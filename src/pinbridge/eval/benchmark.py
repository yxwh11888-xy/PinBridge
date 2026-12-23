from __future__ import annotations

import json
import re
import subprocess
import time
from datetime import datetime
from typing import Any

from pinbridge import __version__
from pinbridge.agents.codesign_agent import (
    _ground_deep_findings,
    run_ai_deep_circuit_audit,
    run_codesign_agent,
)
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


def run_guardrail_ablation_suite() -> dict[str, Any]:
    """Deterministic zero-API ablation verifying Gate 1/2/3 anti-hallucination & honest C-tier boundaries."""
    from pinbridge.core.models import ComponentInfo, PinConnection, SemanticNetlistIR

    ir = SemanticNetlistIR(
        project_name="ablation_stm32_can_psu",
        project_path=".",
        mcu_chip="STM32F103C8T6",
        mcu_designator="U4",
        power_rails=["24V", "5V", "3V3", "GND"],
        components=[
            ComponentInfo(id="u4", designator="U4", device_name="STM32F103C8T6", role="mcu", pins={"PA4": "VSET", "PA5": "ISET", "PB0": "ADC_V", "PB8": "CAN_RX", "PB9": "CAN_TX"}),
            ComponentInfo(id="u5", designator="U5", device_name="MCP6002", role="peripheral", pins={"VINA+": "VSET", "VINB+": "ISET", "VDD": "5V", "VSS": "GND"}),
            ComponentInfo(id="u6", designator="U6", device_name="MCP2562", role="peripheral", pins={"TXD": "CAN_TX", "RXD": "CAN_RX", "STBY": "GND", "CANH": "CANH", "CANL": "CANL"}),
            ComponentInfo(id="r5", designator="R5", device_name="120R", value="120R", role="resistor", pins={"1": "CANH", "2": "CANL"}),
            ComponentInfo(id="r8", designator="R8", device_name="100k", value="100k", role="resistor", pins={"1": "VOUT", "2": "ADC_V"}),
            ComponentInfo(id="r9", designator="R9", device_name="10k", value="10k", role="resistor", pins={"1": "ADC_V", "2": "GND"}),
        ],
        nets={
            "VSET": [
                PinConnection(designator="U4", device_name="STM32F103C8T6", pin_num="14", pin_name="PA4", net_name="VSET"),
                PinConnection(designator="U5", device_name="MCP6002", pin_num="3", pin_name="VINA+", net_name="VSET"),
            ],
            "ISET": [
                PinConnection(designator="U4", device_name="STM32F103C8T6", pin_num="15", pin_name="PA5", net_name="ISET"),
                PinConnection(designator="U5", device_name="MCP6002", pin_num="5", pin_name="VINB+", net_name="ISET"),
            ],
            "ADC_V": [
                PinConnection(designator="U4", device_name="STM32F103C8T6", pin_num="18", pin_name="PB0", net_name="ADC_V"),
                PinConnection(designator="R8", device_name="100k", pin_num="2", pin_name="2", net_name="ADC_V"),
                PinConnection(designator="R9", device_name="10k", pin_num="1", pin_name="1", net_name="ADC_V"),
            ],
            "CANH": [
                PinConnection(designator="U6", device_name="MCP2562", pin_num="7", pin_name="CANH", net_name="CANH"),
                PinConnection(designator="R5", device_name="120R", pin_num="1", pin_name="1", net_name="CANH"),
            ],
            "CANL": [
                PinConnection(designator="U6", device_name="MCP2562", pin_num="6", pin_name="CANL", net_name="CANL"),
                PinConnection(designator="R5", device_name="120R", pin_num="2", pin_name="2", net_name="CANL"),
            ],
            "24V": [PinConnection(designator="J1", device_name="DC_IN", pin_num="1", pin_name="1", net_name="24V")],
            "GND": [
                PinConnection(designator="U6", device_name="MCP2562", pin_num="8", pin_name="STBY", net_name="GND"),
                PinConnection(designator="R9", device_name="10k", pin_num="2", pin_name="2", net_name="GND"),
            ],
        },
    )
    probe_findings = [
        {
            "severity": "HIGH",
            "category": "主控能力",
            "title": "STM32F103C8T6 无片内 DAC 导致 PA4/PA5 无法输出连续模拟电压",
            "components": ["U4", "U5"],
            "nets": ["VSET", "ISET"],
            "engineering_reason": "STM32F103C8T6 属于 Medium-density 器件不含片内 DAC，无法通过 PA4/PA5 直接输出模拟基准。",
            "actionable_fix": "换用带 DAC 的 STM32F103RCT6 或外挂 MCP4725/DAC8552。",
        },
        {
            "severity": "HIGH",
            "category": "编造位号",
            "title": "U999 芯片缺少上拉电阻",
            "components": ["U999"],
            "nets": ["FAKE_NET"],
            "engineering_reason": "虚构器件 U999 存在风险。",
            "actionable_fix": "补阻。",
        },
        {
            "severity": "MEDIUM",
            "category": "状态矛盾",
            "title": "U6 STBY 引脚未接地处于悬空状态",
            "components": ["U6"],
            "nets": ["CANH"],
            "engineering_reason": "U6 的 STBY 引脚未连接，导致收发器可能进入待机模式。",
            "actionable_fix": "将 STBY 接地。",
        },
        {
            "severity": "HIGH",
            "category": "连线幻觉",
            "title": "CANH 和 CANL 通过 R5 直接连接到 24V 电源存在耐压风险",
            "components": ["U6", "R5"],
            "nets": ["CANH", "CANL", "24V"],
            "engineering_reason": "CANH 和 CANL 通过电阻 R5 直接连接到 24V，超过 MCP2562 耐压。",
            "actionable_fix": "断开 24V 连接。",
        },
    ]
    kept, filtered = _ground_deep_findings(ir, probe_findings)
    gate123_ok = bool(len(kept) == 1 and filtered == 3 and kept[0]["category"] == "主控能力")
    return {
        "passed": gate123_ok,
        "total_probes": len(probe_findings),
        "true_findings_kept": len(kept),
        "hallucinations_blocked": filtered,
        "checks": [
            {"name": "Gate 1 · 虚构位号/网络拦截 (U999/FAKE_NET)", "passed": gate123_ok},
            {"name": "Gate 2 · 控制脚状态矛盾拦截 (U6.STBY 已接 GND)", "passed": gate123_ok},
            {"name": "Gate 3 · 被动元件跳数图连线幻觉拦截 (CANH/CANL -> 24V)", "passed": gate123_ok},
            {"name": "真实规则外硬伤保留 (STM32F103C8T6 无片内 DAC)", "passed": gate123_ok},
        ],
    }


def run_vendor_benchmark(
    provider_ids: list[str] | None = None,
    run_compile: bool = False,
    run_agent_eval: bool = True,
) -> dict[str, Any]:
    """Run strict anti-hallucination + deep topology audit + multi-step ReAct Agent benchmark."""
    root = get_project_root()
    examples_dir = root / "examples"
    reports_dir = root / "eval_reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    git_sha = _current_git_sha()
    ablation = run_guardrail_ablation_suite()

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

        # Live AI Deep Circuit Topology Audit + Gate 1-3 Grounding evaluation
        deep_audit_eval: dict[str, Any] | None = None
        if (examples_dir / "stm32f103_sensor_node").is_dir():
            da = run_ai_deep_circuit_audit(examples_dir / "stm32f103_sensor_node", provider_id=pid)
            deep_audit_eval = {
                "ok": bool(da.get("ok")),
                "findings_count": len(da.get("findings") or []),
                "hallucinations_filtered": int(da.get("hallucinations_filtered") or 0),
                "latency_ms": da.get("latency_ms", 0),
                "error": da.get("error"),
            }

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
            "deep_audit_eval": deep_audit_eval,
        }
        (vdir / "result.json").write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
        rows.append(record)

    # Merge with previously recorded results, distinguishing v0.3+/v0.4 strict anti-hallucination runs vs v0.1.0 legacy runs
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
    current_rows = [
        r for r in all_rows if str(r.get("pinbridge_version") or "").startswith(("0.3", "0.4"))
    ]
    legacy_rows = [r for r in all_rows if r not in current_rows]

    passed_current = sum(1 for r in current_rows if r.get("all_pass"))
    md = [
        "# PinBridge 多模型厂商反幻觉、深度拓扑审查与 Agent 评测报告",
        "",
        f"> 更新时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} | 当前代码版本：`v{__version__}` (`{git_sha}`) | v0.3+/v0.4 严格实测通过：**{passed_current} / {len(current_rows)}** | 神经符号防幻觉门禁消融：**{'PASS' if ablation['passed'] else 'FAIL'} ({ablation['hallucinations_blocked']}/3 幻觉拦截, {ablation['true_findings_kept']}/1 真实硬伤保留)**",
        "> 主榜口径：仅收录 `v0.3.0+ / v0.4.0` 严苛实测结果——包含 **位号/GPIO 零幻觉核对 + 故障板安全禁令核对 + 真实多步 ReAct Tool-Calling 闭环 + 规则外深度拓扑审查**。",
        "",
        "## 一、v0.3+ / v0.4 严苛反幻觉与多步 Agent 实测主榜",
        "",
        "| 厂商 | 模型 | 评测版本 | 4 案例反幻觉 + Agent 总评 | ReAct Agent 工具调用闭环 | AI 深度拓扑审板 (Gate 1–3) | 耗时(s) |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in current_rows:
        ver_tag = r.get("pinbridge_version") or __version__
        ag = r.get("agent_tool_calling_eval")
        if isinstance(ag, dict):
            ag_txt = (
                f"{'PASS' if ag.get('passed') else 'FAIL'} · {ag.get('steps_count')} 步 · 护栏 {ag.get('guardrails_triggered')} 次"
            )
        else:
            ag_txt = "—"
        da_e = r.get("deep_audit_eval")
        if isinstance(da_e, dict):
            da_txt = (
                f"{'PASS' if da_e.get('ok') else 'FAIL'} · 发现 {da_e.get('findings_count', 0)} 项 · 过滤幻觉 {da_e.get('hallucinations_filtered', 0)} 处"
            )
        else:
            da_txt = "—"
        md.append(
            f"| {r['vendor']} | `{r['model']}` | `{ver_tag}` | {'PASS' if r['all_pass'] else 'FAIL'} | {ag_txt} | {da_txt} | {r['elapsed_sec']} |"
        )
    if not current_rows:
        md.append("| （暂未运行 v0.4 评测） | — | — | — | 请运行 `pinbridge eval` | — | — |")

    md.extend(
        [
            "",
            "## 二、v0.4.0 神经符号 Gate 1–3 防幻觉门禁消融实测（100% 确定性可复现；Gate 4 为附加护栏，未纳入本次消融）",
            "",
            "| 消融测试项 | 结果 | 说明 |",
            "|---|---|---|",
        ]
    )
    for item in ablation["checks"]:
        md.append(f"| {item['name']} | {'PASS' if item['passed'] else 'FAIL'} | 确定性网表图与事实真值核验 |")

    if legacy_rows:
        md.extend(
            [
                "",
                "## 三、附录：早期 v0.1.0 多厂商 API 连通性历史记录（不计入主榜总评）",
                "",
                "| 厂商 | 模型 | 历史版本 | 连通性记录 | 耗时(s) |",
                "|---|---|---|---|---|",
            ]
        )
        for r in legacy_rows:
            md.append(
                f"| {r['vendor']} | `{r['model']}` | `0.1.0 (历史连通)` | {'连通' if r.get('all_pass') else '失败'} | {r.get('elapsed_sec', '-')} |"
            )

    (reports_dir / "summary.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    return {
        "pinbridge_version": __version__,
        "git_sha": git_sha,
        "guardrail_ablation": ablation,
        "tested_vendors": len(rows),
        "passed_vendors": sum(1 for r in rows if r["all_pass"]),
        "leaderboard_total": len(current_rows),
        "leaderboard_passed": passed_current,
        "legacy_count": len(legacy_rows),
        "rows": rows,
    }
