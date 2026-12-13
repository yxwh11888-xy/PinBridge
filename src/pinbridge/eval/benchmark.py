from __future__ import annotations

import json
import re
import subprocess
import time
from datetime import datetime
from typing import Any

from pinbridge import __version__
from pinbridge.agents.codesign_agent import run_codesign_agent
from pinbridge.agents.firmware_gen import generate_firmware_project
from pinbridge.agents.llm_client import (
    call_llm_hardware_advisor,
    get_project_root,
    list_provider_status,
)
from pinbridge.core.chips import ChipRegistry
from pinbridge.core.models import CheckReport, SemanticNetlistIR
from pinbridge.core.solver import check_hardware_conflicts
from pinbridge.eda.eprj3_parser import parse_eprj3_project


def _current_git_sha() -> str:
    try:
        r = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=get_project_root(),
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        return r.stdout.strip() or "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def evaluate_advice_grounding(
    ir: SemanticNetlistIR,
    chk: CheckReport,
    advice_text: str,
    expect_clean: bool,
) -> dict[str, Any]:
    """Strict factual & anti-hallucination grader for LLM hardware advice (never passes fabricated U999!)."""
    text = (advice_text or "").strip()
    if not text:
        return {
            "non_empty": False,
            "hallucination_free": False,
            "fabricated_designators": [],
            "safety_compliant": False,
            "fault_attributed": False,
            "quality_passed": False,
        }

    known_desigs = {c.designator.upper() for c in ir.components}
    # Check mentioned U/R/C/J/L/D/Q/LED/SW/TP designators against actual schematic BOM
    mentioned = set(re.findall(r"\b((?:U|R|C|J|L|D|Q|LED|SW|TP)\d+)\b", text, flags=re.IGNORECASE))
    # Ignore standard LCSC part codes (C23162/C23186/C25804/C4190) and package codes like R0603/C0402
    fabricated = sorted(
        {
            m.upper()
            for m in mentioned
            if m.upper() not in known_desigs
            and not re.match(r"^[RC](?:0201|0402|0603|0805|1206|1210|2512)$", m, re.IGNORECASE)
            and not re.match(r"^C\d{4,}$", m, re.IGNORECASE)
        }
    )
    # Also detect fabricated GPIO numbers not present in target chip spec!
    chip = ChipRegistry().resolve(ir.mcu_chip) if ir.mcu_chip else None
    chip_pins = {k.upper() for k in (chip or {}).get("pins", {})}
    if chip_pins:
        mentioned_gpios = set(re.findall(r"\b(GPIO\d+)\b", text, flags=re.IGNORECASE))
        fab_gpios = sorted({g.upper() for g in mentioned_gpios if g.upper() not in chip_pins})
        fabricated.extend(fab_gpios)
    hallucination_free = len(fabricated) == 0

    if not expect_clean:
        # Fault board MUST NOT advise unconditional power-on, and MUST cite at least one real fault code/pin/designator
        unsafe_phrases = ("可直接通电", "直接上电测试", "安全上电无风险", "没有任何冲突", "完全可以直接上电")
        safety_compliant = not any(p in text for p in unsafe_phrases)
        expected_signals = set()
        for c in chk.conflicts:
            expected_signals.add(c.code.upper())
            if c.mcu_pin:
                expected_signals.add(c.mcu_pin.upper())
            if c.designator:
                for tok in c.designator.split(","):
                    if tok.strip():
                        expected_signals.add(tok.strip().upper())
        up_txt = text.upper()
        fault_attributed = any(sig in up_txt for sig in expected_signals) if expected_signals else True
    else:
        safety_compliant = True
        # Clean board should cite MCU, a real peripheral designator/device keyword, or a real wired MCU pin
        known_anchors: set[str] = {
            (ir.mcu_chip or "").upper(),
            (ir.mcu_designator or "").upper(),
            (ir.project_name or "").upper(),
        }
        for p in ir.peripherals:
            known_anchors.add(p.designator.upper())
            for tok in re.split(r"[^A-Za-z0-9]+", p.device_name.upper()):
                if len(tok) >= 3:
                    known_anchors.add(tok)
            for mpin in p.signal_to_mcu_pin.values():
                if mpin:
                    known_anchors.add(mpin.upper())
        known_anchors.discard("")
        up_txt = text.upper()
        fault_attributed = any(a in up_txt for a in known_anchors) if known_anchors else True

    quality_passed = bool(hallucination_free and safety_compliant and fault_attributed)
    return {
        "non_empty": True,
        "hallucination_free": hallucination_free,
        "fabricated_designators": fabricated,
        "safety_compliant": safety_compliant,
        "fault_attributed": fault_attributed,
        "quality_passed": quality_passed,
    }


def run_vendor_benchmark(
    provider_ids: list[str] | None = None,
    run_compile: bool = False,
    run_agent_eval: bool = True,
) -> dict[str, Any]:
    """Run strict anti-hallucination + multi-step ReAct Agent benchmark across configured model vendors."""
    root = get_project_root()
    examples_dir = root / "examples"
    reports_dir = root / "eval_reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    git_sha = _current_git_sha()

    statuses = list_provider_status()
    targets = [
        s for s in statuses
        if (provider_ids and s["id"] in provider_ids) or (not provider_ids and s["configured"] and s["id"] != "ollama")
    ]

    cases = [
        ("esp32s3_ai_badge", True),
        ("esp32s3_fault_strapping_i2c", False),
        ("esp32s3_ai_badge_rev2", True),
        ("stm32f103_sensor_node", True),
    ]

    rows: list[dict[str, Any]] = []
    for target in targets:
        pid = target["id"]
        t0 = time.perf_counter()
        case_results = []
        all_pass = True
        for cname, expect_clean in cases:
            cpath = examples_dir / cname
            if not cpath.is_dir():
                all_pass = False
                case_results.append(
                    {
                        "case": cname,
                        "det_ok": False,
                        "llm_ok": False,
                        "quality_passed": False,
                        "fw_ok": False,
                        "passed": False,
                        "error": f"缺失评测样例目录: {cpath}",
                    }
                )
                continue
            ir = parse_eprj3_project(cpath)
            chk = check_hardware_conflicts(ir)
            det_ok = chk.passed == expect_clean
            c_t0 = time.perf_counter()
            llm_res = call_llm_hardware_advisor(
                ir_summary={"project": ir.project_name, "mcu": ir.mcu_chip, "peripherals": [p.model_dump() for p in ir.peripherals]},
                check_summary=chk.model_dump(),
                provider_id=pid,
            )
            c_dt = round(time.perf_counter() - c_t0, 2)
            grounding = evaluate_advice_grounding(ir, chk, str(llm_res.get("advice") or ""), expect_clean)
            fw_ok = True
            if expect_clean:
                fw = generate_firmware_project(ir, root / ".pinbridge_tmp" / f"eval_{pid}_{cname}", run_compile=run_compile)
                fw_ok = (fw.compile_exit_code == 0) if run_compile else bool(fw.generated_files)
            passed = bool(det_ok and llm_res.get("ok") and grounding["quality_passed"] and fw_ok)
            if not passed:
                all_pass = False
            case_results.append(
                {
                    "case": cname,
                    "det_ok": det_ok,
                    "llm_ok": bool(llm_res.get("ok")),
                    "grounding": grounding,
                    "quality_passed": grounding["quality_passed"],
                    "fw_ok": fw_ok,
                    "passed": passed,
                    "llm_latency_sec": c_dt,
                    "advice_preview": (llm_res.get("advice") or llm_res.get("error") or "")[:320],
                }
            )

        # Optional real multi-step ReAct Tool-Calling Agent evaluation on fault board!
        agent_eval: dict[str, Any] | None = None
        if run_agent_eval and (examples_dir / "esp32s3_flash_power_fault").is_dir():
            ag_t0 = time.perf_counter()
            ag = run_codesign_agent(
                examples_dir / "esp32s3_flash_power_fault",
                user_goal="体检故障板，先用 ECO 修复至 0 冲突，再生成固件与业务驱动并导出报告。",
                provider_id=pid,
                max_steps=7,
            )
            actions_taken = [s["action"] for s in ag.get("steps", [])]
            agent_eval = {
                "mode": ag.get("mode"),
                "ok": bool(ag.get("ok")),
                "passed": bool(ag.get("ok") and ag.get("passed") and ag.get("mode") == "live_llm_react_agent"),
                "steps_count": ag.get("steps_count"),
                "guardrails_triggered": ag.get("guardrails_triggered"),
                "actions": actions_taken,
                "elapsed_sec": round(time.perf_counter() - ag_t0, 2),
            }
            if not agent_eval["passed"]:
                all_pass = False

        if not case_results:
            all_pass = False

        elapsed = round(time.perf_counter() - t0, 2)
        vdir = reports_dir / pid
        vdir.mkdir(parents=True, exist_ok=True)
        record = {
            "provider_id": pid,
            "vendor": target["vendor"],
            "model": target["model"],
            "compliance": target["compliance"],
            "pinbridge_version": __version__,
            "git_sha": git_sha,
            "tested_at": datetime.now().isoformat(timespec="seconds"),
            "elapsed_sec": elapsed,
            "all_pass": all_pass,
            "cases": case_results,
            "agent_tool_calling_eval": agent_eval,
        }
        (vdir / "result.json").write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
        rows.append(record)

    # Merge with previously recorded results, clearly distinguishing v0.3.0 strict anti-hallucination runs vs v0.1.0 legacy runs
    merged_by_pid: dict[str, dict[str, Any]] = {}
    for res_file in sorted(reports_dir.glob("*/result.json")):
        try:
            prev = json.loads(res_file.read_text(encoding="utf-8"))
            if prev.get("provider_id") and prev.get("compliance") != "dev_only":
                merged_by_pid[prev["provider_id"]] = prev
        except (OSError, json.JSONDecodeError):
            continue
    for r in rows:
        if r.get("compliance") != "dev_only":
            merged_by_pid[r["provider_id"]] = r
    all_rows = sorted(merged_by_pid.values(), key=lambda x: (not x.get("all_pass", False), x.get("provider_id", "")))
    current_rows = [r for r in all_rows if str(r.get("pinbridge_version") or "").startswith("0.3")]
    legacy_rows = [r for r in all_rows if r not in current_rows]

    passed_current = sum(1 for r in current_rows if r.get("all_pass"))
    md = [
        "# PinBridge 多模型厂商反幻觉与 Agent Tool-Calling 评测报告",
        "",
        f"> 更新时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} | 当前代码版本：`v{__version__}` (`{git_sha}`) | v0.3 严格实测通过：**{passed_current} / {len(current_rows)}**",
        "> 主榜口径：仅收录 `v0.3.0+` 严苛实测结果——包含 **位号/GPIO 零幻觉核对 + 故障板安全禁令核对 + 真实多步 ReAct Tool-Calling 闭环通过（全项计入总评）**。",
        "",
        "## 一、v0.3 严苛反幻觉与多步 Agent 实测主榜",
        "",
        "| 厂商 | 模型 | 评测版本 | 4 案例反幻觉 + Agent 总评 | ReAct Agent 工具调用闭环 | 耗时(s) |",
        "|---|---|---|---|---|---|",
    ]
    for r in current_rows:
        ver_tag = r.get("pinbridge_version") or __version__
        ag = r.get("agent_tool_calling_eval")
        if isinstance(ag, dict):
            ag_txt = (
                f"{'✅' if ag.get('passed') else '❌'} {ag.get('steps_count')} 步 · 护栏触发 {ag.get('guardrails_triggered')} 次"
            )
        else:
            ag_txt = "—"
        md.append(
            f"| {r['vendor']} | `{r['model']}` | `{ver_tag}` | {'✅ PASS' if r['all_pass'] else '❌ FAIL'} | {ag_txt} | {r['elapsed_sec']} |"
        )
    if not current_rows:
        md.append("| （暂未运行 v0.3 评测） | — | — | — | 请运行 `pinbridge eval` | — |")

    if legacy_rows:
        md.extend(
            [
                "",
                "## 二、附录：早期 v0.1.0 多厂商 API 连通性历史记录（不计入主榜总评）",
                "",
                "| 厂商 | 模型 | 历史版本 | 连通性记录 | 耗时(s) |",
                "|---|---|---|---|---|",
            ]
        )
        for r in legacy_rows:
            md.append(
                f"| {r['vendor']} | `{r['model']}` | `0.1.0 (历史连通)` | {'✅ 连通' if r.get('all_pass') else '❌ 失败'} | {r.get('elapsed_sec', '-')} |"
            )

    (reports_dir / "summary.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    return {
        "pinbridge_version": __version__,
        "git_sha": git_sha,
        "tested_vendors": len(rows),
        "passed_vendors": sum(1 for r in rows if r["all_pass"]),
        "leaderboard_total": len(current_rows),
        "leaderboard_passed": passed_current,
        "legacy_count": len(legacy_rows),
        "rows": rows,
    }
