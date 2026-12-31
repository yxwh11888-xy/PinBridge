from __future__ import annotations

import base64
import hashlib
import hmac
import io
import json
import re
import secrets
import sys
import tempfile
import threading
import time
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, StrictBool

from pinbridge import __version__
from pinbridge.agents.firmware_gen import (
    USER_BEGIN,
    USER_END,
    generate_firmware_project,
)
from pinbridge.agents.llm_client import (
    call_llm_hardware_advisor,
    get_project_root,
    list_provider_status,
    save_relay_env,
    save_vendor_key_env,
)
from pinbridge.agents.review_report import generate_pre_tapeout_html_report
from pinbridge.core.chips import ChipRegistry, resolve_pin_name
from pinbridge.core.diff_engine import diff_projects, plan_cross_mcu_migration
from pinbridge.core.firmware_audit import audit_firmware_against_schematic
from pinbridge.core.flash_bringup import (
    build_flash_plan,
    make_demo_bringup_log,
    parse_bringup_serial_log,
    run_flash_upload,
)
from pinbridge.core.solver import check_hardware_conflicts
from pinbridge.eda.cli_eco import apply_eco_to_project_copy, generate_cli_eco_js
from pinbridge.eda.detector import (
    close_eda_session,
    detect_environment,
    invoke_eda_script,
    open_eda_session,
    validate_eda_file,
)
from pinbridge.eda.eprj3_parser import parse_eprj3_project
from pinbridge.eda.project_discovery import (
    browse_local_directory,
    discover_local_projects,
    extract_uploaded_eprj3_zip,
)
from pinbridge.eval.benchmark import (
    _IPV4_RE,
    FAULT_BOARDS,
    EvalRunBusyError,
    _redact_hosts,
    _sanitize_report_value,
    run_vendor_benchmark,
)
from pinbridge.mcp_server import TOOLS as MCP_TOOLS

app = FastAPI(title="PinBridge Studio", version=__version__)
STATIC_DIR = Path(__file__).resolve().parent
_CHIP_REGISTRY = ChipRegistry()
_IR_CACHE: dict[str, tuple[tuple[tuple[str, int, int], ...], Any]] = {}
_IR_CACHE_MAX = 16
_SESSION_CSRF_TOKEN = secrets.token_urlsafe(32)
_ALLOWED_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1", "testserver"}
_FW_EXPORT_ALLOWLIST = {
    "platformio.ini",
    "flash_board.bat",
    "include/board_pins.h",
    "include/bsp_init.h",
    "src/bsp_init.cpp",
    "src/smoke_test.cpp",
    "src/user_app.cpp",
    "docs/SMOKE_CHECKLIST.md",
    "docs/PINOUT_HANDOFF.md",
}
_SCH_EXPORT_EXTENSIONS = {
    ".eprj3",
    ".epru",
    ".esch",
    ".esch2",
    ".epcb",
    ".epcb2",
    ".epro",
    ".epro2",
    ".elib",
    ".esym",
    ".efoo",
    ".json",
}
_SCH_EXPORT_SKIP_NAMES = {".pinbridge_managed_copy.json", ".env", "providers.local.yaml"}


def _extract_hostname(host_header: str) -> str:
    raw = (host_header or "").strip()
    if not raw:
        return ""
    parsed = urlparse(f"http://{raw}")
    return (parsed.hostname or "").strip().lower()


@app.middleware("http")
async def _studio_caller_guard(request: Request, call_next: Any) -> Response:
    host_name = _extract_hostname(request.headers.get("host", ""))
    if host_name and host_name not in _ALLOWED_LOOPBACK_HOSTS:
        return JSONResponse(status_code=403, content={"detail": "已拒绝非回环 Host 请求（DNS 重绑定防护）"})

    if request.method.upper() not in ("GET", "HEAD", "OPTIONS"):
        origin = (request.headers.get("origin") or "").strip()
        if origin:
            origin_host = (urlparse(origin).hostname or "").strip().lower()
            if origin_host not in _ALLOWED_LOOPBACK_HOSTS:
                return JSONResponse(status_code=403, content={"detail": "已拒绝跨源写请求（Origin 校验失败）"})
        token = (request.headers.get("x-pinbridge-token") or "").strip()
        if not token or not hmac.compare_digest(token, _SESSION_CSRF_TOKEN):
            return JSONResponse(status_code=403, content={"detail": "缺少或无效的会话令牌（X-PinBridge-Token）"})

    return await call_next(request)


def _project_fw_dir(proj: Path, project_name: str) -> Path:
    """Isolate generated firmware directories by canonical project path hash (never bare display name)."""
    slug = _safe_dir_slug(project_name)
    ident = hashlib.sha256(str(proj.resolve()).encode("utf-8")).hexdigest()[:10]
    return get_project_root() / ".pinbridge_tmp" / f"fw_{slug}_{ident}"


def _is_safe_export_file(path: Path, root: Path) -> bool:
    if _is_reparse_point(path) or not path.is_file():
        return False
    try:
        root_res = root.resolve()
        fp_res = path.resolve()
        if not fp_res.is_relative_to(root_res):
            return False
        # Reject if any intermediate directory between root and file is a symlink/junction.
        cur = path.parent
        while cur != root and cur != cur.parent:
            if _is_reparse_point(cur):
                return False
            cur = cur.parent
    except (OSError, ValueError):
        return False
    return True


def _safe_dir_slug(name: str) -> str:
    slug = "".join(ch if ch.isalnum() or ch in ("_", "-") else "_" for ch in name).strip("_")
    return slug[:64] or "pinbridge_board"


def _extract_user_block_text(text: str) -> str | None:
    m = re.search(re.escape(USER_BEGIN) + r"(.*?)" + re.escape(USER_END), text, re.DOTALL)
    return m.group(1) if m else None


def _strip_user_block_text(text: str) -> str:
    return re.sub(re.escape(USER_BEGIN) + r".*?" + re.escape(USER_END), "", text, count=1, flags=re.DOTALL)


def _looks_like_eda_project_dir(path: Path) -> bool:
    if not path.is_dir():
        return False
    if any(path.glob("*.eprj3")) or any(path.glob("*.epru")):
        return True
    return (path / "sch").is_dir() or (path / "pcb").is_dir()


def _is_reparse_point(path: Path) -> bool:
    try:
        if path.is_symlink():
            return True
        is_junction = getattr(path, "is_junction", None)
        return bool(is_junction and is_junction())
    except OSError:
        return False


def _reject_reparse_components(path: Path, stop_at: Path | None = None) -> None:
    """Reject symlink/junction components in an existing path (optionally below stop_at)."""
    if stop_at is not None:
        try:
            rel = path.relative_to(stop_at)
        except ValueError:
            rel = None
        if rel is not None:
            cur = stop_at
            for part in rel.parts:
                cur = cur / part
                if cur.exists() and _is_reparse_point(cur):
                    raise HTTPException(status_code=400, detail=f"firmware_dir 不允许经过符号链接/目录联接：{cur}")
            return
    cur = path
    while True:
        if cur.exists() and _is_reparse_point(cur):
            raise HTTPException(status_code=400, detail=f"firmware_dir 不允许经过符号链接/目录联接：{cur}")
        if cur == cur.parent:
            break
        cur = cur.parent


def _resolve_sync_firmware_dir(raw: str, base_project: Path, new_project: Path) -> Path:
    """Resolve and containment-check Studio /api/sync firmware_dir.

    Allowed roots: <repo>/.pinbridge_tmp and the OS temp root. Traversal components, reparse points,
    source EDA project directories, and arbitrary absolute paths outside those roots are rejected.
    """
    raw_text = raw.strip()
    normalized_raw = raw_text.replace("\\", "/")
    if ".." in [part for part in normalized_raw.split("/") if part]:
        raise HTTPException(status_code=400, detail="firmware_dir 不允许包含路径穿越 `..` 组件。")
    raw_path = Path(normalized_raw)
    project_root = get_project_root().resolve()
    managed_temp_root = (project_root / ".pinbridge_tmp").resolve()
    system_temp_root = Path(tempfile.gettempdir()).resolve()
    if raw_path.is_absolute():
        _reject_reparse_components(raw_path)
        candidate = raw_path.resolve()
    else:
        _reject_reparse_components(managed_temp_root / raw_path, stop_at=managed_temp_root)
        candidate = (managed_temp_root / raw_path).resolve()
    allowed_roots = [managed_temp_root, system_temp_root]
    if not any(candidate == root or candidate.is_relative_to(root) for root in allowed_roots):
        raise HTTPException(
            status_code=400,
            detail=f"firmware_dir 必须位于受控临时目录 {managed_temp_root} 或系统临时目录内，已拒绝：{candidate}",
        )
    source_projects = [
        base_project.resolve(),
        new_project.resolve(),
        (project_root / "examples").resolve(),
    ]
    for proj in source_projects:
        if candidate == proj or candidate.is_relative_to(proj) or proj.is_relative_to(candidate):
            raise HTTPException(status_code=400, detail="firmware_dir 不能指向或落入源 EDA 工程目录。")
    cur = candidate
    while True:
        if _looks_like_eda_project_dir(cur):
            raise HTTPException(status_code=400, detail=f"firmware_dir 不能位于源 EDA 工程目录内：{cur}")
        if cur == cur.parent:
            break
        cur = cur.parent
    if candidate.exists() and candidate.is_file():
        raise HTTPException(status_code=400, detail="firmware_dir 必须是目录，不能是文件。")
    return candidate


def _project_mtime_sig(proj: Path) -> tuple[tuple[str, int, int], ...]:
    """Compute a per-file (relpath, size, mtime_ns) snapshot signature so editing any older file invalidates cache."""
    if proj.is_file():
        st = proj.stat()
        return ((proj.name, st.st_size, st.st_mtime_ns),)
    entries: list[tuple[str, int, int]] = []
    for pat in ("*.eprj3", "*.epru", "sch/**/*.esch2", "pcb/**/*.epcb2"):
        for f in sorted(proj.glob(pat)):
            try:
                st = f.stat()
                entries.append((f.relative_to(proj).as_posix(), st.st_size, st.st_mtime_ns))
            except OSError:
                pass
    return tuple(entries)


def _parse_cached(proj: Path) -> Any:
    key = str(proj.resolve())
    sig = _project_mtime_sig(proj)
    hit = _IR_CACHE.get(key)
    if hit is not None and hit[0] == sig:
        return hit[1]
    ir = parse_eprj3_project(proj, registry=_CHIP_REGISTRY)
    if len(_IR_CACHE) >= _IR_CACHE_MAX:
        _IR_CACHE.pop(next(iter(_IR_CACHE)))
    _IR_CACHE[key] = (sig, ir)
    return ir


class ProjectReq(BaseModel):
    project_path: str
    run_compile: bool = False
    prefer_live_cli: bool = False
    provider_id: str | None = None
    job_id: str | None = None


class SyncReq(BaseModel):
    base_project: str
    new_project: str
    firmware_dir: str | None = None


class MigrateReq(BaseModel):
    project_path: str
    target_chip: str = "ESP32-C3"


class RelayConfigReq(BaseModel):
    api_base: str
    api_key: str
    model: str


class VendorKeyReq(BaseModel):
    provider_id: str
    api_key: str
    model_override: str | None = None
    base_url_override: str | None = None
    set_as_default: bool = True


class UploadZipReq(BaseModel):
    filename: str
    content_base64: str


class FirmwareAuditReq(BaseModel):
    project_path: str
    code_text: str
    filename: str = "board_pins.h"


class FlashUploadReq(BaseModel):
    project_path: str
    port: str = ""
    dry_run: bool = False


class VerifySerialLogReq(BaseModel):
    project_path: str
    serial_log: str


class AgentRunReq(BaseModel):
    project_path: str
    goal: str = "全面体检该原理图，若有致命电气或烧录缺陷则自动执行 ECO 修复，随后生成固件并为板载外设合成业务驱动代码，最后输出打样前签核报告。"
    provider_id: str | None = None
    max_steps: int = 7
    prefer_live_cli: bool = False


class NlEcoReq(BaseModel):
    project_path: str
    instruction: str
    provider_id: str | None = None
    apply_changes: bool = True


class AgentChatReq(BaseModel):
    project_path: str
    message: str
    provider_id: str | None = None
    prefer_live_cli: bool = False
    run_compile: bool = False
    history: list[dict[str, str]] | None = None
    job_id: str | None = None


class SynthDriversReq(BaseModel):
    project_path: str
    requirement: str = "为板载全部外设编写可编译业务初始化与周期状态汇报驱动代码"
    provider_id: str | None = None


def _resolve_project(path_str: str) -> Path:
    p = Path(path_str)
    if p.exists():
        return p.resolve()
    cand = get_project_root() / "examples" / path_str
    if cand.exists():
        return cand.resolve()
    raise HTTPException(status_code=404, detail=f"找不到工程目录：{path_str}")


def _build_mcu_pinout_view(ir: Any, check: Any) -> list[dict[str, Any]]:
    """Build structured pinout data for the interactive SVG MCU chip visualizer."""
    chip = _CHIP_REGISTRY.resolve(ir.mcu_chip)
    mcu_comp = next((c for c in ir.components if c.designator == ir.mcu_designator), None)
    if not chip or not mcu_comp:
        return []

    conflict_by_pin: dict[str, list[dict[str, Any]]] = {}
    for c in check.conflicts:
        if c.mcu_pin:
            canonical_conflict_pin = resolve_pin_name(chip, c.mcu_pin) or c.mcu_pin
            conflict_by_pin.setdefault(canonical_conflict_pin, []).append(c.model_dump())

    mcu_pin_by_canonical: dict[str, str] = {}
    for raw_pin in mcu_comp.pins:
        canonical_pin = resolve_pin_name(chip, raw_pin) or raw_pin
        mcu_pin_by_canonical.setdefault(canonical_pin, raw_pin)

    pins_spec = chip.get("pins", {})
    pinout: list[dict[str, Any]] = []
    # Keep deterministic visual ordering matching chip spec (one entry per physical pad)
    for pin_name, spec in pins_spec.items():
        raw_pin = mcu_pin_by_canonical.get(pin_name)
        if raw_pin is None and pin_name not in conflict_by_pin:
            continue
        net = mcu_comp.pins.get(raw_pin, "") if raw_pin is not None else ""
        is_connected = bool(net) and (len(ir.nets.get(net, [])) > 1 or not net.startswith("NET_"))
        conflicts = conflict_by_pin.get(pin_name, [])
        if conflicts:
            status = "conflict"
        elif spec.get("direction") == "power":
            status = "power"
        elif spec.get("direction") == "reserved":
            status = "reserved"
        elif is_connected:
            status = "bound"
        elif spec.get("strapping"):
            status = "strapping"
        else:
            status = "free"

        pinout.append(
            {
                "pin_name": pin_name,
                "pin_num": spec.get("pin_num", ""),
                "direction": spec.get("direction", "io"),
                "strapping": bool(spec.get("strapping")),
                "strapping_rule": spec.get("strapping_rule", ""),
                "functions": spec.get("functions", []),
                "net": net if is_connected else "",
                "status": status,
                "conflicts": conflicts,
            }
        )
    return pinout


_LATEST_AI_BY_PROJECT: dict[str, dict[str, Any]] = {}
_LATEST_DEEP_AUDIT_BY_PROJECT: dict[str, dict[str, Any]] = {}
_CHAT_HISTORY_BY_PROJECT: dict[str, list[dict[str, str]]] = {}

# ---------------------------------------------------------------------------
# Cooperative job cancellation registry (Studio Stop buttons / AbortController)
# ---------------------------------------------------------------------------
_JOB_LOCK = threading.Lock()
_JOBS: dict[str, dict[str, Any]] = {}
_JOBS_MAX = 64


def _clean_job_id(raw: str | None) -> str:
    return re.sub(r"[^A-Za-z0-9_-]", "", str(raw or ""))[:64]


def _job_create(job_id: str | None, kind: str) -> dict[str, Any] | None:
    """Register (or re-attach to) a client-generated job id so Stop can race ahead of the worker."""
    jid = _clean_job_id(job_id)
    if not jid:
        return None
    with _JOB_LOCK:
        job = _JOBS.get(jid)
        if job is not None and job["status"] == "running":
            return job
        if len(_JOBS) >= _JOBS_MAX:
            stale = next((k for k, v in _JOBS.items() if v["status"] != "running"), next(iter(_JOBS)))
            _JOBS.pop(stale, None)
        job = {
            "id": jid,
            "kind": kind,
            "status": "running",
            "phase": "启动",
            "cancel": threading.Event(),
            "t0": time.monotonic(),
            "elapsed_sec": 0.0,
        }
        _JOBS[jid] = job
        return job


def _job_phase(job: dict[str, Any] | None, phase: str) -> None:
    if job is not None:
        with _JOB_LOCK:
            job["phase"] = phase


def _job_cancelled(job: dict[str, Any] | None) -> bool:
    return bool(job is not None and job["cancel"].is_set())


def _job_should_cancel(job: dict[str, Any] | None):
    if job is None:
        return None
    return job["cancel"].is_set


def _job_finish(job: dict[str, Any] | None, status: str) -> None:
    if job is not None:
        with _JOB_LOCK:
            job["status"] = status
            job["elapsed_sec"] = round(time.monotonic() - job["t0"], 2)


def _job_public(job: dict[str, Any]) -> dict[str, Any]:
    with _JOB_LOCK:
        elapsed = round(time.monotonic() - job["t0"], 2) if job["status"] == "running" else job["elapsed_sec"]
        return {
            "found": True,
            "job_id": job["id"],
            "kind": job["kind"],
            "status": job["status"],
            "phase": job["phase"],
            "cancel_requested": job["cancel"].is_set(),
            "elapsed_sec": elapsed,
        }


class JobCancelReq(BaseModel):
    job_id: str


@app.post("/api/jobs/cancel")
def api_jobs_cancel(req: JobCancelReq) -> dict[str, Any]:
    """Request cooperative cancellation of a running Studio job (chat / deep-audit / ECO).

    Cancellation is honored at safe checkpoints (between LLM retries / SSE chunks / ReAct steps /
    ECO phases). An in-flight atomic ECO write-back always finishes safely on its isolated copy.
    """
    jid = _clean_job_id(req.job_id)
    with _JOB_LOCK:
        job = _JOBS.get(jid)
    if job is None:
        raise HTTPException(status_code=404, detail=f"未知或已过期的任务 ID：{jid}")
    job["cancel"].set()
    return {"ok": True, **_job_public(job)}


@app.get("/api/jobs/{job_id}")
def api_job_status(job_id: str) -> dict[str, Any]:
    jid = _clean_job_id(job_id)
    with _JOB_LOCK:
        job = _JOBS.get(jid)
    if job is None:
        raise HTTPException(status_code=404, detail=f"未知或已过期的任务 ID：{jid}")
    return {"ok": True, **_job_public(job)}


def _chat_cancelled_envelope(proj: Path, partial_reply: str = "") -> dict[str, Any]:
    reply = "[已中断] 本次回复已被你停止，服务端任务已请求取消。"
    if partial_reply:
        reply += f"\n\n已完成的部分结论：\n{partial_reply}"
    return {
        "ok": False,
        "cancelled": True,
        "intent": "cancelled",
        "mode": "cancelled",
        "passed": False,
        "final_project_path": str(proj).replace("\\", "/"),
        "schematic_modified": False,
        "user_reply": reply,
        "artifacts": {},
        "clean_steps": [],
    }


def _record_chat_turn(proj_key: str, user_msg: str, assistant_reply: str) -> None:
    hist = _CHAT_HISTORY_BY_PROJECT.setdefault(proj_key, [])
    hist.append({"role": "user", "content": user_msg[:400]})
    hist.append({"role": "assistant", "content": assistant_reply[:600]})
    if len(hist) > 6:
        del hist[:-6]


def _classify_followup_repair_tiers(
    proj: Path,
    ir: Any,
    chk: Any,
    latest_da: dict[str, Any] | None,
) -> dict[str, Any]:
    """Deterministically partition rule-level vs deep-audit findings into honest A/B/C repair tiers."""
    is_eprj3_dir = bool(proj.is_dir() and list(proj.glob("*.eprj3")))
    auto_fixable: list[dict[str, Any]] = []
    script_only: list[dict[str, Any]] = []
    manual_bom_required: list[dict[str, Any]] = []

    for act in chk.eco_plan or []:
        item = {
            "source": "deterministic_rule",
            "title": f"{act.target_designator} ({act.action_type})",
            "detail": act.rationale,
        }
        if is_eprj3_dir:
            auto_fixable.append(item)
        else:
            script_only.append(item)

    for f in (latest_da or {}).get("findings") or []:
        refs = " / ".join((f.get("components") or []) + (f.get("nets") or []))
        manual_bom_required.append(
            {
                "source": "deep_audit",
                "severity": f.get("severity") or "MEDIUM",
                "category": f.get("category") or "电路拓扑",
                "title": f.get("title") or "",
                "refs": refs,
                "reason": f.get("engineering_reason") or "",
                "actionable_fix": f.get("actionable_fix") or "",
            }
        )

    return {
        "project_format": "eprj3_writable" if is_eprj3_dir else "epro2_readonly",
        "auto_fixable": auto_fixable,
        "script_only": script_only,
        "manual_bom_required": manual_bom_required,
    }


_STUDIO_CSP = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; "
    "font-src 'self' data:; "
    "connect-src 'self'; "
    "object-src 'none'; "
    "base-uri 'none'; "
    "frame-ancestors 'none'"
)


@app.get("/", response_class=HTMLResponse)
def index() -> HTMLResponse:
    raw_html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    token_meta = f'<meta name="pinbridge-token" content="{_SESSION_CSRF_TOKEN}">'
    if "</head>" in raw_html:
        injected = raw_html.replace("</head>", f"  {token_meta}\n</head>", 1)
    else:
        injected = f"{token_meta}\n{raw_html}"
    return HTMLResponse(
        content=injected,
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
            "Content-Security-Policy": _STUDIO_CSP,
            "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "DENY",
            "Referrer-Policy": "no-referrer",
        },
    )


@app.get("/favicon.svg")
@app.get("/favicon.ico")
def favicon() -> Response:
    svg_path = STATIC_DIR / "favicon.svg"
    if svg_path.is_file():
        return Response(content=svg_path.read_text(encoding="utf-8"), media_type="image/svg+xml")
    raise HTTPException(status_code=404, detail="favicon not found")


@app.get("/design-lab", response_class=HTMLResponse)
def design_lab() -> str:
    demo = get_project_root() / "docs" / "ui_design_concepts.html"
    if not demo.is_file():
        raise HTTPException(status_code=404, detail="Design concepts preview not found")
    return demo.read_text(encoding="utf-8")


_EVAL_DISPLAY_NAMES: dict[str, str] = {
    "custom_relay_grok_4_7": "Grok 4.7",
    "custom_relay_claude": "Claude",
    "custom_relay_gpt": "GPT",
    "custom_relay_gpt_6_1_sol": "GPT 6.1 Sol",
    "custom_relay_gemini": "Gemini",
    "tokenhub_deepseek_v41_flash": "DeepSeek V4.1 Flash",
    "tokenhub_deepseek_v4_pro": "DeepSeek V4 Pro",
    "tokenhub_glm_54": "GLM 5.4",
    "tokenhub_hy4_flash": "混元 HY4 Flash",
    "tokenhub_kimi_k31_pro": "Kimi K3.1 Pro",
    "kimi": "Kimi K3.2 Flash",
    "hunyuan_free": "混元 HY4 Free",
    "siliconflow": "硅基流动 SiliconFlow",
    "volcengine": "字节火山方舟（豆包）",
    "zhipu": "智谱 AI（GLM）",
    "anthropic": "Anthropic（Claude）",
    "google": "Google（Gemini）",
    "grok": "xAI（Grok）",
    "hunyuan": "腾讯混元",
    "moonshot": "月之暗面（Kimi）",
    "openai": "OpenAI（GPT）",
}

_NEUTRAL_RELAY_LABELS: dict[str, str] = {
    "channel_a": "第三方中转通道 A",
    "channel_b": "第三方中转通道 B",
    "channel_c": "第三方中转通道 C",
    "relay_slot": "中转槽位",
}


def _neutral_relay_channel(report_id: str, category: str) -> tuple[str, str]:
    """Map internal relay report prefixes to deterministic neutral public channel labels."""
    if category != "relay":
        return "", ""
    if report_id.startswith("custom_relay"):
        return "channel_a", _NEUTRAL_RELAY_LABELS["channel_a"]
    if report_id.startswith("tokenhub_"):
        return "channel_b", _NEUTRAL_RELAY_LABELS["channel_b"]
    return "channel_c", _NEUTRAL_RELAY_LABELS["channel_c"]


def _neutralize_channel_slugs(text: str, channel_label: str) -> str:
    """Replace internal relay slug strings (tokenhub / custom_relay) with neutral public labels."""
    if not text:
        return ""
    s = str(text)
    fallback = channel_label or _NEUTRAL_RELAY_LABELS["relay_slot"]
    s = re.sub(r"tokenhub\s+relay", fallback, s, flags=re.IGNORECASE)
    s = re.sub(r"custom_relay", fallback, s, flags=re.IGNORECASE)
    s = re.sub(r"tokenhub", fallback, s, flags=re.IGNORECASE)
    return s


def _extract_eval_failure_reason(
    raw: dict[str, Any],
    all_pass: bool,
    cases_passed: int,
    cases_total: int,
    react_passed: int,
    react_total: int,
    da_passed: int,
    da_total: int,
    da_skipped: bool,
    redact_hosts: set[str],
) -> str:
    """Extract a concise, honest, non-secret failure reason from a FAIL result.json record."""
    if all_pass:
        return ""
    cases = raw.get("cases") if isinstance(raw.get("cases"), list) else []
    ag = raw.get("agent_tool_calling_eval") if isinstance(raw.get("agent_tool_calling_eval"), dict) else {}
    da = raw.get("deep_audit_eval") if isinstance(raw.get("deep_audit_eval"), dict) else {}

    err_blob = " ".join(
        [
            str(ag.get("error") or ""),
            str(da.get("error") or ""),
            *[str(c.get("llm_error") or "") for c in cases if isinstance(c, dict)],
        ]
    ).lower()

    if ag.get("mode") == "skipped_provider_unavailable" or da_skipped:
        if "429" in err_blob or "too many requests" in err_blob or "rate limit" in err_blob:
            return "上游限流 (HTTP 429)，探针已跳过"
        if "503" in err_blob or "no_healthy_account" in err_blob:
            return "上游端点不可用 (HTTP 503)，探针已跳过"
        if "401" in err_blob or "403" in err_blob:
            return "上游鉴权失败，探针已跳过"
        if "timeout" in err_blob or "timed out" in err_blob:
            return "上游响应超时，探针已跳过"
        return "上游端点不可用，探针已跳过"

    reasons: list[str] = []
    if cases_total > 0 and cases_passed < cases_total:
        if "429" in err_blob:
            reasons.append(f"案例受限流影响 ({cases_passed}/{cases_total})")
        elif "503" in err_blob:
            reasons.append(f"案例端点 503 ({cases_passed}/{cases_total})")
        else:
            reasons.append(f"案例未全过 ({cases_passed}/{cases_total})")

    if react_total > 0 and react_passed < react_total:
        actions = ag.get("actions") if isinstance(ag.get("actions"), list) else []
        retries = sum(1 for a in actions if a == "format_retry")
        if retries >= 3:
            reasons.append(f"ReAct 未闭环 ({react_passed}/{react_total} · 格式重试)")
        else:
            reasons.append(f"ReAct 未闭环 ({react_passed}/{react_total})")

    if da_total > 0 and da_passed == 0:
        da_err = _sanitize_report_value(str(da.get("error") or "").strip(), redact_hosts)
        if "json" in da_err.lower():
            reasons.append("深审未返回有效 JSON")
        elif (
            "incomplete chunked read" in da_err.lower()
            or "peer closed connection" in da_err.lower()
            or "server disconnected" in da_err.lower()
        ):
            reasons.append("深审上游连接中断 (chunked EOF)")
        elif "unexpected_eof_while_reading" in da_err.lower():
            reasons.append("深审上游连接中断 (SSL EOF)")
        elif da_err:
            reasons.append(f"深审失败：{da_err[:36]}")
        else:
            reasons.append("深审未通过")

    return "；".join(reasons) if reasons else "未通过严格闭环验收"


def _collect_private_provider_hosts(raw_providers: list[dict[str, Any]] | None = None) -> set[str]:
    provs = raw_providers if raw_providers is not None else list_provider_status()
    hosts: set[str] = set()
    for p in provs:
        if p.get("source") != "official":
            hosts |= _redact_hosts(p)
    return hosts


def _sanitize_public_providers(raw_providers: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Strip any non-official relay base_url / IPv4 / hostname before returning provider status to browser UI."""
    provs = raw_providers if raw_providers is not None else list_provider_status()
    redact_hosts = _collect_private_provider_hosts(provs)
    cleaned: list[dict[str, Any]] = []
    for p in provs:
        item = dict(p)
        base_url = str(item.get("base_url") or "").strip()
        if item.get("source") != "official" or _IPV4_RE.search(base_url):
            item["base_url"] = ""
        item["vendor"] = _sanitize_report_value(str(item.get("vendor") or ""), redact_hosts)
        item["model"] = _sanitize_report_value(str(item.get("model") or ""), redact_hosts)
        cleaned.append(item)
    return cleaned


def _friendly_eval_display_name(report_id: str, vendor: str, model: str, category: str) -> str:
    if report_id in _EVAL_DISPLAY_NAMES:
        return _EVAL_DISPLAY_NAMES[report_id]
    if report_id == "deepseek":
        return "DeepSeek V4.1 Flash" if category == "relay" else "DeepSeek（深度求索）"
    if report_id == "dashscope":
        return "Qwen4 Max" if category == "relay" else "阿里云百炼（通义千问）"
    m_low = model.lower()
    r_low = report_id.lower()
    if report_id.startswith("custom_relay"):
        if "claude" in m_low or "claude" in r_low:
            return "Claude"
        if "grok" in m_low or "grok" in r_low:
            return "Grok 4.7" if ("4.7" in m_low or "4_7" in r_low) else "Grok"
        if "gpt" in m_low or "gpt" in r_low:
            return "GPT"
        if "gemini" in m_low or "gemini" in r_low:
            return "Gemini"
        return model or "中转槽位"
    if report_id.startswith("tokenhub_"):
        return model or "中转槽位"
    return vendor or model or "中转槽位"


def load_eval_reports_status(reports_dir: Path | None = None) -> dict[str, Any]:
    """Load and sanitize all eval_reports/*/result.json records for Studio vendor & relay verification badges."""
    rdir = reports_dir if reports_dir is not None else (get_project_root() / "eval_reports")
    redact_hosts = _collect_private_provider_hosts()
    official_entries: list[dict[str, Any]] = []
    relay_entries: list[dict[str, Any]] = []
    legacy_entries: list[dict[str, Any]] = []

    if rdir.is_dir():
        for res_file in sorted(rdir.glob("*/result.json")):
            try:
                raw = json.loads(res_file.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(raw, dict):
                continue
            report_id = res_file.parent.name
            pid = str(raw.get("provider_id") or report_id)
            ver = str(raw.get("pinbridge_version") or "").strip()
            is_current_ver = ver.startswith(("0.3", "0.4"))
            raw_source = str(raw.get("source") or "").strip().lower()
            compliance = str(raw.get("compliance") or "").strip().lower()
            all_pass = bool(raw.get("all_pass"))
            vendor = str(raw.get("vendor") or pid)
            model = str(raw.get("model") or "")

            if is_current_ver and raw_source == "official" and compliance != "dev_only":
                category = "official"
                source = "official"
                badge_label = "official · PASS" if all_pass else "official · FAIL"
            elif raw_source == "relay" or report_id.startswith(("custom_relay", "tokenhub_")):
                category = "relay"
                source = "relay"
                badge_label = "relay · PASS" if all_pass else "relay · FAIL"
            else:
                category = "legacy"
                source = raw_source or "unlabeled"
                badge_label = "v0.1 早期连通"

            cases = raw.get("cases") if isinstance(raw.get("cases"), list) else []
            cases_total = len(cases)
            cases_passed = sum(1 for c in cases if isinstance(c, dict) and c.get("passed"))

            ag = raw.get("agent_tool_calling_eval")
            if isinstance(ag, dict):
                if ag.get("mode") == "skipped_provider_unavailable":
                    react_total = len(FAULT_BOARDS)
                    react_passed = 0
                else:
                    bg = ag.get("boards_guarded") if isinstance(ag.get("boards_guarded"), list) else []
                    react_total = len(bg) or len(FAULT_BOARDS)
                    react_passed = sum(1 for b in bg if isinstance(b, dict) and b.get("passed"))
            else:
                react_total = 0
                react_passed = 0

            da = raw.get("deep_audit_eval")
            if isinstance(da, dict):
                da_total = 1
                da_passed = 1 if da.get("ok") else 0
                da_skipped = da.get("mode") == "skipped_provider_unavailable"
            else:
                da_total = 0
                da_passed = 0
                da_skipped = False

            boards_total = cases_total + react_total + da_total
            boards_passed = cases_passed + react_passed + da_passed
            if react_total > 0 or da_total > 0:
                da_txt = "深审跳过" if da_skipped else ("深审PASS" if da_passed else "深审FAIL")
                board_summary = f"{boards_passed}/{boards_total}项 · {cases_passed}/{cases_total}案例 · {react_passed}/{react_total}板 · {da_txt}"
            else:
                board_summary = f"{cases_passed}/{cases_total}案例 · v0.1连通(无闭环)"

            relay_channel, relay_channel_label = _neutral_relay_channel(report_id, category)
            safe_vendor = _neutralize_channel_slugs(vendor, relay_channel_label)
            display_name = _friendly_eval_display_name(report_id, safe_vendor, model, category)
            failure_reason = _extract_eval_failure_reason(
                raw=raw,
                all_pass=all_pass,
                cases_passed=cases_passed,
                cases_total=cases_total,
                react_passed=react_passed,
                react_total=react_total,
                da_passed=da_passed,
                da_total=da_total,
                da_skipped=da_skipped,
                redact_hosts=redact_hosts,
            )
            failure_reason = _neutralize_channel_slugs(failure_reason, relay_channel_label)

            entry = {
                "report_id": report_id,
                "provider_id": pid,
                "display_name": display_name,
                "vendor": safe_vendor,
                "model": model,
                "category": category,
                "source": source,
                "relay_channel": relay_channel,
                "relay_channel_label": relay_channel_label,
                "endpoint_type": str(raw.get("endpoint_type") or ""),
                "pinbridge_version": ver or "0.1.0",
                "git_sha": str(raw.get("git_sha") or ""),
                "tested_at": str(raw.get("tested_at") or ""),
                "elapsed_sec": raw.get("elapsed_sec"),
                "all_pass": all_pass,
                "badge_label": badge_label,
                "cases_passed": cases_passed,
                "cases_total": cases_total,
                "react_boards_passed": react_passed,
                "react_boards_total": react_total,
                "deep_audit_passed": da_passed,
                "deep_audit_total": da_total,
                "boards_passed": boards_passed,
                "boards_total": boards_total,
                "board_summary": board_summary,
                "failure_reason": failure_reason,
            }
            if category == "official":
                official_entries.append(entry)
            elif category == "relay":
                relay_entries.append(entry)
            else:
                legacy_entries.append(entry)

    official_entries.sort(key=lambda x: (0 if x["all_pass"] else 1, x["report_id"]))
    channel_rank = {"channel_a": 0, "channel_b": 1, "channel_c": 2}
    slot_rank = {
        "custom_relay_grok_4_7": 0,
        "custom_relay_claude": 1,
        "custom_relay_gpt": 2,
        "custom_relay_gpt_6_1_sol": 3,
        "custom_relay_gemini": 4,
    }
    relay_entries.sort(
        key=lambda x: (
            0 if x["all_pass"] else 1,
            channel_rank.get(x["relay_channel"], 3),
            slot_rank.get(x["report_id"], 9),
            x["display_name"],
            x["report_id"],
        )
    )
    legacy_entries.sort(key=lambda x: x["report_id"])

    payload = {
        "counts": {
            "total_reports": len(official_entries) + len(relay_entries) + len(legacy_entries),
            "official_total": len(official_entries),
            "official_passed": sum(1 for x in official_entries if x["all_pass"]),
            "relay_total": len(relay_entries),
            "relay_passed": sum(1 for x in relay_entries if x["all_pass"]),
            "legacy_total": len(legacy_entries),
        },
        "official_entries": official_entries,
        "relay_entries": relay_entries,
        "legacy_entries": legacy_entries,
    }
    return _sanitize_report_value(payload, redact_hosts)


@app.get("/api/eval/status")
def api_eval_status() -> dict[str, Any]:
    """Return sanitized official & relay G5 benchmark verification badges across all eval_reports/*."""
    return load_eval_reports_status()


@app.get("/api/health")
def api_health() -> dict[str, Any]:
    """Lightweight health check for multi-port discovery (.eext / launchers / portable smoke tests)."""
    return {
        "ok": True,
        "service": "pinbridge-studio",
        "version": __version__,
    }


@app.get("/api/overview")
def api_overview() -> dict[str, Any]:
    root = get_project_root()
    examples_dir = root / "examples"
    examples = []
    labels = {
        "esp32s3_ai_badge": ("ESP32-S3", "正常闭环", "AI 随身语音徽章", "OLED + I2S 麦克风 + 功放 + WS2812", "verified"),
        "esp32s3_fault_strapping_i2c": ("ESP32-S3", "防炸板拦截", "Strapping / I2C 故障板", "GPIO0 强下拉 + I2C 缺上拉 + GPIO46 只读脚", "fault"),
        "esp32s3_flash_power_fault": ("ESP32-S3", "通电/烧录拦截", "Type-C 与烧录故障板", "CC 缺 5.1kΩ 无供电 + CH340 TX/RX 接反 + EN 短地", "fault"),
        "esp32s3_ai_badge_rev2": ("ESP32-S3", "改版增量", "AI 徽章 Rev2 改版", "I2C 挪脚 GPIO17/18 + 新增 W25Q64 Flash", "verified"),
        "stm32f103_sensor_node": ("STM32F103", "跨主控源", "STM32 温湿度传感节点", "ARM Cortex-M3 工业节点，支持跨主控迁移", "verified"),
        "esp32_classic_smart_relay": ("ESP32", "5 项高危故障", "工业继电器控制板", "SPI Flash 保留脚 + GPIO12 1.8V + 5V 上拉 + 地址冲突", "fault"),
        "ch32v307_industrial_gateway": ("CH32V307", "国产 RISC-V", "沁恒工业通信网关", "双外设共享 SPI + SHT30 I2C + RS485 串口", "verified"),
        "rp2040_robot_controller": ("RP2040", "双核运动控", "机器人底盘控制器", "多设备共享 I2C (IMU+OLED) + 双路电机 PWM", "verified"),
        "esp32c3_iot_battery_node": ("ESP32-C3", "低功耗 IoT", "电池传感监测节点", "BME280 环境传感 + VBAT 电量 ADC + 调试口", "verified"),
        "stm32f103_industrial_node": ("STM32F103", "复杂真板·双晶振", "STM32 工业节点（8M+32.768k 晶振）", "8MHz HSE + 32.768kHz LSE + USB-C 5.1kΩ + RS485 + I2C + SPI Flash + SWD", "verified"),
        "esp32s3_ai_voice_devkit": ("ESP32-S3", "复杂真板·RTC晶振", "ESP32-S3 AI 语音开发板", "32.768kHz 晶振 + USB-C CC + I2S 麦/功放 + SPI LCD + I2C IMU + LDO", "verified"),
        "rp2040_usb_bridge": ("RP2040", "复杂真板·12M晶振", "RP2040 USB 桥接板", "12MHz 晶振 + W25Q128 QSPI Flash + USB-C + 3.3V Buck + 双 I2C/SPI", "verified"),
        "ai_drawn_broken_complex_board": ("ESP32-S3", "AI 画板排雷", "AI 辅助复杂板（3 项隐性炸板陷阱）", "原厂 ERC 全绿但缺 CC 5.1kΩ / GPIO0 强下拉 / UART 接反，一键 ECO 归零", "fault"),
    }
    ordered_names = [
        "stm32f103_industrial_node",
        "esp32s3_ai_voice_devkit",
        "rp2040_usb_bridge",
        "ai_drawn_broken_complex_board",
        "esp32s3_ai_badge",
        "esp32s3_fault_strapping_i2c",
        "esp32s3_flash_power_fault",
        "esp32_classic_smart_relay",
        "ch32v307_industrial_gateway",
        "rp2040_robot_controller",
        "esp32c3_iot_battery_node",
        "esp32s3_ai_badge_rev2",
        "stm32f103_sensor_node",
    ]
    if examples_dir.is_dir():
        found_dirs = {d.name: d for d in examples_dir.iterdir() if d.is_dir() and list(d.glob("*.eprj3"))}
        iter_names = [n for n in ordered_names if n in found_dirs] + sorted(
            n for n in found_dirs if n not in ordered_names
        )
        for name in iter_names:
            d = found_dirs[name]
            mcu, tag, title, desc, status = labels.get(name, ("CUSTOM", "本地工程", name, name, "verified"))
            examples.append(
                {
                    "name": name,
                    "mcu": mcu,
                    "tag": tag,
                    "title": title,
                    "desc": desc,
                    "status": status,
                    "path": str(d).replace("\\", "/"),
                }
            )
    return {
        "version": __version__,
        "env": None,
        "chips": _CHIP_REGISTRY.list_chips(),
        "examples": examples,
        "discovered": None,
        "providers": _sanitize_public_providers(),
        "eval_status": load_eval_reports_status(),
    }


@app.get("/api/env")
def api_env(refresh: bool = False) -> dict[str, Any]:
    """Asynchronous environment probe & local JLCEDA project discovery (cached 30s)."""
    root = get_project_root()
    env = detect_environment(check_doctor=True, force_refresh=refresh)
    return {
        "env": env.to_dict(),
        "discovered": discover_local_projects(root, eda_env=env),
    }


@app.post("/api/analyze")
def api_analyze(req: ProjectReq) -> dict[str, Any]:
    proj = _resolve_project(req.project_path)
    try:
        ir = _parse_cached(proj)
    except (ValueError, FileNotFoundError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    check = check_hardware_conflicts(ir, registry=_CHIP_REGISTRY)
    pinout = _build_mcu_pinout_view(ir, check)
    return {
        "ir": ir.model_dump(),
        "check": check.model_dump(),
        "pinout": pinout,
    }


@app.post("/api/fix")
def api_fix(req: ProjectReq) -> dict[str, Any]:
    job = _job_create(req.job_id, "eco")
    try:
        res = _api_fix_impl(req, job)
    except Exception:
        _job_finish(job, "failed")
        raise
    _job_finish(job, "cancelled" if res.get("cancelled") else ("completed" if (res.get("already_clean") or (res.get("eco") or {}).get("ok")) else "failed"))
    if job is not None:
        res["job"] = _job_public(job)
    return res


def _api_fix_impl(req: ProjectReq, job: dict[str, Any] | None) -> dict[str, Any]:
    proj = _resolve_project(req.project_path)
    _job_phase(job, "校验 20 项硬规则")
    ir = _parse_cached(proj)
    check = check_hardware_conflicts(ir, registry=_CHIP_REGISTRY)
    if check.passed:
        return {
            "already_clean": True,
            "eco": {
                "ok": True,
                "mode": "already_clean",
                "output_project_dir": str(proj).replace("\\", "/"),
                "message": "当前工程已通过全部电气与烧录安全门禁，无需修改。",
            },
            "cli_js": "",
            "fixed_ir": ir.model_dump(),
            "recheck": check.model_dump(),
            "check": check.model_dump(),
            "pinout": _build_mcu_pinout_view(ir, check),
        }
    if proj.is_file() or not list(proj.glob("*.eprj3")):
        cli_js = generate_cli_eco_js(check.eco_plan)
        return {
            "already_clean": False,
            "eco": {
                "ok": True,
                "mode": "eco_script_only",
                "output_project_dir": str(proj).replace("\\", "/"),
                "message": "单文件 .epro2 为只读归档，已为你生成可直接执行的嘉立创专业版 SCH_Source* ECO 修复脚本；在嘉立创专业版另存为 .eprj3 目录后即可一键自动写回。",
            },
            "cli_js": cli_js,
            "fixed_ir": ir.model_dump(),
            "recheck": check.model_dump(),
            "pinout": _build_mcu_pinout_view(ir, check),
        }
    env = detect_environment(check_doctor=True)
    if _job_cancelled(job):
        return {
            "cancelled": True,
            "already_clean": False,
            "eco": {"ok": False, "mode": "cancelled", "output_project_dir": str(proj).replace("\\", "/"), "message": "[已中断] 写回前被用户取消，原工程未做任何修改。"},
            "cli_js": "",
            "fixed_ir": ir.model_dump(),
            "recheck": check.model_dump(),
            "check": check.model_dump(),
            "pinout": _build_mcu_pinout_view(ir, check),
        }
    ts_tag = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:19]
    out_copy = get_project_root() / ".pinbridge_tmp" / f"{_safe_dir_slug(proj.name)}_eco_{ts_tag}"
    use_live = bool(req.prefer_live_cli and env.ok and env.editor_connected)
    _job_phase(job, "写入嘉立创（安全副本）" if not use_live else "写入嘉立创（真机 CLI）")
    live_failure_reason: str | None = None
    eco_res = apply_eco_to_project_copy(
        proj,
        check.eco_plan,
        output_dir=out_copy,
        eda_env=env,
        prefer_live_cli=use_live,
    )
    if req.prefer_live_cli and not use_live:
        live_failure_reason = (
            "未检测到已连接的嘉立创EDA专业版客户端，已自动回退为离线安全副本修补（未执行原生 format validate）"
        )
        eco_res["mode"] = "offline_fallback"
        eco_res["requested_mode"] = "live_lceda_cli"
        eco_res["fallback_from_live"] = True
        eco_res["fallback_reason"] = live_failure_reason
    elif use_live and not eco_res.get("ok"):
        live_failure_reason = (
            eco_res.get("failure_reason")
            or eco_res.get("error")
            or "真机 CLI 调用或原生 format validate 未通过"
        )
        live_attempt_summary = {
            "invoke_ok": eco_res.get("invoke_ok"),
            "native_validate_passed": eco_res.get("native_validate_passed"),
            "failure_reason": live_failure_reason,
            "post_eco_format_validate": eco_res.get("post_eco_format_validate") or [],
        }
        eco_res = apply_eco_to_project_copy(
            proj,
            check.eco_plan,
            output_dir=out_copy,
            eda_env=env,
            prefer_live_cli=False,
        )
        eco_res["mode"] = "offline_fallback"
        eco_res["requested_mode"] = "live_lceda_cli"
        eco_res["fallback_from_live"] = True
        eco_res["fallback_reason"] = f"真机 CLI 未完成验证（{live_failure_reason}），已回退为离线安全副本修补"
        eco_res["live_attempt"] = live_attempt_summary

    _job_phase(job, "正在重读副本并复核电气规则")
    fixed_ir = parse_eprj3_project(eco_res["output_project_dir"], registry=_CHIP_REGISTRY)
    recheck = check_hardware_conflicts(fixed_ir, registry=_CHIP_REGISTRY)

    mode_final = str(eco_res.get("mode") or "offline_eprj3_copy_patch")
    native_ok = bool(eco_res.get("native_validate_passed"))
    fallback_from_live = bool(eco_res.get("fallback_from_live"))
    remain_crit = recheck.critical_count
    remain_warn = recheck.warning_count

    if remain_crit > 0:
        ver_status = "partial_fix"
        ver_headline = f"部分修复，仍余 {remain_crit} 项致命冲突"
        ver_reason = eco_res.get("fallback_reason") or eco_res.get("failure_reason") or "部分规则需手工或架构级修改"
        _job_phase(job, f"复核完成：仍余 {remain_crit} 项致命冲突")
    elif fallback_from_live or mode_final == "offline_fallback":
        ver_status = "offline_fallback"
        ver_headline = "已回退离线副本（电气复检 0 致命，未完成原生校验）"
        ver_reason = eco_res.get("fallback_reason") or "真机 CLI 不可用或未通过原生校验"
        _job_phase(job, "已回退离线副本（未完成原生校验）")
    elif mode_final == "live_lceda_cli" and native_ok:
        ver_status = "live_verified_zero"
        ver_headline = "真机已复验归零（0 致命 · 原生 0E/0W）"
        ver_reason = ""
        _job_phase(job, "真机复验归零（0E/0W）")
    elif mode_final == "live_lceda_cli" and not native_ok:
        ver_status = "live_unverified_native"
        ver_headline = "未完成原生校验（真机写回后电气复检 0 致命）"
        ver_reason = eco_res.get("failure_reason") or "原生 format validate 缺失或未通过"
        _job_phase(job, "电气复检 0 致命（未完成原生校验）")
    else:
        ver_status = "offline_verified_zero"
        ver_headline = "离线安全副本修复完成（电气复检 0 致命，未执行原生校验）"
        ver_reason = "显式离线副本模式"
        _job_phase(job, "离线副本复检 0 致命")

    verification = {
        "status": ver_status,
        "headline": ver_headline,
        "reason": ver_reason,
        "mode": mode_final,
        "fallback_from_live": fallback_from_live,
        "native_validate_passed": native_ok,
        "remaining_critical": remain_crit,
        "remaining_warning": remain_warn,
    }
    cli_js = Path(eco_res["cli_script_path"]).read_text(encoding="utf-8")
    return {
        "already_clean": False,
        "cancelled": False,
        "eco": eco_res,
        "verification": verification,
        "cli_js": cli_js,
        "fixed_ir": fixed_ir.model_dump(),
        "recheck": recheck.model_dump(),
        "pinout": _build_mcu_pinout_view(fixed_ir, recheck),
    }


@app.post("/api/build")
def api_build(req: ProjectReq) -> dict[str, Any]:
    proj = _resolve_project(req.project_path)
    ir = _parse_cached(proj)
    check = check_hardware_conflicts(ir, registry=_CHIP_REGISTRY)
    if not check.passed:
        raise HTTPException(status_code=400, detail=f"存在 {check.critical_count} 个致命冲突，请先执行受控 ECO 修复后再生成固件！")
    if not ir.mcu_chip:
        raise HTTPException(status_code=400, detail="当前工程为独立扩展板（无主控 MCU），无需生成固件。")
    out_dir = _project_fw_dir(proj, ir.project_name)
    res = generate_firmware_project(ir, out_dir, registry=_CHIP_REGISTRY, run_compile=req.run_compile)
    previews: dict[str, str] = {}
    for rel in [
        "include/board_pins.h",
        "src/bsp_init.cpp",
        "src/smoke_test.cpp",
        "src/user_app.cpp",
        "platformio.ini",
        "docs/PINOUT_HANDOFF.md",
    ]:
        fp = out_dir / rel
        if fp.is_file():
            previews[rel] = fp.read_text(encoding="utf-8")
    return {"build": res.model_dump(), "previews": previews}


@app.post("/api/build/download-zip")
def api_build_download_zip(req: ProjectReq) -> StreamingResponse:
    """Package the full buildable PlatformIO firmware + handoff docs as a downloadable ZIP."""
    proj = _resolve_project(req.project_path)
    ir = _parse_cached(proj)
    check = check_hardware_conflicts(ir, registry=_CHIP_REGISTRY)
    if not check.passed:
        raise HTTPException(status_code=400, detail=f"存在 {check.critical_count} 个致命冲突，请先修复后再导出固件包！")
    if not ir.mcu_chip:
        raise HTTPException(status_code=400, detail="当前工程为独立扩展板（无主控 MCU），无对应可编译固件包。")
    safe_name = _safe_dir_slug(ir.project_name)
    out_dir = _project_fw_dir(proj, ir.project_name)
    generate_firmware_project(ir, out_dir, registry=_CHIP_REGISTRY, run_compile=False)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for rel in sorted(_FW_EXPORT_ALLOWLIST):
            fp = out_dir / rel
            if _is_safe_export_file(fp, out_dir):
                zf.write(fp, arcname=f"{safe_name}_firmware/{rel}")
    buf.seek(0)
    headers = {"Content-Disposition": f'attachment; filename="{safe_name}_firmware.zip"'}
    return StreamingResponse(buf, media_type="application/zip", headers=headers)


@app.post("/api/sync")
def api_sync(req: SyncReq) -> dict[str, Any]:
    base_proj = _resolve_project(req.base_project)
    new_proj = _resolve_project(req.new_project)
    ir1 = parse_eprj3_project(base_proj)
    ir2 = parse_eprj3_project(new_proj)
    diff_rep = diff_projects(ir1, ir2)
    chk2 = check_hardware_conflicts(ir2, registry=_CHIP_REGISTRY)
    if not chk2.passed:
        raise HTTPException(
            status_code=400,
            detail=f"改版后工程存在 {chk2.critical_count} 个致命电气冲突，已阻断固件增量同步，请先执行受控 ECO 修复！",
        )
    if req.firmware_dir and req.firmware_dir.strip():
        out_dir = _resolve_sync_firmware_dir(req.firmware_dir, base_proj, new_proj)
    else:
        ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        out_dir = (get_project_root() / ".pinbridge_tmp" / f"fw_{_safe_dir_slug(ir1.project_name)}_synced_{ts}").resolve()
    user_fp = out_dir / "src" / "user_app.cpp"
    existed_before = user_fp.is_file()
    before_bytes: bytes | None = None
    before_text: str | None = None
    try:
        if existed_before:
            before_bytes = user_fp.read_bytes()
            before_text = before_bytes.decode("utf-8", errors="replace")
        else:
            # No existing firmware supplied: materialize the base revision template first.
            generate_firmware_project(ir1, out_dir, registry=_CHIP_REGISTRY, run_compile=False)
        fw_after = generate_firmware_project(ir2, out_dir, registry=_CHIP_REGISTRY, run_compile=False)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    after_bytes = user_fp.read_bytes() if user_fp.is_file() else b""
    after_text = after_bytes.decode("utf-8", errors="replace")
    before_block = _extract_user_block_text(before_text) if before_text is not None else None
    after_block = _extract_user_block_text(after_text)
    if not existed_before:
        # Brand-new user_app.cpp template created by this sync call (not "preserved" from an existing user file).
        user_app_preserved = False
        user_app_created = True
        preservation_mode = "created"
        outside_marker_preserved = False
    elif before_bytes == after_bytes:
        # Raw-byte equality: CRLF/LF or encoding-only changes are NOT reported as preserved.
        user_app_preserved = True
        user_app_created = False
        preservation_mode = "marked_block" if before_block is not None else "unmarked_file_untouched"
        outside_marker_preserved = True
    else:
        user_app_preserved = False
        user_app_created = False
        outside_marker_preserved = _strip_user_block_text(before_text or "") == _strip_user_block_text(after_text)
        if before_block is not None and after_block == before_block:
            preservation_mode = "outside_marker_changed"
        else:
            preservation_mode = "changed"
    return {
        "diff": diff_rep.model_dump(),
        "firmware_dir": str(out_dir).replace("\\", "/"),
        "user_app_preserved": user_app_preserved,
        "user_app_created": user_app_created,
        "user_app_preservation_mode": preservation_mode,
        "user_app_outside_marker_preserved": outside_marker_preserved,
        "board_pins_after": (out_dir / "include" / "board_pins.h").read_text(encoding="utf-8"),
        "user_app_after": after_text,
        "build": fw_after.model_dump(),
    }


@app.post("/api/migrate")
def api_migrate(req: MigrateReq) -> dict[str, Any]:
    src_ir = parse_eprj3_project(_resolve_project(req.project_path))
    try:
        mig_ir, diff_rep = plan_cross_mcu_migration(src_ir, req.target_chip)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    check = check_hardware_conflicts(mig_ir, registry=_CHIP_REGISTRY)
    if not check.passed:
        raise HTTPException(
            status_code=400,
            detail=f"迁移至 {req.target_chip} 后仍存在 {check.critical_count} 项致命电气冲突，已阻断固件导出。",
        )
    out_dir = get_project_root() / ".pinbridge_tmp" / f"fw_{_safe_dir_slug(mig_ir.project_name)}"
    fw = generate_firmware_project(mig_ir, out_dir, run_compile=False)
    return {
        "migrated_ir": mig_ir.model_dump(),
        "check": check.model_dump(),
        "pinout": _build_mcu_pinout_view(mig_ir, check),
        "diff": diff_rep.model_dump(),
        "build": fw.model_dump(),
        "board_pins": (out_dir / "include" / "board_pins.h").read_text(encoding="utf-8"),
        "platformio_ini": (out_dir / "platformio.ini").read_text(encoding="utf-8"),
    }


@app.post("/api/eda/probe")
def api_eda_probe() -> dict[str, Any]:
    """Run a live headless lceda-pro CLI session round-trip to verify real bridge responsiveness."""
    env = detect_environment(check_doctor=True)
    if not env.ok or not env.cli_capable:
        return {"ok": False, "env": env.to_dict(), "error": "未检测到支持 CLI 的嘉立创EDA专业版 (v4.1.70+)"}
    op = open_eda_session(env.executable, headless=True)
    if not op.get("ok"):
        return {"ok": False, "env": env.to_dict(), "open": op}
    sid = op["value"]["sessionId"]
    try:
        inv = invoke_eda_script(
            env.executable,
            sid,
            """
            return {
              editorVersion: eda.sys_Environment.getEditorCurrentVersion(),
              isClient: eda.sys_Environment.isClient(),
              isHalfOffline: eda.sys_Environment.isHalfOfflineMode(),
              projectsPaths: await eda.sys_FileSystem.getProjectsPaths(),
            };
            """,
        )
    finally:
        cl = close_eda_session(env.executable, sid)
    return {"ok": bool(inv.get("ok")), "env": env.to_dict(), "open": op, "invoke": inv, "close": cl}


@app.post("/api/eda/validate")
def api_eda_validate(req: ProjectReq) -> dict[str, Any]:
    env = detect_environment(check_doctor=False)
    if not env.ok or not env.cli_capable:
        raise HTTPException(status_code=400, detail="未检测到嘉立创EDA专业版 CLI")
    proj = _resolve_project(req.project_path)
    esch_files = sorted(proj.glob("sch/**/*.esch2"))
    if not esch_files:
        raise HTTPException(status_code=404, detail="未找到 .esch2 原理图文件")
    res = validate_eda_file(env.executable, str(esch_files[0]))
    return {"file": str(esch_files[0]).replace("\\", "/"), "result": res}


@app.post("/api/ai-advise")
def api_ai_advise(req: ProjectReq) -> dict[str, Any]:
    proj = _resolve_project(req.project_path)
    ir = parse_eprj3_project(proj)
    check = check_hardware_conflicts(ir)
    res = call_llm_hardware_advisor(
        ir_summary={"project": ir.project_name, "mcu": ir.mcu_chip, "peripherals": [p.model_dump() for p in ir.peripherals]},
        check_summary=check.model_dump(),
        provider_id=req.provider_id,
    )
    if res.get("ok") and res.get("advice"):
        _LATEST_AI_BY_PROJECT[str(proj)] = {
            "summary_md": str(res["advice"]),
            "meta": {"vendor": res.get("vendor"), "model": res.get("model")},
        }
    return res


@app.post("/api/config/relay")
def api_config_relay(req: RelayConfigReq) -> dict[str, Any]:
    try:
        save_relay_env(req.api_base, req.api_key, req.model)
        return {"ok": True, "providers": _sanitize_public_providers(), "eval_status": load_eval_reports_status()}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/config/vendor")
def api_config_vendor(req: VendorKeyReq) -> dict[str, Any]:
    try:
        save_vendor_key_env(
            req.provider_id,
            req.api_key,
            req.model_override,
            req.set_as_default,
            base_url_override=req.base_url_override,
        )
        return {"ok": True, "providers": _sanitize_public_providers(), "eval_status": load_eval_reports_status()}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


class EvalRunReq(BaseModel):
    confirm_overwrite: StrictBool = False


@app.post("/api/eval")
def api_eval(req: EvalRunReq | None = None) -> dict[str, Any]:
    if req is None or req.confirm_overwrite is not True:
        raise HTTPException(
            status_code=400,
            detail=(
                "已拦截全量评测：该接口会同步重跑全部已配置槽位并覆盖现有 eval_reports/<id>/result.json（耗时数十分钟）。"
                "如需强制执行，请显式传入 {\"confirm_overwrite\": true}（严格布尔值）；"
                "日常单模型重跑请使用 CLI：pinbridge eval --vendors <id>"
            ),
        )
    try:
        return run_vendor_benchmark(run_compile=False)
    except EvalRunBusyError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.get("/api/projects/discover")
def api_projects_discover() -> dict[str, Any]:
    root = get_project_root()
    return discover_local_projects(root)


@app.get("/api/projects/browse")
def api_projects_browse(path: str = "") -> dict[str, Any]:
    try:
        return browse_local_directory(path)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/projects/upload-zip")
def api_projects_upload_zip(req: UploadZipReq) -> dict[str, Any]:
    try:
        raw = base64.b64decode(req.content_base64)
        dest_root = get_project_root() / ".pinbridge_tmp" / "imported"
        proj_dir = extract_uploaded_eprj3_zip(raw, req.filename, dest_root)
        ir = parse_eprj3_project(proj_dir)
        return {
            "ok": True,
            "project_path": str(proj_dir).replace("\\", "/"),
            "project_name": ir.project_name,
            "mcu_chip": ir.mcu_chip,
        }
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"导入 ZIP 工程失败：{exc}") from exc


@app.post("/api/audit-firmware")
def api_audit_firmware(req: FirmwareAuditReq) -> dict[str, Any]:
    """Reverse-audit user firmware source code against the authoritative schematic IR."""
    proj = _resolve_project(req.project_path)
    ir = _parse_cached(proj)
    rep = audit_firmware_against_schematic(
        ir,
        req.code_text,
        filename=req.filename or "board_pins.h",
        registry=_CHIP_REGISTRY,
    )
    return rep.model_dump()


@app.get("/api/flash/plan")
def api_flash_plan(project_path: str, port: str = "") -> dict[str, Any]:
    """Inspect power-on/flashing readiness, scan local COM ports & toolchains, and return exact upload plan."""
    proj = _resolve_project(project_path)
    ir = _parse_cached(proj)
    check = check_hardware_conflicts(ir, registry=_CHIP_REGISTRY)
    fw_dir = _project_fw_dir(proj, ir.project_name)
    return build_flash_plan(ir, check_report=check, port=port or None, firmware_dir=fw_dir, registry=_CHIP_REGISTRY)


@app.post("/api/flash/upload")
def api_flash_upload(req: FlashUploadReq) -> dict[str, Any]:
    """Gate-check -> generate firmware -> compile & upload to connected hardware (or dry-run)."""
    proj = _resolve_project(req.project_path)
    ir = _parse_cached(proj)
    if not ir.mcu_chip:
        return {
            "ok": False,
            "blocked": True,
            "message": "当前工程为独立扩展板（无主控 MCU），无需生成或烧录固件。",
        }
    chip = _CHIP_REGISTRY.resolve(ir.mcu_chip)
    if chip and chip.get("parse_only"):
        return {
            "ok": False,
            "blocked": True,
            "message": f"{chip.get('chip_id', ir.mcu_chip)} 当前仅支持解析/审板（parse-only），已禁止自动烧录。",
        }
    check = check_hardware_conflicts(ir, registry=_CHIP_REGISTRY)
    if not check.passed:
        return {
            "ok": False,
            "blocked": True,
            "message": f"安全门禁已阻断烧录：当前存在 {check.critical_count} 项致命硬件/通电/烧录冲突，请先修复！",
        }
    fw_dir = _project_fw_dir(proj, ir.project_name)
    fw = generate_firmware_project(ir, fw_dir, registry=_CHIP_REGISTRY, run_compile=False)
    res = run_flash_upload(fw.output_dir, port=req.port or None, dry_run=req.dry_run)
    return {"blocked": False, "firmware_dir": fw.output_dir, **res}


@app.get("/api/flash/demo-log")
def api_flash_demo_log(project_path: str, fault: bool = False) -> dict[str, Any]:
    """Generate a realistic 115200bps bring-up smoke-test serial log tailored to this board."""
    proj = _resolve_project(project_path)
    ir = _parse_cached(proj)
    return {"serial_log": make_demo_bringup_log(ir, inject_fault=fault)}


@app.post("/api/flash/verify-log")
def api_flash_verify_log(req: VerifySerialLogReq) -> dict[str, Any]:
    """Cross-verify real or pasted 115200bps serial bring-up logs against the schematic netlist."""
    proj = _resolve_project(req.project_path)
    ir = _parse_cached(proj)
    return parse_bringup_serial_log(ir, req.serial_log)


@app.post("/api/agent/run")
def api_agent_run(req: AgentRunReq) -> dict[str, Any]:
    """Run PinBridge Neuro-Symbolic Multi-Step ReAct Co-Design Agent with deterministic guardrails."""
    from pinbridge.agents.codesign_agent import run_codesign_agent

    proj = _resolve_project(req.project_path)
    return run_codesign_agent(
        proj,
        user_goal=req.goal,
        provider_id=req.provider_id,
        max_steps=max(1, min(req.max_steps, 10)),
        prefer_live_cli=req.prefer_live_cli,
    )


@app.post("/api/agent/nl-eco")
def api_agent_nl_eco(req: NlEcoReq) -> dict[str, Any]:
    """Plan and safety-validate open-ended natural-language ECO modifications."""
    from pinbridge.agents.codesign_agent import plan_and_apply_nl_eco

    proj = _resolve_project(req.project_path)
    return plan_and_apply_nl_eco(
        proj,
        instruction=req.instruction,
        provider_id=req.provider_id,
        apply_changes=req.apply_changes,
    )


@app.post("/api/projects/download-eprj3-zip")
def api_download_eprj3_zip(req: ProjectReq) -> StreamingResponse:
    """Download a modified .eprj3 schematic folder as a ZIP ready to open directly in JLCEDA Pro."""
    proj = _resolve_project(req.project_path)
    if not proj.is_dir() or not list(proj.glob("*.eprj3")):
        raise HTTPException(status_code=400, detail="当前路径不是可打包的 .eprj3 工程目录（只读 .epro2 请使用立创写回脚本）。")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for fp in sorted(proj.rglob("*")):
            if not _is_safe_export_file(fp, proj):
                continue
            low_name = fp.name.lower()
            if low_name in _SCH_EXPORT_SKIP_NAMES or low_name.startswith(".env."):
                continue
            if fp.suffix.lower() not in _SCH_EXPORT_EXTENSIONS:
                continue
            zf.write(fp, arcname=f"{proj.name}/{fp.relative_to(proj).as_posix()}")
    buf.seek(0)
    safe_name = _safe_dir_slug(proj.name)
    return StreamingResponse(
        buf,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{safe_name}_fixed_eprj3.zip"'},
    )


@app.post("/api/agent/chat")
def api_agent_chat(req: AgentChatReq) -> dict[str, Any]:
    """Conversational hardware-software AI assistant with smart routing and plain-Chinese replies."""
    job = _job_create(req.job_id, "chat")
    try:
        res = _api_agent_chat_impl(req, job)
    except Exception:
        _job_finish(job, "failed")
        raise
    _job_finish(job, "cancelled" if res.get("cancelled") else ("completed" if res.get("ok") else "failed"))
    if job is not None:
        res["job"] = _job_public(job)
    return res


def _api_agent_chat_impl(req: AgentChatReq, job: dict[str, Any] | None) -> dict[str, Any]:
    from pinbridge.agents.codesign_agent import (
        plan_and_apply_nl_eco,
        run_codesign_agent,
        synthesize_drivers_with_self_heal,
    )

    proj = _resolve_project(req.project_path)
    should_cancel = _job_should_cancel(job)
    msg = (req.message or "").strip()
    if not msg:
        raise HTTPException(status_code=400, detail="请输入你的问题或改板需求。")
    if _job_cancelled(job):
        return _chat_cancelled_envelope(proj)

    # Route 1: Direct pin-remap / resistor-edit natural language ECO request
    is_pin_edit = bool(
        re.search(r"(改接到|换到|改到|移到|迁到|加一个|补一个|上拉电阻|下拉电阻|交换.*TX.*RX)", msg, re.IGNORECASE)
        and not re.search(r"(全面体检|全部|固件|驱动|报告|会烧吗|为什么)", msg)
    )
    if is_pin_edit:
        _job_phase(job, "自然语言改板规划")
        nl = plan_and_apply_nl_eco(
            proj,
            instruction=msg,
            provider_id=req.provider_id,
            apply_changes=True,
            prefer_live_cli=req.prefer_live_cli,
            should_cancel=should_cancel,
        )
        if nl.get("cancelled"):
            return _chat_cancelled_envelope(proj)
        acc = nl.get("validated_actions") or []
        rej = nl.get("rejected_actions") or []
        eco_dir = (nl.get("eco_execution") or {}).get("output_project_dir")
        reply_lines: list[str] = []
        if nl.get("ok") and acc:
            reply_lines.append("已按你的要求完成安全校验并直接修改了原理图：")
            for a in acc:
                reply_lines.append(
                    f"- **{a.get('target_designator', '')}.{a.get('net_name', '')}**：{a.get('rationale', '')}"
                )
            if eco_dir:
                reply_lines.append(f"\n修复后的新原理图已保存在 `{eco_dir}` 并自动载入左侧画布，可以直接下载并在嘉立创 EDA 中打开。")
        else:
            reply_lines.append(f"本次改板请求未通过电气安全护栏，已保护原图未做破坏性修改：{nl.get('summary', '')}")
        if rej:
            reply_lines.append("\n**被安全护栏拦截的风险项：**")
            for r in rej:
                reply_lines.append(f"- {r}")
        return {
            "ok": bool(nl.get("ok")),
            "intent": "nl_eco",
            "mode": nl.get("mode"),
            "provider": nl.get("provider"),
            "model": nl.get("model"),
            "passed": bool((nl.get("recheck") or {}).get("passed", nl.get("ok"))),
            "final_project_path": eco_dir or str(proj).replace("\\", "/"),
            "schematic_modified": bool(eco_dir),
            "user_reply": "\n".join(reply_lines),
            "artifacts": {
                "eco_dir": eco_dir,
                "cli_js": nl.get("cli_js") or "",
                "firmware_dir": None,
                "user_app_path": None,
                "user_app_code": None,
                "review_report_path": None,
            },
            "steps": [
                {
                    "step": 1,
                    "title": "自然语言改板安全规划与写回",
                    "action": "plan_nl_eco",
                    "guardrail_triggered": bool(rej or nl.get("rolled_back")),
                    "summary": nl.get("summary") or "",
                }
            ],
        }

    # Route 2: Pure driver code synthesis request (LLM writes real business C++ + deterministic anti-hallucination self-heal)
    is_driver_only = bool(
        re.search(r"(只写驱动|写一套.*驱动|合成.*驱动|编写.*业务|编写.*固件|写.*业务驱动|写.*程序|生成.*user_app)", msg, re.IGNORECASE)
        and not re.search(r"(体检|修复|修好|改板|改图|ECO|会烧吗)", msg, re.IGNORECASE)
    )
    if is_driver_only:
        ir = _parse_cached(proj)
        if not ir.mcu_chip:
            return {
                "ok": False,
                "intent": "synth_drivers",
                "mode": "no_mcu",
                "passed": False,
                "final_project_path": str(proj).replace("\\", "/"),
                "schematic_modified": False,
                "user_reply": "当前工程为无主控独立扩展板，无需生成嵌入式 MCU 固件。你可以改用「AI 深度电路审查」排查供电、接口与器件选型隐患。",
                "artifacts": {},
                "steps": [],
            }
        chk = check_hardware_conflicts(ir, registry=_CHIP_REGISTRY)
        if not chk.passed:
            return {
                "ok": False,
                "intent": "synth_drivers",
                "mode": "gate_blocked",
                "passed": False,
                "final_project_path": str(proj).replace("\\", "/"),
                "schematic_modified": False,
                "user_reply": (
                    f"当前原理图还存在 **{chk.critical_count} 项致命电气/烧录隐患**（{chk.conflicts[0].title}），"
                    "为了防止烧板或代码引脚错乱，安全门禁已拦截直接写驱动。\n\n"
                    "你可以先修复原理图冲突（`.eprj3` 工程可直接回复「先帮我修好再写驱动」；`.epro2` 工程可先查看立创原图写回脚本）。"
                ),
                "artifacts": {"cli_js": generate_cli_eco_js(chk.eco_plan) if chk.eco_plan else ""},
                "steps": [
                    {
                        "step": 1,
                        "title": "电气安全门禁拦截",
                        "action": "check_hardware_rules",
                        "guardrail_triggered": True,
                        "summary": chk.summary,
                    }
                ],
            }
        out_dir = _project_fw_dir(proj, ir.project_name)
        _job_phase(job, "合成业务驱动")
        drv = synthesize_drivers_with_self_heal(ir, out_dir, user_requirement=msg, provider_id=req.provider_id, should_cancel=should_cancel)
        if drv.get("cancelled"):
            return _chat_cancelled_envelope(proj)
        rnds = drv.get("rounds") or []
        audit_ok = bool((drv.get("audit") or {}).get("passed", False))
        used_macros = sorted({m for r in rnds for m in (r.get("macros_verified") or [])})
        return {
            "ok": bool(drv.get("ok")),
            "intent": "synth_drivers",
            "mode": drv.get("mode"),
            "provider": drv.get("provider"),
            "model": drv.get("model"),
            "passed": audit_ok,
            "final_project_path": str(proj).replace("\\", "/"),
            "schematic_modified": False,
            "user_reply": (
                f"已由 **{drv.get('provider') or 'AI 引擎'}**（`{drv.get('model') or 'local'}`）根据 **{ir.project_name}**（`{ir.mcu_chip}`）的真实网表引脚编写业务驱动 `src/user_app.cpp`：\n\n"
                f"- **硬件防幻觉反审**：{'通过（0 裸引脚号、0 保留脚冲突）' if audit_ok else '存在告警，请查看明细'}\n"
                f"- **校验通过的引脚宏**：{', '.join(f'`{m}`' for m in used_macros[:8]) if used_macros else '使用标准总线外设接口'}\n"
                f"- **自愈校验轮次**：{len(rnds) or 1} 轮\n\n"
                "下方已展示生成的 C++ 核心源码，可一键查看完整工程或打包下载。"
            ),
            "artifacts": {
                "eco_dir": None,
                "firmware_dir": str(out_dir).replace("\\", "/"),
                "user_app_path": drv.get("user_app_path"),
                "user_app_code": drv.get("user_app_code"),
                "review_report_path": None,
            },
            "clean_steps": [
                {
                    "step": r.get("round", i),
                    "title": f"LLM 生成业务代码 + 硬件防幻觉反审（第 {r.get('round', i)} 轮）",
                    "action": "synthesize_peripheral_drivers",
                    "guardrail_triggered": bool(r.get("violations")),
                    "summary": "通过校验（0 幻觉引脚）" if r.get("ok") else "拦截并打回重写：" + "；".join(r.get("violations") or [str(r.get("error") or "")]),
                }
                for i, r in enumerate(rnds, start=1)
            ],
        }

    # Route 2.1: Multi-turn follow-up on previous Deep Audit / C-tier honest capability boundaries
    proj_key = str(proj)
    latest_da = _LATEST_DEEP_AUDIT_BY_PROJECT.get(proj_key)
    prior_hist = req.history if req.history is not None else _CHAT_HISTORY_BY_PROJECT.get(proj_key, [])
    has_followup_action = bool(
        re.search(
            r"(能自动修|能直接修|直接改好|修好|怎么修|怎么改|怎么换|换芯片|整改清单|BOM|分级|怎么处理|处理这些)",
            msg,
            re.IGNORECASE,
        )
    )
    has_prior_ref = bool(
        re.search(
            r"(刚才|上面|前面|这几个|那些|上述|深审|深度审查|能自动修|能直接修|换芯片|整改清单|BOM)",
            msg,
            re.IGNORECASE,
        )
    )
    is_deep_followup = bool(
        latest_da
        and (latest_da.get("findings") or [])
        and has_followup_action
        and has_prior_ref
        and not re.search(r"(重新深审|再做一次深审|写驱动|编写.*业务)", msg, re.IGNORECASE)
    )
    if is_deep_followup:
        ir = _parse_cached(proj)
        chk = check_hardware_conflicts(ir, registry=_CHIP_REGISTRY)
        tiers = _classify_followup_repair_tiers(proj, ir, chk, latest_da)
        cli_js = generate_cli_eco_js(chk.eco_plan) if chk.eco_plan else ""
        lines: list[str] = [
            f"已结合上一轮对 **{ir.project_name}** 的 AI 深度电路审查结果（共 {len(tiers['manual_bom_required'])} 项规则外发现），按可落地边界分级说明处理方式：\n"
        ]
        if tiers["auto_fixable"]:
            lines.append(f"**A 级 · 可自动改图落盘（{len(tiers['auto_fixable'])} 项，规则层安全改线/补阻）**")
            for item in tiers["auto_fixable"]:
                lines.append(f"- {item['title']}：{item['detail']}")
            lines.append("（回复「执行规则层自动 ECO」或点击顶部【自动修复】即可生成修复后 `.eprj3` 副本。）\n")
        elif tiers["script_only"]:
            lines.append(f"**B 级 · 只读 `.epro2` 写回脚本（{len(tiers['script_only'])} 项）**")
            for item in tiers["script_only"]:
                lines.append(f"- {item['title']}：{item['detail']}")
            lines.append("当前文件是只读 `.epro2` 单文件，已生成立创专业版 `SCH_Source*` 脚本（可点击下方按钮查看），或在嘉立创另存为 `.eprj3` 目录后自动写回。\n")

        lines.append(f"**C 级 · 需人工换型 / 原理图结构整改（{len(tiers['manual_bom_required'])} 项，禁止自动脚本强行改线）**")
        lines.append("以下问题涉及芯片选型变更、功率器件封装/额定参数升级或外围模拟电路重算，自动化脚本无法代为增删芯片符号或更改 BOM 选型，请按以下清单在嘉立创 EDA 原理图中逐项修改：")
        for idx, m in enumerate(tiers["manual_bom_required"], start=1):
            ref_tag = f"（`{m['refs']}`）" if m["refs"] else ""
            lines.append(
                f"{idx}. **[{m['severity']} · {m['category']}] {m['title']}**{ref_tag}\n"
                f"   - 根因：{m['reason']}\n"
                f"   - 原理图/BOM 整改步骤：{m['actionable_fix']}"
            )
        lines.append("\n改完保存后重新拖入 PinBridge，可立即执行二次复检并生成与新电路严格对齐的固件与交接文档。")
        reply_text = "\n".join(lines)
        _record_chat_turn(proj_key, msg, reply_text)
        return {
            "ok": True,
            "intent": "deep_audit_followup",
            "mode": "honest_tier_boundary",
            "provider": latest_da.get("provider") or "deterministic_guard",
            "model": latest_da.get("model") or "tier_classifier",
            "passed": chk.passed and len(tiers["manual_bom_required"]) == 0,
            "final_project_path": str(proj).replace("\\", "/"),
            "schematic_modified": False,
            "repair_tiers": tiers,
            "user_reply": reply_text,
            "artifacts": {
                "eco_dir": None,
                "eco_mode": "eco_script_only" if cli_js else None,
                "cli_js": cli_js,
                "firmware_dir": None,
                "user_app_path": None,
                "user_app_code": None,
                "review_report_path": None,
            },
            "clean_steps": [
                {
                    "step": 1,
                    "title": "读取上轮深度审查上下文与最近对话记录",
                    "action": "load_session_context",
                    "guardrail_triggered": False,
                    "summary": f"已关联上轮 {len(tiers['manual_bom_required'])} 项深度发现与 {len(prior_hist)} 条会话记录",
                },
                {
                    "step": 2,
                    "title": "执行 A/B/C 级能力边界判定（严禁编造自动换芯）",
                    "action": "classify_repair_tiers",
                    "guardrail_triggered": True,
                    "summary": f"A级自动={len(tiers['auto_fixable'])}，B级脚本={len(tiers['script_only'])}，C级人工换型={len(tiers['manual_bom_required'])}",
                },
            ],
        }

    # Route 2.2: AI Deep Circuit Topology Audit (explicitly goes BEYOND Python's 20 deterministic rules)
    is_deep_audit = bool(
        re.search(r"(深度.*审|深审|规则之外|死规则|拓扑|模拟电路|耐压|隐蔽.*隐患|深层.*风险)", msg, re.IGNORECASE)
        and not re.search(r"(直接修好|自动修|帮我修好|写驱动|写代码)", msg, re.IGNORECASE)
    )
    if is_deep_audit:
        from pinbridge.agents.codesign_agent import run_ai_deep_circuit_audit

        _job_phase(job, "AI 深度拓扑审查")
        da = run_ai_deep_circuit_audit(proj, provider_id=req.provider_id, should_cancel=should_cancel)
        if da.get("cancelled"):
            return _chat_cancelled_envelope(proj)
        findings = da.get("findings") or []
        if da.get("ok") and findings:
            md_lines = []
            if da.get("board_purpose"):
                md_lines.append(f"**电路架构识别**：{da['board_purpose']}")
            filt_n = int(da.get("hallucinations_filtered") or 0)
            filt_note = f"，已拦截 {filt_n} 条与实际网表连线矛盾的模型推测" if filt_n else ""
            md_lines.append(
                f"\n**AI 深度拓扑发现（共 {len(findings)} 项，超越 Python 确定性规则，已通过网表连通性核验{filt_note}）**："
            )
            for idx, f in enumerate(findings, start=1):
                refs = " / ".join((f.get("components") or []) + (f.get("nets") or []))
                md_lines.append(
                    f"\n{idx}. **[{f.get('severity')} · {f.get('category')}] {f.get('title')}**"
                    + (f"（`{refs}`）" if refs else "")
                    + f"\n- **原理分析**：{f.get('engineering_reason')}"
                    + f"\n- **整改建议**：{f.get('actionable_fix')}"
                )
            md_lines.append(
                "\n**能力边界提示**：涉及芯片换型（如无内置 DAC）、功率电感封装升级或新增保护器件的整改，无法靠自动改线脚本直接完成，请按上方参数清单在立创原理图中换型；若需复核模拟细节，建议挂载本机强 Agent（MCP 模式）做二次深审。"
            )
            reply_text = "\n".join(md_lines)
        elif da.get("ok") and int(da.get("hallucinations_filtered") or 0) > 0:
            reply_text = (
                f"本次深度审查中，确定性网表连通性核验共拦截了 **{da['hallucinations_filtered']} 条**与当前原理图连线矛盾的模型推测，剩余 0 条高可信规则外发现。\n\n"
                "建议切换更强参数模型（如 DeepSeek / 本机 Agent 挂载 `pinbridge mcp`）对复杂模拟电路执行二次深审。"
            )
        else:
            reply_text = f"深度电路审查调用未返回有效结果：{da.get('error') or '请检查模型配置或稍后重试。'}"
        _LATEST_DEEP_AUDIT_BY_PROJECT[str(proj)] = da
        _LATEST_AI_BY_PROJECT[str(proj)] = {
            "summary_md": reply_text,
            "meta": {"vendor": da.get("provider"), "model": da.get("model")},
        }
        _record_chat_turn(str(proj), msg, reply_text)
        return {
            "ok": bool(da.get("ok")),
            "intent": "deep_audit",
            "mode": da.get("mode"),
            "provider": da.get("provider"),
            "model": da.get("model"),
            "passed": da.get("deterministic_count", 0) == 0,
            "final_project_path": str(proj).replace("\\", "/"),
            "schematic_modified": False,
            "user_reply": reply_text,
            "deep_audit": da,
            "artifacts": {},
            "clean_steps": [
                {
                    "step": 1,
                    "title": "提取全板网表拓扑与模拟/供电连接",
                    "action": "build_topology_snapshot",
                    "guardrail_triggered": False,
                    "summary": f"排除 Python 规则已检出的 {da.get('deterministic_count', 0)} 项，避免重复复述",
                },
                {
                    "step": 2,
                    "title": "大模型深度语义审板 + 网表反幻觉核验",
                    "action": "ai_deep_circuit_audit",
                    "guardrail_triggered": bool(da.get("hallucinations_filtered", 0)),
                    "summary": f"产出 {len(findings)} 项规则外深度发现，拦截编造位号 {da.get('hallucinations_filtered', 0)} 处（{da.get('latency_ms', 0)} ms）",
                },
            ],
        }

    # Route 2.5: Fast grounded diagnosis / Q&A (avoids multi-step spin on consultation or read-only .epro2 questions)
    is_consult_only = bool(
        re.search(r"(会不会|有没有问题|有什么风险|怎么修|为什么|能不能烧录|分析|诊断|评估)", msg)
        and not re.search(r"(直接修好|自动修|帮我修好|写驱动|生成固件|写代码|导出报告)", msg)
    )
    if is_consult_only:
        _job_phase(job, "网表真值诊断")
        ir = _parse_cached(proj)
        chk = check_hardware_conflicts(ir, registry=_CHIP_REGISTRY)
        cli_js = generate_cli_eco_js(chk.eco_plan) if chk.eco_plan else ""
        adv = call_llm_hardware_advisor(
            ir_summary={"project": ir.project_name, "mcu": ir.mcu_chip, "peripherals": [p.model_dump() for p in ir.peripherals]},
            check_summary=chk.model_dump(),
            provider_id=req.provider_id,
            should_cancel=should_cancel,
        )
        if adv.get("cancelled"):
            return _chat_cancelled_envelope(proj)
        reply_text = str(adv.get("advice") or "").strip()
        if not reply_text:
            if chk.conflicts:
                reply_text = "\n".join(
                    [f"**检出 {chk.critical_count} 项致命缺陷、{chk.warning_count} 项警示：**"]
                    + [f"- `{c.code}` {c.title}：{c.detail}" for c in chk.conflicts]
                )
            else:
                reply_text = chk.summary
        _LATEST_AI_BY_PROJECT[str(proj)] = {
            "summary_md": reply_text,
            "meta": {"vendor": adv.get("vendor"), "model": adv.get("model")},
        }
        return {
            "ok": True,
            "intent": "hardware_qa",
            "mode": "live_llm_qa" if adv.get("ok") else "deterministic_fallback",
            "provider": adv.get("vendor") or adv.get("provider_id"),
            "model": adv.get("model"),
            "passed": chk.passed,
            "final_project_path": str(proj).replace("\\", "/"),
            "schematic_modified": False,
            "user_reply": reply_text,
            "artifacts": {
                "eco_dir": None,
                "eco_mode": "eco_script_only" if cli_js else None,
                "cli_js": cli_js,
                "firmware_dir": None,
                "user_app_path": None,
                "user_app_code": None,
                "review_report_path": None,
            },
            "clean_steps": [
                {
                    "step": 1,
                    "title": "解析原理图网表并执行 20 项规则体检",
                    "action": "check_hardware_rules",
                    "guardrail_triggered": not chk.passed,
                    "summary": chk.summary,
                },
                {
                    "step": 2,
                    "title": "结合网表真值生成工程诊断与修改方案",
                    "action": "hardware_advisor",
                    "guardrail_triggered": False,
                    "summary": f"模型 {adv.get('vendor') or '本地引擎'} 已完成分析",
                },
            ],
        }

    # Route 3: Full autonomous hardware-software co-design agent
    _job_phase(job, "ReAct 多步闭环")
    res = run_codesign_agent(
        proj,
        user_goal=msg,
        provider_id=req.provider_id,
        max_steps=7,
        prefer_live_cli=req.prefer_live_cli,
        run_compile=req.run_compile,
        should_cancel=should_cancel,
    )
    if res.get("cancelled"):
        # Keep completed steps & partial artifacts visible, clearly labeled interrupted.
        res["intent"] = "codesign_agent"
        res["clean_steps"] = [
            {
                "step": st.get("step"),
                "title": str(st.get("action") or ""),
                "action": st.get("action"),
                "guardrail_triggered": bool(st.get("guardrail_triggered")),
                "summary": str((st.get("observation") or {}).get("summary") or ""),
            }
            for st in res.get("steps") or []
        ]
        return res
    # Build human-readable step summaries (no raw English JSON dumps!)
    action_cn = {
        "inspect_schematic": "解析原理图网表与外设清单",
        "check_hardware_rules": "执行 20 项防炸板与烧录体检",
        "apply_hardware_eco": "直接修改原理图（自动重映射引脚 / 补齐电阻）",
        "plan_nl_eco": "执行自然语言改板与安全护栏校验",
        "generate_bsp_firmware": "生成底层引脚定义与上电自检固件",
        "synthesize_peripheral_drivers": "编写外设业务驱动并执行反幻觉核对",
        "export_review_report": "生成打样前评审报告",
        "finish": "整理最终交付结论",
    }
    clean_steps = []
    for st in res.get("steps") or []:
        act = str(st.get("action") or "")
        obs = st.get("observation") or {}
        obs_msg = (
            obs.get("recheck_summary")
            or obs.get("summary")
            or obs.get("reason")
            or obs.get("message")
            or ("执行完成" if obs.get("ok") else "触发安全拦截")
        )
        clean_steps.append(
            {
                "step": st.get("step"),
                "title": action_cn.get(act, act),
                "action": act,
                "thought": st.get("thought") or "",
                "guardrail_triggered": bool(st.get("guardrail_triggered")),
                "summary": str(obs_msg),
            }
        )

    # Also attach CLI JS script if an ECO folder was produced
    arts = dict(res.get("artifacts") or {})
    eco_dir = arts.get("eco_dir")
    if eco_dir:
        js_file = Path(eco_dir) / ".pinbridge_eco_cli.js"
        if js_file.is_file():
            arts["cli_js"] = js_file.read_text(encoding="utf-8", errors="replace")

    res["intent"] = "codesign_agent"
    res["artifacts"] = arts
    res["clean_steps"] = clean_steps
    if res.get("user_reply"):
        _record_chat_turn(str(proj), msg, str(res["user_reply"]))
        cache_entry = {
            "summary_md": str(res["user_reply"]),
            "meta": {"vendor": res.get("provider"), "model": res.get("model")},
        }
        _LATEST_AI_BY_PROJECT[str(proj)] = cache_entry
        if res.get("final_project_path"):
            _LATEST_AI_BY_PROJECT[str(Path(res["final_project_path"]).resolve())] = cache_entry
    return res


@app.post("/api/agent/deep-audit")
def api_agent_deep_audit(req: ProjectReq) -> dict[str, Any]:
    """Run LLM semantic circuit topology audit BEYOND deterministic rules with netlist grounding verification."""
    from pinbridge.agents.codesign_agent import run_ai_deep_circuit_audit

    job = _job_create(req.job_id, "deep_audit")
    _job_phase(job, "提取网表拓扑")
    proj = _resolve_project(req.project_path)
    try:
        _job_phase(job, "AI 深度语义审板")
        da = run_ai_deep_circuit_audit(proj, provider_id=req.provider_id, should_cancel=_job_should_cancel(job))
    except Exception:
        _job_finish(job, "failed")
        raise
    _job_finish(job, "cancelled" if da.get("cancelled") else ("completed" if da.get("ok") else "failed"))
    if job is not None:
        da["job"] = _job_public(job)
    if da.get("cancelled"):
        return da
    _LATEST_DEEP_AUDIT_BY_PROJECT[str(proj)] = da
    if da.get("ok") and da.get("findings"):
        md_lines = [da.get("board_purpose") or ""] + [
            f"- [{f.get('severity')}] {f.get('title')}：{f.get('engineering_reason')} 建议：{f.get('actionable_fix')}"
            for f in da["findings"]
        ]
        _LATEST_AI_BY_PROJECT[str(proj)] = {
            "summary_md": "\n".join(x for x in md_lines if x),
            "meta": {"vendor": da.get("provider"), "model": da.get("model")},
        }
    return da


@app.post("/api/agent/synthesize-drivers")
def api_agent_synthesize_drivers(req: SynthDriversReq) -> dict[str, Any]:
    """Synthesize real peripheral driver code in src/user_app.cpp with anti-hallucination self-healing loop."""
    from pinbridge.agents.codesign_agent import synthesize_drivers_with_self_heal

    proj = _resolve_project(req.project_path)
    ir = _parse_cached(proj)
    chk = check_hardware_conflicts(ir, registry=_CHIP_REGISTRY)
    if not chk.passed:
        raise HTTPException(status_code=400, detail=f"存在 {chk.critical_count} 项致命电气冲突，已阻断业务驱动合成，请先执行 ECO 修复！")
    out_dir = _project_fw_dir(proj, ir.project_name)
    return synthesize_drivers_with_self_heal(ir, out_dir, user_requirement=req.requirement, provider_id=req.provider_id)


def _render_report_for_path(project_path: str) -> str:
    proj = _resolve_project(project_path)
    ir = _parse_cached(proj)
    check = check_hardware_conflicts(ir, registry=_CHIP_REGISTRY)
    # Pure in-memory smoke checklist (ZERO disk-write side effects on GET /api/report/html!)
    smoke_checklist = [
        {"step": 1, "stage": "断电蜂鸣", "check": "万用表二极管/通断档测 3V3 与 GND 阻值，确认无短路", "location": "主供电 3V3 / GND"},
        {"step": 2, "stage": "限流上电", "check": "直流电源设 5V / 200mA 限流上电，测量 3V3 轨稳定在 3.25V–3.35V", "location": f"主控 {ir.mcu_designator or 'U1'} 供电脚"},
    ]
    step_no = 3
    for pb in ir.peripherals[:6]:
        pin_desc = ", ".join(f"{s}={p}" for s, p in pb.signal_to_mcu_pin.items())
        addr_s = f" (地址 {pb.i2c_address})" if pb.i2c_address else ""
        smoke_checklist.append(
            {
                "step": step_no,
                "stage": f"{pb.bus_type} 外设验证",
                "check": f"核对 {pb.designator}({pb.device_name}){addr_s} 引脚连通与总线应答",
                "location": pin_desc or pb.designator,
            }
        )
        step_no += 1
    cached_ai = _LATEST_AI_BY_PROJECT.get(str(proj)) or {}
    return generate_pre_tapeout_html_report(
        ir,
        check,
        smoke_checklist=smoke_checklist,
        ai_summary_md=cached_ai.get("summary_md"),
        ai_meta=cached_ai.get("meta"),
        project_path=str(proj).replace("\\", "/"),
        csrf_token=_SESSION_CSRF_TOKEN,
    )


@app.get("/api/report/html", response_class=HTMLResponse)
def api_report_html_get(project_path: str) -> HTMLResponse:
    """Open self-contained print-ready pre-tapeout review report directly in browser tab (never popup-blocked)."""
    return HTMLResponse(
        content=_render_report_for_path(project_path),
        headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0"},
    )


@app.post("/api/report/html", response_class=HTMLResponse)
def api_report_html(req: ProjectReq) -> HTMLResponse:
    """Export self-contained print-ready pre-tapeout hardware-software review report."""
    return HTMLResponse(
        content=_render_report_for_path(req.project_path),
        headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0"},
    )


@app.get("/api/mcp/info")
def api_mcp_info() -> dict[str, Any]:
    scripts_dir = Path(sys.executable).resolve().parent
    pinbridge_exe = scripts_dir / ("pinbridge.exe" if sys.platform == "win32" else "pinbridge")
    cmd = str(pinbridge_exe).replace("\\", "/") if pinbridge_exe.exists() else "pinbridge"
    mcp_config = {
        "mcpServers": {
            "pinbridge": {
                "command": cmd,
                "args": ["mcp"],
            }
        }
    }
    return {
        "server_name": "pinbridge-mcp",
        "version": __version__,
        "protocol_version": "2024-11-05",
        "command": cmd,
        "tools": MCP_TOOLS,
        "config_snippet": mcp_config,
    }
