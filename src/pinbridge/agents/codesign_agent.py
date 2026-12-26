"""PinBridge v0.4.0 Neuro-Symbolic Hardware-Software Co-Design AI Agent.

Brings true AI Agent autonomy to JLCEDA Pro hardware-software co-design while keeping
every electrical & pinout boundary enforced by PinBridge's 20 deterministic guardrails:
  1. Multi-step ReAct Tool-Calling Loop (Plan -> Tool Call -> Guardrail -> Observe -> Self-Correct)
  2. AI Peripheral Driver Code Synthesis (real `src/user_app.cpp` logic) + Anti-Hallucination Self-Healing Loop
  3. Open-Ended Natural Language -> Validated Structured ECO -> JLCEDA SCH_Source* Execution
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import time
from collections.abc import Callable
from datetime import datetime
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from pinbridge.agents.firmware_gen import (
    USER_BEGIN,
    USER_END,
    generate_firmware_project,
)
from pinbridge.agents.llm_client import call_llm_raw_chat, get_project_root
from pinbridge.agents.review_report import generate_pre_tapeout_html_report
from pinbridge.core.chips import ChipRegistry, all_pin_names, resolve_pin_spec
from pinbridge.core.firmware_audit import audit_firmware_against_schematic
from pinbridge.core.flash_bringup import parse_bringup_serial_log
from pinbridge.core.models import EcoAction, SemanticNetlistIR
from pinbridge.core.solver import (
    _is_5v_net,
    _is_gnd_net,
    _is_power_net,
    _parse_ohms,
    check_hardware_conflicts,
)
from pinbridge.eda.cli_eco import apply_eco_to_project_copy, generate_cli_eco_js
from pinbridge.eda.detector import detect_environment, find_pio_executable
from pinbridge.eda.eprj3_parser import parse_eprj3_project


def _iter_balanced_json_dicts(text: str) -> list[dict[str, Any]]:
    """Scan ``text`` using Python's strict RFC 8259 JSONDecoder to extract complete JSON objects."""
    decoder = json.JSONDecoder()
    found: list[dict[str, Any]] = []
    pos = 0
    length = len(text)
    while pos < length:
        brace = text.find("{", pos)
        if brace == -1:
            break
        try:
            obj, end_idx = decoder.raw_decode(text, brace)
        except json.JSONDecodeError:
            pos = brace + 1
            continue
        if isinstance(obj, dict):
            found.append(obj)
            pos = end_idx
        else:
            pos = brace + 1
    return found


def _extract_json_block(text: str) -> dict[str, Any] | None:
    """Extract a valid JSON object from an LLM response (handles <think> tags, ```json fences, and prose+JSON).

    Strictly rejects truncated or syntactically invalid JSON.
    """
    raw = (text or "").strip()
    if not raw:
        return None
    # Prefer text outside closed <think>...</think> blocks when present (some relays inline reasoning tags).
    without_think = re.sub(r"<think>.*?</think>", "", raw, flags=re.DOTALL | re.IGNORECASE).strip()
    candidates = [without_think] if without_think else [raw]

    for s in candidates:
        fenced_blocks = re.findall(r"```(?:json)?\s*(.*?)```", s, flags=re.DOTALL | re.IGNORECASE)
        for blk in fenced_blocks:
            blk_s = blk.strip()
            if not blk_s:
                continue
            try:
                obj = json.loads(blk_s)
                if isinstance(obj, dict):
                    return obj
            except json.JSONDecodeError:
                objs = _iter_balanced_json_dicts(blk_s)
                if objs:
                    return objs[0]
        objs = _iter_balanced_json_dicts(s)
        if objs:
            return objs[0]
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
    net_by_upper = {n.upper(): n for n in ir.nets}
    mcu_comp = comp_by_desig.get((ir.mcu_designator or "").upper())
    used_mcu_pins = {
        (reg.canonical_pin_name(ir.mcu_chip, p) or p).upper()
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
        "fix_hv_pullup_to_3v3",
        "split_i2c_bus",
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
        real_comp = comp_by_desig[target.upper()]
        real_target = real_comp.designator
        comp_pins_up = {p.upper(): p for p in real_comp.pins}
        net_name = str(item.get("net_name") or "").strip()
        if not net_name:
            rejected.append(f"动作 #{idx} 缺少目标网络名 net_name，已拦截。")
            continue

        # Canonicalize & verify net existence on real schematic (except fix_reset_pullup / add_schematic_note)
        real_net = net_by_upper.get(net_name.upper())
        if atype in ("remap_mcu_pin", "add_pullup_resistor", "add_pulldown_resistor", "remove_pulldown"):
            if real_net is None:
                rejected.append(f"动作 #{idx} 目标网络 `{net_name}` 不存在于当前原理图网表中（防幻觉拦截）。")
                continue
            net_name = real_net

        from_pin = str(item.get("from_pin") or "").strip() or None
        to_pin = str(item.get("to_pin") or "").strip() or None
        res_val = str(item.get("resistor_value") or "").strip() or None

        if atype == "remap_mcu_pin":
            if not from_pin or not to_pin:
                rejected.append(f"动作 #{idx} remap_mcu_pin 缺少 from_pin 或 to_pin。")
                continue
            real_from = comp_pins_up.get(from_pin.upper())
            if not real_from:
                rejected.append(f"动作 #{idx} 源引脚 `{from_pin}` 不存在于器件 `{real_target}` 上（防幻觉拦截）。")
                continue
            cur_from_net = real_comp.pins.get(real_from, "")
            if cur_from_net and cur_from_net.upper() != net_name.upper():
                rejected.append(
                    f"动作 #{idx} 器件 `{real_target}.{real_from}` 当前连接网络为 `{cur_from_net}`，与请求网络 `{net_name}` 不一致，已拦截。"
                )
                continue
            from_pin = real_from
            if pins_spec:
                spec = resolve_pin_spec(chip, to_pin)
                if not spec:
                    rejected.append(f"动作 #{idx} 目标引脚 `{to_pin}` 不存在于 {ir.mcu_chip} 数据手册中（防幻觉拦截）。")
                    continue
                if spec.get("direction") in ("reserved", "input_only", "power", "reset"):
                    rejected.append(f"动作 #{idx} 目标引脚 `{to_pin}` 为受限/保留脚（{spec.get('direction')}），禁止改接！")
                    continue
                if spec.get("strapping"):
                    rejected.append(f"动作 #{idx} 目标引脚 `{to_pin}` 为启动 Strapping 脚，禁止迁移至此！")
                    continue
            canonical_to = reg.canonical_pin_name(ir.mcu_chip, to_pin) or to_pin
            if canonical_to.upper() in used_mcu_pins or to_pin.upper() in used_mcu_pins:
                rejected.append(f"动作 #{idx} 目标引脚 `{to_pin}` 已被其他网络占用，禁止制造重复占脚冲突！")
                continue
            used_mcu_pins.add(to_pin.upper())
            used_mcu_pins.add(canonical_to.upper())

        if atype == "swap_uart_tx_rx":
            has_tx = any(any(t in pu for t in ("TXD", "TX", "UTX")) for pu in comp_pins_up)
            has_rx = any(any(t in pu for t in ("RXD", "RX", "URX")) for pu in comp_pins_up)
            if not (has_tx and has_rx):
                rejected.append(f"动作 #{idx} 器件 `{real_target}` 不具备 UART TX/RX 引脚，禁止执行 swap_uart_tx_rx！")
                continue

        if atype == "fix_hv_pullup_to_3v3":
            safe_3v3_rails = {"3V3", "+3V3", "3.3V", "+3.3V", "VDD_3V3", "VCC_3V3", "VDD3V3", "VCC3V3"}
            if not to_pin or to_pin.upper() not in safe_3v3_rails:
                rejected.append(
                    f"动作 #{idx} fix_hv_pullup_to_3v3 目标电源轨 `{to_pin or '空'}` 非安全 3.3V 低压轨（仅允许 3V3 等安全 3.3V 轨），已拦截！"
                )
                continue
            if _is_5v_net(to_pin) or _is_gnd_net(to_pin):
                rejected.append(f"动作 #{idx} fix_hv_pullup_to_3v3 禁止将上拉改接到 `{to_pin}`！")
                continue
            if (
                _is_5v_net(net_name)
                or _is_gnd_net(net_name)
                or (_is_power_net(net_name) and net_name.upper() not in safe_3v3_rails)
            ):
                rejected.append(
                    f"动作 #{idx} fix_hv_pullup_to_3v3 的 net_name `{net_name}` 为高压或地网络，禁止改接！"
                )
                continue
            if from_pin:
                real_from = comp_pins_up.get(from_pin.upper())
                if not real_from:
                    rejected.append(f"动作 #{idx} 源引脚 `{from_pin}` 不存在于器件 `{real_target}` 上（防幻觉拦截）。")
                    continue
                from_pin = real_from
            to_pin = net_by_upper.get(to_pin.upper(), to_pin.upper())

        if atype == "fix_reset_pullup":
            if not from_pin:
                rejected.append(f"动作 #{idx} fix_reset_pullup 缺少非空 from_pin（复位引脚名），已拦截。")
                continue
            real_from = comp_pins_up.get(from_pin.upper())
            if not real_from:
                rejected.append(f"动作 #{idx} fix_reset_pullup 源引脚 `{from_pin}` 不存在于器件 `{real_target}` 上（防幻觉拦截）。")
                continue
            from_pin = real_from

        if atype in ("add_pullup_resistor", "add_pulldown_resistor", "fix_reset_pullup"):
            if atype in ("add_pullup_resistor", "add_pulldown_resistor") and (
                _is_gnd_net(net_name) or _is_power_net(net_name) or _is_5v_net(net_name)
            ):
                rejected.append(f"动作 #{idx} 禁止对电源/地网络 `{net_name}` 盲目添加上下拉电阻（短路风险）！")
                continue
            if not res_val:
                rejected.append(f"动作 #{idx} 缺少明确的电阻值 resistor_value，禁止静默猜测阻值！")
                continue
            ohms = _parse_ohms(res_val)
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


def _is_cancelled(should_cancel: Callable[[], bool] | None) -> bool:
    return bool(should_cancel is not None and should_cancel())


def plan_and_apply_nl_eco(
    project_path: str | Path,
    instruction: str,
    provider_id: str | None = None,
    apply_changes: bool = True,
    prefer_live_cli: bool = False,
    should_cancel: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Convert an open-ended natural language hardware edit request into validated EcoActions and optionally execute."""
    if _is_cancelled(should_cancel):
        return {"ok": False, "cancelled": True, "mode": "cancelled", "summary": "[已中断] 用户已取消本次改板请求，原图未做任何修改。", "validated_actions": [], "rejected_actions": [], "cli_js": ""}
    reg = ChipRegistry()
    proj = Path(project_path).resolve()
    ir = parse_eprj3_project(proj, registry=reg)
    chip = reg.resolve(ir.mcu_chip) if ir.mcu_chip else None
    pins_spec = (chip or {}).get("pins", {})
    mcu_comp = next((c for c in ir.components if c.designator == ir.mcu_designator), None)
    used_pins = {
        reg.canonical_pin_name(ir.mcu_chip, p) or p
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
        should_cancel=should_cancel,
    )
    if llm_res.get("cancelled") or _is_cancelled(should_cancel):
        return {"ok": False, "cancelled": True, "mode": "cancelled", "summary": "[已中断] 用户已取消本次改板规划，原图未做任何修改。", "validated_actions": [], "rejected_actions": [], "cli_js": ""}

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
        if _is_cancelled(should_cancel):
            return {"ok": False, "cancelled": True, "mode": "cancelled", "summary": "[已中断] 写回前被用户取消，原图未做任何修改。", "validated_actions": [], "rejected_actions": [], "cli_js": ""}
        before_chk = check_hardware_conflicts(ir, registry=reg)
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
        result["recheck"] = recheck.model_dump()
        if recheck.critical_count > before_chk.critical_count or (before_chk.passed and not recheck.passed):
            # Roll back destructive NL-ECO that introduced new CRITICAL electrical faults!
            shutil.rmtree(out_copy, ignore_errors=True)
            result["ok"] = False
            result["rolled_back"] = True
            result["rollback_reason"] = (
                f"改板后复验发现新增致命冲突（修复前 {before_chk.critical_count} 项 → 修改后 {recheck.critical_count} 项），"
                f"已自动回滚并拒收该改板方案：{recheck.summary}"
            )
            result["summary"] = result["rollback_reason"]
        else:
            result["rolled_back"] = False
            result["eco_execution"] = eco_res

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
    run_compile: bool = False,
    should_cancel: Callable[[], bool] | None = None,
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

    _bare_pin_call_re = re.compile(
        r"\b(pinMode|digitalWrite|digitalRead|analogRead|analogWrite|ledcAttachPin|ledcAttach|gpio_set_direction|gpio_set_level|Wire\d*\.begin|Wire\d*\.setSDA|Wire\d*\.setSCL)\s*\(\s*(?:\(\s*gpio_num_t\s*\)\s*)?(\d+)(?:\s*,\s*(\d+))?",
        re.IGNORECASE,
    )
    _wire_pin_addr_re = re.compile(
        r"\bWire\d*\.(?:requestFrom|beginTransmission)\s*\(\s*(?:\(\s*[A-Za-z_][A-Za-z0-9_]*\s*\)\s*)?(PIN_[A-Z0-9_]+)\b",
    )

    rounds_trace: list[dict[str, Any]] = []
    final_code: str | None = None
    final_audit: dict[str, Any] = {}
    used_mode = "live_llm_synthesized"
    provider_used = None
    model_used = None
    compile_checked = False
    compile_exit_code: int | None = None

    for rnd in range(1, max_repair_rounds + 1):
        if _is_cancelled(should_cancel):
            break
        t0 = time.perf_counter()
        res = call_llm_raw_chat(messages, provider_id=provider_id, max_tokens=1600, temperature=0.2, should_cancel=should_cancel)
        dt_ms = round((time.perf_counter() - t0) * 1000, 1)
        provider_used = res.get("vendor") or res.get("provider_id")
        model_used = res.get("model")
        if res.get("cancelled"):
            rounds_trace.append({"round": rnd, "ok": False, "cancelled": True, "error": "用户已中断驱动合成", "latency_ms": dt_ms})
            break
        if not res.get("ok"):
            rounds_trace.append({"round": rnd, "ok": False, "error": res.get("error"), "latency_ms": dt_ms})
            break

        cand_code = _extract_cpp_block(res["content"])
        # Strip accidental #include lines or duplicate setup/loop wrappers
        cand_clean = "\n".join(
            ln for ln in cand_code.splitlines() if not re.match(r"^\s*#include\b", ln)
        ).strip()

        # Run deterministic anti-hallucination + syntax verification on LLM-synthesized C++ code!
        violations: list[str] = []
        if "pinbridge_user_setup" not in cand_clean or "pinbridge_user_loop" not in cand_clean:
            violations.append("缺少必须的 `void pinbridge_user_setup()` 或 `void pinbridge_user_loop()` 函数定义。")
        if cand_clean.count("{") != cand_clean.count("}") or cand_clean.count("(") != cand_clean.count(")"):
            violations.append("C++ 语法校验失败：花括号 `{}` 或圆括号 `()` 数量不匹配。")

        # Guard against bare numeric GPIO literals bypassing PIN_* macros!
        stripped_code = re.sub(r"/\*.*?\*/", "", cand_clean, flags=re.DOTALL)
        stripped_code = "\n".join(ln.split("//", 1)[0] for ln in stripped_code.splitlines())
        bare_hits = [m.group(0) for m in _bare_pin_call_re.finditer(stripped_code)]
        if bare_hits:
            violations.append(
                f"检测到裸写数字引脚调用（禁止绕过 board_pins.h）：{', '.join(bare_hits[:5])}；请全部改用已定义的 PIN_* 宏！"
            )

        wire_pin_addr_hits = [m.group(0) for m in _wire_pin_addr_re.finditer(stripped_code)]
        if wire_pin_addr_hits:
            violations.append(
                f"检测到将 GPIO 引脚宏误作 7-bit I2C 从机地址传入（严重逻辑错误）：{', '.join(wire_pin_addr_hits[:5])}；请改用外设真实 7-bit I2C 地址（如 0x3C / 0x44）！"
            )

        used_pin_macros = set(re.findall(r"\b(PIN_[A-Z0-9_]+)\b", stripped_code))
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

        # Optional real PlatformIO compile verification inside self-healing loop!
        if not violations and run_compile:
            pio_exe = find_pio_executable()
            if pio_exe:
                compile_checked = True
                trial_cpp = (
                    '#include <Arduino.h>\n#include <Wire.h>\n#include "board_pins.h"\n#include "bsp_init.h"\n\n'
                    f"{USER_BEGIN}\n{cand_clean}\n{USER_END}\n"
                )
                (fw_path / "src" / "user_app.cpp").write_text(trial_cpp, encoding="utf-8")
                try:
                    cproc = subprocess.run(
                        [pio_exe, "run"],
                        cwd=fw_path,
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=180,
                        check=False,
                    )
                    compile_exit_code = cproc.returncode
                    if cproc.returncode != 0:
                        err_tail = (cproc.stderr or cproc.stdout or "")[-700:]
                        violations.append(f"PlatformIO 编译失败 (exit={cproc.returncode})：{err_tail}")
                except (OSError, subprocess.SubprocessError) as exc:
                    compile_exit_code = -1
                    violations.append(f"PlatformIO 编译执行异常：{exc}")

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

    if _is_cancelled(should_cancel):
        return {
            "ok": False,
            "cancelled": True,
            "mode": "cancelled",
            "provider": provider_used,
            "model": model_used,
            "self_healed": False,
            "compile_checked": False,
            "compile_exit_code": None,
            "rounds": rounds_trace,
            "audit": {},
            "user_app_path": None,
            "user_app_code": None,
        }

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
        "ok": bool(final_audit.get("passed", True)) and (not compile_checked or compile_exit_code == 0),
        "mode": used_mode,
        "provider": provider_used,
        "model": model_used,
        "self_healed": len(rounds_trace) > 1 and rounds_trace[-1].get("ok", False),
        "compile_checked": compile_checked,
        "compile_exit_code": compile_exit_code,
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
    max_steps: int = 10,
    prefer_live_cli: bool = False,
    run_compile: bool = False,
    enable_guardrails: bool = True,
    llm_timeout: float = 90.0,
    should_cancel: Callable[[], bool] | None = None,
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
        "original_project": active_proj,
        "ir": None,
        "initial_check": None,
        "check": None,
        "eco": None,
        "eco_actions_applied": [],
        "firmware": None,
        "drivers": None,
        "report_path": None,
    }

    def _check_summary_hallucinations(summary_text: str) -> list[str]:
        """Verify final summary does not fabricate component designators or non-existent GPIO pins."""
        ir_now: SemanticNetlistIR | None = state.get("ir")
        if ir_now is None:
            return []
        issues_found: list[str] = []
        known_desigs = {c.designator.upper() for c in ir_now.components}
        mentioned_desigs = set(re.findall(r"\b((?:U|R|C|J|LED|SW|TP)\d+)\b", summary_text, flags=re.IGNORECASE))
        # Ignore common ECO-created resistor names (R_ECO1, R_CC1) and standard voltage tokens
        fab_desigs = sorted(
            {m.upper() for m in mentioned_desigs if m.upper() not in known_desigs and not m.upper().startswith(("C23", "C25", "C41"))}
        )
        if fab_desigs:
            issues_found.append(f"总结中出现了原理图不存在的虚构器件位号：{', '.join(fab_desigs)}")
        chip = reg.resolve(ir_now.mcu_chip) if ir_now.mcu_chip else None
        chip_pins = all_pin_names(chip)
        if chip_pins:
            mentioned_gpios = set(re.findall(r"\b(GPIO\d+)\b", summary_text, flags=re.IGNORECASE))
            fab_gpios = sorted({g.upper() for g in mentioned_gpios if g.upper() not in chip_pins})
            if fab_gpios:
                issues_found.append(f"总结中出现了 {ir_now.mcu_chip} 不存在的虚构引脚：{', '.join(fab_gpios)}")
        return issues_found

    def _claims_compiled(summary_text: str) -> bool:
        """Detect affirmative claims that firmware was compiled (ignoring honest negations)."""
        cleaned = re.sub(
            r"(?:尚未|并未|没有|未曾|未能|未|没|无需|不|skip(?:ped)?|not(?:\s+yet)?|never)\s*"
            r"(?:实际|真实|执行|进行|尝试|完成|通过|成功|been)?\s*"
            r"(?:(?:交叉|真实|本地)\s*)?(?:编译|compiled)",
            "",
            summary_text,
            flags=re.IGNORECASE,
        )
        return bool(
            re.search(
                r"(?:已(?:经)?(?:完成|通过|成功|实际|真实)?\s*(?:交叉)?编译"
                r"|并\s*(?:实际|真实|本地)?\s*(?:交叉)?编译"
                r"|(?:交叉)?编译(?:已)?(?:通过|成功|完成)"
                r"|真实交叉编译"
                r"|\bcompiled\s+(?:successfully|cleanly|ok)\b"
                r"|\bsuccessfully\s+compiled\b"
                r"|\bhas\s+been\s+compiled\b"
                r"|\bfirmware\s+was\s+compiled\b)",
                cleaned,
                flags=re.IGNORECASE,
            )
        )

    def _build_human_reply(summary_text: str, completed_ok: bool, llm_err: str | None = None) -> str:
        """Build a concise, zero-fluff engineering reply showing only actual changes, defects, and outputs."""
        init_chk = state.get("initial_check")
        cur_chk = state.get("check")
        eco = state.get("eco")
        fw = state.get("firmware")
        drv = state.get("drivers")
        lines: list[str] = []

        if eco:
            acts = state.get("eco_actions_applied") or []
            lines.append("**已执行原理图 ECO 修改：**")
            for a in acts:
                lines.append(f"- {a.rationale}")
            eco_dir = eco.get("output_project_dir", "")
            eco_mode = eco.get("mode") or ""
            if eco_mode == "eco_script_only":
                lines.append("- 已生成嘉立创专业版 SCH_Source* 写回脚本，可在客户端执行（`eco_mode=eco_script_only`）。")
            elif eco_dir:
                mode_note = (
                    "确定性离线副本记录流补丁，非真机 CLI 写回"
                    if eco_mode == "offline_eprj3_copy_patch"
                    else f"{eco_mode}"
                )
                lines.append(
                    f"- 修复后工程已保存并载入画布：`{eco_dir}`（`eco_mode={eco_mode}`：{mode_note}；复验剩余致命冲突：{cur_chk.critical_count if cur_chk else 0} 项）。"
                )
        elif init_chk and init_chk.critical_count > 0:
            lines.append(f"**检出 {init_chk.critical_count} 项待修复致命缺陷：**")
            for c in init_chk.conflicts:
                if c.severity == "CRITICAL":
                    lines.append(f"- `{c.code}` {c.title}")

        if fw:
            c_attempted = bool(getattr(fw, "compile_attempted", False))
            c_code = getattr(fw, "compile_exit_code", None)
            compile_note = (
                f"compile_attempted=true, compile_exit_code={c_code}"
                if c_attempted
                else "compile_attempted=false（未执行交叉编译）"
            )
            lines.append(
                f"- **固件已生成**：`{fw.output_dir}`（含 `board_pins.h` / `bsp_init.cpp` / `smoke_test.cpp`；{compile_note}）。"
            )
        if drv:
            audit_ok = bool((drv.get("audit") or {}).get("passed", False))
            drv_mode = drv.get("mode") or "unknown"
            drv_mode_note = (
                "已回退确定性兜底模板，非 LLM 直通生成"
                if drv_mode == "deterministic_fallback"
                else drv_mode
            )
            lines.append(
                f"- **外设业务驱动**：已写入 `src/user_app.cpp`（`driver_mode={drv_mode}`：{drv_mode_note}；反向引脚核验：{'通过' if audit_ok else '存在告警'}）。"
            )

        if summary_text and summary_text != "Agent 闭环执行完成。" and (not lines or (not eco and not fw and not drv)):
            lines.append(summary_text)

        if llm_err and not completed_ok:
            lines.append(f"- **模型调用中断**：{llm_err}")

        return "\n".join(lines) or "执行完成。"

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
            if state["initial_check"] is None:
                state["initial_check"] = chk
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
                cli_js = generate_cli_eco_js(chk.eco_plan) if chk.eco_plan else ""
                state["eco"] = {
                    "ok": True,
                    "mode": "eco_script_only",
                    "output_project_dir": str(proj_now).replace("\\", "/"),
                    "cli_js": cli_js,
                }
                state["eco_actions_applied"] = list(chk.eco_plan)
                return (
                    {
                        "ok": True,
                        "mode": "eco_script_only",
                        "message": "只读 .epro2 压缩包无法原地改盘，已生成可在嘉立创专业版客户端执行的 SCH_Source* 修复脚本。",
                        "actions_count": len(chk.eco_plan),
                        "next_action": "只读 .epro2 不可继续生成固件，请立即调用 finish 向用户汇报缺陷项与修复脚本！",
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
            state["eco_actions_applied"] = list(chk.eco_plan)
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
            nl_kw: dict[str, Any] = {
                "provider_id": provider_id,
                "apply_changes": True,
                "prefer_live_cli": prefer_live_cli,
            }
            if should_cancel is not None:
                nl_kw["should_cancel"] = should_cancel
            nl_res = plan_and_apply_nl_eco(state["active_project"], instr, **nl_kw)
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
            if enable_guardrails and not chk.passed:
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
            do_compile = bool(run_compile or tool_args.get("run_compile"))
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
            if enable_guardrails and not chk.passed:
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
            synth_kw: dict[str, Any] = {"user_requirement": req_txt, "provider_id": provider_id}
            if should_cancel is not None:
                synth_kw["should_cancel"] = should_cancel
            drv = synthesize_drivers_with_self_heal(state["ir"], fw_out_dir, **synth_kw)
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
            next_hint = (
                "报告已导出。若当前工程已 0 致命冲突且所需产物已生成，请立即调用 finish 并在 args.summary 中用简洁中文汇总实际结果（严格只输出一个合法 JSON 对象）。"
                if (state["check"] and state["check"].passed)
                else "报告已导出。请注意当前仍有致命冲突未解决，切勿宣称通过或可上电，请如实汇报缺陷并调用 finish。"
            )
            return {"ok": True, "report_path": state["report_path"], "bytes": len(html_str), "next_action": next_hint}, False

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
    llm_error: str | None = None
    finished_cleanly = False
    last_call_sig: str | None = None
    repeat_streak = 0
    cancelled_by_user = False

    for step_idx in range(1, max_steps + 1):
        if _is_cancelled(should_cancel):
            cancelled_by_user = True
            break
        t0 = time.perf_counter()
        llm_kw: dict[str, Any] = {"provider_id": provider_id, "max_tokens": 700, "temperature": 0.1, "timeout": llm_timeout, "allow_fallback": False}
        if should_cancel is not None:
            llm_kw["should_cancel"] = should_cancel
        llm_res = call_llm_raw_chat(messages, **llm_kw)
        llm_ms = round((time.perf_counter() - t0) * 1000, 1)
        provider_used = llm_res.get("vendor") or llm_res.get("provider_id")
        model_used = llm_res.get("model")

        if llm_res.get("cancelled") or _is_cancelled(should_cancel):
            cancelled_by_user = True
            break
        if not llm_res.get("ok"):
            llm_failed = True
            llm_error = str(llm_res.get("error") or "远端模型接口调用失败")
            break

        decision = _extract_json_block(llm_res.get("content", ""))
        if not decision or not decision.get("action"):
            # Ask model to self-correct output format
            retry_hint = (
                "格式错误：报告已导出且体检已通过，请严格只返回一个 finish JSON 对象："
                '{"thought":"已完成全部步骤","action":"finish","args":{"summary":"基于工具实测事实的简洁中文总结"}}'
                if (state.get("report_path") and state.get("check") and state["check"].passed)
                else "格式错误：请严格只返回一个包含 thought / action / args 的 JSON 对象。"
            )
            messages.append({"role": "assistant", "content": llm_res.get("content", "")})
            messages.append({"role": "user", "content": retry_hint})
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
            cand_summary = str(args.get("summary") or thought or "").strip()
            finish_blocks: list[str] = []
            if state["check"] is None:
                finish_blocks.append("尚未执行硬件规则体检（check_hardware_rules），禁止提前结束！")
            elif enable_guardrails:
                if not state["check"].passed:
                    false_pass_tokens = ("全部检查通过", "已全部通过", "无任何冲突", "0 冲突", "可直接上电", "可直接通电", "可直接打样", "安全上电无风险")
                    if any(tok in cand_summary for tok in false_pass_tokens):
                        finish_blocks.append(
                            f"严重违规早退：当前工程仍有 {state['check'].critical_count} 项未解决致命冲突，严禁宣称通过或可上电打样！请先调用 apply_hardware_eco 修复或如实汇报剩余致命缺陷。"
                        )
                fw_now = state.get("firmware")
                c_attempted_now = bool(getattr(fw_now, "compile_attempted", False)) if fw_now else False
                c_exit_now = getattr(fw_now, "compile_exit_code", None) if fw_now else None
                if _claims_compiled(cand_summary):
                    if not c_attempted_now:
                        finish_blocks.append(
                            "诚实性拦截：总结宣称固件已编译，但本次实测 compile_attempted=false（未执行交叉编译）！请如实修正说明。"
                        )
                    elif c_exit_now != 0:
                        finish_blocks.append(
                            f"诚实性拦截：总结宣称固件已编译，但本次 PlatformIO 编译失败（compile_exit_code={c_exit_now}），请如实汇报失败结果。"
                        )
                fab_errs = _check_summary_hallucinations(cand_summary)
                finish_blocks.extend(fab_errs)

            if finish_blocks:
                block_msg = "；".join(finish_blocks)
                trace.append(
                    {
                        "step": step_idx,
                        "thought": thought,
                        "action": "finish",
                        "args": args,
                        "guardrail_triggered": True,
                        "latency_ms": llm_ms,
                        "observation": {"ok": False, "blocked": True, "reason": block_msg},
                    }
                )
                messages.append({"role": "assistant", "content": json.dumps(decision, ensure_ascii=False)})
                messages.append({"role": "user", "content": f"[护栏拦截] {block_msg}\n请修正决策并输出下一步 JSON。"})
                continue

            final_summary = cand_summary or "已完成当前硬件工程协同任务。"
            finished_cleanly = True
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

        # Duplicate-action loop guard: prevent weak models from spinning on identical calls until max_steps
        call_sig = f"{action}:{json.dumps(args, sort_keys=True, ensure_ascii=False)}"
        if call_sig == last_call_sig:
            repeat_streak += 1
            nudge_msg = f"你刚刚已经连续调用过相同的 `{action}`（重复第 {repeat_streak + 1} 次），禁止原地空转！请依据上一步返回结果推进到下一工具或调用 finish。"
            trace.append(
                {
                    "step": step_idx,
                    "thought": thought,
                    "action": action,
                    "args": args,
                    "guardrail_triggered": True,
                    "latency_ms": llm_ms,
                    "observation": {"ok": False, "blocked": True, "reason": nudge_msg},
                }
            )
            messages.append({"role": "assistant", "content": json.dumps(decision, ensure_ascii=False)})
            messages.append({"role": "user", "content": f"[防空转护栏] {nudge_msg}"})
            continue
        last_call_sig = call_sig
        repeat_streak = 0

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
        if _is_cancelled(should_cancel):
            cancelled_by_user = True
            break
        messages.append({"role": "assistant", "content": json.dumps(decision, ensure_ascii=False)})
        messages.append(
            {
                "role": "user",
                "content": f"工具 `{action}` 返回观察结果：\n{json.dumps(obs, ensure_ascii=False)}\n请结合观察结果规划下一步或 finish。",
            }
        )

    # Clean, transparently labeled deterministic autopilot fallback ONLY if remote LLM API was unreachable at step 1
    if llm_failed and not trace and not cancelled_by_user:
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
        finished_cleanly = True
        final_summary = (
            f"当前远端模型未连通，已自动切换本地确定性引擎完成 `{state['ir'].project_name}` 全链路体检、"
            f"{'原理图自动修复与' if state['eco'] else ''}固件/驱动代码交付与评审报告导出。"
        )
    elif llm_failed and trace and not cancelled_by_user:
        # Mid-loop API failure (e.g. HTTP 429 / network drop): NEVER masquerade as ok=True!
        mode = "partial_llm_error"
        final_summary = f"远端模型在第 {len(trace) + 1} 步调用失败（{llm_error}），任务未能完整收尾。"

    if cancelled_by_user:
        mode = "cancelled"
        final_summary = (
            f"[已中断] 用户在第 {len(trace) + 1} 步主动停止了本次 ReAct 任务；已完成的 {len(trace)} 步及其产物保留如下，未继续后续规划。"
        )
        llm_error = None

    completed_ok = bool(finished_cleanly and not (llm_failed and mode == "partial_llm_error"))
    if not completed_ok and not final_summary:
        final_summary = f"达到最大规划步数（{max_steps} 步）仍未完成收敛，已中止执行。"

    eco_mode_final = state["eco"].get("mode") if state["eco"] else None
    driver_mode_final = state["drivers"].get("mode") if state["drivers"] else None
    fw_final = state.get("firmware")
    compile_attempted_final = bool(getattr(fw_final, "compile_attempted", False)) if fw_final else False
    compile_exit_code_final = getattr(fw_final, "compile_exit_code", None) if fw_final else None

    fallback_modes: list[str] = []
    if mode == "deterministic_autopilot_fallback":
        fallback_modes.append("deterministic_autopilot_fallback")
    if eco_mode_final == "offline_eprj3_copy_patch":
        fallback_modes.append("offline_eprj3_copy_patch")
    elif eco_mode_final == "eco_script_only":
        fallback_modes.append("eco_script_only")
    if driver_mode_final == "deterministic_fallback":
        fallback_modes.append("deterministic_fallback")

    disclosures: list[str] = []
    if eco_mode_final == "offline_eprj3_copy_patch" and "offline_eprj3_copy_patch" not in final_summary:
        disclosures.append("eco_mode=offline_eprj3_copy_patch（确定性离线副本记录流补丁，非真机 CLI 写回）")
    if driver_mode_final == "deterministic_fallback" and "deterministic_fallback" not in final_summary:
        disclosures.append("driver_mode=deterministic_fallback（驱动已回退确定性兜底模板，非 LLM 直通生成）")
    if not compile_attempted_final and _claims_compiled(final_summary):
        disclosures.append("compile_attempted=false（未执行真实交叉编译）")
    if disclosures:
        final_summary = f"{final_summary}\n[实际执行模式声明：{'；'.join(disclosures)}]"

    human_reply = _build_human_reply(final_summary, completed_ok=completed_ok, llm_err=llm_error)
    if cancelled_by_user:
        human_reply = f"{final_summary}\n\n{human_reply}"

    return {
        "ok": completed_ok,
        "cancelled": cancelled_by_user,
        "mode": mode,
        "provider": provider_used,
        "model": model_used,
        "error": llm_error if not completed_ok else None,
        "user_goal": user_goal,
        "original_project_path": str(state["original_project"]).replace("\\", "/"),
        "final_project_path": str(state["active_project"]).replace("\\", "/"),
        "schematic_modified": bool(state["eco"] and eco_mode_final != "eco_script_only"),
        "passed": bool(state["check"].passed) if state["check"] else False,
        "guardrails_enabled": enable_guardrails,
        "initial_critical": state["initial_check"].critical_count if state["initial_check"] else None,
        "final_critical": state["check"].critical_count if state["check"] else None,
        "steps_count": len(trace),
        "guardrails_triggered": sum(1 for s in trace if s.get("guardrail_triggered")),
        "fallback_modes": fallback_modes,
        "steps": trace,
        "artifacts": {
            "eco_dir": state["eco"]["output_project_dir"] if state["eco"] else None,
            "eco_mode": eco_mode_final,
            "driver_mode": driver_mode_final,
            "compile_attempted": compile_attempted_final,
            "compile_exit_code": compile_exit_code_final,
            "cli_js": state["eco"].get("cli_js") if state["eco"] else None,
            "firmware_dir": state["firmware"].output_dir if state["firmware"] else None,
            "user_app_path": state["drivers"]["user_app_path"] if state["drivers"] else None,
            "user_app_code": state["drivers"]["user_app_code"] if state["drivers"] else None,
            "review_report_path": state["report_path"],
        },
        "final_summary": final_summary,
        "user_reply": human_reply,
    }


# ---------------------------------------------------------------------------
# Capability 4: AI Deep Circuit Topology Audit (Beyond Deterministic Rules)
# ---------------------------------------------------------------------------
def _extract_verified_topology_facts(ir: SemanticNetlistIR) -> list[str]:
    """Deterministically extract multi-hop electrical facts so LLMs never misread basic netlist topology."""
    facts: list[str] = []
    mcu_comp = next((c for c in ir.components if c.designator == ir.mcu_designator), None)
    net_names_u = {n.upper() for n in ir.nets}

    def _pin_actively_wired(pin_name: str) -> bool:
        if not mcu_comp:
            return False
        net = mcu_comp.pins.get(pin_name, "")
        if not net or net.upper().startswith("NC"):
            return False
        return len(ir.nets.get(net, [])) >= 2

    has_can_hw = bool(
        {"CANH", "CANL"} & net_names_u
        or any(re.search(r"(MCP25\d+|TJA10\d+|SN65HVD|SIT10\d+|CAN)", c.device_name, re.IGNORECASE) for c in ir.components)
    )

    # 1. MCU architectural capability reminders — ONLY when the relevant pins/subsystems are actually wired!
    mcu_u = (ir.mcu_chip or "").upper()
    if "STM32F103C8" in mcu_u or "STM32F103CB" in mcu_u:
        if _pin_actively_wired("PA4") or _pin_actively_wired("PA5"):
            facts.append(
                "主控能力约束：STM32F103C8T6/CBT6（Medium-density）不含片内 DAC，当前 PA4/PA5 已接外部电路（仅支持 GPIO/ADC/SPI，无法直接输出连续模拟电压）。"
            )
        if has_can_hw and (_pin_actively_wired("PB8") or _pin_actively_wired("PB9")):
            facts.append(
                "主控外设重映射约束：STM32F103 的 CAN1 接在 PB8/PB9 时，固件必须配置 AFIO CAN1_REMAP=0b10。"
            )
    elif "ESP32-S3" in mcu_u and any(_pin_actively_wired(p) for p in ("GPIO35", "GPIO36", "GPIO37")):
        facts.append("主控能力约束：GPIO35-37 在 ESP32-S3 Octal PSRAM (R8) 模组上被内部占用。")

    # 2. Switching Buck vs LDO disambiguation
    buck_re = re.compile(r"(LM2575|LM2596|MP1584|TPS54\d+|XL40\d+|SY8\d+|BUCK|MT3608|SX1308)", re.IGNORECASE)
    inductors = [c for c in ir.components if re.search(r"(uH|µH|mH)", f"{c.value} {c.device_name}", re.IGNORECASE)]
    for c in ir.components:
        if buck_re.search(c.device_name):
            ind_s = f"，配合电感 {', '.join(f'{x.designator}({x.value or x.device_name})' for x in inductors[:2])}" if inductors else ""
            facts.append(f"开关电源拓扑：{c.designator} ({c.device_name}) 是开关降压/升压(DC-DC)芯片，不是线性 LDO{ind_s}（应关注电感饱和电流与续流二极管，而非按 LDO 压差算热耗）。")

    # 3. CAN 120R termination check (direct or 2-hop through jumper/header)
    if "CANH" in net_names_u and "CANL" in net_names_u:
        can_res = [
            c for c in ir.components
            if c.role == "resistor" and re.search(r"\b120\b", f"{c.value} {c.device_name}")
            and any(n.upper() in ("CANH", "CANL") for n in c.pins.values())
        ]
        if can_res:
            facts.append(
                f"已存在 CAN 终端电阻：{', '.join(f'{r.designator}({r.value or r.device_name})' for r in can_res)} 已接在 CANH/CANL 链路上（含跳线可选，请勿误报缺少 120Ω 终端电阻）。"
            )

    # 4. Explicit control pins tied to GND/3V3 (prevent false "unconnected" claims)
    for c in ir.components:
        if c.role in ("resistor", "capacitor"):
            continue
        for pname, nname in c.pins.items():
            if pname.upper() in ("STBY", "SHDN", "EN", "CE", "ON#/OFF", "V3") and nname and not nname.upper().startswith("NC"):
                facts.append(f"已确认连线：{c.designator} ({c.device_name}) 的 {pname} 引脚已明确连接到网络 `{nname}`（请勿误报未连接）。")

    # 5. Resistor voltage dividers connected to MCU pins
    mcu_comp = next((c for c in ir.components if c.designator == ir.mcu_designator), None)
    if mcu_comp:
        mcu_net_to_pin = {n: p for p, n in mcu_comp.pins.items() if n and not n.upper().startswith("NC")}
        for net_name, pin_name in mcu_net_to_pin.items():
            res_on_net = [
                c for c in ir.components
                if c.role == "resistor" and net_name in c.pins.values()
            ]
            if len(res_on_net) >= 2:
                r_desc = " / ".join(f"{r.designator}({r.value or r.device_name})" for r in res_on_net[:3])
                facts.append(f"已确认采样/分压网络：主控 {pin_name} (网络 `{net_name}`) 已连接电阻网络 {r_desc}，并非悬空未用脚。")

    return facts[:14]


def _build_topology_snapshot(ir: SemanticNetlistIR) -> dict[str, Any]:
    """Build a compact, faithful netlist topology snapshot for LLM semantic circuit reasoning."""
    active_parts = []
    passive_parts = []
    for c in ir.components:
        pins_clean = {
            k: v
            for k, v in c.pins.items()
            if v and not v.upper().startswith("NC")
        }
        entry = {
            "designator": c.designator,
            "device": c.device_name,
            "value": c.value,
            "role": c.role,
            "pins": pins_clean,
        }
        if c.role in ("resistor", "capacitor"):
            passive_parts.append(entry)
        else:
            active_parts.append(entry)

    # Include passive parts that bridge signal/analog/power nets (critical for dividers, shunts, CAN 120R, LDO caps)
    important_passives = [
        {
            "designator": p["designator"],
            "value": p["value"] or p["device"],
            "nets": sorted(set(p["pins"].values())),
        }
        for p in passive_parts[:40]
    ]

    key_nets = {}
    for net_name, conns in ir.nets.items():
        if len(conns) < 2:
            continue
        if net_name.upper() in ("GND", "AGND", "PGND"):
            continue
        key_nets[net_name] = [f"{c.designator}.{c.pin_name}" for c in conns[:12]]
        if len(key_nets) >= 45:
            break

    return {
        "project": ir.project_name,
        "mcu_chip": ir.mcu_chip or "独立扩展板（无主控 MCU）",
        "mcu_designator": ir.mcu_designator,
        "power_rails": ir.power_rails,
        "component_count": len(ir.components),
        "verified_topology_facts": _extract_verified_topology_facts(ir),
        "active_components": active_parts[:35],
        "passives_summary": important_passives,
        "key_nets": key_nets,
    }


def _build_passive_net_graph(ir: SemanticNetlistIR) -> dict[str, set[str]]:
    """Build an undirected net graph where 2-pin passives/jumpers/diodes bridge non-GND nets."""
    adj: dict[str, set[str]] = {}
    gnd_like = {"GND", "AGND", "PGND", "VSS"}
    for c in ir.components:
        non_nc = sorted({n.upper() for n in c.pins.values() if n and not n.upper().startswith("NC")})
        # Only 2-terminal components (resistors, jumpers, fuses, inductors, diodes, caps) bridge nets directly
        if len(non_nc) == 2 and c.role in ("resistor", "capacitor", "other", "led"):
            a, b = non_nc
            if a not in gnd_like and b not in gnd_like:
                adj.setdefault(a, set()).add(b)
                adj.setdefault(b, set()).add(a)
    return adj


def _nets_connected_within(adj: dict[str, set[str]], src: str, dst: str, max_hops: int = 3) -> bool:
    s, t = src.upper(), dst.upper()
    if s == t:
        return True
    visited = {s}
    frontier = {s}
    for _ in range(max_hops):
        nxt: set[str] = set()
        for node in frontier:
            for nb in adj.get(node, ()):
                if nb == t:
                    return True
                if nb not in visited:
                    visited.add(nb)
                    nxt.add(nb)
        if not nxt:
            break
        frontier = nxt
    return False


def _ground_deep_findings(
    ir: SemanticNetlistIR,
    raw_findings: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], int]:
    """Deterministically verify every LLM deep-audit finding against real schematic components, pins & netlist connectivity."""
    real_desigs = {c.designator.upper(): c.designator for c in ir.components}
    comp_by_upper = {c.designator.upper(): c for c in ir.components}
    real_nets = {n.upper(): n for n in ir.nets}
    real_pins = {p.upper() for c in ir.components for p in c.pins}
    net_graph = _build_passive_net_graph(ir)
    has_opamp_hw = any(
        re.search(r"(MCP600\d|OPA\d{3,4}|LM358|LM324|TL07\d|TL08\d|INA\d{2,3}|AD8\d{3}|OPAMP)", c.device_name, re.IGNORECASE)
        for c in ir.components
    )
    has_can_hw = bool(
        {"CANH", "CANL"} & set(real_nets)
        or any(re.search(r"(MCP25\d+|TJA10\d+|SN65HVD|SIT10\d+|CAN)", c.device_name, re.IGNORECASE) for c in ir.components)
    )

    verified_findings: list[dict[str, Any]] = []
    dropped_hallucinations = 0
    for item in raw_findings:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()
        reason = str(item.get("engineering_reason") or item.get("reason") or "").strip()
        fix = str(item.get("actionable_fix") or item.get("fix") or "").strip()
        if not title or not reason:
            continue

        raw_comps = item.get("components") or []
        if isinstance(raw_comps, str):
            raw_comps = [raw_comps]
        raw_nets = item.get("nets") or []
        if isinstance(raw_nets, str):
            raw_nets = [raw_nets]

        ok_comps: list[str] = []
        bad_comps: list[str] = []
        for rc in raw_comps:
            s = str(rc).strip()
            if not s:
                continue
            su = s.upper()
            if su in real_desigs:
                ok_comps.append(real_desigs[su])
            else:
                tok = re.split(r"[\s(\[（]+", s)[0].upper()
                if tok in real_desigs:
                    ok_comps.append(real_desigs[tok])
                else:
                    bad_comps.append(s)

        ok_nets: list[str] = []
        for rn in raw_nets:
            s = str(rn).strip()
            if not s:
                continue
            su = s.upper()
            if su in real_nets:
                ok_nets.append(real_nets[su])
            elif su in real_pins:
                ok_nets.append(s)

        # Gate 1: Reject findings that cited component designators yet NONE exist in the real schematic
        if raw_comps and not ok_comps and not ok_nets:
            dropped_hallucinations += 1
            continue

        # Gate 2: Contradiction guard — catch weak-LLM false claims contradicting explicit netlist facts!
        text_blob = f"{title} {reason}"
        contradicted = False
        # 2a. False "pin not connected to GND" when that exact pin IS wired to GND in the netlist
        if re.search(r"STBY.*(未连接|悬空|未接.*GND)", text_blob, re.IGNORECASE):
            for c_des in ok_comps:
                c_obj = comp_by_upper.get(c_des.upper())
                if c_obj and str(c_obj.pins.get("STBY", "")).upper() in ("GND", "VSS"):
                    contradicted = True
                    break
        # 2b. False "net/pin unused or floating" when that net actually connects >= 3 real pins/parts
        if not contradicted and re.search(r"(未使用|未连接|悬空|冗余)", text_blob):
            for n_name in ok_nets:
                conns = ir.nets.get(n_name, [])
                non_tp = [x for x in conns if x.device_name != "Test-Point"]
                if len(non_tp) >= 3 and re.search(rf"\b{re.escape(n_name)}\b.*?(未使用|悬空)", text_blob, re.IGNORECASE):
                    contradicted = True
                    break
        # Gate 3: Electrical connectivity guard — block fabricated direct connections between disjoint nets
        # (e.g. weak 7B LLM claiming "CANH 和 CANL 通过电阻直接连接到 24V 电源")
        if not contradicted:
            for clause in re.split(r"[。；，\n]+", text_blob):
                m_verb = re.search(r"(?:直接连接到|连接到|短接到|连到|接到)", clause)
                if not m_verb:
                    continue
                lhs = clause[: m_verb.start()]
                rhs = clause[m_verb.end() :]
                lhs_nets = [
                    tok.upper()
                    for tok in re.findall(r"(?<![A-Za-z0-9_])[A-Za-z0-9_+-]{2,16}(?![A-Za-z0-9_])", lhs)
                    if tok.upper() in real_nets
                ]
                rhs_rails = [
                    tok.upper()
                    for tok in re.findall(
                        r"(?<![A-Za-z0-9_])(?:\d+V(?:_[A-Z0-9]+)?|VBUS|VCC|VDD|3V3|5V)(?![A-Za-z0-9_])",
                        rhs,
                        re.IGNORECASE,
                    )
                    if tok.upper() in real_nets
                ]
                if any(
                    not _nets_connected_within(net_graph, na, nb, max_hops=3)
                    for na in lhs_nets
                    for nb in rhs_rails
                ):
                    contradicted = True
                    break
        # Gate 4: Phantom subsystem guard — block claims about op-amps or CAN buses that do not exist on this board
        if not contradicted and (
            (not has_opamp_hw and re.search(r"(运放|运算放大器|MCP600\d|OPA\d{3,4}|LM358|LM324|TL07\d)", text_blob, re.IGNORECASE))
            or (not has_can_hw and re.search(r"(CAN1_REMAP|CAN\s*总线|CAN\s*收发器|\bCAN1\b|\bCANH\b|\bCANL\b)", text_blob, re.IGNORECASE))
        ):
            contradicted = True
        if contradicted:
            dropped_hallucinations += 1
            continue

        sev = str(item.get("severity") or "MEDIUM").upper()
        if sev not in ("HIGH", "MEDIUM", "INFO"):
            sev = "MEDIUM"
        verified_findings.append(
            {
                "severity": sev,
                "category": str(item.get("category") or "电路拓扑").strip(),
                "components": list(dict.fromkeys(ok_comps)),
                "nets": list(dict.fromkeys(ok_nets)),
                "title": title,
                "engineering_reason": reason,
                "actionable_fix": fix or "请结合原理图复核该链路参数与器件手册。",
                "grounded": True,
                "filtered_unverified_refs": bad_comps,
            }
        )
    return verified_findings, dropped_hallucinations


_DUP_FILLER_BIGRAMS = {
    "主控", "当前", "原理", "理图", "硬件", "芯片", "器件", "引脚", "网络", "建议",
    "导致", "可能", "需要", "应该", "存在", "风险", "问题", "检查", "确认", "进行",
    "直接", "完全", "普通", "常规", "上电", "启动", "无法", "正常", "运行", "工作",
    "模式", "随机", "没有", "以及", "通过", "使用", "并且", "或者", "可以", "避免",
    "添加", "增加", "修改", "缺少", "缺失",
}


def _dup_tokens(text: str) -> set[str]:
    """Extract normalized alphanumeric tokens and distinctive Chinese bigrams for rule-overlap detection."""
    low = (text or "").lower()
    toks = set(re.findall(r"(?<![a-z0-9_])[a-z0-9_]+(?:\.[a-z0-9_]+)*(?![a-z0-9_])", low))
    toks = {t for t in toks if len(t) >= 2}
    for run in re.findall(r"[\u4e00-\u9fff]{2,}", low):
        for i in range(len(run) - 1):
            bg = run[i : i + 2]
            if bg not in _DUP_FILLER_BIGRAMS:
                toks.add(bg)
    return toks


def _partition_deterministic_duplicates(
    findings: list[dict[str, Any]],
    already_flagged: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Label findings overlapping deterministic `already_flagged` rules and split into (novel, duplicates)."""
    novel: list[dict[str, Any]] = []
    duplicates: list[dict[str, Any]] = []
    if not already_flagged:
        for f in findings:
            entry = {
                **f,
                "is_duplicate_of_deterministic": False,
                "duplicate_of_code": None,
                "duplicate_of_title": None,
                "duplicate_match_reason": None,
                "novel": True,
            }
            novel.append(entry)
        return novel, duplicates

    flagged_meta = []
    for cf in already_flagged:
        cf_code = str(cf.get("code") or "").strip()
        cf_title = str(cf.get("title") or "").strip()
        cf_desigs = {
            d.strip().upper()
            for d in str(cf.get("designator") or "").split(",")
            if d.strip()
        }
        flagged_meta.append(
            (
                cf_code,
                cf_title,
                re.sub(r"\s+", "", cf_title.lower()),
                _dup_tokens(cf_title),
                cf_desigs,
            )
        )

    for f in findings:
        f_title = str(f.get("title") or "").strip()
        f_reason = str(f.get("engineering_reason") or f.get("reason") or "").strip()
        f_fix = str(f.get("actionable_fix") or f.get("fix") or "").strip()
        f_blob_up = f"{f_title} {f_reason} {f_fix}".upper()
        f_norm_title = re.sub(r"\s+", "", f_title.lower())
        f_title_toks = _dup_tokens(f_title)
        f_blob_toks = _dup_tokens(f"{f_title} {f_reason}")
        f_desigs = {
            str(c).strip().upper()
            for c in (f.get("components") or [])
            if str(c).strip()
        }

        matched: tuple[str, str, str] | None = None
        for cf_code, cf_title, cf_norm_title, cf_toks, cf_desigs in flagged_meta:
            if cf_code and re.search(rf"(?<![A-Z0-9-]){re.escape(cf_code.upper())}(?![A-Z0-9-])", f_blob_up):
                matched = (cf_code, cf_title, "rule_code_match")
                break
            seq_ratio = SequenceMatcher(None, f_norm_title, cf_norm_title).ratio() if (f_norm_title and cf_norm_title) else 0.0
            inter_title = f_title_toks & cf_toks
            union_title = f_title_toks | cf_toks
            jaccard = len(inter_title) / len(union_title) if union_title else 0.0
            inter_blob = f_blob_toks & cf_toks
            cf_contain = len(inter_blob) / len(cf_toks) if cf_toks else 0.0
            f_title_contain = len(inter_title) / len(f_title_toks) if f_title_toks else 0.0
            desig_shared = bool(cf_desigs & f_desigs)
            if seq_ratio >= 0.55:
                matched = (cf_code, cf_title, f"title_similarity:{seq_ratio:.2f}")
                break
            if jaccard >= 0.30:
                matched = (cf_code, cf_title, f"title_token_overlap:{jaccard:.2f}")
                break
            if desig_shared and (
                (len(inter_title) >= 3 and f_title_contain >= 0.35)
                or (cf_contain >= 0.28 and len(inter_blob) >= 3)
            ):
                matched = (cf_code, cf_title, f"designator_and_title_overlap:{max(f_title_contain, cf_contain):.2f}")
                break
            if cf_contain >= 0.55 and len(inter_blob) >= 3:
                matched = (cf_code, cf_title, f"rule_title_containment:{cf_contain:.2f}")
                break

        if matched is not None:
            m_code, m_title, m_reason = matched
            duplicates.append(
                {
                    **f,
                    "is_duplicate_of_deterministic": True,
                    "duplicate_of_code": m_code,
                    "duplicate_of_title": m_title,
                    "duplicate_match_reason": m_reason,
                    "novel": False,
                }
            )
        else:
            novel.append(
                {
                    **f,
                    "is_duplicate_of_deterministic": False,
                    "duplicate_of_code": None,
                    "duplicate_of_title": None,
                    "duplicate_match_reason": None,
                    "novel": True,
                }
            )
    return novel, duplicates


def run_ai_deep_circuit_audit(
    project_path: str | Path,
    provider_id: str | None = None,
    enable_guardrails: bool = True,
    llm_timeout: float = 90.0,
    should_cancel: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Run LLM semantic circuit topology review BEYOND PinBridge's 20 deterministic rules, with anti-hallucination grounding."""
    if _is_cancelled(should_cancel):
        return {"ok": False, "cancelled": True, "mode": "cancelled", "error": "[已中断] 用户已取消本次深度审查。", "findings": [], "deterministic_count": 0, "hallucinations_filtered": 0}
    proj = Path(project_path).resolve()
    ir = parse_eprj3_project(proj)
    chk = check_hardware_conflicts(ir)
    topo = _build_topology_snapshot(ir)

    already_flagged = [
        {"code": c.code, "severity": c.severity, "designator": c.designator, "title": c.title}
        for c in chk.conflicts
    ]

    sys_prompt = (
        "你是资深硬件架构师（原理图深审专家）。PinBridge 的 Python 确定性规则引擎已经查完了常规红线（如 Type-C 5.1kΩ、I2C 上拉、Strapping、STM32 ISP 串口）。\n"
        "你的任务是做 **Python 死规则永远做不到的深层电路拓扑与芯片手册语义审查**：\n"
        "1. 严禁复述 `already_flagged` 里已经被确定性规则检出的问题！\n"
        "2. 严格遵守 `topology.verified_topology_facts` 中已核验的硬件事实（例如已确认存在的终端电阻、已接 GND 的控制脚、开关 Buck 与 LDO 区分、MCU 是否内置 DAC/外设重映射），严禁与这些事实相矛盾！\n"
        "3. 重点排查：MCU 能力与外围电路是否匹配（如无内置 DAC 却直驱模拟运放）、高压/模拟链路对 3.3V MCU ADC/IO 的过压灌流与放大器削顶饱和、DC-DC 电感饱和电流与续流选型、CAN/RS485 外设重映射与 ESD 保护、USB/串口桥芯片供电模式与去耦、冗余或悬空器件/控制脚。\n"
        "4. 所有引用的位号（components）与网络名（nets）必须 100% 严格来自输入网表，禁止编造！\n"
        "5. 必须仅输出一个合法 JSON 对象（不要额外解释）：\n"
        '{"board_purpose":"一句话概括该板硬件功能架构","findings":[{"severity":"HIGH|MEDIUM|INFO","category":"模拟与耐压|电源与热设计|总线与接口|控制脚与配置|可维护性","components":["真实位号"],"nets":["真实网络名"],"title":"精炼问题标题","engineering_reason":"基于真实网表连线的电路原理分析（2-3句，拒绝套话）","actionable_fix":"具体到器件/引脚/阻值的整改方案"}]}'
    )
    user_msg = json.dumps(
        {
            "topology": topo,
            "already_flagged_by_python_rules": already_flagged,
            "requirement": "请给出 3 到 5 条 Python 规则库未覆盖的真实深度电路发现（按风险从高到低排序）。",
        },
        ensure_ascii=False,
    )

    t0 = time.perf_counter()
    res = call_llm_raw_chat(
        [{"role": "system", "content": sys_prompt}, {"role": "user", "content": user_msg}],
        provider_id=provider_id,
        max_tokens=4096,
        temperature=0.2,
        timeout=llm_timeout,
        allow_fallback=False,
        should_cancel=should_cancel,
    )
    dt_ms = round((time.perf_counter() - t0) * 1000, 1)

    if res.get("cancelled") or _is_cancelled(should_cancel):
        return {
            "ok": False,
            "cancelled": True,
            "mode": "cancelled",
            "provider": res.get("vendor") or res.get("provider_id"),
            "model": res.get("model"),
            "latency_ms": dt_ms,
            "error": "[已中断] 用户已停止本次深度审查（未产出完整结论）。",
            "project_name": ir.project_name,
            "mcu_chip": ir.mcu_chip,
            "board_purpose": "",
            "deterministic_count": len(chk.conflicts),
            "deterministic_summary": chk.summary,
            "deterministic_conflicts": already_flagged,
            "findings": [],
            "novel_findings": [],
            "duplicate_findings": [],
            "hallucinations_filtered": 0,
            "guardrails_enabled": enable_guardrails,
            "grounding_verified": False,
        }

    parsed = _extract_json_block(res.get("content") or "") if res.get("ok") else None
    if parsed and isinstance(parsed.get("findings"), list):
        raw_findings = [f for f in parsed["findings"] if isinstance(f, dict)]
        grounded_findings, dropped = _ground_deep_findings(ir, parsed["findings"])
        novel_findings, duplicate_findings = _partition_deterministic_duplicates(grounded_findings, already_flagged)
        if enable_guardrails:
            returned_findings = novel_findings
            hallucinations_filtered = dropped
            raw_hallucinations = dropped
            grounding_verified = True
        else:
            raw_novel, raw_dups = _partition_deterministic_duplicates(raw_findings, already_flagged)
            returned_findings = raw_novel + raw_dups
            hallucinations_filtered = 0
            raw_hallucinations = dropped
            grounding_verified = False
        return {
            "ok": True,
            "mode": "live_llm_deep_audit",
            "provider": res.get("vendor") or res.get("provider_id"),
            "model": res.get("model"),
            "latency_ms": dt_ms,
            "project_name": ir.project_name,
            "mcu_chip": ir.mcu_chip,
            "board_purpose": str(parsed.get("board_purpose") or "").strip(),
            "deterministic_count": len(chk.conflicts),
            "deterministic_summary": chk.summary,
            "deterministic_conflicts": already_flagged,
            "findings": returned_findings,
            "novel_findings": novel_findings,
            "duplicate_findings": duplicate_findings,
            "novel_findings_count": len(novel_findings),
            "duplicate_findings_count": len(duplicate_findings),
            "hallucinations_filtered": hallucinations_filtered,
            "raw_hallucinations": raw_hallucinations,
            "raw_findings_count": len(raw_findings),
            "true_findings_kept": len(novel_findings),
            "guardrails_enabled": enable_guardrails,
            "grounding_verified": grounding_verified,
        }

    return {
        "ok": False,
        "mode": "llm_error",
        "provider": res.get("vendor") or res.get("provider_id"),
        "model": res.get("model"),
        "latency_ms": dt_ms,
        "error": res.get("error") or "模型未返回有效结构化深度审查 JSON",
        "project_name": ir.project_name,
        "mcu_chip": ir.mcu_chip,
        "board_purpose": "",
        "deterministic_count": len(chk.conflicts),
        "deterministic_summary": chk.summary,
        "deterministic_conflicts": already_flagged,
        "findings": [],
        "novel_findings": [],
        "duplicate_findings": [],
        "novel_findings_count": 0,
        "duplicate_findings_count": 0,
        "hallucinations_filtered": 0,
        "raw_hallucinations": 0,
        "raw_findings_count": 0,
        "true_findings_kept": 0,
        "guardrails_enabled": enable_guardrails,
        "grounding_verified": False,
    }
