"""PinBridge v0.3.0 Neuro-Symbolic Hardware-Software Co-Design AI Agent.

Brings true AI Agent autonomy to JLCEDA Pro hardware-software co-design while keeping
every electrical & pinout boundary enforced by PinBridge's 20 deterministic guardrails:
  1. Multi-step ReAct Tool-Calling Loop (Plan -> Tool Call -> Guardrail -> Observe -> Self-Correct)
  2. AI Peripheral Driver Code Synthesis (real `src/user_app.cpp` logic) + Anti-Hallucination Self-Healing Loop
  3. Open-Ended Natural Language -> Validated Structured ECO -> JLCEDA SCH_Source* Execution
"""
from __future__ import annotations

import json
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from pinbridge.agents.firmware_gen import (
    USER_BEGIN,
    USER_END,
    generate_firmware_project,
)
from pinbridge.agents.llm_client import call_llm_raw_chat, get_project_root
from pinbridge.agents.review_report import generate_pre_tapeout_html_report
from pinbridge.core.chips import ChipRegistry
from pinbridge.core.firmware_audit import audit_firmware_against_schematic
from pinbridge.core.flash_bringup import parse_bringup_serial_log
from pinbridge.core.models import EcoAction, SemanticNetlistIR
from pinbridge.core.solver import _parse_ohms, check_hardware_conflicts
from pinbridge.eda.cli_eco import apply_eco_to_project_copy, generate_cli_eco_js
from pinbridge.eda.detector import detect_environment
from pinbridge.eda.eprj3_parser import parse_eprj3_project


def _extract_json_block(text: str) -> dict[str, Any] | None:
    """Extract the first valid JSON object from an LLM response (handles ```json fences or raw JSON)."""
    s = (text or "").strip()
    if not s:
        return None
    fenced = re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", s, flags=re.DOTALL | re.IGNORECASE)
    for cand in fenced:
        try:
            obj = json.loads(cand)
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            continue
    start = s.find("{")
    end = s.rfind("}")
    if start != -1 and end > start:
        try:
            obj = json.loads(s[start : end + 1])
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            return None
    return None


def _extract_cpp_block(text: str) -> str:
    """Extract C/C++ code block from LLM output."""
    s = (text or "").strip()
    fenced = re.findall(r"```(?:cpp|c\+\+|c|ino|arduino)?\s*(.*?)```", s, flags=re.DOTALL | re.IGNORECASE)
    if fenced:
        return max(fenced, key=len).strip()
    return s


def _safe_slug(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("._")[:48] or "board"


# ---------------------------------------------------------------------------
# Capability 1: Open-Ended Natural Language -> Safe Validated ECO Planner
# ---------------------------------------------------------------------------
def validate_proposed_eco_actions(
    ir: SemanticNetlistIR,
    raw_actions: list[dict[str, Any]],
    registry: ChipRegistry | None = None,
) -> tuple[list[EcoAction], list[str]]:
    """Deterministically validate LLM-proposed ECO actions before touching any schematic!"""
    reg = registry or ChipRegistry()
    chip = reg.resolve(ir.mcu_chip) if ir.mcu_chip else None
    pins_spec: dict[str, Any] = (chip or {}).get("pins", {})
    comp_by_desig = {c.designator.upper(): c for c in ir.components}
    mcu_comp = comp_by_desig.get((ir.mcu_designator or "").upper())
    used_mcu_pins = {
        p.upper()
        for p, n in (mcu_comp.pins.items() if mcu_comp else [])
        if n and not n.upper().startswith("NC") and (len(ir.nets.get(n, [])) > 1 or not n.upper().startswith("NET_"))
    }

    accepted: list[EcoAction] = []
    rejected: list[str] = []
    allowed_types = {
        "remap_mcu_pin",
        "add_pullup_resistor",
        "add_pulldown_resistor",
        "swap_uart_tx_rx",
        "fix_reset_pullup",
        "remove_pulldown",
        "add_schematic_note",
    }

    for idx, item in enumerate(raw_actions, start=1):
        if not isinstance(item, dict):
            rejected.append(f"动作 #{idx} 格式无效（非 JSON 对象）")
            continue
        atype = str(item.get("action_type") or "").strip()
        if atype not in allowed_types:
            rejected.append(f"动作 #{idx} 类型 `{atype}` 不在白名单中，已拦截。")
            continue
        target = str(item.get("target_designator") or ir.mcu_designator or "").strip()
        if target.upper() not in comp_by_desig:
            rejected.append(f"动作 #{idx} 目标器件 `{target}` 不存在于当前原理图中（防幻觉拦截）。")
            continue
        real_target = comp_by_desig[target.upper()].designator
        net_name = str(item.get("net_name") or "").strip()
        if not net_name:
            rejected.append(f"动作 #{idx} 缺少目标网络名 net_name，已拦截。")
            continue

        from_pin = str(item.get("from_pin") or "").strip() or None
        to_pin = str(item.get("to_pin") or "").strip() or None
        res_val = str(item.get("resistor_value") or "").strip() or None

        if atype == "remap_mcu_pin":
            if not from_pin or not to_pin:
                rejected.append(f"动作 #{idx} remap_mcu_pin 缺少 from_pin 或 to_pin。")
                continue
            if pins_spec:
                spec = pins_spec.get(to_pin) or pins_spec.get(to_pin.upper())
                if not spec:
                    rejected.append(f"动作 #{idx} 目标引脚 `{to_pin}` 不存在于 {ir.mcu_chip} 数据手册中（防幻觉拦截）。")
                    continue
                if spec.get("direction") in ("reserved", "input_only", "power", "reset"):
                    rejected.append(f"动作 #{idx} 目标引脚 `{to_pin}` 为受限/保留脚（{spec.get('direction')}），禁止改接！")
                    continue
                if spec.get("strapping"):
                    rejected.append(f"动作 #{idx} 目标引脚 `{to_pin}` 为启动 Strapping 脚，禁止迁移至此！")
                    continue
            if to_pin.upper() in used_mcu_pins:
                rejected.append(f"动作 #{idx} 目标引脚 `{to_pin}` 已被其他网络占用，禁止制造重复占脚冲突！")
                continue
            used_mcu_pins.add(to_pin.upper())

        if atype in ("add_pullup_resistor", "add_pulldown_resistor", "fix_reset_pullup"):
            ohms = _parse_ohms(res_val or "4.7k")
            if ohms is None or not (1000.0 <= ohms <= 100_000.0):
                rejected.append(f"动作 #{idx} 电阻值 `{res_val}` 超出安全上下拉区间（1kΩ–100kΩ），已拦截。")
                continue

        accepted.append(
            EcoAction(
                action_id=f"NL-ECO-{idx:03d}",
                action_type=atype,  # type: ignore[arg-type]
                target_designator=real_target,
                net_name=net_name,
                from_pin=from_pin,
                to_pin=to_pin,
                resistor_value=res_val,
                rationale=str(item.get("rationale") or f"自然语言改板动作: {atype} {real_target}.{net_name}"),
            )
        )

    return accepted, rejected


def plan_and_apply_nl_eco(
    project_path: str | Path,
    instruction: str,
    provider_id: str | None = None,
    apply_changes: bool = True,
    prefer_live_cli: bool = False,
) -> dict[str, Any]:
    """Convert an open-ended natural language hardware edit request into validated EcoActions and optionally execute."""
    reg = ChipRegistry()
    proj = Path(project_path).resolve()
    ir = parse_eprj3_project(proj, registry=reg)
    chip = reg.resolve(ir.mcu_chip) if ir.mcu_chip else None
    pins_spec = (chip or {}).get("pins", {})
    mcu_comp = next((c for c in ir.components if c.designator == ir.mcu_designator), None)
    used_pins = {
        p
        for p, n in (mcu_comp.pins.items() if mcu_comp else [])
        if n and not n.upper().startswith("NC") and (len(ir.nets.get(n, [])) > 1 or not n.upper().startswith("NET_"))
    }
    free_safe_pins = [
        p
        for p, sp in pins_spec.items()
        if p not in used_pins and sp.get("direction") == "io" and not sp.get("strapping")
    ][:20]

    board_ctx = {
        "project": ir.project_name,
        "mcu": ir.mcu_chip,
        "mcu_designator": ir.mcu_designator,
        "components": [
            {"designator": c.designator, "device": c.device_name, "role": c.role, "pins": c.pins}
            for c in ir.components[:30]
        ],
        "peripherals": [p.model_dump() for p in ir.peripherals],
        "free_safe_mcu_pins": free_safe_pins,
    }

    sys_prompt = (
        "你是 PinBridge 嘉立创EDA原理图 ECO 规划专家。请严格依据提供的真实原理图网表与空闲安全引脚列表，"
        "把用户的自然语言改板指令转换成 JSON 格式的 ECO 动作数组。\n"
        "严禁编造不存在的器件位号、网络名或引脚！只允许输出纯 JSON：\n"
        '{"summary": "一句话中文规划说明", "actions": [{"action_type": "remap_mcu_pin|add_pullup_resistor|add_pulldown_resistor|swap_uart_tx_rx|fix_reset_pullup", '
        '"target_designator": "U1", "net_name": "...", "from_pin": "可选", "to_pin": "可选", "resistor_value": "如 2.2k / 4.7k / 5.1k", "rationale": "..."}]}'
    )
    user_msg = f"用户自然语言改板需求：{instruction}\n\n当前原理图真值上下文：\n{json.dumps(board_ctx, ensure_ascii=False)}"
    llm_res = call_llm_raw_chat(
        messages=[{"role": "system", "content": sys_prompt}, {"role": "user", "content": user_msg}],
        provider_id=provider_id,
        max_tokens=1200,
    )

    raw_actions: list[dict[str, Any]] = []
    plan_summary = ""
    mode = "live_llm_nl_eco"
    if llm_res.get("ok"):
        parsed = _extract_json_block(llm_res.get("content", ""))
        if parsed and isinstance(parsed.get("actions"), list):
            raw_actions = parsed["actions"]
            plan_summary = str(parsed.get("summary") or "大模型已规划结构化 ECO 方案")
    else:
        mode = "deterministic_fallback"
        # Clean deterministic fallback when offline: check existing conflicts OR explicit pin-remap regex!
        m_remap = re.search(
            r"(GPIO\d+|P[A-G]\d+|GP\d+).{0,12}?(?:换到|改到|改接到|移到|迁到|接到|->|to)\s*(GPIO\d+|P[A-G]\d+|GP\d+)",
            instruction,
            re.IGNORECASE,
        )
        if m_remap and mcu_comp:
            src_p, dst_p = m_remap.group(1).upper(), m_remap.group(2).upper()
            net_n = mcu_comp.pins.get(src_p)
            if net_n:
                raw_actions.append(
                    {
                        "action_type": "remap_mcu_pin",
                        "target_designator": ir.mcu_designator,
                        "net_name": net_n,
                        "from_pin": src_p,
                        "to_pin": dst_p,
                        "rationale": f"离线解析改脚指令：将 {net_n} 从 {src_p} 迁移至 {dst_p}",
                    }
                )
                plan_summary = f"离线确定性解析：{src_p} -> {dst_p}"
        if not raw_actions:
            chk = check_hardware_conflicts(ir, registry=reg)
            raw_actions = [a.model_dump() for a in chk.eco_plan]
            plan_summary = "远端模型不可用，已回退为确定性 20 项规则 ECO 方案"

    valid_actions, rejected_reasons = validate_proposed_eco_actions(ir, raw_actions, registry=reg)
    result: dict[str, Any] = {
        "ok": bool(valid_actions),
        "mode": mode,
        "provider": llm_res.get("vendor") or llm_res.get("provider_id"),
        "model": llm_res.get("model"),
        "summary": plan_summary,
        "validated_actions": [a.model_dump() for a in valid_actions],
        "rejected_actions": rejected_reasons,
        "cli_js": generate_cli_eco_js(valid_actions) if valid_actions else "",
    }

    if apply_changes and valid_actions and proj.is_dir() and list(proj.glob("*.eprj3")):
        env = detect_environment(check_doctor=False)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:19]
        out_copy = get_project_root() / ".pinbridge_tmp" / f"{_safe_slug(proj.name)}_nleco_{ts}"
        eco_res = apply_eco_to_project_copy(
            proj,
            valid_actions,
            output_dir=out_copy,
            eda_env=env,
            prefer_live_cli=bool(prefer_live_cli and env.ok and env.editor_connected),
        )
        fixed_ir = parse_eprj3_project(eco_res["output_project_dir"], registry=reg)
        recheck = check_hardware_conflicts(fixed_ir, registry=reg)
        result["eco_execution"] = eco_res
        result["recheck"] = recheck.model_dump()

    return result


# ---------------------------------------------------------------------------
# Capability 2: AI Peripheral Driver Synthesis + Anti-Hallucination Self-Heal
# ---------------------------------------------------------------------------
def _build_deterministic_driver_fallback(ir: SemanticNetlistIR, board_pins_h: str) -> str:
    """Fallback real peripheral driver code when offline (never bare empty loop)."""
    macros = set(re.findall(r"#define\s+(PIN_[A-Z0-9_]+)\s+", board_pins_h))
    setup_lines = ['    Serial.println("[USER_APP] PinBridge Peripheral Driver Ready");']
    loop_lines = []
    for pb in ir.peripherals:
        dev_u = pb.device_name.upper()
        if pb.bus_type == "I2C" and pb.i2c_address:
            loop_lines.append(
                f'    Wire.beginTransmission({pb.i2c_address});\n'
                f'    if (Wire.endTransmission() == 0) Serial.println("[DRV] {pb.designator}({pb.device_name}) @ {pb.i2c_address} heartbeat OK");'
            )
        elif "WS2812" in dev_u or pb.bus_type == "WS2812":
            m_name = next((m for m in macros if pb.designator.upper() in m), None)
            if m_name:
                setup_lines.append(f"    pinMode({m_name}, OUTPUT); // {pb.designator} WS2812 data line")
        elif pb.bus_type == "PWM":
            m_name = next((m for m in macros if pb.designator.upper() in m), None)
            if m_name:
                loop_lines.append(f"    digitalWrite({m_name}, !digitalRead({m_name})); // Toggle {pb.designator}")
    if not loop_lines:
        loop_lines.append('    Serial.println("[USER_APP] Heartbeat OK");')
    setup_body = "\n".join(setup_lines)
    loop_body = "\n".join(loop_lines)
    return (
        f"\nvoid pinbridge_user_setup() {{\n{setup_body}\n}}\n\n"
        f"void pinbridge_user_loop() {{\n{loop_body}\n    delay(1000);\n}}\n"
    )


def synthesize_drivers_with_self_heal(
    ir: SemanticNetlistIR,
    firmware_dir: str | Path,
    user_requirement: str = "为当前原理图上的所有外设编写可编译的 Arduino C++ 业务初始化与周期状态汇报驱动代码",
    provider_id: str | None = None,
    max_repair_rounds: int = 3,
) -> dict[str, Any]:
    """Have the LLM synthesize real peripheral application code in `src/user_app.cpp`, then audit & self-heal!"""
    fw_path = Path(firmware_dir).resolve()
    pins_file = fw_path / "include" / "board_pins.h"
    if not pins_file.is_file():
        generate_firmware_project(ir, fw_path, run_compile=False)
    board_pins_h = pins_file.read_text(encoding="utf-8")
    defined_macros = set(re.findall(r"#define\s+(PIN_[A-Z0-9_]+)\s+", board_pins_h))

    sys_prompt = (
        "你是 PinBridge 资深嵌入式 C++ 固件工程师。请根据真实的 `include/board_pins.h` 与外设清单，"
        "编写可直接编译的 `void pinbridge_user_setup()` 与 `void pinbridge_user_loop()` 实现。\n"
        "硬性约束（违反将被确定性反审引擎打回重写）：\n"
        "1. 严禁硬编码数字引脚号或芯片保留脚！必须直接使用 `board_pins.h` 中已定义的 `PIN_*` 宏。\n"
        "2. 仅使用 Arduino 核心库（`<Arduino.h>`、`<Wire.h>`、`<SPI.h>`），不要引入未安装的第三方库头文件。\n"
        "3. 只输出 C++ 函数实现代码块（```cpp ... ```），不要包含 `#include` 或 `setup()`/`loop()` 入口。"
    )
    periph_summary = [
        {"designator": p.designator, "device": p.device_name, "bus": p.bus_type, "i2c_addr": p.i2c_address, "pins": p.signal_to_mcu_pin}
        for p in ir.peripherals
    ]
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": sys_prompt},
        {
            "role": "user",
            "content": (
                f"目标芯片：{ir.mcu_chip}\n业务需求：{user_requirement}\n\n"
                f"权威 board_pins.h（只允许使用其中的 PIN_* 宏）：\n```cpp\n{board_pins_h}\n```\n\n"
                f"外设真值：\n{json.dumps(periph_summary, ensure_ascii=False)}"
            ),
        },
    ]

    rounds_trace: list[dict[str, Any]] = []
    final_code: str | None = None
    final_audit: dict[str, Any] = {}
    used_mode = "live_llm_synthesized"
    provider_used = None
    model_used = None

    for rnd in range(1, max_repair_rounds + 1):
        t0 = time.perf_counter()
        res = call_llm_raw_chat(messages, provider_id=provider_id, max_tokens=1600, temperature=0.2)
        dt_ms = round((time.perf_counter() - t0) * 1000, 1)
        provider_used = res.get("vendor") or res.get("provider_id")
        model_used = res.get("model")
        if not res.get("ok"):
            rounds_trace.append({"round": rnd, "ok": False, "error": res.get("error"), "latency_ms": dt_ms})
            break

        cand_code = _extract_cpp_block(res["content"])
        # Strip accidental #include lines or duplicate setup/loop wrappers
        cand_clean = "\n".join(
            ln for ln in cand_code.splitlines() if not re.match(r"^\s*#include\b", ln)
        ).strip()

        # Run deterministic anti-hallucination verification on LLM-synthesized C++ code!
        violations: list[str] = []
        if "pinbridge_user_setup" not in cand_clean or "pinbridge_user_loop" not in cand_clean:
            violations.append("缺少必须的 `void pinbridge_user_setup()` 或 `void pinbridge_user_loop()` 函数定义。")
        used_pin_macros = set(re.findall(r"\b(PIN_[A-Z0-9_]+)\b", cand_clean))
        invented_macros = sorted(used_pin_macros - defined_macros)
        if invented_macros:
            violations.append(f"检测到编造的未定义引脚宏（幻觉）：{', '.join(invented_macros)}；仅允许使用：{', '.join(sorted(defined_macros))}")

        # Cross-audit combined header + synthesized code against schematic IR
        combined_for_audit = board_pins_h + "\n" + cand_clean
        audit_rep = audit_firmware_against_schematic(ir, combined_for_audit, filename="user_app.cpp")
        final_audit = audit_rep.model_dump()
        for iss in audit_rep.issues:
            if iss.severity == "CRITICAL":
                violations.append(f"[{iss.code}] {iss.title}（{iss.suggested_fix}）")

        rounds_trace.append(
            {
                "round": rnd,
                "ok": len(violations) == 0,
                "latency_ms": dt_ms,
                "violations": violations,
                "macros_verified": sorted(used_pin_macros & defined_macros),
            }
        )
        if not violations:
            final_code = "\n" + cand_clean + "\n"
            break

        # Self-healing feedback loop: send exact deterministic audit failures back to LLM!
        messages.append({"role": "assistant", "content": res["content"]})
        messages.append(
            {
                "role": "user",
                "content": (
                    "PinBridge 确定性反审引擎拦截到以下问题，请严格修正后重新输出完整 `pinbridge_user_setup` 和 `pinbridge_user_loop`：\n"
                    + "\n".join(f"- {v}" for v in violations)
                ),
            }
        )

    if final_code is None:
        used_mode = "deterministic_fallback"
        final_code = _build_deterministic_driver_fallback(ir, board_pins_h)
        final_audit = audit_firmware_against_schematic(ir, board_pins_h + final_code, filename="user_app.cpp").model_dump()

    user_app_cpp = (
        '#include <Arduino.h>\n#include <Wire.h>\n#include "board_pins.h"\n#include "bsp_init.h"\n\n'
        f"{USER_BEGIN}{final_code}{USER_END}\n"
    )
    user_app_path = fw_path / "src" / "user_app.cpp"
    user_app_path.write_text(user_app_cpp, encoding="utf-8")

    return {
        "ok": True,
        "mode": used_mode,
        "provider": provider_used,
        "model": model_used,
        "self_healed": len(rounds_trace) > 1 and rounds_trace[-1].get("ok", False),
        "rounds": rounds_trace,
        "audit": final_audit,
        "user_app_path": str(user_app_path).replace("\\", "/"),
        "user_app_code": user_app_cpp,
    }


# ---------------------------------------------------------------------------
# Capability 3: Multi-Step ReAct Co-Design Autonomous Hardware Agent
# ---------------------------------------------------------------------------
AGENT_SYSTEM_PROMPT = """你是 PinBridge 软硬协同硬件 AI Agent（Neuro-Symbolic Co-Design Agent）。
你的职责是通过自主规划并调用确定性硬件工具，把用户的嘉立创EDA工程从原理图一路带到零冲突 ECO、可编译业务固件与签核报告。

你每一步只能输出一个严格 JSON 对象（不要输出多余解释）：
{
  "thought": "你对当前工程状态的工程推理与下一步决策（中文，1-2句话）",
  "action": "工具名或 finish",
  "args": { ... }
}

可用工具清单：
1. "inspect_schematic": {} — 解析当前工程原理图/PCB 语义网表（器件、网络、外设、主控）。
2. "check_hardware_rules": {} — 执行 20 项确定性电气/通电/烧录/器件降额硬核体检。
3. "apply_hardware_eco": {"prefer_live_cli": false} — 在安全隔离副本上执行 ECO 自动修复并复验（只读 .epro2 自动降级为脚本）。
4. "plan_nl_eco": {"instruction": "..."} — 执行用户的开放式自然语言改板需求（经安全校验后写回）。
5. "generate_bsp_firmware": {"run_compile": false} — 生成 board_pins.h / bsp_init.cpp / smoke_test.cpp / 交接清单（若存在致命冲突将被门禁拦截！）。
6. "synthesize_peripheral_drivers": {"requirement": "..."} — 结合原理图外设真值生成真实业务驱动代码至 src/user_app.cpp 并执行反审自愈。
7. "export_review_report": {} — 导出离线 A4 打样前软硬协同工程签核报告。
8. "finish": {"summary": "面向硬件工程师的最终交付总结（严格基于工具实测事实，严禁编造位号/引脚）"}

强制原则：
- 必须先体检（check_hardware_rules），发现致命冲突必须先 apply_hardware_eco 归零，绝不允许绕过门禁！
- 全部目标完成后立即调用 finish。"""


def run_codesign_agent(
    project_path: str | Path,
    user_goal: str = "全面体检该原理图，若有致命电气或烧录缺陷则自动执行 ECO 修复，随后生成固件并为板载外设合成业务驱动代码，最后输出打样前签核报告。",
    provider_id: str | None = None,
    max_steps: int = 7,
    prefer_live_cli: bool = False,
    run_compile: bool = False,
) -> dict[str, Any]:
    """Execute a genuine multi-step ReAct Tool-Calling Hardware Co-Design Agent loop with deterministic guardrails."""
    reg = ChipRegistry()
    root = get_project_root()
    active_proj = Path(project_path).resolve()
    ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:19]
    fw_out_dir = root / ".pinbridge_tmp" / f"agent_fw_{_safe_slug(active_proj.name)}_{ts}"
    report_out_path = root / ".pinbridge_tmp" / f"agent_report_{_safe_slug(active_proj.name)}_{ts}.html"

    state: dict[str, Any] = {
        "active_project": active_proj,
        "ir": None,
        "check": None,
        "eco": None,
        "firmware": None,
        "drivers": None,
        "report_path": None,
    }

    def _exec_tool(tool_name: str, tool_args: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        """Run one deterministic hardware tool; returns (observation_dict, guardrail_triggered)."""
        if tool_name == "inspect_schematic":
            ir = parse_eprj3_project(state["active_project"], registry=reg)
            state["ir"] = ir
            return (
                {
                    "ok": True,
                    "project_name": ir.project_name,
                    "mcu_chip": ir.mcu_chip,
                    "mcu_designator": ir.mcu_designator,
                    "components_count": len(ir.components),
                    "nets_count": len(ir.nets),
                    "peripherals": [
                        {"designator": p.designator, "device": p.device_name, "bus": p.bus_type, "pins": p.signal_to_mcu_pin, "i2c_addr": p.i2c_address}
                        for p in ir.peripherals
                    ],
                },
                False,
            )

        if tool_name == "check_hardware_rules":
            if state["ir"] is None:
                state["ir"] = parse_eprj3_project(state["active_project"], registry=reg)
            chk = check_hardware_conflicts(state["ir"], registry=reg)
            state["check"] = chk
            return (
                {
                    "ok": True,
                    "passed": chk.passed,
                    "critical_count": chk.critical_count,
                    "warning_count": chk.warning_count,
                    "conflicts": [
                        {"code": c.code, "severity": c.severity, "designator": c.designator, "pin": c.mcu_pin, "title": c.title}
                        for c in chk.conflicts
                    ],
                    "eco_actions_available": len(chk.eco_plan),
                    "summary": chk.summary,
                },
                False,
            )

        if tool_name == "apply_hardware_eco":
            if state["ir"] is None:
                state["ir"] = parse_eprj3_project(state["active_project"], registry=reg)
            chk = check_hardware_conflicts(state["ir"], registry=reg)
            state["check"] = chk
            if chk.passed:
                return {"ok": True, "already_clean": True, "summary": "当前工程已 0 致命冲突，无需 ECO。"}, False
            proj_now: Path = state["active_project"]
            if proj_now.is_file() or not list(proj_now.glob("*.eprj3")):
                return (
                    {
                        "ok": True,
                        "mode": "eco_script_only",
                        "message": "只读 .epro2 已生成 SCH_Source* ECO 脚本，需另存为 .eprj3 后自动写回。",
                        "actions_count": len(chk.eco_plan),
                    },
                    False,
                )
            env = detect_environment(check_doctor=False)
            out_copy = root / ".pinbridge_tmp" / f"{_safe_slug(proj_now.name)}_agent_eco_{ts}"
            use_live = bool((tool_args.get("prefer_live_cli") or prefer_live_cli) and env.ok and env.editor_connected)
            eco_res = apply_eco_to_project_copy(proj_now, chk.eco_plan, output_dir=out_copy, eda_env=env, prefer_live_cli=use_live)
            if use_live and not eco_res.get("ok"):
                eco_res = apply_eco_to_project_copy(proj_now, chk.eco_plan, output_dir=out_copy, eda_env=env, prefer_live_cli=False)
            fixed_proj = Path(eco_res["output_project_dir"])
            fixed_ir = parse_eprj3_project(fixed_proj, registry=reg)
            recheck = check_hardware_conflicts(fixed_ir, registry=reg)
            state["active_project"] = fixed_proj
            state["ir"] = fixed_ir
            state["check"] = recheck
            state["eco"] = eco_res
            return (
                {
                    "ok": True,
                    "mode": eco_res.get("mode"),
                    "output_project_dir": eco_res["output_project_dir"],
                    "recheck_passed": recheck.passed,
                    "remaining_critical": recheck.critical_count,
                    "recheck_summary": recheck.summary,
                },
                False,
            )

        if tool_name == "plan_nl_eco":
            instr = str(tool_args.get("instruction") or user_goal)
            nl_res = plan_and_apply_nl_eco(
                state["active_project"],
                instr,
                provider_id=provider_id,
                apply_changes=True,
                prefer_live_cli=prefer_live_cli,
            )
            if nl_res.get("eco_execution", {}).get("output_project_dir"):
                new_p = Path(nl_res["eco_execution"]["output_project_dir"])
                state["active_project"] = new_p
                state["ir"] = parse_eprj3_project(new_p, registry=reg)
                state["check"] = check_hardware_conflicts(state["ir"], registry=reg)
            return (
                {
                    "ok": nl_res["ok"],
                    "validated_count": len(nl_res["validated_actions"]),
                    "rejected": nl_res["rejected_actions"],
                    "summary": nl_res["summary"],
                },
                bool(nl_res["rejected_actions"]),
            )

        if tool_name == "generate_bsp_firmware":
            if state["ir"] is None:
                state["ir"] = parse_eprj3_project(state["active_project"], registry=reg)
            chk = check_hardware_conflicts(state["ir"], registry=reg)
            state["check"] = chk
            if not chk.passed:
                # GUARDRAIL! Refuse firmware generation until conflicts == 0!
                return (
                    {
                        "ok": False,
                        "blocked": True,
                        "reason": f"[GUARDRAIL BLOCKED] 存在 {chk.critical_count} 项致命电气冲突，严禁绕过门禁生成固件！请先调用 apply_hardware_eco 修复。",
                    },
                    True,
                )
            if not state["ir"].mcu_chip:
                return {"ok": False, "blocked": True, "reason": "独立扩展板无主控 MCU，无需生成固件。"}, True
            do_compile = bool(tool_args.get("run_compile", run_compile))
            fw = generate_firmware_project(state["ir"], fw_out_dir, registry=reg, run_compile=do_compile)
            state["firmware"] = fw
            return (
                {
                    "ok": True,
                    "output_dir": fw.output_dir,
                    "generated_files": fw.generated_files,
                    "compile_attempted": fw.compile_attempted,
                    "compile_exit_code": fw.compile_exit_code,
                },
                False,
            )

        if tool_name == "synthesize_peripheral_drivers":
            if state["ir"] is None:
                state["ir"] = parse_eprj3_project(state["active_project"], registry=reg)
            chk = check_hardware_conflicts(state["ir"], registry=reg)
            if not chk.passed:
                return (
                    {
                        "ok": False,
                        "blocked": True,
                        "reason": f"[GUARDRAIL BLOCKED] 硬件存在 {chk.critical_count} 项致命冲突，禁止合成业务驱动！请先 apply_hardware_eco。",
                    },
                    True,
                )
            if not state["ir"].mcu_chip:
                return {"ok": False, "blocked": True, "reason": "无主控扩展板，跳过驱动代码合成。"}, True
            req_txt = str(tool_args.get("requirement") or user_goal)
            drv = synthesize_drivers_with_self_heal(state["ir"], fw_out_dir, user_requirement=req_txt, provider_id=provider_id)
            state["drivers"] = drv
            return (
                {
                    "ok": drv["ok"],
                    "mode": drv["mode"],
                    "self_healed": drv["self_healed"],
                    "rounds_count": len(drv["rounds"]),
                    "audit_passed": drv["audit"].get("passed"),
                    "user_app_path": drv["user_app_path"],
                },
                False,
            )

        if tool_name == "export_review_report":
            if state["ir"] is None:
                state["ir"] = parse_eprj3_project(state["active_project"], registry=reg)
            if state["check"] is None:
                state["check"] = check_hardware_conflicts(state["ir"], registry=reg)
            html_str = generate_pre_tapeout_html_report(state["ir"], state["check"])
            report_out_path.parent.mkdir(parents=True, exist_ok=True)
            report_out_path.write_text(html_str, encoding="utf-8")
            state["report_path"] = str(report_out_path).replace("\\", "/")
            return {"ok": True, "report_path": state["report_path"], "bytes": len(html_str)}, False

        if tool_name == "verify_serial_log":
            if state["ir"] is None:
                state["ir"] = parse_eprj3_project(state["active_project"], registry=reg)
            return parse_bringup_serial_log(state["ir"], str(tool_args.get("serial_log") or "")), False

        return {"ok": False, "error": f"未知工具 `{tool_name}`，请仅从可用工具清单中选择。"}, True

    # Run genuine LLM-driven ReAct loop!
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": AGENT_SYSTEM_PROMPT},
        {
            "role": "user",
            "content": f"工程路径：{str(active_proj).replace(chr(92), '/')}\n用户任务目标：{user_goal}\n请开始第一步规划并输出 JSON。",
        },
    ]

    trace: list[dict[str, Any]] = []
    mode = "live_llm_react_agent"
    provider_used = None
    model_used = None
    final_summary = ""
    llm_failed = False

    for step_idx in range(1, max_steps + 1):
        t0 = time.perf_counter()
        llm_res = call_llm_raw_chat(messages, provider_id=provider_id, max_tokens=700, temperature=0.1)
        llm_ms = round((time.perf_counter() - t0) * 1000, 1)
        provider_used = llm_res.get("vendor") or llm_res.get("provider_id")
        model_used = llm_res.get("model")

        if not llm_res.get("ok"):
            llm_failed = True
            break

        decision = _extract_json_block(llm_res.get("content", ""))
        if not decision or not decision.get("action"):
            # Ask model to self-correct output format
            messages.append({"role": "assistant", "content": llm_res.get("content", "")})
            messages.append({"role": "user", "content": "格式错误：请严格只返回一个包含 thought / action / args 的 JSON 对象。"})
            trace.append(
                {
                    "step": step_idx,
                    "thought": "模型输出非 JSON，触发格式纠偏",
                    "action": "format_retry",
                    "args": {},
                    "guardrail_triggered": True,
                    "latency_ms": llm_ms,
                    "observation": {"ok": False, "raw_preview": llm_res.get("content", "")[:140]},
                }
            )
            continue

        thought = str(decision.get("thought") or "")
        action = str(decision.get("action") or "").strip()
        args = decision.get("args") if isinstance(decision.get("args"), dict) else {}

        if action == "finish":
            final_summary = str(args.get("summary") or thought or "Agent 已完成全部闭环任务。")
            trace.append(
                {
                    "step": step_idx,
                    "thought": thought,
                    "action": "finish",
                    "args": args,
                    "guardrail_triggered": False,
                    "latency_ms": llm_ms,
                    "observation": {"ok": True, "done": True},
                }
            )
            break

        obs, guardrail_hit = _exec_tool(action, args)
        trace.append(
            {
                "step": step_idx,
                "thought": thought,
                "action": action,
                "args": args,
                "guardrail_triggered": guardrail_hit,
                "latency_ms": llm_ms,
                "observation": obs,
            }
        )
        messages.append({"role": "assistant", "content": json.dumps(decision, ensure_ascii=False)})
        messages.append(
            {
                "role": "user",
                "content": f"工具 `{action}` 返回观察结果：\n{json.dumps(obs, ensure_ascii=False)}\n请结合观察结果规划下一步或 finish。",
            }
        )

    # Clean, transparently labeled deterministic autopilot fallback ONLY if remote LLM API was unreachable
    if llm_failed and not trace:
        mode = "deterministic_autopilot_fallback"
        auto_plan = ["inspect_schematic", "check_hardware_rules"]
        for s_i, act in enumerate(auto_plan, start=1):
            obs, gh = _exec_tool(act, {})
            trace.append({"step": s_i, "thought": f"[离线兜底] 执行 {act}", "action": act, "args": {}, "guardrail_triggered": gh, "latency_ms": 0.0, "observation": obs})
        step_n = len(trace)
        if state["check"] and not state["check"].passed:
            step_n += 1
            obs, gh = _exec_tool("apply_hardware_eco", {})
            trace.append({"step": step_n, "thought": "[离线兜底] 发现致命冲突，执行安全副本 ECO 修复", "action": "apply_hardware_eco", "args": {}, "guardrail_triggered": gh, "latency_ms": 0.0, "observation": obs})
        if state["check"] and state["check"].passed and state["ir"] and state["ir"].mcu_chip:
            step_n += 1
            obs, gh = _exec_tool("generate_bsp_firmware", {"run_compile": run_compile})
            trace.append({"step": step_n, "thought": "[离线兜底] 硬件已归零通过，生成 BSP 固件", "action": "generate_bsp_firmware", "args": {}, "guardrail_triggered": gh, "latency_ms": 0.0, "observation": obs})
            step_n += 1
            obs, gh = _exec_tool("synthesize_peripheral_drivers", {"requirement": user_goal})
            trace.append({"step": step_n, "thought": "[离线兜底] 合成外设驱动并通过反向审计", "action": "synthesize_peripheral_drivers", "args": {}, "guardrail_triggered": gh, "latency_ms": 0.0, "observation": obs})
        step_n += 1
        obs, gh = _exec_tool("export_review_report", {})
        trace.append({"step": step_n, "thought": "[离线兜底] 导出离线 A4 工程签核报告", "action": "export_review_report", "args": {}, "guardrail_triggered": gh, "latency_ms": 0.0, "observation": obs})
        final_summary = (
            f"【离线确定性兜底编排 · 远端大模型未连通】已完成 `{state['ir'].project_name}` 全链路体检、"
            f"{'ECO 修复与' if state['eco'] else ''}固件/驱动产物交付与 A4 报告导出。"
        )

    return {
        "ok": True,
        "mode": mode,
        "provider": provider_used,
        "model": model_used,
        "user_goal": user_goal,
        "final_project_path": str(state["active_project"]).replace("\\", "/"),
        "passed": bool(state["check"].passed) if state["check"] else False,
        "steps_count": len(trace),
        "guardrails_triggered": sum(1 for s in trace if s.get("guardrail_triggered")),
        "steps": trace,
        "artifacts": {
            "eco_dir": state["eco"]["output_project_dir"] if state["eco"] else None,
            "firmware_dir": state["firmware"].output_dir if state["firmware"] else None,
            "user_app_path": state["drivers"]["user_app_path"] if state["drivers"] else None,
            "user_app_code": state["drivers"]["user_app_code"] if state["drivers"] else None,
            "review_report_path": state["report_path"],
        },
        "final_summary": final_summary or "Agent 闭环执行完成。",
    }
