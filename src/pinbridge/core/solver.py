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
    if _is_5v_net(u):
        return False
    return any(t == u or u.startswith(t) or u.endswith(f"_{t}") or f"_{t}_" in u for t in POWER_NET_TOKENS)


def _is_gnd_net(net: str) -> bool:
    u = net.upper()
    return any(t == u or u.startswith(t) for t in GND_NET_TOKENS)


def _is_5v_net(net: str) -> bool:
    u = net.upper()
    return any(t == u or u.startswith(t) for t in HIGH_VOLT_TOKENS)


def _find_pull_resistors(ir: SemanticNetlistIR, net_name: str) -> tuple[list[str], list[str], list[tuple[str, str]]]:
    """Return (pullup_3v3_resistors, pulldown_resistors, high_volt_pullups[(res_desig, rail_net)])."""
    pullups: list[str] = []
    pulldowns: list[str] = []
    hv_pullups: list[tuple[str, str]] = []
    for comp in ir.components:
        if comp.role != "resistor":
            continue
        pin_nets = list(comp.pins.values())
        if net_name not in pin_nets:
            continue
        others = [n for n in pin_nets if n != net_name]
        for n in others:
            if _is_5v_net(n):
                hv_pullups.append((comp.designator, n))
                pullups.append(comp.designator)
            elif _is_power_net(n):
                pullups.append(comp.designator)
            elif _is_gnd_net(n):
                pulldowns.append(comp.designator)
    return pullups, pulldowns, hv_pullups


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

    # Map mcu_pin -> peripherals using it: (desig, bus_type, net, sig_name)
    pin_usage: dict[str, list[tuple[str, str, str, str]]] = defaultdict(list)
    for pb in ir.peripherals:
        for sig, mpin in pb.signal_to_mcu_pin.items():
            pin_usage[mpin].append((pb.designator, pb.bus_type, pb.signal_to_net.get(sig, ""), sig))

    # Rule 1: Reserved / Flash / SWD / Input-Only pin misuse
    comp_role_by_desig = {c.designator: c.role for c in ir.components}
    comp_dev_by_desig = {c.designator: c.device_name for c in ir.components}
    for mpin, net in mcu_comp.pins.items():
        spec = pins_spec.get(mpin)
        if not spec:
            continue
        usages = pin_usage.get(mpin, [])
        if spec.get("direction") == "reserved" and usages:
            funcs_up = {f.upper() for f in spec.get("functions", [])}
            is_debug_pin = bool(funcs_up & {"SWDIO", "SWCLK", "JTAG", "JTMS", "JTCK"})
            # A pin header / debug connector exposing SWDIO/SWCLK is valid programming access, not misuse!
            non_debug_usages = [
                u for u in usages if not (is_debug_pin and comp_role_by_desig.get(u[0]) == "connector")
            ]
            if not non_debug_usages:
                continue
            desig, bus_t, unet, _ = non_debug_usages[0]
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
            # Check if driven as output (PWM / WS2812 / SPI / I2C / I2S / UART)
            output_usages = [u for u in usages if u[1] in ("PWM", "WS2812", "SPI", "I2C", "I2S", "UART")]
            if output_usages:
                desig, bus_t, unet, _ = output_usages[0]
                # Distinguish true silicon input-only pins (e.g. ESP32 GPIO34-39, strapping=False)
                # from Strapping pins that support digital output after boot (e.g. ESP32-S3 GPIO46 on QSPI/SPI/I2S).
                is_strapping_soft_warn = bool(spec.get("strapping")) and bus_t in ("SPI", "I2S", "UART")
                if is_strapping_soft_warn:
                    conflicts.append(
                        ConflictItem(
                            code="PB-STRAP-WARN",
                            severity="WARNING",
                            title=f"Strapping 引脚 {mpin} 复用为 {bus_t} 输出（需确认上电电平）",
                            designator=desig,
                            mcu_pin=mpin,
                            net_name=unet or net,
                            detail=f"外设 {desig}({bus_t}) 使用了启动 Strapping 引脚 {mpin}（{spec.get('strapping_rule', '')}）。芯片支持上电后输出，但请确保外部器件在复位瞬间不将该脚拉高。",
                            datasheet_ref=ds_ref,
                        )
                    )
                else:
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
        pullups, pulldowns, _ = _find_pull_resistors(ir, net)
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

    # Rule 3: I2C Bus missing external pull-up resistors (ONLY check actual SDA/SCL open-drain lines!)
    checked_i2c_nets: set[str] = set()
    for pb in ir.peripherals:
        if pb.bus_type != "I2C":
            continue
        for sig, net in pb.signal_to_net.items():
            sig_up = sig.upper()
            net_up = net.upper()
            is_i2c_line = any(tok in sig_up for tok in ("SDA", "SCL", "SDX", "SCX")) or any(
                tok in net_up for tok in ("SDA", "SCL")
            )
            if not is_i2c_line:
                continue
            if net in checked_i2c_nets:
                continue
            checked_i2c_nets.add(net)
            pullups, _, _ = _find_pull_resistors(ir, net)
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

    # Rule 4: Non-shared duplicate pin assignment (I2C, SPI MOSI/MISO/SCLK, and I2S clocks MCLK/SCLK/LRCK are shared!)
    spi_shared_sigs = {"MOSI", "MISO", "SCLK", "SCK", "SDI", "SDO"}
    i2s_shared_tokens = ("MCLK", "SCLK", "BCLK", "BCK", "LRCK", "WS")
    for mpin, usages in pin_usage.items():
        if len(usages) > 1:
            # Deduplicate multiple pads on the SAME component (e.g. USB Type-C DN1/DN2, DP1/DP2)
            # and ignore passive jumpers / pin headers bridging or tapping signals
            active_usages = [
                u
                for u in usages
                if "JUMPER" not in comp_dev_by_desig.get(u[0], "").upper()
                and "跳线" not in comp_dev_by_desig.get(u[0], "")
            ]
            distinct_desigs = {u[0] for u in active_usages}
            if len(distinct_desigs) <= 1:
                continue
            bus_types = {u[1] for u in active_usages}
            if bus_types == {"I2C"}:
                continue
            # A shared I2C net (e.g. BAT_SCL / BAT_SDA) connecting an IMU + combo LCD-Touch FPC is valid multi-drop I2C
            net_up = (active_usages[0][2] or "").upper()
            is_qspi_lane = any(f"SDA{d}" in net_up for d in ("0", "1", "2", "3"))
            if not is_qspi_lane and any(tok in net_up for tok in ("SCL", "SDA", "I2C")):
                continue
            if bus_types == {"SPI"} and all(u[3].upper() in spi_shared_sigs for u in active_usages):
                continue
            if bus_types == {"I2S"} and all(
                any(tok in u[3].upper() for tok in i2s_shared_tokens) for u in active_usages
            ):
                continue
            desigs = ", ".join(f"{u[0]}.{u[3]}" for u in active_usages)
            conflicts.append(
                ConflictItem(
                    code="PB-DUP-004",
                    severity="CRITICAL",
                    title=f"主控引脚 {mpin} 被多个非共享外设信号重复占用",
                    designator=desigs,
                    mcu_pin=mpin,
                    net_name=active_usages[0][2],
                    detail=f"引脚 {mpin} 同时被 {desigs} 占用（非 I2C/SPI 共享总线信号），将导致电气驱动打架或片选冲突！",
                    datasheet_ref=ds_ref,
                )
            )

    # Rule 5: 5V / high-voltage domain mismatch (direct OR via pull-up resistor!)
    for mpin, net in mcu_comp.pins.items():
        spec = pins_spec.get(mpin)
        if not spec or spec.get("five_volt_tolerant", False) or spec.get("direction") == "power":
            continue
        if _is_5v_net(net):
            conflicts.append(
                ConflictItem(
                    code="PB-VOLT-005",
                    severity="CRITICAL",
                    title=f"非 5V 耐压引脚 {mpin} 直连高电压电源/信号域（高危烧芯片）",
                    designator=ir.mcu_designator,
                    mcu_pin=mpin,
                    net_name=net,
                    detail=f"{ir.mcu_chip} 引脚 {mpin} 最大耐压 {chip_data.get('vdd_max', 3.6)}V，严禁直连 {net}！",
                    datasheet_ref=ds_ref,
                )
            )
        else:
            _, _, hv_pullups = _find_pull_resistors(ir, net)
            if hv_pullups:
                res_str = ", ".join(f"{r}→{rail}" for r, rail in hv_pullups)
                conflicts.append(
                    ConflictItem(
                        code="PB-VOLT-005",
                        severity="CRITICAL",
                        title=f"非 5V 耐压引脚 {mpin} 被上拉至高电压轨（高危烧 IO）",
                        designator=",".join(r for r, _ in hv_pullups),
                        mcu_pin=mpin,
                        net_name=net,
                        detail=f"网络 {net} 接入 {ir.mcu_chip} 引脚 {mpin}（最大耐压 {chip_data.get('vdd_max', 3.6)}V），但检测到高电压上拉电阻 {res_str}！请改上拉至 3V3 或加电平转换芯片。",
                        datasheet_ref=ds_ref,
                    )
                )

    # Rule 6: Duplicate I2C 7-bit address collision on the same I2C bus
    i2c_bus_devices: dict[tuple[str, str], list[tuple[str, str, str]]] = defaultdict(list)
    for pb in ir.peripherals:
        if pb.bus_type != "I2C" or not pb.i2c_address:
            continue
        sda_net = next((n for s, n in pb.signal_to_net.items() if "SDA" in s.upper()), "")
        scl_net = next((n for s, n in pb.signal_to_net.items() if "SCL" in s.upper()), "")
        if sda_net or scl_net:
            i2c_bus_devices[(sda_net, scl_net)].append((pb.designator, pb.device_name, pb.i2c_address))

    for (sda_net, scl_net), devs in i2c_bus_devices.items():
        by_addr: dict[str, list[tuple[str, str]]] = defaultdict(list)
        for desig, dname, addr in devs:
            by_addr[addr.upper()].append((desig, dname))
        for addr, colliding in by_addr.items():
            if len(colliding) > 1:
                names = ", ".join(f"{d}({n})" for d, n in colliding)
                conflicts.append(
                    ConflictItem(
                        code="PB-I2C-ADDR-006",
                        severity="CRITICAL",
                        title=f"同一 I2C 总线存在重复从机地址 {addr}",
                        designator=",".join(d for d, _ in colliding),
                        net_name=sda_net or scl_net,
                        detail=f"I2C 总线 ({sda_net}/{scl_net}) 上同时挂载了多个地址为 {addr} 的器件：{names}。请更改其中一个器件的 ADDR/SA0 跳线电阻或改接独立 I2C 总线/TCA9548A 多路复用器。",
                        datasheet_ref="I2C-bus specification UM10204 (7-bit addressing uniqueness)",
                    )
                )

    # Rule 7 & 8: Power Rail Short-Circuit & MCU Decoupling Capacitor Health Audit
    vdd_nets_on_mcu: set[str] = set()
    gnd_nets_on_mcu: set[str] = set()
    for pname, net in mcu_comp.pins.items():
        pup = pname.upper()
        if any(t in pup for t in ("3V3", "VDD", "VCC")) or (_is_power_net(net) and not _is_gnd_net(net)):
            vdd_nets_on_mcu.add(net)
        if _is_gnd_net(net) or any(t in pup for t in ("GND", "VSS")):
            gnd_nets_on_mcu.add(net)

    # Rule 7: Direct power-to-ground short on MCU supply rails
    shorted_rails = vdd_nets_on_mcu & gnd_nets_on_mcu
    for snet in sorted(shorted_rails):
        conflicts.append(
            ConflictItem(
                code="PB-PWR-SHORT-007",
                severity="CRITICAL",
                title=f"致命电源短路：供电网络 {snet} 同时连接主控 VDD 与 GND",
                designator=ir.mcu_designator,
                net_name=snet,
                detail=f"主控 {ir.mcu_designator} 的正电源引脚与地引脚被并入同一网络 {snet}，上电将直接短路烧毁电源芯片！",
                datasheet_ref=ds_ref,
            )
        )

    # Rule 8: Decoupling / bypass capacitor detection across MCU power rails and GND
    decoupling_caps: list[dict[str, str]] = []
    for comp in ir.components:
        is_cap = comp.role == "capacitor" or comp.designator.upper().startswith("C")
        if not is_cap:
            continue
        cnets = set(comp.pins.values())
        has_vdd = any(_is_power_net(n) or n in vdd_nets_on_mcu for n in cnets)
        has_gnd = any(_is_gnd_net(n) or n in gnd_nets_on_mcu for n in cnets)
        if has_vdd and has_gnd:
            rail = next((n for n in cnets if _is_power_net(n) or n in vdd_nets_on_mcu), "3V3")
            decoupling_caps.append(
                {
                    "designator": comp.designator,
                    "value": comp.value or comp.device_name,
                    "rail": rail,
                }
            )

    power_health: dict[str, Any] = {
        "vdd_rails": sorted(vdd_nets_on_mcu),
        "gnd_rails": sorted(gnd_nets_on_mcu),
        "decoupling_cap_count": len(decoupling_caps),
        "decoupling_caps": decoupling_caps,
        "status": "shorted" if shorted_rails else ("healthy" if decoupling_caps else "no_external_decap"),
    }
    # On larger multi-part schematics (>=15 components), warn cleanly if zero decoupling caps exist on MCU VDD rail
    if len(ir.components) >= 15 and vdd_nets_on_mcu and not decoupling_caps:
        conflicts.append(
            ConflictItem(
                code="PB-PWR-DECAP-008",
                severity="WARNING",
                title="主控供电轨未检测到旁路去耦电容",
                designator=ir.mcu_designator,
                net_name=next(iter(sorted(vdd_nets_on_mcu))),
                detail=f"在主控 {ir.mcu_designator} 供电轨 ({', '.join(sorted(vdd_nets_on_mcu))}) 与 GND 之间未检出 100nF/10uF 去耦电容，建议就近并联 0.1uF 陶瓷电容抑制上电瞬态跌落。",
                datasheet_ref="Hardware Design Guidelines (Power Supply Decoupling)",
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
        power_health=power_health,
        summary=summary,
    )
