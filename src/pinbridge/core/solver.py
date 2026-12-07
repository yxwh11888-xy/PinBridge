from __future__ import annotations

import re
from collections import defaultdict
from typing import Any

from pinbridge.core.chips import ChipRegistry
from pinbridge.core.models import (
    CheckReport,
    ConflictItem,
    EcoAction,
    SemanticNetlistIR,
)

POWER_NET_TOKENS = ("3V3", "VCC", "VDD", "DCDC", "LDO", "VSYS", "VIO", "1V8", "2V8")
GND_NET_TOKENS = ("GND", "VSS", "PGND", "AGND")
HIGH_VOLT_TOKENS = ("5V", "VBUS", "12V", "24V")
_CAP_DESIG_RE = re.compile(r"^C\d+", re.IGNORECASE)
_SERIES_OHM_RE = re.compile(r"^(?:0|0R|0Ω|R0|[1-9]\d?[RΩ]?|100[RΩ]?)$", re.IGNORECASE)
_USBC_CONN_DESIG_RE = re.compile(r"^(?:USB|J|CN|CON|P|TYPEC)\d*", re.IGNORECASE)
_PD_CONTROLLER_TOKENS = ("FUSB30", "CH224", "TUSB32", "STUSB", "TPS258", "TPS659", "IP272", "SC200", "SW351", "LDR60", "HUSB23")


def _is_power_net(net: str, extra_vdd_nets: set[str] | None = None) -> bool:
    if extra_vdd_nets and net in extra_vdd_nets:
        return True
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


def _is_mcu_power_pin(pin_name: str) -> bool:
    up = pin_name.upper()
    return any(up == t or up.startswith(t) for t in ("VDD", "VCC", "VDDA", "VDDPST", "VSS", "GND", "3V3", "VBUS", "VBAT"))


def _find_pull_resistors(
    ir: SemanticNetlistIR,
    net_name: str,
    extra_vdd_nets: set[str] | None = None,
    allow_series_hop: bool = True,
) -> tuple[list[str], list[str], list[tuple[str, str]]]:
    """Return (pullup_3v3_resistors, pulldown_resistors, high_volt_pullups[(res_desig, rail_net)])."""
    pullups: list[str] = []
    pulldowns: list[str] = []
    hv_pullups: list[tuple[str, str]] = []
    search_nets = {net_name}
    if allow_series_hop:
        # Traverse 1-hop 0R..100R series isolation/jumper resistors (e.g. R26 0Ω bridging TG28_SCL <-> LP_I2C_SCL)
        for comp in ir.components:
            if comp.role != "resistor":
                continue
            vals = list(comp.pins.values())
            if net_name in vals and _SERIES_OHM_RE.match((comp.value or "").strip()):
                for other in vals:
                    if other and other != net_name and not _is_gnd_net(other) and not _is_power_net(other, extra_vdd_nets):
                        search_nets.add(other)

    for comp in ir.components:
        if comp.role != "resistor":
            continue
        pin_nets = list(comp.pins.values())
        matched = [n for n in pin_nets if n in search_nets]
        if not matched:
            continue
        others = [n for n in pin_nets if n not in search_nets]
        for n in others:
            if _is_5v_net(n):
                hv_pullups.append((comp.designator, n))
                pullups.append(comp.designator)
            elif _is_power_net(n, extra_vdd_nets):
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
    # Pre-discover MCU VDD & GND rails so PMIC-named supply rails (e.g. TG28_DCDC1, VDDPST_1) are recognized everywhere!
    vdd_nets_on_mcu: set[str] = set()
    gnd_nets_on_mcu: set[str] = set()
    for pname, net in mcu_comp.pins.items():
        pup = pname.upper()
        if any(t in pup for t in ("3V3", "VDD", "VCC")) or (_is_power_net(net) and not _is_gnd_net(net)):
            vdd_nets_on_mcu.add(net)
        if _is_gnd_net(net) or any(t in pup for t in ("GND", "VSS")):
            gnd_nets_on_mcu.add(net)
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
            pullups, _, _ = _find_pull_resistors(ir, net, extra_vdd_nets=vdd_nets_on_mcu)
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
        if _is_mcu_power_pin(mpin):
            continue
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
        is_cap = comp.role == "capacitor" or bool(_CAP_DESIG_RE.match(comp.designator))
        if not is_cap:
            continue
        cnets = set(comp.pins.values())
        has_vdd = any(_is_power_net(n, vdd_nets_on_mcu) for n in cnets)
        has_gnd = any(_is_gnd_net(n) or n in gnd_nets_on_mcu for n in cnets)
        if has_vdd and has_gnd:
            rail = next((n for n in cnets if _is_power_net(n, vdd_nets_on_mcu)), "3V3")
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

    # -------------------------------------------------------------------------
    # Rules 9-12: Power-On & Flashing / Bring-Up Readiness Audit (v0.2.0)
    # -------------------------------------------------------------------------
    # Helper: trace net across 1-hop passive series resistor to find connected MCU pins
    mcu_net_to_pins: dict[str, list[str]] = defaultdict(list)
    for mp, mn in mcu_comp.pins.items():
        if mn and not mn.upper().startswith("NC"):
            mcu_net_to_pins[mn].append(mp)

    def _trace_net_to_mcu_pins(start_net: str) -> list[str]:
        if not start_net or start_net.upper().startswith("NC"):
            return []
        found = list(mcu_net_to_pins.get(start_net, []))
        if found:
            return found
        # 1-hop series resistor bridge (e.g. 22R / 470R / 1kR UART damping resistor)
        for comp in ir.components:
            if comp.role != "resistor":
                continue
            vals = list(comp.pins.values())
            if start_net in vals:
                for other_net in vals:
                    if other_net != start_net and other_net in mcu_net_to_pins:
                        found.extend(mcu_net_to_pins[other_net])
        return found

    # Rule 9: USB Type-C CC1 / CC2 5.1kΩ Pull-Down Audit (0V Dead Board Prevention on C-to-C Cables!)
    # Identify active USB-C CC/PD controller ICs (e.g. U17 FUSB303, CH224K, TUSB320) — NEVER match USB1/USB2 connectors!
    active_cc_ic_nets: set[str] = set()
    for comp in ir.components:
        dev_u = comp.device_name.upper()
        is_ic_desig = bool(re.match(r"^U\d+", comp.designator, re.IGNORECASE))
        if is_ic_desig or any(tok in dev_u for tok in _PD_CONTROLLER_TOKENS):
            for kp, np in comp.pins.items():
                if (kp.upper() in ("CC1", "CC2") or kp.upper().startswith(("CC1_", "CC2_"))) and np and not np.upper().startswith("NC"):
                    active_cc_ic_nets.add(np)

    usbc_cc_status = "na"
    usbc_connectors: list[str] = []
    for comp in ir.components:
        dev_u = comp.device_name.upper()
        # Skip active ICs (U*) / PD controllers — only audit physical Type-C receptacles!
        if comp.designator.upper().startswith("U") and not comp.designator.upper().startswith("USB"):
            continue
        if any(tok in dev_u for tok in _PD_CONTROLLER_TOKENS):
            continue
        pin_keys_up = {k.upper(): k for k in comp.pins}
        cc_pins = [orig for up, orig in pin_keys_up.items() if up in ("CC1", "CC2") or up.startswith(("CC1_", "CC2_"))]
        if not cc_pins:
            continue
        if not (_USBC_CONN_DESIG_RE.match(comp.designator) or any(t in dev_u for t in ("TYPE-C", "TYPE_C", "USBC", "USB-C", "USB"))):
            continue
        usbc_connectors.append(comp.designator)
        cc_nets_seen: list[tuple[str, str]] = []
        missing_cc: list[tuple[str, str]] = []
        for cp in sorted(cc_pins):
            cnet = comp.pins.get(cp, "")
            if not cnet or cnet.upper().startswith("NC"):
                missing_cc.append((cp, cnet or "NC"))
                continue
            cc_nets_seen.append((cp, cnet))
            if cnet in active_cc_ic_nets:
                continue  # Managed by active USB-C CC/PD controller IC (e.g. FUSB303 / CH224K)
            _, pulldowns, _ = _find_pull_resistors(ir, cnet, extra_vdd_nets=vdd_nets_on_mcu)
            if not pulldowns and not _is_gnd_net(cnet):
                missing_cc.append((cp, cnet))
        if missing_cc:
            usbc_cc_status = "missing_5k1"
            miss_desc = ", ".join(f"{p}({n})" for p, n in missing_cc)
            first_eco: EcoAction | None = None
            for cp_name, cc_net in missing_cc:
                target_net = cc_net if (cc_net and not cc_net.upper().startswith("NC")) else f"{comp.designator}_{cp_name}"
                eco = EcoAction(
                    action_id=f"ECO-{eco_idx:03d}",
                    action_type="add_pulldown_resistor",
                    target_designator=comp.designator,
                    net_name=target_net,
                    from_pin=cp_name,
                    resistor_value="5.1k",
                    rationale=f"为 USB Type-C {comp.designator}.{cp_name} ({target_net}) 补充独立 5.1kΩ 下拉电阻至 GND（USB-PD Sink Rd 识别）",
                )
                eco_idx += 1
                eco_plan.append(eco)
                if first_eco is None:
                    first_eco = eco
            conflicts.append(
                ConflictItem(
                    code="PB-USBC-CC-009",
                    severity="CRITICAL",
                    title=f"USB Type-C {comp.designator} 的 CC 引脚缺失 5.1kΩ 对地下拉电阻（C-to-C 线插电无供电）",
                    designator=comp.designator,
                    mcu_pin=None,
                    net_name=missing_cc[0][1],
                    detail=f"检测到 Type-C 接口 {comp.designator} 的 {miss_desc} 未接对地 5.1kΩ 下拉电阻。使用双头 C-to-C 数据线接电脑或 PD 充电器时，供电端无法识别受电设备（Rd），板卡将输出 0V 完全无法通电！",
                    datasheet_ref="USB Type-C Spec R2.1 §4.5.1 (UFP Sink Rd = 5.1kΩ ±1% independently on CC1 & CC2)",
                    suggested_eco=first_eco,
                )
            )
        elif len(cc_nets_seen) >= 2 and len({n for _, n in cc_nets_seen}) == 1:
            usbc_cc_status = "shared_cc_warn"
            shared_net = cc_nets_seen[0][1]
            conflicts.append(
                ConflictItem(
                    code="PB-USBC-CC-SHARED",
                    severity="WARNING",
                    title=f"USB Type-C {comp.designator} 的 CC1 与 CC2 短接共用电阻（E-Marker 线材不供电风险）",
                    designator=comp.designator,
                    net_name=shared_net,
                    detail=f"{comp.designator} 的 CC1 与 CC2 并入同一网络 {shared_net}。普通线材可用，但插入带 E-Marker 芯片的 100W C-to-C 线时易触发 Ra/Rd 误判导致 0V 不供电，建议 CC1/CC2 各自独立接一颗 5.1kΩ 下拉电阻。",
                    datasheet_ref="USB Type-C Spec R2.1 §4.5.1 (Independent Rd resistors for e-marked cables)",
                )
            )
        elif usbc_cc_status == "na":
            usbc_cc_status = "ok"

    # Rule 10: MCU Reset Pin (EN / CHIP_PU / NRST / RST / RUN) Power-On & Reset Circuit Check
    reset_circuit_status = "na"
    rst_pin_tokens = {"EN", "CHIP_PU", "NRST", "RESET", "RST", "NRESET", "RUN", "MCU_RST"}
    for mpin, net in mcu_comp.pins.items():
        mp_up = mpin.upper().split("/")[0].strip()
        if mp_up not in rst_pin_tokens:
            continue
        if _is_gnd_net(net):
            reset_circuit_status = "shorted_gnd"
            rst_eco = EcoAction(
                action_id=f"ECO-{eco_idx:03d}",
                action_type="fix_reset_pullup",
                target_designator=ir.mcu_designator,
                net_name="MCU_EN_RST",
                from_pin=mpin,
                resistor_value="10k",
                rationale=f"断开主控复位脚 {ir.mcu_designator}.{mpin} 对地短路，改接独立复位网络 MCU_EN_RST 并补充 10kΩ 上拉电阻至 3V3",
            )
            eco_idx += 1
            eco_plan.append(rst_eco)
            conflicts.append(
                ConflictItem(
                    code="PB-RST-010",
                    severity="CRITICAL",
                    title=f"主控复位脚 {mpin} 被直连到地（通电永久锁死无法启动/烧录）",
                    designator=ir.mcu_designator,
                    mcu_pin=mpin,
                    net_name=net,
                    detail=f"主控 {ir.mcu_designator} 的低有效复位/使能脚 {mpin} 直接接到了地网络 {net}，芯片将永远处于复位态，上电无任何电流响应且无法烧录固件！请改为 10kΩ 上拉至 3V3 并对地并联 0.1uF~1uF RC 延时电容。",
                    datasheet_ref=ds_ref,
                    suggested_eco=rst_eco,
                )
            )
        elif _is_power_net(net):
            reset_circuit_status = "direct_vdd"
        elif net and not net.upper().startswith("NC"):
            pullups, _, _ = _find_pull_resistors(ir, net, extra_vdd_nets=vdd_nets_on_mcu)
            has_cap = any(
                (c.role == "capacitor" or c.designator.upper().startswith("C")) and net in c.pins.values()
                for c in ir.components
            )
            has_active_driver = any(
                c.designator != ir.mcu_designator
                and c.role in ("other", "peripheral", "power")
                and net in c.pins.values()
                for c in ir.components
            )
            if pullups or has_cap or has_active_driver:
                reset_circuit_status = "ok"
            else:
                reset_circuit_status = "missing_rc"
                if len(ir.components) >= 15:
                    conflicts.append(
                        ConflictItem(
                            code="PB-RST-010",
                            severity="WARNING",
                            title=f"主控复位脚 {mpin} 缺少上拉电阻与 RC 延时电容（易卡在烧录/无法冷启动）",
                            designator=ir.mcu_designator,
                            mcu_pin=mpin,
                            net_name=net,
                            detail=f"网络 {net} 接入主控复位脚 {mpin}，但未检测到上拉电阻与对地延时电容。建议增加 10kΩ 上拉至 3V3 + 0.1uF~1uF 对地电容，防止上电复位毛刺和烧录超时。",
                            datasheet_ref=ds_ref,
                        )
                    )
        break

    # Rule 11: USB-to-UART Bridge (CH340 / CP2102 / CH9102 / CH343 / FT232) TX/RX Crossover Check
    uart_bridge_tokens = ("CH340", "CH341", "CH343", "CH9102", "CP2102", "CP2104", "FT232", "PL2303")
    detected_uart_bridge: str | None = None
    uart_tx_mcu_tokens = ("TXD0", "U0TXD", "UART0_TX", "UART_TX", "TXD", "USART1_TX", "PA9")
    uart_rx_mcu_tokens = ("RXD0", "U0RXD", "UART0_RX", "UART_RX", "RXD", "USART1_RX", "PA10")

    def _mcu_pin_uart_dir(mp: str) -> str | None:
        up = mp.upper()
        spec = pins_spec.get(mp, {})
        funcs = [f.upper() for f in spec.get("functions", [])]
        if any("UART0_TX" in f or f == "TXD0" or f == "U0TXD" for f in funcs) or any(t in up for t in ("TXD", "U0TX")):
            return "TX"
        if any("UART0_RX" in f or f == "RXD0" or f == "U0RXD" for f in funcs) or any(t in up for t in ("RXD", "U0RX")):
            return "RX"
        # STM32 / CH32V default USART1 boot pins (PA9=TX, PA10=RX)
        if up in uart_tx_mcu_tokens:
            return "TX"
        if up in uart_rx_mcu_tokens:
            return "RX"
        return None

    for comp in ir.components:
        if comp.designator == ir.mcu_designator:
            continue
        dev_up = comp.device_name.upper()
        if not any(tok in dev_up for tok in uart_bridge_tokens):
            continue
        detected_uart_bridge = f"{comp.designator} ({comp.device_name})"
        tx_net = ""
        rx_net = ""
        for p_name, p_net in comp.pins.items():
            pu = p_name.upper()
            if pu in ("TXD", "TX", "TXO", "UART_TX") or pu.startswith("TXD"):
                tx_net = p_net
            elif pu in ("RXD", "RX", "RXI", "UART_RX") or pu.startswith("RXD"):
                rx_net = p_net

        tx_mcu_pins = _trace_net_to_mcu_pins(tx_net)
        rx_mcu_pins = _trace_net_to_mcu_pins(rx_net)
        tx_swapped = [mp for mp in tx_mcu_pins if _mcu_pin_uart_dir(mp) == "TX"]
        rx_swapped = [mp for mp in rx_mcu_pins if _mcu_pin_uart_dir(mp) == "RX"]

        # Also check 1-hop far-side MCU-side net names across series damping resistors (e.g. CH343P_TXD -R36-> ESP32S31_UART0_TXD!)
        def _far_side_nets(start_net: str) -> list[str]:
            res_nets: list[str] = []
            if not start_net:
                return res_nets
            for c_r in ir.components:
                if c_r.role != "resistor":
                    continue
                vals = list(c_r.pins.values())
                if start_net in vals:
                    for other_n in vals:
                        if other_n and other_n != start_net and not _is_gnd_net(other_n) and not _is_power_net(other_n, vdd_nets_on_mcu):
                            res_nets.append(other_n)
            return res_nets

        if not tx_swapped:
            for fn in _far_side_nets(tx_net):
                fu = fn.upper()
                if not any(bt in fu for bt in uart_bridge_tokens) and re.search(r"(?:UART\d*_TXD?|U\dTXD|MCU_TXD?|_TXD?)$", fu):
                    tx_swapped.append(fn)
        if not rx_swapped:
            for fn in _far_side_nets(rx_net):
                fu = fn.upper()
                if not any(bt in fu for bt in uart_bridge_tokens) and re.search(r"(?:UART\d*_RXD?|U\dRXD|MCU_RXD?|_RXD?)$", fu):
                    rx_swapped.append(fn)
        if tx_swapped or rx_swapped:
            bad_pin = (tx_swapped or rx_swapped)[0]
            bad_net = tx_net if tx_swapped else rx_net
            eco = EcoAction(
                action_id=f"ECO-{eco_idx:03d}",
                action_type="swap_uart_tx_rx",
                target_designator=comp.designator,
                net_name=bad_net,
                from_pin=tx_net or "TXD",
                to_pin=rx_net or "RXD",
                rationale=f"交叉对调 {comp.designator}({comp.device_name}) 与主控 {ir.mcu_designator} 的 TX/RX 连线（桥接 TXD → 主控 RX，桥接 RXD → 主控 TX）",
            )
            eco_idx += 1
            eco_plan.append(eco)
            conflicts.append(
                ConflictItem(
                    code="PB-UART-SWAP-011",
                    severity="CRITICAL",
                    title=f"烧录串口桥 {comp.designator}({comp.device_name}) 的 TX/RX 接反（未交叉连接，串口烧录必失联）",
                    designator=comp.designator,
                    mcu_pin=bad_pin,
                    net_name=bad_net,
                    detail=f"检测到串口下载芯片 {comp.designator} 的 TXD/RXD 与主控 {ir.mcu_designator} 的 UART TX/RX 做了同向直连（TX→TX / RX→RX），实板将无法握手烧录也看不到串口日志！请务必交叉连接：桥接 TXD 接主控 RXD，桥接 RXD 接主控 TXD。",
                    datasheet_ref="UART Full-Duplex Crossover Standard (Bridge TXD → MCU RXD, Bridge RXD → MCU TXD)",
                    suggested_eco=eco,
                )
            )

    # Rule 12: Detect available Programming / Debugging Channels & Build flash_health summary
    flash_channels: list[str] = []
    if detected_uart_bridge:
        flash_channels.append(f"USB-UART 串口下载 ({detected_uart_bridge})")

    # Native USB D+/D- on MCU
    has_usb_native = False
    for mp, mn in mcu_comp.pins.items():
        spec = pins_spec.get(mp, {})
        funcs = {f.upper() for f in spec.get("functions", [])}
        if (
            ((funcs & {"USB_DN", "USB_DP"}) or any(t in mn.upper() for t in ("USB_D", "USBD", "USB_N", "USB_P")))
            and mn
            and not mn.upper().startswith("NC")
            and (len(ir.nets.get(mn, [])) > 1 or "USB" in mn.upper())
        ):
            has_usb_native = True
            break
    if has_usb_native:
        flash_channels.append("USB 原生下载 / JTAG (D+/D-)")

    # SWD / JTAG debug header
    has_swd = False
    for mp, mn in mcu_comp.pins.items():
        spec = pins_spec.get(mp, {})
        funcs = {f.upper() for f in spec.get("functions", [])}
        if (
            ((funcs & {"SWDIO", "SWCLK"}) or any(t in mp.upper() for t in ("SWDIO", "SWCLK")))
            and mn
            and not mn.upper().startswith("NC")
            and (len(ir.nets.get(mn, [])) > 1 or "SWD" in mn.upper())
        ):
            has_swd = True
            break
    if has_swd:
        flash_channels.append("SWD 在线烧录/仿真接口 (SWDIO/SWCLK)")

    # UART0 / UART header exposed to connector or test point
    has_uart_hdr = False
    for mp, mn in mcu_comp.pins.items():
        if (
            _mcu_pin_uart_dir(mp) in ("TX", "RX")
            and mn
            and not mn.upper().startswith("NC")
            and len(ir.nets.get(mn, [])) > 1
            and not detected_uart_bridge
        ):
            has_uart_hdr = True
            break
    if has_uart_hdr:
        flash_channels.append("UART 串口下载排针/测试点")

    if len(ir.components) >= 15 and not flash_channels:
        conflicts.append(
            ConflictItem(
                code="PB-FLASH-PORT-012",
                severity="WARNING",
                title="未检测到外部烧录/调试接口（USB / SWD / UART 烧录口）",
                designator=ir.mcu_designator,
                detail=f"全板 {len(ir.components)} 个器件中未发现连接至主控 {ir.mcu_designator} 的 USB D+/D-、USB-UART 桥接芯片或 SWD 调试排针，回板后可能无法烧录固件，请确认已预留烧录焊盘或测试点。",
                datasheet_ref=ds_ref,
            )
        )

    fam = (chip_data.get("family") or "").lower()
    chip_id_up = (chip_data.get("chip_id") or ir.mcu_chip or "").upper()
    if "ESP32-S3" in chip_id_up:
        rec_tool, rec_cmd = "PlatformIO / esptool", "pio run -t upload  (或 esptool --chip esp32s3 -p COMx write_flash 0x0 firmware.bin)"
    elif "ESP32-C3" in chip_id_up:
        rec_tool, rec_cmd = "PlatformIO / esptool", "pio run -t upload  (或 esptool --chip esp32c3 -p COMx write_flash 0x0 firmware.bin)"
    elif "ESP8266" in chip_id_up:
        rec_tool, rec_cmd = "PlatformIO / esptool", "pio run -t upload  (或 esptool --chip esp8266 -p COMx write_flash 0x0 firmware.bin)"
    elif fam == "esp32":
        rec_tool, rec_cmd = "PlatformIO / esptool", "pio run -t upload  (或 esptool --chip esp32 -p COMx write_flash 0x1000 firmware.bin)"
    elif fam == "ch32v" or "CH32" in chip_id_up:
        rec_tool, rec_cmd = "WCH-LinkE / wchisp", "wchisp flash .pio/build/*/firmware.bin  (或 WCH-LinkUtility SWD 烧录)"
    elif fam == "rp2040":
        rec_tool, rec_cmd = "BOOTSEL UF2 / picotool", "按住 BOOTSEL 插入 USB 拖入 firmware.uf2  (或 picotool load -f firmware.uf2)"
    elif fam == "stm32":
        rec_tool, rec_cmd = "ST-Link SWD / PlatformIO", "pio run -t upload  (或 STM32_Programmer_CLI -c port=SWD -w firmware.bin 0x08000000)"
    else:
        rec_tool, rec_cmd = "PlatformIO CLI", "pio run -t upload"

    flash_blocker_codes = {"PB-USBC-CC-009", "PB-RST-010", "PB-UART-SWAP-011", "PB-STRAP-001", "PB-STRAP-002", "PB-RSV-001", "PB-PWR-SHORT-007"}
    has_flash_blocker = any(c.severity == "CRITICAL" and c.code in flash_blocker_codes for c in conflicts)
    flash_health: dict[str, Any] = {
        "status": "blocked" if has_flash_blocker else ("ready" if flash_channels else "minimal_module"),
        "channels": flash_channels,
        "usbc_connectors": usbc_connectors,
        "usbc_cc_status": usbc_cc_status,
        "reset_circuit_status": reset_circuit_status,
        "uart_bridge": detected_uart_bridge,
        "recommended_tool": rec_tool,
        "recommended_cmd": rec_cmd,
    }

    crit = sum(1 for c in conflicts if c.severity == "CRITICAL")
    warn = sum(1 for c in conflicts if c.severity == "WARNING")
    passed = crit == 0
    summary = (
        f"全部检查通过（0 个致命冲突，{warn} 个提示），通电与烧录通道核验就绪，可安全生成固件并进入烧录闭环。"
        if passed
        else f"拦截到 {crit} 个致命软硬/通电/烧录冲突（{warn} 个警告），已阻断固件生成，请执行受控 ECO 修复后再编译烧录。"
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
        flash_health=flash_health,
        summary=summary,
    )
