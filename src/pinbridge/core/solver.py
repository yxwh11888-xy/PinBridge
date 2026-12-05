from __future__ import annotations

from collections import defaultdict
from typing import Any

from pinbridge.core.chips import ChipRegistry
from pinbridge.core.models import (
    CheckReport,
    ConflictItem,
    EcoAction,
    SemanticNetlistIR,
)

POWER_NET_TOKENS = ("3V3", "VCC", "VDD")
GND_NET_TOKENS = ("GND", "VSS", "PGND", "AGND")
HIGH_VOLT_TOKENS = ("5V", "VBUS", "12V", "24V")


def _is_power_net(net: str) -> bool:
    u = net.upper()
    return any(t == u or u.startswith(t) for t in POWER_NET_TOKENS)


def _is_gnd_net(net: str) -> bool:
    u = net.upper()
    return any(t == u or u.startswith(t) for t in GND_NET_TOKENS)


def _is_5v_net(net: str) -> bool:
    u = net.upper()
    return any(t == u or u.startswith(t) for t in HIGH_VOLT_TOKENS)


def _find_pull_resistors(ir: SemanticNetlistIR, net_name: str) -> tuple[list[str], list[str]]:
    """Return (pullup_resistors, pulldown_resistors) attached to net_name."""
    pullups: list[str] = []
    pulldowns: list[str] = []
    for comp in ir.components:
        if comp.role != "resistor":
            continue
        pin_nets = list(comp.pins.values())
        if net_name not in pin_nets:
            continue
        others = [n for n in pin_nets if n != net_name]
        if any(_is_power_net(n) for n in others):
            pullups.append(comp.designator)
        if any(_is_gnd_net(n) for n in others):
            pulldowns.append(comp.designator)
    return pullups, pulldowns


def _pick_safe_replacement_pin(
    chip_data: dict[str, Any],
    used_pins: set[str],
    required_func: str,
    symbol_pins: set[str] | None = None,
) -> str | None:
    pins_spec: dict[str, Any] = chip_data.get("pins", {})
    # Prefer pins already present on the schematic symbol first
    ordered_pins = list(pins_spec.items())
    if symbol_pins:
        ordered_pins.sort(key=lambda kv: (0 if kv[0] in symbol_pins else 1))
    for pin_name, spec in ordered_pins:
        if pin_name in used_pins:
            continue
        if spec.get("direction") != "io":
            continue
        if spec.get("strapping"):
            continue
        funcs = [f.upper() for f in spec.get("functions", [])]
        if any(f in ("USB_DN", "USB_DP", "UART0_TX", "UART0_RX", "SWDIO", "SWCLK") for f in funcs):
            continue
        if required_func.upper() in funcs or "GPIO" in funcs:
            return pin_name
    return None


def check_hardware_conflicts(
    ir: SemanticNetlistIR,
    registry: ChipRegistry | None = None,
) -> CheckReport:
    """Deterministic hardware-software electrical & pin-mux safety checker."""
    reg = registry or ChipRegistry()
    conflicts: list[ConflictItem] = []
    eco_plan: list[EcoAction] = []
    eco_idx = 1

    chip_data = reg.resolve(ir.mcu_chip)
    if not ir.mcu_designator or not chip_data:
        return CheckReport(
            project_name=ir.project_name,
            mcu_chip=ir.mcu_chip,
            passed=False,
            critical_count=1,
            warning_count=0,
            conflicts=[
                ConflictItem(
                    code="PB-MCU-000",
                    severity="CRITICAL",
                    title="未识别到受支持的主控芯片",
                    designator=ir.mcu_designator or "UNKNOWN",
                    detail=f"工程中主控 `{ir.mcu_chip}` 未在 chips/ 约束库中注册，请补充对应芯片 JSON 约束。",
                )
            ],
            summary="未识别主控芯片，已阻断固件生成。",
        )

    mcu_comp = next(c for c in ir.components if c.designator == ir.mcu_designator)
    pins_spec: dict[str, Any] = chip_data.get("pins", {})
    ds_ref = chip_data.get("datasheet_ref", "")
    symbol_pins = set(mcu_comp.pins.keys())
    # A pin is "used" only if its net connects to another component or carries an explicit named net
    used_mcu_pins: set[str] = {
        p
        for p, net in mcu_comp.pins.items()
        if not net.startswith("NC") and (len(ir.nets.get(net, [])) > 1 or not net.startswith("NET_"))
    }

    # Map mcu_pin -> peripherals using it
    pin_usage: dict[str, list[tuple[str, str, str]]] = defaultdict(list)  # pin -> [(desig, bus_type, net)]
    for pb in ir.peripherals:
        for sig, mpin in pb.signal_to_mcu_pin.items():
            pin_usage[mpin].append((pb.designator, pb.bus_type, pb.signal_to_net.get(sig, "")))

    # Rule 1: Reserved / Flash / SWD / Input-Only pin misuse
    for mpin, net in mcu_comp.pins.items():
        spec = pins_spec.get(mpin)
        if not spec:
            continue
        usages = pin_usage.get(mpin, [])
        if spec.get("direction") == "reserved" and usages:
            desig, bus_t, unet = usages[0]
            repl = _pick_safe_replacement_pin(chip_data, used_mcu_pins, bus_t, symbol_pins)
            if repl:
                used_mcu_pins.add(repl)
            eco = EcoAction(
                action_id=f"ECO-{eco_idx:03d}",
                action_type="remap_mcu_pin",
                target_designator=ir.mcu_designator,
                net_name=unet or net,
                from_pin=mpin,
                to_pin=repl,
                rationale=f"将 {unet or net} 从芯片保留脚 {mpin} 改接到安全通用脚 {repl}",
            )
            eco_idx += 1
            eco_plan.append(eco)
            conflicts.append(
                ConflictItem(
                    code="PB-RSV-001",
                    severity="CRITICAL",
                    title=f"非法复用芯片保留引脚 {mpin}",
                    designator=desig,
                    mcu_pin=mpin,
                    net_name=unet or net,
                    detail=f"外设 {desig}({bus_t}) 接入了保留引脚 {mpin}：{spec.get('reserved_reason', '芯片内部专用引脚')}。强行上电将导致死机或无法烧录！",
                    datasheet_ref=ds_ref,
                    suggested_eco=eco,
                )
            )

        if spec.get("direction") == "input_only" and usages:
            # Check if driven as output (PWM / WS2812 / SPI / I2C / LED)
            output_usages = [u for u in usages if u[1] in ("PWM", "WS2812", "SPI", "I2C", "I2S", "UART")]
            if output_usages:
                desig, bus_t, unet = output_usages[0]
                repl = _pick_safe_replacement_pin(chip_data, used_mcu_pins, bus_t, symbol_pins)
                if repl:
                    used_mcu_pins.add(repl)
                eco = EcoAction(
                    action_id=f"ECO-{eco_idx:03d}",
                    action_type="remap_mcu_pin",
                    target_designator=ir.mcu_designator,
                    net_name=unet or net,
                    from_pin=mpin,
                    to_pin=repl,
                    rationale=f"将需要输出驱动的 {unet or net} 从仅输入/受限脚 {mpin} 改接到 {repl}",
                )
                eco_idx += 1
                eco_plan.append(eco)
                conflicts.append(
                    ConflictItem(
                        code="PB-DIR-003",
                        severity="CRITICAL",
                        title=f"输入受限/只读引脚 {mpin} 被误接为输出驱动",
                        designator=desig,
                        mcu_pin=mpin,
                        net_name=unet or net,
                        detail=f"外设 {desig} 需要 {bus_t} 输出能力，但 {mpin} 在手册中定义为 input_only（{spec.get('strapping_rule', '不支持推挽输出')}）。",
                        datasheet_ref=ds_ref,
                        suggested_eco=eco,
                    )
                )

    # Rule 2: Strapping pin pull-up / pull-down conflict
    for mpin, net in mcu_comp.pins.items():
        spec = pins_spec.get(mpin)
        if not spec or not spec.get("strapping"):
            continue
        forbidden = spec.get("strapping_forbidden_pull", "none")
        pullups, pulldowns = _find_pull_resistors(ir, net)
        if forbidden == "pull_down" and pulldowns:
            repl = _pick_safe_replacement_pin(chip_data, used_mcu_pins, "GPIO", symbol_pins)
            if repl:
                used_mcu_pins.add(repl)
            eco = EcoAction(
                action_id=f"ECO-{eco_idx:03d}",
                action_type="remap_mcu_pin",
                target_designator=ir.mcu_designator,
                net_name=net,
                from_pin=mpin,
                to_pin=repl,
                rationale=f"解除启动 Strapping 脚 {mpin} 上的强下拉风险（电阻 {','.join(pulldowns)}），将网络 {net} 迁移至普通脚 {repl}",
            )
            eco_idx += 1
            eco_plan.append(eco)
            conflicts.append(
                ConflictItem(
                    code="PB-STRAP-001",
                    severity="CRITICAL",
                    title=f"启动 Strapping 引脚 {mpin} 被外部电阻强下拉（上电无法正常启动）",
                    designator=",".join(pulldowns),
                    mcu_pin=mpin,
                    net_name=net,
                    detail=f"网络 {net} 连接到 {mpin} 且存在对地电阻 {', '.join(pulldowns)}。{spec.get('strapping_rule', '')}",
                    datasheet_ref=ds_ref,
                    suggested_eco=eco,
                )
            )
        elif forbidden == "pull_up" and pullups:
            repl = _pick_safe_replacement_pin(chip_data, used_mcu_pins, "GPIO", symbol_pins)
            if repl:
                used_mcu_pins.add(repl)
            eco = EcoAction(
                action_id=f"ECO-{eco_idx:03d}",
                action_type="remap_mcu_pin",
                target_designator=ir.mcu_designator,
                net_name=net,
                from_pin=mpin,
                to_pin=repl,
                rationale=f"解除 Strapping 脚 {mpin} 误上拉（{','.join(pullups)}），迁移至 {repl}",
            )
            eco_idx += 1
            eco_plan.append(eco)
            conflicts.append(
                ConflictItem(
                    code="PB-STRAP-002",
                    severity="CRITICAL",
                    title=f"启动 Strapping 引脚 {mpin} 被外部误上拉（可能烧毁或无法启动）",
                    designator=",".join(pullups),
                    mcu_pin=mpin,
                    net_name=net,
                    detail=f"网络 {net} 连接到 {mpin} 且存在上拉电阻 {', '.join(pullups)}。{spec.get('strapping_rule', '')}",
                    datasheet_ref=ds_ref,
                    suggested_eco=eco,
                )
            )

    # Rule 3: I2C Bus missing external pull-up resistors
    checked_i2c_nets: set[str] = set()
    for pb in ir.peripherals:
        if pb.bus_type != "I2C":
            continue
        for sig, net in pb.signal_to_net.items():
            if net in checked_i2c_nets:
                continue
            checked_i2c_nets.add(net)
            pullups, _ = _find_pull_resistors(ir, net)
            if not pullups:
                eco = EcoAction(
                    action_id=f"ECO-{eco_idx:03d}",
                    action_type="add_pullup_resistor",
                    target_designator=pb.designator,
                    net_name=net,
                    resistor_value="4.7k",
                    rationale=f"为开漏总线网络 {net} 补充 4.7kΩ 上拉电阻至 3V3，确保 I2C 通信正常",
                )
                eco_idx += 1
                eco_plan.append(eco)
                conflicts.append(
                    ConflictItem(
                        code="PB-I2C-002",
                        severity="CRITICAL",
                        title=f"I2C 总线网络 {net} 缺失外部上拉电阻",
                        designator=pb.designator,
                        mcu_pin=pb.signal_to_mcu_pin.get(sig),
                        net_name=net,
                        detail=f"外设 {pb.designator}({pb.device_name}) 的 I2C 信号 {sig}（网络 {net}）未检测到连接至 3V3/VCC 的上拉电阻，实板极易出现 I2C 扫描超时或波形畸变。",
                        datasheet_ref="I2C-bus specification UM10204 (Open-drain pull-up requirement, 2.2k–10kΩ)",
                        suggested_eco=eco,
                    )
                )

    # Rule 4: Non-I2C duplicate pin assignment
    for mpin, usages in pin_usage.items():
        if len(usages) > 1:
            non_i2c = [u for u in usages if u[1] != "I2C"]
            if non_i2c:
                desigs = ", ".join(u[0] for u in usages)
                conflicts.append(
                    ConflictItem(
                        code="PB-DUP-004",
                        severity="CRITICAL",
                        title=f"主控引脚 {mpin} 被多个非共享外设重复占用",
                        designator=desigs,
                        mcu_pin=mpin,
                        net_name=usages[0][2],
                        detail=f"引脚 {mpin} 同时被 {desigs} 占用，将导致总线电气打架与电平短路风险。",
                        datasheet_ref=ds_ref,
                    )
                )

    # Rule 5: 5V voltage domain mismatch warning
    for mpin, net in mcu_comp.pins.items():
        spec = pins_spec.get(mpin)
        if spec and not spec.get("five_volt_tolerant", False) and _is_5v_net(net):
            conflicts.append(
                ConflictItem(
                    code="PB-VOLT-005",
                    severity="CRITICAL",
                    title=f"非 5V 耐压引脚 {mpin} 直连 5V 电源/信号域（高危烧芯片）",
                    designator=ir.mcu_designator,
                    mcu_pin=mpin,
                    net_name=net,
                    detail=f"{ir.mcu_chip} 引脚 {mpin} 最大耐压 {chip_data.get('vdd_max', 3.6)}V，严禁直连 {net}！",
                    datasheet_ref=ds_ref,
                )
            )

    crit = sum(1 for c in conflicts if c.severity == "CRITICAL")
    warn = sum(1 for c in conflicts if c.severity == "WARNING")
    passed = crit == 0
    summary = (
        f"全部检查通过（0 个致命冲突，{warn} 个提示），可安全生成固件并进入编译闭环。"
        if passed
        else f"拦截到 {crit} 个致命软硬冲突（{warn} 个警告），已阻断固件生成，请执行受控 ECO 修复后再编译。"
    )

    return CheckReport(
        project_name=ir.project_name,
        mcu_chip=ir.mcu_chip,
        passed=passed,
        critical_count=crit,
        warning_count=warn,
        conflicts=conflicts,
        eco_plan=eco_plan,
        summary=summary,
    )
