from __future__ import annotations

import ipaddress
import json
import os
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
import yaml
from dotenv import load_dotenv

_REASONING_MODEL_TOKENS = (
    "kimi",
    "deepseek-r1",
    "deepseek-v4",
    "qwen4",
    "glm-5",
    "hy4",
    "doubao-seed",
    "seed",
    "o1",
    "o3",
    "o4",
    "grok-4",
    "grok-3-mini",
    "gemini-2.5",
    "gemini-4",
    "claude-3-7",
    "claude-sonnet-4",
    "claude-opus-4",
    "claude-4",
    "claude-sonnet-5",
    "claude-opus-5",
    "claude-5",
    "gpt-5",
    "gpt-6",
)

_OFFICIAL_VENDOR_HOST_MAP: dict[str, set[str]] = {
    "deepseek": {"api.deepseek.com"},
    "dashscope": {"dashscope.aliyuncs.com"},
    "zhipu": {"open.bigmodel.cn"},
    "moonshot": {"api.moonshot.cn"},
    "volcengine": {"ark.cn-beijing.volces.com"},
    "hunyuan": {"api.hunyuan.cloud.tencent.com"},
    "grok": {"api.x.ai"},
    "siliconflow": {"api.siliconflow.cn"},
    "google": {"generativelanguage.googleapis.com"},
    "openai": {"api.openai.com"},
    "anthropic": {"api.anthropic.com"},
}

_OFFICIAL_PROVIDER_HOSTS = {h for hs in _OFFICIAL_VENDOR_HOST_MAP.values() for h in hs}

_METADATA_HOSTS = {"169.254.169.254", "metadata.google.internal", "metadata.goog"}


def validate_endpoint_url(url: str, *, allow_local: bool = False) -> str:
    """Validate an outbound LLM endpoint URL against scheme and SSRF rules."""
    cleaned = (url or "").strip().rstrip("/")
    if not cleaned:
        raise ValueError("端点地址不能为空")
    parsed = urlparse(cleaned)
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise ValueError(f"不支持的端点协议：{scheme or 'empty'}（仅允许 http/https）")
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise ValueError("端点地址缺少有效主机名")
    if host in _METADATA_HOSTS:
        raise ValueError("已拦截云元数据地址（SSRF 防护）")
    is_loopback_name = host in ("localhost", "127.0.0.1", "::1")
    ip_obj = None
    try:
        ip_obj = ipaddress.ip_address(host)
    except ValueError:
        ip_obj = None
    if ip_obj is not None:
        if ip_obj.is_link_local or ip_obj.is_multicast or ip_obj.is_unspecified:
            raise ValueError("已拦截链路本地/保留地址（SSRF 防护）")
        if (ip_obj.is_loopback or ip_obj.is_private) and not allow_local:
            raise ValueError("自定义远端端点禁止指向本机或内网地址；本地模型请使用 ollama_local 槽位")
    elif is_loopback_name and not allow_local:
        raise ValueError("自定义远端端点禁止指向 localhost/loopback；本地模型请使用 ollama_local 槽位")
    return cleaned


def _is_verified_official_endpoint(base_url: str, provider_id: str | None = None) -> bool:
    """True only if base_url is HTTPS and its host matches the specific vendor's verified official host."""
    parsed = urlparse(base_url or "")
    if (parsed.scheme or "").lower() != "https":
        return False
    host = (parsed.hostname or "").strip().lower()
    if not host:
        return False
    if provider_id:
        allowed = _OFFICIAL_VENDOR_HOST_MAP.get(provider_id.strip().lower())
        if allowed is not None:
            return host in allowed
        return False
    return host in _OFFICIAL_PROVIDER_HOSTS


_REASONING_MIN_MAX_TOKENS = 16384


def _is_reasoning_model(model: str) -> bool:
    m_low = str(model or "").lower()
    return any(tok in m_low for tok in _REASONING_MODEL_TOKENS)


def _effective_max_tokens(model: str, requested: int) -> int:
    """Give reasoning models enough headroom so thinking tokens don't starve final JSON/text output."""
    if _is_reasoning_model(model):
        return max(requested, _REASONING_MIN_MAX_TOKENS)
    return requested


def _prepare_openai_messages(
    messages: list[dict[str, Any]],
    model: str,
    source: str,
) -> list[dict[str, Any]]:
    """Fold system prompts into the first user message for Gemini models behind OpenAI-compatible relays.

    Some third-party OpenAI-compatible relays silently drop ``role: "system"`` when routing Gemini
    models, starving ReAct tool schemas and deep-audit JSON format instructions. Official endpoints
    and non-Gemini models are returned untouched.
    """
    if source != "relay" or "gemini" not in str(model or "").lower():
        return messages
    sys_parts: list[str] = []
    out: list[dict[str, Any]] = []
    for m in messages:
        if m.get("role") == "system":
            c = m.get("content")
            txt = c if isinstance(c, str) else str(c or "")
            if txt.strip():
                sys_parts.append(txt.strip())
        else:
            out.append(dict(m))
    if not sys_parts:
        return out
    sys_block = "\n\n".join(sys_parts)
    for i, m in enumerate(out):
        if m.get("role") == "user":
            c = m.get("content")
            if isinstance(c, list):
                out[i] = {**m, "content": [{"type": "text", "text": f"{sys_block}\n\n"}, *c]}
            else:
                user_txt = str(c or "")
                combined = f"{sys_block}\n\n{user_txt}" if user_txt else sys_block
                out[i] = {**m, "content": combined}
            return out
    return [{"role": "user", "content": sys_block}, *out]


def _infer_provider_source(base_url: str, p: dict[str, Any], provider_id: str | None = None) -> str:
    explicit = str(p.get("source") or "").strip().lower()
    compliance = str(p.get("compliance") or "").strip().lower()
    host = (urlparse(base_url or "").hostname or "").lower()
    if explicit == "relay" or compliance == "dev_only":
        return "relay"
    if compliance == "local_offline" or host in ("localhost", "127.0.0.1", "::1"):
        return "local"
    # Official status MUST match the verified HTTPS host bound to this vendor ID.
    if provider_id:
        if _is_verified_official_endpoint(base_url, provider_id):
            return "official"
        return "relay" if host else "unknown"
    if _is_verified_official_endpoint(base_url):
        return "official"
    return "relay" if host else "unknown"


def _endpoint_type_for(p: dict[str, Any], source: str) -> str:
    proto = str(p.get("protocol") or "openai_compatible").lower()
    if source == "relay":
        return "relay_openai_compatible" if proto == "openai_compatible" else f"relay_{proto}"
    if source == "local":
        return "local_ollama"
    return f"official_{proto}"


def get_project_root() -> Path:
    candidate = Path(__file__).resolve().parents[3]
    if (candidate / "pyproject.toml").is_file() or (candidate / "chips").is_dir():
        return candidate
    # Non-editable site-packages install: use current working directory for .env / temp outputs
    return Path.cwd()


def load_providers_config() -> dict[str, Any]:
    root = get_project_root()
    load_dotenv(root / ".env", override=True)
    local_cfg = root / "config" / "providers.local.yaml"
    example_cfg = root / "config" / "providers.example.yaml"
    pkg_cfg = Path(__file__).resolve().parent.parent / "_data" / "config" / "providers.example.yaml"
    if local_cfg.is_file():
        cfg_path = local_cfg
    elif example_cfg.is_file():
        cfg_path = example_cfg
    else:
        cfg_path = pkg_cfg
    return yaml.safe_load(cfg_path.read_text(encoding="utf-8"))


def _validate_env_value(field: str, value: str) -> str:
    """Reject CR/LF/NUL characters so .env writes cannot inject extra environment keys."""
    raw = str(value)
    if "\r" in raw or "\n" in raw or "\x00" in raw:
        raise ValueError(f"{field} 不允许包含换行符或空字符（防止 .env 注入）。")
    return raw.strip()


def save_relay_env(api_base: str, api_key: str, model: str) -> Path:
    """Save user's test relay settings strictly into local gitignored .env."""
    clean_base = _validate_env_value("base_url", api_base)
    clean_key = _validate_env_value("api_key", api_key)
    clean_model = _validate_env_value("model", model)
    safe_base = validate_endpoint_url(clean_base, allow_local=False)
    root = get_project_root()
    env_path = root / ".env"
    existing_lines = env_path.read_text(encoding="utf-8").splitlines() if env_path.is_file() else []
    kv: dict[str, str] = {}
    for ln in existing_lines:
        if "=" in ln and not ln.strip().startswith("#"):
            k, v = ln.split("=", 1)
            kv[k.strip()] = v.strip()
    kv["PINBRIDGE_PROVIDER"] = "custom_relay"
    kv["PINBRIDGE_API_BASE"] = safe_base
    kv["PINBRIDGE_API_KEY"] = clean_key
    kv["PINBRIDGE_MODEL"] = clean_model
    out_lines = [f"{k}={v}" for k, v in kv.items()]
    env_path.write_text("\n".join(out_lines) + "\n", encoding="utf-8")
    load_dotenv(env_path, override=True)
    return env_path


def save_vendor_key_env(
    provider_id: str,
    api_key: str,
    model_override: str | None = None,
    set_as_default: bool = True,
    base_url_override: str | None = None,
) -> Path:
    """Save an official or relay-backed vendor's API key into its own isolated .env slot."""
    cfg = load_providers_config()
    p = (cfg.get("providers") or {}).get(provider_id)
    if not p:
        raise ValueError(f"未知厂商 ID: {provider_id}")
    root = get_project_root()
    env_path = root / ".env"
    existing_lines = env_path.read_text(encoding="utf-8").splitlines() if env_path.is_file() else []
    kv: dict[str, str] = {}
    for ln in existing_lines:
        if "=" in ln and not ln.strip().startswith("#"):
            k, v = ln.split("=", 1)
            kv[k.strip()] = v.strip()

    key_env = p.get("api_key_env", "")
    clean_key = _validate_env_value("api_key", api_key)
    if key_env:
        kv[key_env] = clean_key
    if base_url_override is not None:
        clean_base = _validate_env_value("base_url", base_url_override)
        if clean_base:
            allow_local = str(p.get("compliance") or "").strip().lower() == "local_offline"
            safe_override = validate_endpoint_url(clean_base, allow_local=allow_local)
            kv[f"PINBRIDGE_BASE_URL_{provider_id.upper()}"] = safe_override
    if model_override is not None:
        clean_model = _validate_env_value("model", model_override)
        if clean_model:
            kv[f"PINBRIDGE_MODEL_{provider_id.upper()}"] = clean_model
    if set_as_default:
        kv["PINBRIDGE_PROVIDER"] = provider_id
    out_lines = [f"{k}={v}" for k, v in kv.items()]
    env_path.write_text("\n".join(out_lines) + "\n", encoding="utf-8")
    load_dotenv(env_path, override=True)
    return env_path


def _resolve_provider_base_url(key: str, p: dict[str, Any]) -> str:
    override = os.getenv(f"PINBRIDGE_BASE_URL_{key.upper()}", "").strip()
    if override:
        return override.rstrip("/")
    if p.get("base_url_env"):
        return os.getenv(p["base_url_env"], "").strip().rstrip("/")
    return str(p.get("base_url", "")).strip().rstrip("/")


def _resolve_provider_model(key: str, p: dict[str, Any]) -> str:
    override = os.getenv(f"PINBRIDGE_MODEL_{key.upper()}", "").strip()
    if override:
        return override
    if p.get("model_env"):
        return os.getenv(p["model_env"], "").strip()
    return str(p.get("default_model", "")).strip()


def _is_provider_entry_ready(key: str, p: dict[str, Any] | None) -> bool:
    if not p:
        return False
    base_url = _resolve_provider_base_url(key, p)
    model = _resolve_provider_model(key, p)
    api_key_env = p.get("api_key_env", "")
    has_key = True if not api_key_env else bool(os.getenv(api_key_env, "").strip())
    return bool(base_url) and bool(model) and has_key


def _pick_auto_provider_id(cfg: dict[str, Any]) -> str | None:
    """Pick the first configured non-dev_only vendor in YAML order. Never silently fall back to dev_only relay slots."""
    for key, p in (cfg.get("providers") or {}).items():
        if _is_provider_entry_ready(key, p):
            compliance = str(p.get("compliance") or "unknown").strip().lower()
            if compliance != "dev_only":
                return str(key)
    return None


def list_provider_status() -> list[dict[str, Any]]:
    cfg = load_providers_config()
    items = []
    for key, p in (cfg.get("providers") or {}).items():
        api_key_env = p.get("api_key_env", "")
        base_url = _resolve_provider_base_url(key, p)
        model = _resolve_provider_model(key, p)
        has_key = True if not api_key_env else bool(os.getenv(api_key_env, "").strip())
        configured = bool(base_url) and has_key and bool(model)
        source = _infer_provider_source(base_url, p, provider_id=key)
        items.append(
            {
                "id": key,
                "vendor": p.get("vendor", key),
                "compliance": p.get("compliance", "unknown"),
                "model": model,
                "configured": configured,
                "base_url": base_url,
                "source": source,
                "endpoint_type": _endpoint_type_for(p, source),
            }
        )
    return items


class LLMCallCancelled(Exception):
    """Raised at cooperative checkpoints when the user aborts an in-flight LLM call."""


def _raise_if_cancelled(should_cancel: Callable[[], bool] | None) -> None:
    if should_cancel is not None and should_cancel():
        raise LLMCallCancelled("用户已中断本次模型调用")


def _cancellable_sleep(seconds: float, should_cancel: Callable[[], bool] | None) -> None:
    """Retry-backoff sleep that wakes up (and raises) promptly once cancellation is requested."""
    if should_cancel is None:
        import time as _t

        _t.sleep(seconds)
        return
    deadline = threading.Event()
    step = 0.2
    waited = 0.0
    while waited < seconds:
        _raise_if_cancelled(should_cancel)
        chunk = min(step, seconds - waited)
        deadline.wait(chunk)
        waited += chunk
    _raise_if_cancelled(should_cancel)


def call_llm_hardware_advisor(
    ir_summary: dict[str, Any],
    check_summary: dict[str, Any],
    provider_id: str | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Call configured LLM (test relay / 10 global+CN vendors / local Ollama) to produce
    human-readable engineering diagnosis & optimization advice on top of deterministic solver facts.
    """
    if should_cancel is not None and should_cancel():
        return {
            "ok": False,
            "cancelled": True,
            "mode": "cancelled",
            "provider_id": provider_id or "auto",
            "vendor": provider_id or "auto",
            "model": "",
            "error": "用户已中断本次模型调用",
        }
    cfg = load_providers_config()
    env_provider = os.getenv("PINBRIDGE_PROVIDER", "").strip()
    default_pid = str(cfg.get("default_provider") or "auto").strip()
    pid = provider_id or (env_provider if env_provider and env_provider != "auto" else default_pid)

    if not provider_id and pid == "auto":
        auto_pid = _pick_auto_provider_id(cfg)
        if not auto_pid:
            return {
                "ok": False,
                "mode": "deterministic_fallback",
                "provider_id": "auto",
                "vendor": "自动选择（暂无已配置厂商）",
                "message": (
                    "尚未检测到任何已配置的模型 API Key（当前已由确定性约束求解器完成离线校验）。"
                    "设置 SILICONFLOW_API_KEY 或 DEEPSEEK_API_KEY 等官方厂商环境变量即可自动接入；"
                    "也可在 Studio 左侧配置开发中转站（显式选用 custom_relay）。"
                ),
            }
        pid = auto_pid

    p = (cfg.get("providers") or {}).get(pid)
    if not p:
        return {"ok": False, "mode": "unconfigured", "error": f"未知模型配置: {pid}"}

    base_url = _resolve_provider_base_url(pid, p)
    api_key = os.getenv(p.get("api_key_env", ""), "").strip() if p.get("api_key_env") else ""
    model = _resolve_provider_model(pid, p)

    if not base_url or not model or (p.get("api_key_env") and not api_key):
        return {
            "ok": False,
            "mode": "deterministic_fallback",
            "provider_id": pid,
            "vendor": p.get("vendor", pid),
            "message": "尚未配置该模型 API Key（当前已由确定性约束求解器完成离线校验；在 Studio 填入测试中转站或国内大模型 Key 即可启用 AI 深度工程建议）。",
        }

    has_conflicts = not bool(check_summary.get("passed", True))
    if has_conflicts:
        system_prompt = (
            "你是 PinBridge 资深嵌入式与硬件系统评审专家。请严格基于传入的确定性网表 IR 和冲突检查结果，"
            "用清晰干练的中文 Markdown 分三节回答："
            "### 1. 首板上电风险一句话预警；"
            "### 2. 逐条硬件冲突原理与安全改脚说明（讲清为什么会烧板或无法启动）；"
            "### 3. 修复后首板上电 3 步万用表/串口实测清单。"
            "严禁编造输入中不存在的器件位号、引脚或网络名。"
        )
    else:
        system_prompt = (
            "你是 PinBridge 资深嵌入式与硬件系统评审专家。当前工程已通过确定性防炸板硬约束体检（0 致命冲突）。"
            "请勿假设或编造不存在的冲突，直接用清晰干练的中文 Markdown 分三节回答："
            "### 1. 首板上电安全结论（一句话）；"
            "### 2. 已识别主控与外设总线核对摘要；"
            "### 3. 结合板载测试点与外设的 3 条实板上电冒烟调试建议。"
            "严禁编造输入中不存在的器件位号、引脚或网络名。"
        )
    user_payload = json.dumps({"ir": ir_summary, "check": check_summary}, ensure_ascii=False)

    def _post_with_retry(url: str, headers: dict[str, str], body: dict[str, Any]) -> httpx.Response:
        last_exc: Exception | None = None
        req_body = dict(body)
        req_headers = {"User-Agent": "PinBridge/0.1.0", "Connection": "close", **headers}
        if _is_reasoning_model(str(req_body.get("model", ""))):
            req_body.pop("temperature", None)
        for attempt in range(6):
            _raise_if_cancelled(should_cancel)
            try:
                with httpx.Client(trust_env=True, timeout=120.0) as client:
                    resp = client.post(url, headers=req_headers, json=req_body)
                    # Reasoning models reject custom temperature / max_tokens with HTTP 400
                    if resp.status_code == 400 and "temperature" in req_body:
                        req_body.pop("temperature", None)
                        continue
                    if resp.status_code == 400 and "max_tokens" in req_body:
                        if "max_completion_tokens" in resp.text.lower():
                            req_body["max_completion_tokens"] = req_body.pop("max_tokens")
                        else:
                            req_body.pop("max_tokens", None)
                        continue
                    if resp.status_code == 503 and "no_healthy_account" in resp.text.lower():
                        # Relay pool has no healthy upstream account right now: fail fast instead of blocking the batch.
                        if attempt < 1:
                            _cancellable_sleep(1.0, should_cancel)
                            continue
                        resp.raise_for_status()
                    if resp.status_code in (429, 500, 502, 503, 504) and attempt < 5:
                        _cancellable_sleep(5.0 * (attempt + 1) if resp.status_code == 429 else 2.0 * (attempt + 1), should_cancel)
                        continue
                    if resp.status_code == 403 and "INSUFFICIENT_BALANCE" not in resp.text and attempt < 3:
                        _cancellable_sleep(2.0 * (attempt + 1), should_cancel)
                        continue
                    resp.raise_for_status()
                    return resp
            except (httpx.TransportError, OSError) as exc:
                last_exc = exc
                if attempt < 5:
                    _cancellable_sleep(2.0 * (attempt + 1), should_cancel)
                    continue
                raise
        raise last_exc  # type: ignore[misc]

    def _post_openai_stream(url: str, headers: dict[str, str], body: dict[str, Any]) -> str:
        """Use SSE streaming to prevent reverse-proxy 60s read timeouts on long-thinking models (e.g. Kimi K3)."""
        req_body = {**body, "stream": True}
        req_headers = {"User-Agent": "PinBridge/0.1.0", "Connection": "close", **headers}
        if _is_reasoning_model(str(req_body.get("model", ""))):
            req_body.pop("temperature", None)
        last_exc: Exception | None = None
        for attempt in range(4):
            _raise_if_cancelled(should_cancel)
            try:
                content_parts: list[str] = []
                reasoning_parts: list[str] = []
                with (
                    httpx.Client(trust_env=True, timeout=120.0) as client,
                    client.stream("POST", url, headers=req_headers, json=req_body) as resp,
                ):
                        if resp.status_code == 400 and "temperature" in req_body:
                            req_body.pop("temperature", None)
                            continue
                        if resp.status_code == 400 and "max_tokens" in req_body:
                            resp.read()
                            if "max_completion_tokens" in resp.text.lower():
                                req_body["max_completion_tokens"] = req_body.pop("max_tokens")
                            else:
                                req_body.pop("max_tokens", None)
                            continue
                        if resp.status_code == 503 and "no_healthy_account" in resp.read().decode("utf-8", "replace").lower():
                            if attempt < 1:
                                _cancellable_sleep(1.0, should_cancel)
                                continue
                            resp.raise_for_status()
                        if resp.status_code in (429, 500, 502, 503, 504) and attempt < 3:
                            _cancellable_sleep(5.0 * (attempt + 1) if resp.status_code == 429 else 2.0 * (attempt + 1), should_cancel)
                            continue
                        resp.raise_for_status()
                        for line in resp.iter_lines():
                            _raise_if_cancelled(should_cancel)
                            if not line or not line.startswith("data:"):
                                continue
                            payload = line[5:].strip()
                            if payload == "[DONE]":
                                break
                            try:
                                obj = json.loads(payload)
                            except json.JSONDecodeError:
                                continue
                            delta = (obj.get("choices") or [{}])[0].get("delta") or {}
                            if delta.get("content"):
                                content_parts.append(str(delta["content"]))
                            elif delta.get("reasoning_content"):
                                reasoning_parts.append(str(delta["reasoning_content"]))
                return ("".join(content_parts) or "".join(reasoning_parts)).strip()
            except (httpx.TransportError, OSError) as exc:
                last_exc = exc
                if attempt < 3:
                    _cancellable_sleep(2.0 * (attempt + 1), should_cancel)
                    continue
                raise
        raise last_exc  # type: ignore[misc]

    def _extract_content_text(raw_content: Any) -> str:
        """Safely extract plain text whether API returns str, list of content blocks, or None."""
        if isinstance(raw_content, str):
            return raw_content
        if isinstance(raw_content, list):
            parts: list[str] = []
            for blk in raw_content:
                if isinstance(blk, str):
                    parts.append(blk)
                elif isinstance(blk, dict) and blk.get("text"):
                    parts.append(str(blk["text"]))
            return "".join(parts)
        return ""

    def _safe_deterministic_fallback(reason: str) -> dict[str, Any]:
        """Explicitly labeled deterministic fallback report when remote LLM fails (never silently drops guidance)."""
        conflicts = check_summary.get("conflicts") or []
        proj_n = ir_summary.get("project") or ir_summary.get("project_name") or "当前工程"
        mcu_n = ir_summary.get("mcu") or ir_summary.get("mcu_chip") or "无主控扩展板"
        if conflicts:
            items_md = "\n".join(
                f"- **[{c.get('severity')}] `{c.get('code')}`**（`{c.get('designator')}` / `{c.get('mcu_pin') or c.get('net_name') or '-'}`）：{c.get('title')}"
                for c in conflicts[:10]
            )
            advice = (
                f"> **【离线确定性规则兜底报告 · 非大模型生成】**（远端模型不可用：`{reason}`）\n\n"
                f"### 1. 首板上电风险预警\n"
                f"`{proj_n}`（`{mcu_n}`）当前存在 **{check_summary.get('critical_count', len(conflicts))} 项致命电气冲突**，禁止直接通电或烧录！\n\n"
                f"### 2. 确定性规则拦截明细\n{items_md}\n\n"
                f"### 3. 下一步建议\n请点击「一键 ECO 修复」或执行 `pinbridge check <project> --fix` 后复验归零再打样。"
            )
        else:
            periphs = ir_summary.get("peripherals") or []
            p_md = "\n".join(
                f"- `{p.get('designator')}`（{p.get('device_name')} · `{p.get('bus_type')}`）：`{p.get('signal_to_mcu_pin')}`"
                for p in periphs[:8]
            ) or "- 未检出独立外设总线"
            advice = (
                f"> **【离线确定性规则兜底报告 · 非大模型生成】**（远端模型不可用：`{reason}`）\n\n"
                f"### 1. 首板上电安全结论\n`{proj_n}`（`{mcu_n}`）已通过 20 项确定性防炸板规则体检（0 致命冲突）。\n\n"
                f"### 2. 原理图外设真值摘要\n{p_md}\n\n"
                f"### 3. 首板实测建议\n1) 断电测 3V3/GND 阻值 >500Ω；2) 5V/200mA 限流上电核对 3.3V；3) 烧录 `smoke_test.cpp` 观察 115200bps 串口。"
            )
        return {
            "ok": False,
            "mode": "deterministic_fallback",
            "provider_id": pid,
            "vendor": p.get("vendor", pid),
            "model": model,
            "error": reason,
            "advice": advice,
            "is_fallback": True,
        }

    try:
        _raise_if_cancelled(should_cancel)
        if p.get("protocol") == "anthropic":
            clean_base = base_url.rstrip("/")
            url = f"{clean_base}/messages" if clean_base.endswith("/v1") else f"{clean_base}/v1/messages"
            headers = {
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            }
            body = {
                "model": model,
                "max_tokens": _effective_max_tokens(model, 1100),
                "system": system_prompt,
                "messages": [{"role": "user", "content": user_payload}],
            }
            resp = _post_with_retry(url, headers, body)
            data = resp.json()
            blocks = data.get("content") if isinstance(data, dict) else []
            text = _extract_content_text(blocks).strip()
        else:
            clean_base = base_url.rstrip("/")
            if clean_base.endswith("/chat/completions"):
                url = clean_base
            elif any(clean_base.endswith(sfx) for sfx in ("/v1", "/v2", "/v3", "/v4", "/openai")):
                url = f"{clean_base}/chat/completions"
            else:
                url = f"{clean_base}/v1/chat/completions"
            headers = {"Content-Type": "application/json"}
            if api_key:
                headers["Authorization"] = f"Bearer {api_key}"
            source = _infer_provider_source(base_url, p, provider_id=pid)
            body = {
                "model": model,
                "temperature": 0.2,
                "messages": _prepare_openai_messages(
                    [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_payload},
                    ],
                    model,
                    source,
                ),
            }
            use_stream = _is_reasoning_model(model)
            if use_stream:
                body["max_tokens"] = _effective_max_tokens(model, 2048)
                try:
                    text = _post_openai_stream(url, headers, body)
                except AttributeError:
                    # Alternate/test HTTP client without streaming support -> use regular POST path.
                    use_stream = False
            if not use_stream:
                try:
                    resp = _post_with_retry(url, headers, body)
                    data = resp.json()
                    choices = data.get("choices") if isinstance(data, dict) else None
                    if not isinstance(choices, list) or not choices:
                        return _safe_deterministic_fallback("模型返回空 choices 列表")
                    msg = choices[0].get("message") if isinstance(choices[0], dict) else None
                    if not isinstance(msg, dict):
                        return _safe_deterministic_fallback("模型返回缺少 message 对象")
                    text = (_extract_content_text(msg.get("content")) or _extract_content_text(msg.get("reasoning_content"))).strip()
                except httpx.RemoteProtocolError:
                    text = _post_openai_stream(url, headers, body)
        if not text:
            return _safe_deterministic_fallback("模型返回空响应正文")
        _raise_if_cancelled(should_cancel)
        return {
            "ok": True,
            "mode": "live_llm",
            "provider_id": pid,
            "vendor": p.get("vendor", pid),
            "model": model,
            "advice": text,
            "is_fallback": False,
        }
    except LLMCallCancelled:
        return {
            "ok": False,
            "cancelled": True,
            "mode": "cancelled",
            "provider_id": pid,
            "vendor": p.get("vendor", pid),
            "model": model,
            "error": "用户已中断本次模型调用",
        }
    except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError, OSError) as exc:
        return _safe_deterministic_fallback(str(exc))


def call_llm_raw_chat(
    messages: list[dict[str, Any]],
    provider_id: str | None = None,
    max_tokens: int = 2000,
    temperature: float = 0.2,
    timeout: float = 90.0,
    allow_fallback: bool = True,
    should_cancel: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Generic multi-vendor chat completion primitive powering PinBridge Co-Design ReAct Agent & Driver Synthesizer.

    An explicit ``provider_id`` NEVER silently falls back to another configured provider, preventing
    cross-contamination of per-vendor benchmark results. Auto-selection only happens when
    ``provider_id is None`` and ``allow_fallback`` is True.
    """
    if should_cancel is not None and should_cancel():
        return {
            "ok": False,
            "cancelled": True,
            "provider_id": provider_id or "auto",
            "vendor": provider_id or "auto",
            "model": "",
            "error": "用户已中断本次模型调用",
        }
    cfg = load_providers_config()
    explicit_provider = provider_id is not None
    env_provider = os.getenv("PINBRIDGE_PROVIDER", "").strip()
    pid = provider_id or (env_provider if env_provider and env_provider != "auto" else str(cfg.get("default_provider") or "auto").strip())
    if not explicit_provider and pid == "auto":
        auto_pid = _pick_auto_provider_id(cfg)
        if auto_pid:
            pid = auto_pid
    p = (cfg.get("providers") or {}).get(pid)

    def _provider_ready(pid_: str, p_: dict[str, Any] | None) -> bool:
        if not p_:
            return False
        base_url_ = _resolve_provider_base_url(pid_, p_)
        api_key_env_ = p_.get("api_key_env", "")
        has_key_ = True if not api_key_env_ else bool(os.getenv(api_key_env_, "").strip())
        model_ = _resolve_provider_model(pid_, p_)
        return bool(base_url_) and has_key_ and bool(model_)

    if not _provider_ready(pid, p):
        if not explicit_provider and allow_fallback:
            for st in list_provider_status():
                if st["configured"] and st["id"] != "ollama" and st.get("compliance") != "dev_only":
                    pid = st["id"]
                    p = (cfg.get("providers") or {}).get(pid)
                    break
        elif not p:
            err_msg = "未配置任何可用大模型 API Key（default_provider=auto 未找到已就绪厂商）" if pid == "auto" else f"未知模型配置: {pid}"
            return {"ok": False, "error": err_msg, "provider_id": pid}
        else:
            model_hint = _resolve_provider_model(pid, p)
            return {"ok": False, "error": f"厂商 {pid} 未配置 API Key", "provider_id": pid, "model": model_hint}
    if not p:
        return {"ok": False, "error": "未配置任何可用大模型 API Key", "provider_id": pid}

    base_url = _resolve_provider_base_url(pid, p)
    api_key = os.getenv(p.get("api_key_env", ""), "").strip() if p.get("api_key_env") else ""
    model = _resolve_provider_model(pid, p)
    if not base_url or not model or (p.get("api_key_env") and not api_key):
        return {"ok": False, "error": f"厂商 {pid} 未配置 API Key", "provider_id": pid, "model": model}
    try:
        allow_local = str(p.get("compliance") or "").strip().lower() == "local_offline"
        base_url = validate_endpoint_url(base_url, allow_local=allow_local)
    except ValueError as exc:
        return {"ok": False, "error": str(exc), "provider_id": pid, "model": model}

    def _adjust_400(body_: dict[str, Any], resp_text_: str) -> bool:
        if "temperature" in body_:
            body_.pop("temperature", None)
            return True
        if "max_tokens" in body_:
            if "max_completion_tokens" in resp_text_.lower():
                body_["max_completion_tokens"] = body_.pop("max_tokens")
            else:
                body_.pop("max_tokens", None)
            return True
        return False

    try:
        _raise_if_cancelled(should_cancel)
        effective_max_tokens = _effective_max_tokens(model, max_tokens)
        finish_reason: str | None = None
        if p.get("protocol") == "anthropic":
            clean_base = base_url.rstrip("/")
            url = f"{clean_base}/messages" if clean_base.endswith("/v1") else f"{clean_base}/v1/messages"
            sys_txt = "\n".join(m["content"] for m in messages if m.get("role") == "system")
            anth_msgs = [m for m in messages if m.get("role") != "system"]
            headers = {
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
                "User-Agent": "PinBridge/0.3.0",
            }
            body: dict[str, Any] = {"model": model, "max_tokens": effective_max_tokens, "messages": anth_msgs}
            if sys_txt:
                body["system"] = sys_txt
            with httpx.Client(trust_env=True, timeout=timeout) as client:
                resp = client.post(url, headers=headers, json=body)
                resp.raise_for_status()
                data = resp.json()
            text = "".join(
                str(b.get("text", ""))
                for b in (data.get("content") or [])
                if isinstance(b, dict) and b.get("type") == "text"
            ).strip()
        else:
            clean_base = base_url.rstrip("/")
            if clean_base.endswith("/chat/completions"):
                url = clean_base
            elif any(clean_base.endswith(sfx) for sfx in ("/v1", "/v2", "/v3", "/v4", "/openai")):
                url = f"{clean_base}/chat/completions"
            else:
                url = f"{clean_base}/v1/chat/completions"
            headers = {"Content-Type": "application/json", "User-Agent": "PinBridge/0.3.0", "Connection": "close"}
            if api_key:
                headers["Authorization"] = f"Bearer {api_key}"
            use_stream = _is_reasoning_model(model)
            source = _infer_provider_source(base_url, p, provider_id=pid)
            prepared_messages = _prepare_openai_messages(messages, model, source)
            body = {"model": model, "messages": prepared_messages, "max_tokens": effective_max_tokens, "temperature": temperature}
            if _is_reasoning_model(model):
                body.pop("temperature", None)
            text = ""
            last_exc: Exception | None = None
            if use_stream:
                body["stream"] = True
                for attempt in range(4):
                    _raise_if_cancelled(should_cancel)
                    try:
                        chunks: list[str] = []
                        r_chunks: list[str] = []
                        finish_reason = None
                        with (
                            httpx.Client(trust_env=True, timeout=timeout) as client,
                            client.stream("POST", url, headers=headers, json=body) as resp,
                        ):
                            if resp.status_code == 400:
                                raw_err = resp.read().decode("utf-8", "replace")
                                if _adjust_400(body, raw_err):
                                    continue
                                resp.raise_for_status()
                            if resp.status_code == 503:
                                raw_err = resp.read().decode("utf-8", "replace")
                                if "no_healthy_account" in raw_err.lower():
                                    raise RuntimeError(f"HTTP 503 no_healthy_account: {raw_err[:200]}")
                                if attempt < 3:
                                    _cancellable_sleep(2.0 * (attempt + 1), should_cancel)
                                    continue
                                resp.raise_for_status()
                            if resp.status_code in (429, 500, 502, 503, 504) and attempt < 3:
                                _cancellable_sleep(5.0 * (attempt + 1) if resp.status_code == 429 else 2.0 * (attempt + 1), should_cancel)
                                continue
                            resp.raise_for_status()
                            for line in resp.iter_lines():
                                _raise_if_cancelled(should_cancel)
                                if not line or not line.startswith("data:"):
                                    continue
                                pl = line[5:].strip()
                                if pl == "[DONE]":
                                    break
                                try:
                                    obj = json.loads(pl)
                                except json.JSONDecodeError:
                                    continue
                                chs = obj.get("choices") or []
                                if not chs:
                                    continue
                                if chs[0].get("finish_reason"):
                                    finish_reason = str(chs[0]["finish_reason"])
                                delta = chs[0].get("delta") or {}
                                if delta.get("content"):
                                    chunks.append(str(delta["content"]))
                                if delta.get("reasoning_content"):
                                    r_chunks.append(str(delta["reasoning_content"]))
                        content_txt = "".join(chunks).strip()
                        if content_txt:
                            text = content_txt
                        elif finish_reason == "length":
                            return {
                                "ok": False,
                                "provider_id": pid,
                                "vendor": p.get("vendor", pid),
                                "model": model,
                                "content": "",
                                "finish_reason": finish_reason,
                                "truncated": True,
                                "error": "模型输出因达到 max_tokens 上限被截断（finish_reason=length，未生成正文）",
                            }
                        else:
                            text = "".join(r_chunks).strip()
                        break
                    except (httpx.TransportError, OSError) as exc:
                        last_exc = exc
                        if attempt < 3:
                            _cancellable_sleep(2.0 * (attempt + 1), should_cancel)
                            continue
                        raise
                else:
                    if last_exc:
                        raise last_exc
            else:
                for attempt in range(4):
                    _raise_if_cancelled(should_cancel)
                    try:
                        with httpx.Client(trust_env=True, timeout=timeout) as client:
                            resp = client.post(url, headers=headers, json=body)
                            compat_left = 3
                            while resp.status_code == 400 and compat_left > 0 and _adjust_400(body, resp.text or ""):
                                _raise_if_cancelled(should_cancel)
                                compat_left -= 1
                                resp = client.post(url, headers=headers, json=body)
                            if resp.status_code == 503 and "no_healthy_account" in (resp.text or "").lower():
                                raise RuntimeError(f"HTTP 503 no_healthy_account: {(resp.text or '')[:200]}")
                            if resp.status_code in (429, 500, 502, 503, 504) and attempt < 3:
                                _cancellable_sleep(5.0 * (attempt + 1) if resp.status_code == 429 else 2.0 * (attempt + 1), should_cancel)
                                continue
                            resp.raise_for_status()
                            data = resp.json()
                        chs = data.get("choices") if isinstance(data, dict) else []
                        msg = chs[0].get("message", {}) if chs and isinstance(chs[0], dict) else {}
                        raw_c = msg.get("content") or msg.get("reasoning_content") or ""
                        if isinstance(raw_c, list):
                            text = "".join(str(b.get("text", "")) for b in raw_c if isinstance(b, dict)).strip()
                        else:
                            text = str(raw_c).strip()
                        break
                    except (httpx.TransportError, OSError) as exc:
                        last_exc = exc
                        if attempt < 3:
                            _cancellable_sleep(2.0 * (attempt + 1), should_cancel)
                            continue
                        raise
                else:
                    if last_exc:
                        raise last_exc
        _raise_if_cancelled(should_cancel)
        return {
            "ok": bool(text),
            "provider_id": pid,
            "vendor": p.get("vendor", pid),
            "model": model,
            "content": text,
        }
    except LLMCallCancelled:
        return {
            "ok": False,
            "cancelled": True,
            "provider_id": pid,
            "vendor": p.get("vendor", pid),
            "model": model,
            "error": "用户已中断本次模型调用",
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "provider_id": pid,
            "vendor": p.get("vendor", pid),
            "model": model,
            "error": str(exc),
        }
