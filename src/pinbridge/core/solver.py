from __future__ import annotations

import re
from collections import defaultdict
from typing import Any

from pinbridge.core.chips import (
    ChipRegistry,
    normalize_family,
    resolve_pin_name,
    resolve_pin_spec,
)
from pinbridge.core.models import (
    CheckReport,
    ConflictItem,
    EcoAction,
    SemanticNetlistIR,
)

POWER_NET_TOKENS = ("3V3", "3.3V", "VCC", "VDD", "DCDC", "LDO", "VSYS", "VIO", "VOUT", "1V8", "1.8V", "2V8", "2.8V")
GND_NET_TOKENS = ("GND", "VSS", "PGND", "AGND")
HIGH_VOLT_TOKENS = ("5V", "VBUS", "12V", "24V")
_CAP_DESIG_RE = re.compile(r"^C\d+", re.IGNORECASE)
_USBC_CONN_DESIG_RE = re.compile(r"^(?:USB|J|CN|CON|P|TYPEC)\d*", re.IGNORECASE)
_PD_CONTROLLER_TOKENS = ("FUSB30", "CH224", "TUSB32", "STUSB", "TPS258", "TPS659", "IP272", "SC200", "SW351", "LDR60", "HUSB23")
_CAP_VOLT_RE = re.compile(r"(?:^|[\s_/-])(4|6\.3|10|16|25|35|50|63|100)\s*V(?:$|[\s_/-])", re.IGNORECASE)
_OHM_VAL_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([kKmM]?)\s*[RΩrω]?\s*$")
_MILLIOHM_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*m\s*(?:R|Ω|ohm|ω)?\s*$")
_PKG_PREFIX_RE = re.compile(r"^(?:R)?(?:0201|0402|0603|0805|1206|1210|2512)[_\s-]+", re.IGNORECASE)
_PKG_SUFFIX_RE = re.compile(r"(?:[_\s]+(?:0201|0402|0603|0805|1206|1210|2512)|\s*[±+-]?\s*\d+(?:\.\d+)?%|\s*\d+/\d+\s*W|\s*\d+(?:\.\d+)?\s*m?W).*$", re.IGNORECASE)

# Known LDO voltage ratings: (token, vin_max_V, dropout_V, vout_hint_V_or_None)
_LDO_SPECS: tuple[tuple[str, float, float, float | None], ...] = (
    ("ME6211", 6.0, 0.25, None),
    ("XC6206", 6.0, 0.25, None),
    ("XC6204", 6.0, 0.25, None),
    ("SGM2019", 5.5, 0.25, None),
    ("AP2112", 6.0, 0.25, None),
    ("RT9013", 5.5, 0.25, None),
    ("RT9193", 5.5, 0.25, None),
    ("AMS1117", 15.0, 1.1, None),
    ("LM1117", 15.0, 1.1, None),
    ("HT7333", 12.0, 0.1, 3.3),
    ("ME6206", 6.5, 0.25, None),
)


def _parse_rail_voltage(net_name: str) -> float | None:
    """Infer nominal DC voltage from schematic power net names (+5V, +12V_IN, +3.3V, VBUS, DC12V, V5_USB, VBAT, etc.)."""
    u = (net_name or "").strip().upper()
    if not u or _is_gnd_net(u):
        return None
    # Match voltage tokens bounded by start/end or non-alphanumeric delimiters (+, _, -, /, space)
    b_l = r"(?:^|[^A-Z0-9])"
    b_r = r"(?:$|[^A-Z0-9])"
    if re.search(rf"{b_l}(?:DC|PWR|VCC|VIN|USB|SYS|V)?24V0?{b_r}|{b_l}V24{b_r}", u):
        return 24.0
    if re.search(rf"{b_l}(?:DC|PWR|VCC|VIN|USB|SYS|V)?12V0?{b_r}|{b_l}V12{b_r}", u):
        return 12.0
    if re.search(rf"{b_l}(?:DC|PWR|VCC|VIN|USB|SYS|V)?9V0?{b_r}|{b_l}V9{b_r}", u):
        return 9.0
    if re.search(rf"{b_l}(?:DC|PWR|VCC|VIN|USB|SYS|V)?(?:5V0?|5\.0V){b_r}|{b_l}(?:VBUS|V5){b_r}", u):
        return 5.0
    if re.search(rf"{b_l}(?:DC|PWR|VCC|VIN|V)?(?:4V2|4\.2V){b_r}", u):
        return 4.2
    if re.search(rf"{b_l}VBAT{b_r}", u):
        return 3.7
    if re.search(rf"{b_l}(?:DC|PWR|VCC|VIN|V)?(?:3V3|3\.3V){b_r}|{b_l}V3V3{b_r}", u):
        return 3.3
    if re.search(rf"{b_l}(?:DC|PWR|VCC|VIN|V)?(?:2V8|2\.8V){b_r}", u):
        return 2.8
    if re.search(rf"{b_l}(?:DC|PWR|VCC|VIN|V)?(?:1V8|1\.8V){b_r}", u):
        return 1.8
    return None


def _parse_ohms(val_str: str) -> float | None:
    raw = (val_str or "").strip()
    if not raw:
        return None
    # Strip common package prefix/suffix & tolerance/wattage annotations (e.g. "10k±1%", "5.1K_0402", "R0402_10K")
    s = _PKG_PREFIX_RE.sub("", raw)
    s = _PKG_SUFFIX_RE.sub("", s).strip()
    if not s:
        return None
    # Reject obvious capacitor/inductor values (e.g. 100nF, 10uF, 22pF, 4.7uH)
    if re.search(r"(?:PF|NF|UF|MF|UH|NH|MH|HZ)$", s, re.IGNORECASE):
        return None
    # Handle explicit lowercase milliohms BEFORE uppercasing ("100mR", "50mΩ", "100m")
    m_milli = _MILLIOHM_RE.match(s)
    if m_milli:
        return float(m_milli.group(1)) * 1e-3
    # Handle leading-R milliohm notation like "R10" (0.1Ω), "R05" (0.05Ω), "R0" (0Ω)
    m_lead_r = re.match(r"^[rR](\d+)$", s)
    if m_lead_r:
        digits = m_lead_r.group(1)
        return 0.0 if int(digits) == 0 else float(f"0.{digits}")
    # Handle European notation like 4K7, 5K1, 2R2, 0R0, 10R0, 1M5
    m_eu = re.match(r"^(\d+)[kK](\d+)$", s)
    if m_eu:
        return float(f"{m_eu.group(1)}.{m_eu.group(2)}") * 1000.0
    m_eur = re.match(r"^(\d+)[rRΩω](\d+)$", s)
    if m_eur:
        return float(f"{m_eur.group(1)}.{m_eur.group(2)}")
    m_eum = re.match(r"^(\d+)M(\d+)$", s)
    if m_eum:
        return float(f"{m_eum.group(1)}.{m_eum.group(2)}") * 1_000_000.0
    m = _OHM_VAL_RE.match(s)
    if not m:
        return None
    num = float(m.group(1))
    unit = m.group(2)
    if unit in ("k", "K"):
        return num * 1000.0
    if unit == "M":
        return num * 1_000_000.0
    if unit == "m":
        return num * 1e-3
    return num


def _resistor_ohms(comp: Any) -> float | None:
    """Parse a resistor value (value field first, then DeviceName fallback) treating DNP/empty/NC as unpopulated."""
    for raw in (getattr(comp, "value", "") or "", getattr(comp, "device_name", "") or ""):
        val_s = raw.strip()
        if not val_s:
            continue
        val_up = val_s.upper()
        if any(tok in val_up for tok in ("DNP", "DNI", "NOT_MOUNT", "NO_FIT", "EMPTY")) or val_up in ("NC", "NM"):
            return None
        ohms = _parse_ohms(val_s)
        if ohms is not None:
            return ohms
    return None


def _parse_ldo_fixed_output(dev_u: str) -> float | None:
    """Extract fixed output voltage from common LDO part numbers (AP2112K-1.8, AMS1117-3.3, XC6206P332, ME6211C33)."""
    u = (dev_u or "").upper()
    m = re.search(r"[-_](\d+(?:\.\d+)?)V?(?:$|[-_/])", u)
    if m:
        v = float(m.group(1))
        if 0.8 <= v <= 6.0:
            return v
    m = re.search(r"P(\d)(\d)2", u)
    if m:
        v = float(f"{m.group(1)}.{m.group(2)}")
        if 0.8 <= v <= 6.0:
            return v
    m = re.search(r"(?:C|K)(\d{2})(?:M|$|[-_/])", u)
    if m:
        v = float(f"{m.group(1)[0]}.{m.group(1)[1]}")
        if 0.8 <= v <= 6.0:
            return v
    return None


def _is_power_net(net: str, extra_vdd_nets: set[str] | None = None) -> bool:
    if extra_vdd_nets and net in extra_vdd_nets:
        return True
    u = (net or "").strip().upper().lstrip("+")
    if not u or _is_gnd_net(u):
        return False
    if _is_5v_net(net):
        return False
    return any(t == u or u.startswith(t) or u.endswith(f"_{t}") or f"_{t}_" in u for t in POWER_NET_TOKENS)


def _is_gnd_net(net: str) -> bool:
    u = (net or "").strip().upper()
    return any(t == u or u.startswith(t) for t in GND_NET_TOKENS)


def _is_5v_net(net: str) -> bool:
    v = _parse_rail_voltage(net)
    if v is not None and v >= 4.5:
        return True
    u = (net or "").strip().upper().lstrip("+")
    return any(t == u or u.startswith(t) or u.endswith(f"_{t}") or f"_{t}_" in u for t in HIGH_VOLT_TOKENS)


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
        # Traverse 1-hop 0R..100R series isolation/jumper resistors (e.g. 0R, 0R0, 4R7, 22R±1%, 100mR)
        for comp in ir.components:
            if comp.role != "resistor":
                continue
            vals = list(comp.pins.values())
            ohms = _parse_ohms(comp.value or "")
            if net_name in vals and ohms is not None and 0.0 <= ohms <= 100.0:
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
    req = required_func.upper()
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
        max_ma = spec.get("max_ma")
        if isinstance(max_ma, (int, float)) and not isinstance(max_ma, bool) and max_ma <= 5:
            continue
        notes = str(spec.get("notes") or "")
        if re.search(r"(禁止|上限|后备|弱电流)", notes):
            continue
        funcs = [f.upper() for f in spec.get("functions", [])]
        if any(f in ("USB_DN", "USB_DP", "UART0_TX", "UART0_RX", "SWDIO", "SWCLK") for f in funcs):
            continue
        if req == "GPIO":
            if "GPIO" in funcs:
                return pin_name
        elif req == "I2C":
            if "I2C" in funcs:
                return pin_name
        elif req == "SPI":
            if "SPI" in funcs:
                return pin_name
        elif req == "UART":
            if "UART" in funcs:
                return pin_name
        elif req in funcs:
            return pin_name
    return None


def _audit_board_level_feasibility(
    ir: SemanticNetlistIR,
    conflicts: list[ConflictItem],
    eco_plan: list[EcoAction],
    eco_idx: int,
    vdd_nets: set[str],
    mcu_pins_by_net: dict[str, list[str]],
    chip_family: str = "",
    chip_data: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Run board-level electrical feasibility & derating rules (Rules 9, 13, 14, 15, 16).

    Works seamlessly on BOTH full MCU boards AND standalone expansion / USB-UART / power boards!
    """
    # Rule 9: USB Type-C CC1 / CC2 5.1kΩ Pull-Down Audit
    active_cc_ic_nets: set[str] = set()
    for comp in ir.components:
        dev_u = comp.device_name.upper()
        is_ic_desig = bool(re.match(r"^U\d+", comp.designator, re.IGNORECASE))
        if is_ic_desig or any(tok in dev_u for tok in _PD_CONTROLLER_TOKENS):
            for kp, np in comp.pins.items():
                if (kp.upper() in ("CC1", "CC2") or kp.upper().startswith(("CC1_", "CC2_"))) and np and not np.upper().startswith("NC"):
                    active_cc_ic_nets.add(np)

    usbc_cc_status = "na"
    usbc_cc_role = "unknown"
    usbc_connectors: list[str] = []
    for comp in ir.components:
        dev_u = comp.device_name.upper()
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
        bad_cc_details: list[str] = []
        pin_roles: list[str] = []
        for cp in sorted(cc_pins):
            cnet = comp.pins.get(cp, "")
            if not cnet or cnet.upper().startswith("NC"):
                missing_cc.append((cp, cnet or "NC"))
                continue
            if _is_gnd_net(cnet):
                missing_cc.append((cp, cnet))
                bad_cc_details.append(f"{cp} 直连地 {cnet}（0Ω 短路，非 5.1kΩ）")
                continue
            cc_nets_seen.append((cp, cnet))
            if cnet in active_cc_ic_nets:
                pin_roles.append("active_pd")
                continue
            rd_entries: list[tuple[str, float | None, str]] = []
            rp_entries: list[tuple[str, float | None, str, str]] = []
            for r_comp in ir.components:
                if r_comp.role != "resistor":
                    continue
                r_vals = [n for n in r_comp.pins.values() if n]
                if cnet not in r_vals:
                    continue
                ohms = _resistor_ohms(r_comp)
                val_s = (r_comp.value or "").strip()
                for other_net in r_vals:
                    if other_net == cnet:
                        continue
                    if _is_gnd_net(other_net):
                        rd_entries.append((r_comp.designator, ohms, val_s))
                    elif _is_5v_net(other_net) or _is_power_net(other_net, vdd_nets):
                        rp_entries.append((r_comp.designator, ohms, val_s, other_net))
            rd_ohms = [o for _, o, _ in rd_entries if o is not None and o > 0]
            has_short_rd = any(o is not None and o < 100.0 for _, o, _ in rd_entries)
            eff_rd = (1.0 / sum(1.0 / o for o in rd_ohms)) if rd_ohms else None
            rd_ok = eff_rd is not None and 4500.0 <= eff_rd <= 5600.0 and not has_short_rd
            rp_ohms = [o for _, o, _, _ in rp_entries if o is not None and 8000.0 <= o <= 80000.0]
            source_ok = not rd_entries and bool(rp_ohms)
            if rd_ok:
                pin_roles.append("sink")
            elif source_ok:
                pin_roles.append("source")
            else:
                missing_cc.append((cp, cnet))
                if has_short_rd:
                    bad_cc_details.append(f"{cp}({cnet}) 对地短路(<100Ω)")
                elif eff_rd is not None:
                    bad_cc_details.append(f"{cp}({cnet}) 并联等效 Rd={eff_rd:.0f}Ω 不合规（Sink 须为独立 5.1kΩ）")
                elif rp_entries and not rd_entries:
                    bad_cc_details.append(f"{cp}({cnet}) 上拉阻值非 56k/22k/10k 规范范围")
                elif rd_entries:
                    vals_desc = ", ".join(f"{d}={v or '空值/未标阻值'}" for d, _, v in rd_entries)
                    bad_cc_details.append(f"{cp}({cnet}) 下拉阻值异常({vals_desc}，规范须为独立 5.1kΩ)")
                else:
                    bad_cc_details.append(f"{cp}({cnet}) 无合规对地 Rd 下拉")
        if pin_roles and all(r == "source" for r in pin_roles):
            # Fixed Source (Rp pull-up on both CC pins) must NOT be asked to add Sink Rd.
            if usbc_cc_status in ("na", "ok"):
                usbc_cc_status = "source_ok"
                usbc_cc_role = "source"
            continue
        if missing_cc:
            usbc_cc_status = "missing_5k1"
            if usbc_cc_role == "unknown":
                usbc_cc_role = "sink"
            miss_desc = ", ".join(f"{p}({n})" for p, n in missing_cc)
            extra_reason = f"（异常明细：{'; '.join(bad_cc_details)}）" if bad_cc_details else ""
            first_eco: EcoAction | None = None
            for cp_name, cc_net in missing_cc:
                target_net = cc_net if (cc_net and not cc_net.upper().startswith("NC") and not _is_gnd_net(cc_net)) else f"{comp.designator}_{cp_name}"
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
                    title=f"USB Type-C {comp.designator} 的 CC 引脚缺失合规 5.1kΩ 对地下拉电阻（C-to-C 线插电无供电）",
                    designator=comp.designator,
                    mcu_pin=None,
                    net_name=missing_cc[0][1],
                    detail=f"检测到 Type-C 接口 {comp.designator} 的 {miss_desc} 未接合规对地 5.1kΩ 下拉电阻{extra_reason}。使用双头 C-to-C 数据线接电脑或 PD 充电器时，供电端无法识别受电设备（Rd），板卡将输出 0V 完全无法通电！",
                    datasheet_ref="USB Type-C Spec R2.1 §4.5.1 (UFP Sink Rd = 5.1kΩ ±1% independently on CC1 & CC2; parallel Rd invalid)",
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
            usbc_cc_role = "sink"

    # Rule 13: LDO / Regulator Input Over-Voltage, Dropout, Fixed-Output & EN Bias Check
    ldos_checked = 0
    ldo_checks: list[dict[str, Any]] = []
    for comp in ir.components:
        dev_u = comp.device_name.upper()
        matched_spec = next((sp for sp in _LDO_SPECS if sp[0] in dev_u), None)
        if not matched_spec:
            continue
        ldos_checked += 1
        tok, vin_max, dropout, vout_hint = matched_spec
        vin_net = next((n for p, n in comp.pins.items() if p.upper() in ("VIN", "IN", "VI", "VDD_IN")), "")
        vout_net = next((n for p, n in comp.pins.items() if p.upper() in ("VOUT", "OUT", "VO")), "")
        en_pin = next((p for p in comp.pins if p.upper() in ("EN", "ENABLE", "SHDN", "CE")), None)
        en_net = comp.pins.get(en_pin, "") if en_pin else None
        v_in = _parse_rail_voltage(vin_net)
        vout_net_v = _parse_rail_voltage(vout_net)
        fixed_out = _parse_ldo_fixed_output(dev_u)
        v_out = vout_net_v or fixed_out or vout_hint or (3.3 if ("3.3" in dev_u or "33" in dev_u) else None)
        ldo_status = "ok"
        if v_in is not None and v_in > vin_max:
            ldo_status = "overvoltage"
            conflicts.append(
                ConflictItem(
                    code="PB-LDO-VIN-013",
                    severity="CRITICAL",
                    title=f"稳压芯片 {comp.designator}({comp.device_name}) 输入过压（{vin_net}≈{v_in:g}V > 上限 {vin_max:g}V，通电必烧！）",
                    designator=comp.designator,
                    net_name=vin_net,
                    detail=f"{tok} 系列 LDO 最大允许输入电压仅 {vin_max:g}V，但 VIN 引脚接入了高压供电轨 {vin_net}（≈{v_in:g}V），上电瞬间将击穿稳压芯片并可能串烧后级主控！请改用宽压 DC-DC 降压芯片（如 MP2315 / TPS5430 / XL1509）或降低输入轨电压。",
                    datasheet_ref=f"{tok} LDO Absolute Maximum Ratings (Vin_max = {vin_max:g}V)",
                )
            )
        elif v_in is not None and v_out is not None and v_in < (v_out + dropout - 0.05):
            ldo_status = "dropout"
            conflicts.append(
                ConflictItem(
                    code="PB-LDO-VIN-013",
                    severity="CRITICAL",
                    title=f"稳压芯片 {comp.designator}({comp.device_name}) 输入压差不足（{vin_net}≈{v_in:g}V 无法稳出 {v_out:g}V）",
                    designator=comp.designator,
                    net_name=vin_net,
                    detail=f"{tok} 压差至少需 {dropout:g}V，稳压输出 {v_out:g}V 要求输入电压 ≥ {v_out + dropout:.2f}V，但当前 VIN 仅接 {vin_net}（≈{v_in:g}V），实板将严重掉压导致主控反复欠压重启！",
                    datasheet_ref=f"{tok} Dropout Voltage Spec (Vdo >= {dropout:g}V)",
                )
            )
        if fixed_out is not None and vout_net_v is not None and abs(vout_net_v - fixed_out) > 0.15:
            ldo_status = "output_mismatch"
            conflicts.append(
                ConflictItem(
                    code="PB-LDO-VIN-013",
                    severity="CRITICAL",
                    title=f"稳压芯片 {comp.designator}({comp.device_name}) 固定输出 {fixed_out:g}V 与输出网络 {vout_net} 标称 {vout_net_v:g}V 不符",
                    designator=comp.designator,
                    net_name=vout_net,
                    detail=f"{comp.designator}({comp.device_name}) 为固定 {fixed_out:g}V 输出版本，但原理图将其 VOUT 接到标称 {vout_net_v:g}V 的网络 {vout_net}，无法得到所声称的电源电压！请更换为对应固定电压型号或改用可调版本并按分压电阻设定。",
                    datasheet_ref=f"{tok} Fixed Output Voltage Option",
                )
            )
        if en_pin is not None:
            if not en_net or en_net.upper().startswith("NC"):
                if ldo_status == "ok":
                    ldo_status = "unknown"
            elif _is_gnd_net(en_net):
                ldo_status = "en_gnd"
                conflicts.append(
                    ConflictItem(
                        code="PB-LDO-VIN-013",
                        severity="CRITICAL",
                        title=f"稳压芯片 {comp.designator}({comp.device_name}) 的 EN 引脚接地（LDO 永久关闭，无输出）",
                        designator=comp.designator,
                        net_name=en_net,
                        detail=f"{comp.designator} 的使能脚 {en_pin} 直接接到地网络 {en_net}，LDO 将永久处于关断状态，输出轨无法建立！请将 EN 改接 VIN/上拉电阻或有效使能控制信号。",
                        datasheet_ref=f"{tok} EN Pin Active-High Enable Requirement",
                    )
                )
            else:
                en_pullups, en_pulldowns, _ = _find_pull_resistors(ir, en_net, extra_vdd_nets=vdd_nets)
                comp_lookup = {c.designator: c for c in ir.components}
                strong_pd = [
                    d for d in en_pulldowns if (rc := comp_lookup.get(d)) is None or (_resistor_ohms(rc) or 0.0) < 100_000.0
                ]
                en_is_power = _is_power_net(en_net, vdd_nets) or _is_5v_net(en_net)
                if not (en_is_power or en_pullups) and strong_pd:
                    ldo_status = "en_gnd"
                    conflicts.append(
                        ConflictItem(
                            code="PB-LDO-VIN-013",
                            severity="CRITICAL",
                            title=f"稳压芯片 {comp.designator}({comp.device_name}) 的 EN 被强下拉到地（LDO 被关断）",
                            designator=comp.designator,
                            net_name=en_net,
                            detail=f"{comp.designator} 的使能脚 {en_pin} 通过 {', '.join(strong_pd)} 强下拉到地且无上拉/驱动，LDO 上电默认关闭，输出轨无法建立！请改为上拉至 VIN/3V3 或接入有效使能信号。",
                            datasheet_ref=f"{tok} EN Pin Active-High Enable Requirement",
                        )
                    )
                elif ldo_status == "ok" and not en_is_power and not en_pullups:
                    ldo_status = "unknown"
        if (v_in is None or v_out is None or not vin_net or not vout_net) and ldo_status == "ok":
            ldo_status = "unknown"
        ldo_checks.append(
            {
                "designator": comp.designator,
                "device": comp.device_name,
                "vin_net": vin_net,
                "vout_net": vout_net,
                "en_net": en_net,
                "fixed_vout": fixed_out,
                "status": ldo_status,
            }
        )

    # Rule 14: Discrete LED Missing Current-Limiting Resistor / Over-Current Burn Audit
    leds_checked = 0
    for comp in ir.components:
        dev_u = comp.device_name.upper()
        is_smart_led = any(k in dev_u for k in ("WS2812", "SK6812", "APA102", "NEOPIXEL", "ARGB", "LED_RGB"))
        if is_smart_led or len(comp.pins) != 2:
            continue
        if comp.role != "led" and not comp.designator.upper().startswith("LED"):
            continue
        leds_checked += 1
        p_nets = list(comp.pins.values())
        n1, n2 = p_nets[0], p_nets[1]
        if not n1 or not n2 or n1.upper().startswith("NC") or n2.upper().startswith("NC"):
            continue
        # Check if either side connects through a series resistor
        def _is_power_rail(nt: str) -> bool:
            return _is_power_net(nt, vdd_nets) or _is_5v_net(nt)

        def _is_direct_rail_or_gpio(nt: str) -> bool:
            return _is_gnd_net(nt) or _is_power_rail(nt) or nt in mcu_pins_by_net

        if _is_direct_rail_or_gpio(n1) and _is_direct_rail_or_gpio(n2):
            is_rail_short = (_is_power_rail(n1) and _is_gnd_net(n2)) or (_is_power_rail(n2) and _is_gnd_net(n1))
            conflicts.append(
                ConflictItem(
                    code="PB-LED-CUR-014",
                    severity="CRITICAL" if is_rail_short else "WARNING",
                    title=(
                        f"发光二极管 {comp.designator} 直连供电轨与地（缺失限流电阻，通电必烧灯！）"
                        if is_rail_short
                        else f"发光二极管 {comp.designator} 直连主控 GPIO（建议串联 330Ω–1kΩ 限流电阻）"
                    ),
                    designator=comp.designator,
                    net_name=f"{n1}/{n2}",
                    detail=f"普通 2 脚 LED {comp.designator}({comp.device_name}) 两端直接跨接在 {n1} 与 {n2} 之间，未检出串联限流电阻。建议串联 330Ω–2kΩ 限流电阻以防过流烧灯或损伤主控 GPIO 驱动口。",
                    datasheet_ref="LED Forward Current Limiting Guideline (I_f <= 10-20mA)",
                )
            )
        else:
            # Check if the series resistor on the intermediate net is dangerously tiny (< 47Ω)
            for mid_net in (n1, n2):
                if _is_direct_rail_or_gpio(mid_net):
                    continue
                for r_comp in ir.components:
                    if r_comp.role != "resistor" or mid_net not in r_comp.pins.values():
                        continue
                    ohms = _parse_ohms(r_comp.value)
                    if ohms is not None and ohms < 47.0:
                        conflicts.append(
                            ConflictItem(
                                code="PB-LED-CUR-014",
                                severity="CRITICAL",
                                title=f"发光二极管 {comp.designator} 限流电阻 {r_comp.designator}({r_comp.value}) 阻值过小（过流烧灯风险）",
                                designator=comp.designator,
                                net_name=mid_net,
                                detail=f"LED {comp.designator} 串联的限流电阻 {r_comp.designator} 仅 {ohms:g}Ω（< 47Ω），在 3.3V/5V 供电下电流将超过 30–100mA 导致烧灯或烧坏主控 GPIO！建议更换为 330Ω–2kΩ。",
                                datasheet_ref="LED Forward Current Limiting Guideline (R_series >= 100Ω)",
                            )
                        )
                        break

    # Rule 15: USB-UART Auto-Download Chip Engineering Feasibility Check (CH340E / CH340N lacks DTR#!)
    for comp in ir.components:
        dev_u = comp.device_name.upper()
        is_no_dtr_ch340 = any(tok in dev_u for tok in ("CH340E", "CH340N"))
        if not is_no_dtr_ch340:
            continue
        has_dtr_pin = any("DTR" in p.upper() for p in comp.pins)
        wants_autodl = chip_family == "esp32" or any("DTR" in n.upper() or "BOOT" in n.upper() for n in ir.nets)
        if not has_dtr_pin and wants_autodl:
            conflicts.append(
                ConflictItem(
                    code="PB-AUTODL-FEAS-015",
                    severity="WARNING",
                    title=f"工程可行性提示：{comp.designator}({comp.device_name}) 缺少 DTR# 引脚，无法实现免按键自动下载",
                    designator=comp.designator,
                    detail=f"{comp.device_name} 精简封装未引出 DTR# 脚（仅有 RTS#/TNOW），无法搭建 ESP32/ESP8266 经典的 DTR+RTS 一键自动下载复位电路。若需免按键自动烧录，建议换型为内置晶振且支持 DTR#+RTS# 的 CH340C / CH340X (LCSC C3035748, MSOP-10) / CH343P，或确保板卡预留物理 BOOT+EN 按键。",
                    datasheet_ref="WCH CH340E/CH340N vs CH340X/CH340C Pinout Comparison",
                )
            )

    # Rule 16: Power Rail Capacitor Voltage Derating Audit (physically computes exact DC voltage across cap!)
    caps_derate_checked = 0
    for comp in ir.components:
        if comp.role != "capacitor":
            continue
        m_v = _CAP_VOLT_RE.search(f"{comp.value or ''} {comp.device_name or ''}")
        if not m_v:
            continue
        v_rated = float(m_v.group(1))
        pin_nets = [n for n in comp.pins.values() if n]
        if len(pin_nets) < 2:
            continue
        has_gnd = any(_is_gnd_net(n) for n in pin_nets)
        rail_vols = [(n, _parse_rail_voltage(n)) for n in pin_nets if not _is_gnd_net(n)]
        rail_vols = [(n, v) for n, v in rail_vols if v is not None]
        if not rail_vols:
            continue
        if has_gnd:
            # Standard rail-to-GND bypass/bulk cap: DC stress equals the rail voltage
            max_rail, v_stress = max(rail_vols, key=lambda kv: kv[1])
        elif len(rail_vols) >= 2:
            # Inter-rail cap (e.g. 12V to 5V): DC stress equals differential |V_hi - V_lo|!
            hi_net, v_hi = max(rail_vols, key=lambda kv: kv[1])
            lo_net, v_lo = min(rail_vols, key=lambda kv: kv[1])
            v_stress = round(abs(v_hi - v_lo), 2)
            max_rail = f"{hi_net}↔{lo_net}"
        else:
            # One pin is a rail and the other is a floating/switching node (e.g. BST/SW) — skip to avoid false positives
            continue
        if v_stress <= 0:
            continue
        caps_derate_checked += 1
        if v_rated <= v_stress:
            conflicts.append(
                ConflictItem(
                    code="PB-CAP-DERATE-016",
                    severity="CRITICAL",
                    title=f"电容 {comp.designator} 耐压不足（额定 {v_rated:g}V ≤ {max_rail}≈{v_stress:g}V，通电必击穿冒烟！）",
                    designator=comp.designator,
                    net_name=max_rail,
                    detail=f"电容 {comp.designator}({comp.value or comp.device_name}) 额定耐压仅 {v_rated:g}V，但两端直流压差高达 {max_rail}（≈{v_stress:g}V），通电将直接击穿短路冒烟！请至少选用 ≥ {round(v_stress * 1.5)}V 耐压电容。",
                    datasheet_ref="MLCC Voltage Derating Standard (>= 1.5x–2.0x nominal rail voltage)",
                )
            )
        elif v_stress >= 5.0 and v_rated < v_stress * 1.5:
            conflicts.append(
                ConflictItem(
                    code="PB-CAP-DERATE-016",
                    severity="WARNING",
                    title=f"电容 {comp.designator} 高压轨耐压降额余量不足（{max_rail}≈{v_stress:g}V 使用 {v_rated:g}V 电容）",
                    designator=comp.designator,
                    net_name=max_rail,
                    detail=f"在 {max_rail}（≈{v_stress:g}V）直流压差下使用 {v_rated:g}V 贴片电容安全余量低于 1.5×，直流偏置会导致有效容值大幅衰减并增加浪涌击穿风险。建议升级至 ≥ {round(v_stress * 1.5)}V（如 10V/25V/50V）。",
                    datasheet_ref="MLCC Voltage Derating Standard (>= 1.5x nominal rail voltage)",
                )
            )

    # Rule 17: Wi-Fi / RF High-Peak MCU paired with Low-Current LDO (Brownout Reboot Trap!)
    _LOW_CUR_LDO_MA: dict[str, int] = {
        "XC6206": 200,
        "ME6206": 250,
        "HT7333": 250,
        "LP2985": 150,
        "ME6209": 250,
        "ME6211": 300,
    }
    _HIGH_CUR_REG_TOKENS = ("AMS1117", "LM1117", "AP2112", "ME6217", "ME6231", "SY8089", "SY8088", "MP1584", "MP2315", "TPS54", "TPS62", "ETA34", "RT9080", "JW50", "SGM2036", "TMI32", "ETA14", "AXP")
    if chip_family in ("esp32", "esp8266"):
        has_high_cur_reg = any(
            any(tok in comp.device_name.upper() for tok in _HIGH_CUR_REG_TOKENS)
            for comp in ir.components
        )
        if not has_high_cur_reg:
            for comp in ir.components:
                dev_u = comp.device_name.upper()
                low_ma = next((ma for k, ma in _LOW_CUR_LDO_MA.items() if k in dev_u), None)
                if low_ma is None:
                    continue
                if any(_is_power_net(n, vdd_nets) and (_parse_rail_voltage(n) or 3.3) <= 3.6 for n in comp.pins.values()):
                    conflicts.append(
                        ConflictItem(
                            code="PB-LDO-CUR-017",
                            severity="WARNING",
                            title=f"射频主控供电裕量不足：{comp.designator}({comp.device_name}) 最大仅 {low_ma}mA，Wi-Fi 发射易触发 Brownout 重启",
                            designator=comp.designator,
                            detail=f"ESP32/ESP8266 在 Wi-Fi/BLE 射频瞬态发射时峰值电流可达 350–500mA，而 {comp.designator}({comp.device_name}) 额定输出仅 {low_ma}mA，回板后极易反复触发 `Brownout detector was triggered`。建议更换为 ≥500mA LDO（如 AP2112K-3.3 / AMS1117-3.3 / ME6217C33）或同步降压 DC-DC（SY8089）。",
                            datasheet_ref="Espressif Hardware Design Guidelines (3.3V Power Supply >= 500mA)",
                        )
                    )
                    break

    # Rule 18: CH340 / CH343 V3 Pin Power Trap (V3 shorted to 5V fries chip; 3.3V VCC with floating V3 fails USB!)
    for comp in ir.components:
        dev_u = comp.device_name.upper()
        if not any(tok in dev_u for tok in ("CH340", "CH341", "CH343")):
            continue
        v3_net = next((n for p, n in comp.pins.items() if p.upper().strip() == "V3"), None)
        vcc_net = next((n for p, n in comp.pins.items() if p.upper().strip() in ("VCC", "VDD", "VDD5")), None)
        if not v3_net:
            continue
        v3_v = _parse_rail_voltage(v3_net)
        vcc_v = _parse_rail_voltage(vcc_net) if vcc_net else None
        if v3_v is not None and v3_v >= 4.5:
            conflicts.append(
                ConflictItem(
                    code="PB-CH340-V3-018",
                    severity="CRITICAL",
                    title=f"串口芯片 {comp.designator}({comp.device_name}) 的 V3 引脚误接 5V（通电必烧芯片！）",
                    designator=comp.designator,
                    net_name=v3_net,
                    detail=f"CH340/CH343 的 V3 引脚为内部 3.3V 稳压输出端，当 VCC=5V 时 V3 必须仅通过 0.1uF 电容接地，严禁直接接到 {v3_net}（≈{v3_v:g}V）电源轨！否则上电瞬间击穿内部稳压器。",
                    datasheet_ref="WCH CH340/CH343 Datasheet (V3 Pin: 0.1uF to GND at 5V, tie to 3V3 at 3.3V)",
                )
            )
        elif vcc_v is not None and 2.8 <= vcc_v <= 3.6:
            # At 3.3V VCC, V3 MUST be tied to 3.3V rail (not floating single-pin net)
            is_v3_floating = v3_net.upper().startswith("NC") or (len(ir.nets.get(v3_net, [])) <= 1 and not _is_power_net(v3_net, vdd_nets))
            if is_v3_floating:
                conflicts.append(
                    ConflictItem(
                        code="PB-CH340-V3-018",
                        severity="CRITICAL",
                        title=f"串口芯片 {comp.designator}({comp.device_name}) 3.3V 供电时 V3 引脚悬空（USB 无法枚举！）",
                        designator=comp.designator,
                        net_name=v3_net,
                        detail=f"检测到 {comp.designator} 的电源脚接在 {vcc_net}（3.3V），但 V3 引脚（{v3_net}）未与 3.3V 短接。WCH 数据手册规定 3.3V 供电时 V3 必须直连 3.3V，否则插电脑无法识别串口。",
                        datasheet_ref="WCH CH340/CH343 Datasheet (3.3V Operation requires V3 tied to VCC)",
                    )
                )

    # Rule 19: USB D+ / D- Differential Pair Swap Detection (even across 22Ω/33Ω series damping resistors!)
    def _expand_1hop_resistor_nets(start_net: str) -> set[str]:
        out = {start_net}
        for r_comp in ir.components:
            if r_comp.role != "resistor":
                continue
            vals = list(r_comp.pins.values())
            if start_net in vals:
                ohms = _parse_ohms(r_comp.value)
                if ohms is None or ohms <= 100.0:
                    for other in vals:
                        if other and not _is_gnd_net(other) and not _is_power_net(other, vdd_nets):
                            out.add(other)
        return out

    usb_dp_nets: dict[str, str] = {}  # expanded_net -> usb_designator
    usb_dm_nets: dict[str, str] = {}
    for comp in ir.components:
        is_usb_conn = comp.role == "connector" or comp.designator.upper().startswith("USB")
        if not is_usb_conn:
            continue
        for p, n in comp.pins.items():
            if not n or n.upper().startswith("NC") or _is_gnd_net(n) or _is_power_net(n, vdd_nets):
                continue
            pu = p.upper().strip()
            if pu in ("D+", "DP", "D1+", "D2+", "DP1", "DP2", "USB_DP", "UD+"):
                for en in _expand_1hop_resistor_nets(n):
                    usb_dp_nets[en] = comp.designator
            elif pu in ("D-", "DM", "DN", "D1-", "D2-", "DM1", "DM2", "DN1", "DN2", "USB_DM", "USB_DN", "UD-"):
                for en in _expand_1hop_resistor_nets(n):
                    usb_dm_nets[en] = comp.designator

    if usb_dp_nets or usb_dm_nets:
        swapped_reported: set[str] = set()
        for comp in ir.components:
            if comp.role == "connector" or comp.designator.upper().startswith("USB"):
                continue
            if comp.role not in ("mcu", "peripheral", "other"):
                continue
            for p, n in comp.pins.items():
                if not n or n.upper().startswith("NC"):
                    continue
                pu = p.upper()
                pin_spec = resolve_pin_spec(chip_data, p) if comp.designator == ir.mcu_designator else None
                pin_funcs = {str(f).upper() for f in (pin_spec or {}).get("functions", [])}
                is_ic_dp = bool(pin_funcs & {"USB_DP", "USB_DP1", "USB_DP2", "USB_D+", "UD+"}) or bool(
                    re.search(r"(?:^|[/_\s])(UD\+|USB\d*_?DP|USB\d*_?D\+|DP|D\+)(?:$|[/_\s])", pu)
                )
                is_ic_dm = bool(
                    pin_funcs & {"USB_DN", "USB_DM", "USB_DN1", "USB_DN2", "USB_DM1", "USB_DM2", "USB_D-", "UD-"}
                ) or bool(re.search(r"(?:^|[/_\s])(UD-|USB\d*_?DM|USB\d*_?DN|USB\d*_?D-|DM|DN|D-)(?:$|[/_\s])", pu))
                if is_ic_dp and n in usb_dm_nets and comp.designator not in swapped_reported:
                    swapped_reported.add(comp.designator)
                    conflicts.append(
                        ConflictItem(
                            code="PB-USB-DPDM-019",
                            severity="CRITICAL",
                            title=f"USB 差分线 D+/D- 接反：{usb_dm_nets[n]} 的 D- 误连至 {comp.designator}.{p}（电脑必报未知 USB 设备！）",
                            designator=comp.designator,
                            net_name=n,
                            detail=f"检测到 USB 接口 {usb_dm_nets[n]} 的 D- 网络跨接到了芯片 {comp.designator} 的正差分脚 {p}（网络 {n}），D+ 与 D- 交叉接反会导致电脑完全无法识别 USB 烧录口或串口！请改为 D+→D+、D-→D-。",
                            datasheet_ref="USB 2.0 Specification (D+ / D- Polarity Integrity)",
                        )
                    )
                elif is_ic_dm and n in usb_dp_nets and comp.designator not in swapped_reported:
                    swapped_reported.add(comp.designator)
                    conflicts.append(
                        ConflictItem(
                            code="PB-USB-DPDM-019",
                            severity="CRITICAL",
                            title=f"USB 差分线 D+/D- 接反：{usb_dp_nets[n]} 的 D+ 误连至 {comp.designator}.{p}（电脑必报未知 USB 设备！）",
                            designator=comp.designator,
                            net_name=n,
                            detail=f"检测到 USB 接口 {usb_dp_nets[n]} 的 D+ 网络跨接到了芯片 {comp.designator} 的负差分脚 {p}（网络 {n}），D+ 与 D- 交叉接反会导致电脑完全无法识别 USB 烧录口或串口！请改为 D+→D+、D-→D-。",
                            datasheet_ref="USB 2.0 Specification (D+ / D- Polarity Integrity)",
                        )
                    )

    return eco_idx, {
        "usbc_connectors": usbc_connectors,
        "usbc_cc_status": usbc_cc_status,
        "usbc_cc_role": usbc_cc_role,
        "ldos_checked": ldos_checked,
        "ldo_checks": ldo_checks,
        "leds_checked": leds_checked,
        "caps_derate_checked": caps_derate_checked,
    }


def check_hardware_conflicts(
    ir: SemanticNetlistIR,
    registry: ChipRegistry | None = None,
) -> CheckReport:
    """Deterministic hardware-software electrical, flashing & engineering feasibility checker (20 rules)."""
    reg = registry or ChipRegistry()
    conflicts: list[ConflictItem] = []
    eco_plan: list[EcoAction] = []
    eco_idx = 1

    chip_data = reg.resolve(ir.mcu_chip)
    if not ir.mcu_designator or not chip_data:
        # Support standalone expansion / USB-UART / power / external-module boards cleanly while preserving PB-MCU-000!
        has_board_circuitry = len(ir.components) > 0 and any(
            c.role in ("connector", "led", "power", "resistor", "capacitor", "peripheral")
            or any(k in c.device_name.upper() for k in ("TYPE-C", "USB", "CH340", "CP210", "AMS1117", "ME6211", "XC6206"))
            for c in ir.components
        )
        if has_board_circuitry and not ir.mcu_chip:
            conflicts.append(
                ConflictItem(
                    code="PB-MCU-000",
                    severity="INFO",
                    title="独立扩展板 / 外部模块板模式（未含库内主控，已自动执行板级电源/Type-C/LDO/LED/USB 体检）",
                    designator="BOARD",
                    detail="当前图纸未包含 PinBridge 芯片库内主控 MCU（如纯接口扩展板、电源子板或第三方模块底板），已自动切换为板级工程可行性体检模式（核查 Type-C CC 5.1kΩ、LDO 耐压、LED 限流、CH340 V3/自动下载、USB D+/D- 与电容降额）。",
                )
            )
        else:
            conflicts.append(
                ConflictItem(
                    code="PB-MCU-000",
                    severity="CRITICAL",
                    title="未识别到受支持的主控芯片",
                    designator=ir.mcu_designator or "UNKNOWN",
                    detail=f"工程中主控 `{ir.mcu_chip}` 未在 chips/ 约束库中注册，请补充对应芯片 JSON 约束。",
                )
            )
        eco_idx, b_meta = _audit_board_level_feasibility(ir, conflicts, eco_plan, eco_idx, set(), {}, "")
        crit = sum(1 for c in conflicts if c.severity == "CRITICAL")
        warn = sum(1 for c in conflicts if c.severity == "WARNING")
        passed = crit == 0
        return CheckReport(
            project_name=ir.project_name,
            mcu_chip=ir.mcu_chip,
            passed=passed,
            critical_count=crit,
            warning_count=warn,
            conflicts=conflicts,
            eco_plan=eco_plan,
            flash_health={
                "status": "blocked" if not passed else ("ready" if b_meta["usbc_cc_status"] == "ok" else "expansion_board"),
                "channels": [],
                "usbc_connectors": b_meta["usbc_connectors"],
                "usbc_cc_status": b_meta["usbc_cc_status"],
                "reset_circuit_status": "na",
                "uart_bridge": None,
                "recommended_tool": "板级硬件体检（无主控）",
                "recommended_cmd": "—",
            },
            summary=(
                f"板级工程可行性体检通过（0 致命冲突，{warn} 条提示，已核验 Type-C CC / LDO / LED / 电容降额）。"
                if passed
                else f"拦截到 {crit} 项致命板级/主控问题（{warn} 条警告），请先处理后再打样。"
            ),
        )

    mcu_comp = next(c for c in ir.components if c.designator == ir.mcu_designator)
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

    # Rule 0: Fixed-mux I2C/SPI alternate-function same-instance validation (when chip JSON provides bus_roles)
    def _role_variants_for(chip_obj: dict[str, Any], bus_type: str, inst: str) -> list[dict[str, str]]:
        raw = ((chip_obj.get("bus_remap_variants") or {}).get(bus_type) or {}).get(inst)
        if not isinstance(raw, list):
            return []
        return [{str(k).upper(): str(v) for k, v in item.items()} for item in raw if isinstance(item, dict)]

    fixed_mux_family = normalize_family(chip_data.get("family"))
    if fixed_mux_family in ("stm32", "ch32v", "rp2040"):
        for pb in ir.peripherals:
            bt = str(pb.bus_type).upper()
            if bt not in ("I2C", "SPI"):
                continue
            role_instances = (chip_data.get("bus_roles") or {}).get(bt) or {}
            if not isinstance(role_instances, dict) or not role_instances:
                continue
            required_roles: list[tuple[str, str]] = []
            for sig in pb.signal_to_mcu_pin:
                su = sig.upper()
                if bt == "I2C":
                    if "SDA" in su:
                        required_roles.append((sig, "SDA"))
                    elif "SCL" in su:
                        required_roles.append((sig, "SCL"))
                else:
                    if "SCLK" in su or "SCK" in su:
                        required_roles.append((sig, "SCLK"))
                    elif "MOSI" in su:
                        required_roles.append((sig, "MOSI"))
                    elif "MISO" in su:
                        required_roles.append((sig, "MISO"))
            if len(required_roles) < 2:
                continue
            matched_instance = False
            for inst, roles in role_instances.items():
                if not isinstance(roles, dict):
                    continue
                variants = _role_variants_for(chip_data, bt, inst)
                if variants:
                    for variant in variants:
                        if all(
                            variant.get(role) == pb.signal_to_mcu_pin.get(sig)
                            for sig, role in required_roles
                        ):
                            matched_instance = True
                            break
                elif all(
                    pb.signal_to_mcu_pin.get(sig) in [str(x) for x in roles.get(role, [])]
                    for sig, role in required_roles
                ):
                    matched_instance = True
                if matched_instance:
                    break
            if not matched_instance:
                role_desc = ", ".join(f"{sig}→{role}" for sig, role in required_roles)
                pin_desc = ", ".join(f"{sig}={pb.signal_to_mcu_pin.get(sig)}" for sig, _ in required_roles)
                conflicts.append(
                    ConflictItem(
                        code="PB-AF-021",
                        severity="CRITICAL",
                        title=f"外设 {pb.designator} 的 {bt} 引脚未匹配目标芯片同一外设实例的复用角色（{pin_desc}）",
                        designator=pb.designator,
                        net_name=next(iter(pb.signal_to_net.values()), None),
                        detail=(
                            f"目标芯片 {ir.mcu_chip} 的 {bt} 外设要求同实例角色配对（{role_desc}，含原子重映射组合）；"
                            f"当前原理图连线为 {pin_desc}，不在任何同一实例/重映射组合内。请改用数据手册同实例复用脚，避免角色错位。"
                        ),
                        datasheet_ref=ds_ref,
                    )
                )

    # Rule 1: Reserved / Flash / SWD / Input-Only pin misuse
    comp_role_by_desig = {c.designator: c.role for c in ir.components}
    comp_dev_by_desig = {c.designator: c.device_name for c in ir.components}
    for mpin, net in mcu_comp.pins.items():
        spec = resolve_pin_spec(chip_data, mpin)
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

            def _usage_input_safe(usage: tuple[str, str, str, str]) -> bool:
                u_desig, u_bus, u_net, u_sig = usage
                bus_up = u_bus.upper()
                sig_up = (u_sig or "").upper()
                dev_up = (comp_dev_by_desig.get(u_desig) or "").upper()
                if bus_up == "ADC":
                    return True
                if bus_up == "UART":
                    # Device-side TXD/TX drives the MCU RX input: input-only pin is legal here.
                    return ("TX" in sig_up and "RX" not in sig_up) or sig_up in ("TXD", "TX", "TXO", "UART_TX")
                if bus_up in ("GPIO", "OTHER"):
                    sig_net_blob = f"{sig_up} {u_net.upper()}"
                    if any(
                        tok in sig_net_blob
                        for tok in ("KEY", "BTN", "BUTTON", "IRQ", "INT", "DET", "SENSE", "ECHO", "_IN", "IN_", "RX", "ADC")
                    ):
                        return True
                    if any(
                        tok in sig_net_blob
                        for tok in ("OUT", "LED", "PWM", "EN", "CS", "DRV", "MOSI", "SCLK", "SDA", "SCL", "TX")
                    ):
                        return False
                    return any(tok in dev_up for tok in ("KEY", "BTN", "BUTTON", "INPUT", "RECEIVER"))
                return False

            unsafe_usages = [u for u in usages if not _usage_input_safe(u)]
            if unsafe_usages:
                desig, bus_t, unet, _ = unsafe_usages[0]
                # Distinguish true silicon input-only pins (e.g. ESP32 GPIO34-39, strapping=False)
                # from Strapping pins that support digital output after boot.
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

    # Rule 2: Strapping pin pull-up / pull-down conflict (ignore ultra-weak >=100kΩ ESD/bleed resistors!)
    comp_map_all = {c.designator: c for c in ir.components}

    def _is_strong_pull(res_desigs: list[str]) -> list[str]:
        strong: list[str] = []
        for rd in res_desigs:
            rc = comp_map_all.get(rd)
            ohms = _parse_ohms((rc.value if rc else "") or "")
            if ohms is None or ohms < 100_000.0:
                strong.append(rd)
        return strong

    for mpin, net in mcu_comp.pins.items():
        spec = resolve_pin_spec(chip_data, mpin)
        if not spec or not spec.get("strapping"):
            continue
        forbidden = spec.get("strapping_forbidden_pull", "none")
        pullups, pulldowns, _ = _find_pull_resistors(ir, net)
        strong_pulldowns = _is_strong_pull(pulldowns)
        strong_pullups = _is_strong_pull(pullups)
        if forbidden == "pull_down" and strong_pulldowns:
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
                rationale=f"解除启动 Strapping 脚 {mpin} 上的强下拉风险（电阻 {','.join(strong_pulldowns)}），将网络 {net} 迁移至普通脚 {repl}",
            )
            eco_idx += 1
            eco_plan.append(eco)
            conflicts.append(
                ConflictItem(
                    code="PB-STRAP-001",
                    severity="CRITICAL",
                    title=f"启动 Strapping 引脚 {mpin} 被外部电阻强下拉（上电无法正常启动）",
                    designator=",".join(strong_pulldowns),
                    mcu_pin=mpin,
                    net_name=net,
                    detail=f"网络 {net} 连接到 {mpin} 且存在对地强下拉电阻 {', '.join(strong_pulldowns)}。{spec.get('strapping_rule', '')}",
                    datasheet_ref=ds_ref,
                    suggested_eco=eco,
                )
            )
        elif forbidden == "pull_up" and strong_pullups:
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
                rationale=f"解除 Strapping 脚 {mpin} 误上拉（{','.join(strong_pullups)}），迁移至 {repl}",
            )
            eco_idx += 1
            eco_plan.append(eco)
            conflicts.append(
                ConflictItem(
                    code="PB-STRAP-002",
                    severity="CRITICAL",
                    title=f"启动 Strapping 引脚 {mpin} 被外部误上拉（可能烧毁或无法启动）",
                    designator=",".join(strong_pullups),
                    mcu_pin=mpin,
                    net_name=net,
                    detail=f"网络 {net} 连接到 {mpin} 且存在上拉电阻 {', '.join(strong_pullups)}。{spec.get('strapping_rule', '')}",
                    datasheet_ref=ds_ref,
                    suggested_eco=eco,
                )
            )

    # Rule 2b: Strapping pin reused by a peripheral -> always emit a WARNING (post-boot usage is legal only if reset level is safe).
    for mpin, net in mcu_comp.pins.items():
        spec = resolve_pin_spec(chip_data, mpin)
        if not spec or not spec.get("strapping"):
            continue
        usages = pin_usage.get(mpin, [])
        if not usages:
            continue
        if any(c.mcu_pin == mpin and c.code in ("PB-STRAP-001", "PB-STRAP-002", "PB-STRAP-WARN") for c in conflicts):
            continue
        desig, bus_t, unet, _ = usages[0]
        conflicts.append(
            ConflictItem(
                code="PB-STRAP-WARN",
                severity="WARNING",
                title=f"Strapping 引脚 {mpin} 复用为 {bus_t} 外设（需确认上电复位电平）",
                designator=desig,
                mcu_pin=mpin,
                net_name=unet or net,
                detail=f"外设 {desig}({bus_t}) 使用了启动 Strapping 引脚 {mpin}（{spec.get('strapping_rule', '')}）。芯片上电复位后才进入用户功能，请确保外部电路在复位瞬间不将引脚拉到禁止电平。",
                datasheet_ref=ds_ref,
            )
        )

    # Rule 3: I2C Bus missing or out-of-spec external pull-up resistors (valid range 1kΩ..20kΩ; reject 0Ω short & 1MΩ open!)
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
            bad_pu_vals: list[str] = []
            has_valid_pu = False
            has_short_pu = False
            for pu_des in pullups:
                rc = comp_map_all.get(pu_des)
                val_s = ((rc.value if rc else "") or "").strip()
                val_up = val_s.upper()
                is_dnp = (not val_s) or any(tok in val_up for tok in ("DNP", "DNI", "NC", "NM", "NOT_MOUNT", "NO_FIT", "EMPTY"))
                ohms = None if is_dnp else _parse_ohms(val_s)
                if ohms is not None and 1000.0 <= ohms <= 20_000.0:
                    has_valid_pu = True
                elif ohms is not None and ohms < 100.0:
                    has_short_pu = True
                    bad_pu_vals.append(f"{pu_des}={val_s}(短接死锁)")
                else:
                    bad_pu_vals.append(f"{pu_des}={val_s or '空值/未标阻值'}")
            if not pullups or not has_valid_pu or has_short_pu:
                eco = EcoAction(
                    action_id=f"ECO-{eco_idx:03d}",
                    action_type="add_pullup_resistor",
                    target_designator=pb.designator,
                    net_name=net,
                    resistor_value="4.7k",
                    rationale=f"为开漏总线网络 {net} 补充合规 4.7kΩ 上拉电阻至 3V3，确保 I2C 通信正常",
                )
                eco_idx += 1
                eco_plan.append(eco)
                if bad_pu_vals:
                    title_s = f"I2C 总线网络 {net} 上拉电阻阻值异常（{', '.join(bad_pu_vals)}，需 1kΩ–20kΩ）"
                    detail_s = f"外设 {pb.designator}({pb.device_name}) 的 I2C 信号 {sig}（网络 {net}）上拉电阻阻值超出合理区间（{', '.join(bad_pu_vals)}）：过小（如 0Ω）会将总线死锁在高电平并烧毁开漏引脚，过大（如 1MΩ）会导致上升沿畸变无法通信。建议更换为 2.2kΩ–10kΩ（推荐 4.7kΩ）。"
                else:
                    title_s = f"I2C 总线网络 {net} 缺失外部上拉电阻"
                    detail_s = f"外设 {pb.designator}({pb.device_name}) 的 I2C 信号 {sig}（网络 {net}）未检测到连接至 3V3/VCC 的上拉电阻，实板极易出现 I2C 扫描超时或波形畸变。"
                conflicts.append(
                    ConflictItem(
                        code="PB-I2C-002",
                        severity="CRITICAL",
                        title=title_s,
                        designator=pb.designator,
                        mcu_pin=pb.signal_to_mcu_pin.get(sig),
                        net_name=net,
                        detail=detail_s,
                        datasheet_ref="I2C-bus specification UM10204 (Open-drain pull-up requirement, 1.5k–10kΩ)",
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
            # and ignore passive jumpers / pin headers / numbered breakout connectors tapping signals
            def _is_passive_tap(des: str) -> bool:
                comp_obj = comp_map_all.get(des)
                dev_u = comp_dev_by_desig.get(des, "").upper()
                des_u = des.upper()
                if any(tok in dev_u for tok in ("JUMPER", "跳线", "HDR", "排针", "排母", "HEADER", "SOCKET", "CON", "PH2.0", "XH2.54")):
                    return True
                if comp_obj is not None:
                    if comp_obj.role == "connector":
                        return True
                    # Pure numbered-pin 2P..8P breakout header (e.g. USART3 with pins {'1':'3V3','2':'PB11','3':'PB10','4':'GND'})
                    if (
                        2 <= len(comp_obj.pins) <= 8
                        and all(str(pk).strip().isdigit() for pk in comp_obj.pins)
                        and any(des_u.startswith(p) for p in ("USART", "UART", "I2C", "SPI", "CAN", "J", "P", "H", "CN", "CON", "PORT"))
                    ):
                        return True
                return False

            active_usages = [u for u in usages if not _is_passive_tap(u[0])]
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
            # Shared multi-drop management buses (Ethernet SMI MDC/MDIO), shared active-low RESET/EN lines, or shared open-drain IRQ/CLK
            shared_ctrl_tokens = ("MDC", "MDIO", "RESET", "RST", "NRST", "EN", "IRQ", "INT", "CLK", "SYNC", "CAN")
            if all(any(tok in u[3].upper() for tok in shared_ctrl_tokens) for u in active_usages):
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

    # Rule 5: Absolute maximum / high-voltage domain mismatch (power pins, 5V-tolerant limits,
    # direct rails, pull-ups, and resistive voltage dividers).
    def _resistor_direct_edges(net_name: str) -> tuple[list[tuple[str, float, str, float]], list[tuple[str, float]]]:
        top_edges: list[tuple[str, float, str, float]] = []
        bottom_edges: list[tuple[str, float]] = []
        for r_comp in ir.components:
            if r_comp.role != "resistor":
                continue
            ohms = _resistor_ohms(r_comp)
            if ohms is None or ohms <= 0:
                continue
            vals = [n for n in r_comp.pins.values() if n]
            if net_name not in vals:
                continue
            for other in vals:
                if other == net_name:
                    continue
                if _is_gnd_net(other):
                    bottom_edges.append((r_comp.designator, ohms))
                else:
                    v_other = _parse_rail_voltage(other)
                    if v_other is None and _is_5v_net(other):
                        v_other = 5.0
                    if v_other is not None and v_other > 0:
                        top_edges.append((r_comp.designator, ohms, other, v_other))
        return top_edges, bottom_edges

    def _effective_pin_voltage(net_name: str) -> tuple[float | None, str]:
        u_net = (net_name or "").upper()
        analog_like = any(tok in u_net for tok in ("ADC", "SENSE", "DIV", "MON", "MEAS", "_FB", "FB_"))
        v_direct = _parse_rail_voltage(net_name)
        if analog_like and "VBAT" in u_net and v_direct is not None and 3.5 <= v_direct <= 3.8:
            # VBAT_ADC_IN / SENSE nets are divided battery-sense names, not a direct 3.7V pin rail.
            v_direct = None
        if v_direct is None and _is_5v_net(net_name):
            v_direct = 5.0
        if v_direct is not None:
            return v_direct, f"直接连接 {net_name}（≈{v_direct:g}V）"
        top_edges, bottom_edges = _resistor_direct_edges(net_name)
        if top_edges and bottom_edges:
            rail_v = max(v for _, _, _, v in top_edges)
            top_same = [ohms for _, ohms, _, v in top_edges if abs(v - rail_v) < 1e-6]
            r_top_eq = 1.0 / sum(1.0 / ohms for ohms in top_same)
            r_bot_eq = 1.0 / sum(1.0 / ohms for _, ohms in bottom_edges)
            v_eff = rail_v * r_bot_eq / (r_top_eq + r_bot_eq)
            return v_eff, (
                f"电阻分压 {rail_v:g}V → {v_eff:.2f}V（上拉等效 {r_top_eq:.4g}Ω / 下拉等效 {r_bot_eq:.4g}Ω）"
            )
        if top_edges:
            rail_v = max(v for _, _, _, v in top_edges)
            return rail_v, f"经上拉电阻接至 {rail_v:g}V 高电压轨"
        return None, ""

    vdd_max_val = float(chip_data.get("vdd_max", 3.6))
    for mpin, net in mcu_comp.pins.items():
        spec = resolve_pin_spec(chip_data, mpin)
        if not spec or not net or net.upper().startswith("NC"):
            continue
        direction = spec.get("direction")
        is_power_pin = direction == "power"
        is_tolerant = bool(spec.get("five_volt_tolerant", False))
        limit = vdd_max_val if is_power_pin else (max(vdd_max_val, 5.5) if is_tolerant else vdd_max_val)
        v_eff, v_desc = _effective_pin_voltage(net)
        if v_eff is None or v_eff <= limit + 0.05:
            continue
        top_edges, bottom_edges = _resistor_direct_edges(net)
        hv_pullups = [(d, rail) for d, _o, rail, v in top_edges if v > limit + 0.05]
        first_hv_eco: EcoAction | None = None
        if hv_pullups and not is_power_pin:
            for res_desig, hv_rail in hv_pullups:
                rc = comp_map_all.get(res_desig)
                hv_pin = next((pk for pk, pn in (rc.pins.items() if rc else []) if pn == hv_rail), None)
                hv_eco = EcoAction(
                    action_id=f"ECO-{eco_idx:03d}",
                    action_type="fix_hv_pullup_to_3v3",
                    target_designator=res_desig,
                    net_name="3V3",
                    from_pin=hv_pin or "2",
                    to_pin="3V3",
                    rationale=f"将高危上拉电阻 {res_desig} 的供电端从 {hv_rail} 改接至安全电源轨 3V3，消除倒灌烧毁主控 {mpin} 的风险",
                )
                eco_idx += 1
                eco_plan.append(hv_eco)
                if first_hv_eco is None:
                    first_hv_eco = hv_eco
        if is_power_pin:
            title_s = f"主控电源引脚 {mpin} 过压（网络 {net} 有效电压 ≈{v_eff:.2f}V > 绝对上限 {limit:g}V，通电烧芯片）"
            detail_s = f"{ir.mcu_chip} 电源引脚 {mpin} 接到 {net}，{v_desc}，超过芯片最大耐压 {limit:g}V！请立即改接合规 3.3V 电源轨。"
        elif hv_pullups and not bottom_edges:
            res_str = ", ".join(f"{r}→{rail}" for r, rail in hv_pullups)
            title_s = f"引脚 {mpin} 被上拉至高电压轨（有效电压 ≈{v_eff:.2f}V > 允许上限 {limit:g}V，高危烧 IO）"
            detail_s = f"网络 {net} 接入 {ir.mcu_chip} 引脚 {mpin}（允许上限 {limit:g}V），{v_desc}，检测到高电压上拉电阻 {res_str}！请改上拉至 3V3 或加电平转换/分压。"
        else:
            title_s = f"引脚 {mpin} 电压超过芯片允许上限（有效电压 ≈{v_eff:.2f}V > {limit:g}V）"
            detail_s = f"网络 {net} 接入 {ir.mcu_chip} 引脚 {mpin}，{v_desc}，超过允许上限 {limit:g}V！严禁直连高电压轨或超限分压网络。"
        conflicts.append(
            ConflictItem(
                code="PB-VOLT-005",
                severity="CRITICAL",
                title=title_s,
                designator=",".join(r for r, _ in hv_pullups) if hv_pullups and not is_power_pin else ir.mcu_designator,
                mcu_pin=mpin,
                net_name=net,
                detail=detail_s,
                datasheet_ref=ds_ref,
                suggested_eco=first_hv_eco,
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

    i2c_split_idx = 1
    for (sda_net, scl_net), devs in i2c_bus_devices.items():
        by_addr: dict[str, list[tuple[str, str]]] = defaultdict(list)
        for desig, dname, addr in devs:
            by_addr[addr.upper()].append((desig, dname))
        for addr, colliding in by_addr.items():
            if len(colliding) > 1:
                names = ", ".join(f"{d}({n})" for d, n in colliding)
                first_split_eco: EcoAction | None = None
                for sec_desig, sec_name in colliding[1:]:
                    new_sda = _pick_safe_replacement_pin(chip_data, used_mcu_pins, "I2C", symbol_pins)
                    if new_sda:
                        used_mcu_pins.add(new_sda)
                    new_scl = _pick_safe_replacement_pin(chip_data, used_mcu_pins, "I2C", symbol_pins)
                    if new_scl:
                        used_mcu_pins.add(new_scl)
                    if new_sda and new_scl:
                        new_sda_net = f"I2C{i2c_split_idx}_SDA"
                        new_scl_net = f"I2C{i2c_split_idx}_SCL"
                        i2c_split_idx += 1
                        split_eco = EcoAction(
                            action_id=f"ECO-{eco_idx:03d}",
                            action_type="split_i2c_bus",
                            target_designator=sec_desig,
                            net_name=f"{new_sda_net},{new_scl_net}",
                            from_pin=ir.mcu_designator,
                            to_pin=f"{new_sda},{new_scl}",
                            rationale=f"将重复地址外设 {sec_desig}({sec_name}) 拆分为独立 I²C 总线（{new_sda_net}→{new_sda}、{new_scl_net}→{new_scl}，并自动补 4.7kΩ 上拉），彻底解决 {addr} 地址撞车",
                        )
                        eco_idx += 1
                        eco_plan.append(split_eco)
                        if first_split_eco is None:
                            first_split_eco = split_eco
                        # Automatically add 4.7kΩ pull-ups for the newly created independent I2C bus!
                        for pnet in (new_sda_net, new_scl_net):
                            pu_eco = EcoAction(
                                action_id=f"ECO-{eco_idx:03d}",
                                action_type="add_pullup_resistor",
                                target_designator=sec_desig,
                                net_name=pnet,
                                resistor_value="4.7k",
                                rationale=f"为拆分后的独立总线 {pnet} 补充 4.7kΩ 上拉电阻至 3V3",
                            )
                            eco_idx += 1
                            eco_plan.append(pu_eco)
                conflicts.append(
                    ConflictItem(
                        code="PB-I2C-ADDR-006",
                        severity="CRITICAL",
                        title=f"同一 I2C 总线存在重复从机地址 {addr}",
                        designator=",".join(d for d, _ in colliding),
                        net_name=sda_net or scl_net,
                        detail=f"I2C 总线 ({sda_net}/{scl_net}) 上同时挂载了多个地址为 {addr} 的器件：{names}。两颗器件地址撞车会导致通信互相打架、屏幕乱码或无响应。",
                        datasheet_ref="I2C-bus specification UM10204 (7-bit addressing uniqueness)",
                        suggested_eco=first_split_eco,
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

    # Rules 9, 13, 14, 15, 16: Board-Level Power, USB-C CC, LDO, LED, Auto-Download Feasibility & Cap Derating
    eco_idx, b_meta = _audit_board_level_feasibility(
        ir,
        conflicts,
        eco_plan,
        eco_idx,
        vdd_nets_on_mcu,
        mcu_net_to_pins,
        normalize_family(chip_data.get("family")),
        chip_data,
    )
    usbc_connectors = b_meta["usbc_connectors"]
    usbc_cc_status = b_meta["usbc_cc_status"]
    usbc_cc_role = b_meta.get("usbc_cc_role", "unknown")
    power_health["ldo_checks"] = b_meta.get("ldo_checks", [])
    power_health["ldo_unknown_count"] = sum(1 for x in power_health["ldo_checks"] if x.get("status") == "unknown")
    ldo_statuses = [x.get("status", "") for x in power_health["ldo_checks"]]
    if any(s in ("overvoltage", "dropout", "output_mismatch", "en_gnd") for s in ldo_statuses):
        power_health["ldo_status"] = "error"
    elif any(s == "unknown" for s in ldo_statuses):
        power_health["ldo_status"] = "unknown"
    elif ldo_statuses:
        power_health["ldo_status"] = "ok"
    else:
        power_health["ldo_status"] = "na"
    power_health["usbc_cc_role"] = usbc_cc_role

    # Rule 10: MCU Reset Pin (EN / CHIP_PU / NRST / RST / RUN) Power-On & Reset Circuit Check
    reset_circuit_status = "unknown"
    rst_pin_tokens = {"EN", "CHIP_PU", "NRST", "RESET", "RST", "NRESET", "RUN", "MCU_RST"}
    for mpin, net in mcu_comp.pins.items():
        mp_spec = resolve_pin_spec(chip_data, mpin) or {}
        mp_funcs = {str(f).upper() for f in mp_spec.get("functions", [])}
        canonical_mp = resolve_pin_name(chip_data, mpin) or mpin
        rst_tokens = {
            mpin.upper().split("/")[0].strip(),
            canonical_mp.upper().split("/")[0].strip(),
        }
        if not (
            mp_spec.get("direction") == "reset"
            or "RESET" in mp_funcs
            or bool(rst_tokens & rst_pin_tokens)
        ):
            continue
        if not net or net.upper().startswith("NC"):
            reset_circuit_status = "unknown"
            break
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
        elif _is_power_net(net, vdd_nets_on_mcu):
            reset_circuit_status = "direct_vdd"
        else:
            pullups, _, _ = _find_pull_resistors(ir, net, extra_vdd_nets=vdd_nets_on_mcu)
            has_cap = any(
                (c.role == "capacitor" or c.designator.upper().startswith("C")) and net in c.pins.values()
                for c in ir.components
            )
            has_active_driver = any(
                c.designator != ir.mcu_designator
                and c.role in ("peripheral", "power")
                and net in c.pins.values()
                for c in ir.components
            )
            if pullups or has_active_driver:
                reset_circuit_status = "ok"
            elif has_cap:
                # A capacitor to GND alone provides NO DC bias: EN/CHIP_PU/NRST can float or stay low!
                reset_circuit_status = "missing_dc_bias"
                conflicts.append(
                    ConflictItem(
                        code="PB-RST-010",
                        severity="CRITICAL",
                        title=f"主控复位/使能脚 {mpin} 仅接电容到地，缺少上拉电阻或直流偏置",
                        designator=ir.mcu_designator,
                        mcu_pin=mpin,
                        net_name=net,
                        detail=f"网络 {net} 接入主控复位/使能脚 {mpin}，仅检测到对地电容而无上拉电阻/有效直流偏置。上电时电容只会延后电平而无法建立高电平，芯片可能永远不启动或随机复位！请增加 10kΩ 上拉至 3V3（或有效复位驱动）。",
                        datasheet_ref=ds_ref,
                    )
                )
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

    # Rule 20: STM32 / GD32 / CH32V BOOT0 Floating Pin Trap (random ISP boot failure!)
    if normalize_family(chip_data.get("family")) in ("stm32", "ch32v"):
        for mpin, net in mcu_comp.pins.items():
            mp_parts = {tok.strip() for tok in mpin.upper().split("/")}
            if "BOOT0" not in mp_parts:
                continue
            is_floating = (
                not net
                or net.upper().startswith("NC")
                or (
                    not _is_gnd_net(net)
                    and not _is_power_net(net, vdd_nets_on_mcu)
                    and len(ir.nets.get(net, [])) <= 1
                )
            )
            if is_floating:
                conflicts.append(
                    ConflictItem(
                        code="PB-BOOT0-FLOAT-020",
                        severity="WARNING",
                        title=f"主控启动脚 {mpin} 完全悬空（上电可能随机误入 ISP 模式导致程序无法运行）",
                        designator=ir.mcu_designator,
                        mcu_pin=mpin,
                        net_name=net,
                        detail=f"STM32/GD32/CH32 主控 {ir.mcu_designator} 的 {mpin} 引脚当前悬空（{net or 'NC'}），未接下拉电阻或启动跳线。高阻态下容易受干扰误判为高电平导致烧录后不跑用户程序，建议通过 10kΩ 下拉至 GND。",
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
        spec = resolve_pin_spec(chip_data, mp) or {}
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
        elif (ir.mcu_chip or "").upper().startswith(("STM32F103", "GD32F103")):
            all_uart_pins = {p.upper() for p in (tx_mcu_pins + rx_mcu_pins)}
            if all_uart_pins and not (all_uart_pins & {"PA9", "PA10"}):
                pin_list_s = "/".join(sorted(all_uart_pins))
                detected_uart_bridge = f"{comp.designator} ({comp.device_name}, 仅调试串口 {pin_list_s}，非 ISP 烧录口)"
                conflicts.append(
                    ConflictItem(
                        code="PB-STM32-ISP-011",
                        severity="WARNING",
                        title=f"串口桥 {comp.designator} 接在 {pin_list_s}，无法用于 STM32F103 串口 ISP 烧录",
                        designator=comp.designator,
                        mcu_pin=next(iter(sorted(all_uart_pins))),
                        net_name=tx_net or rx_net,
                        detail=f"STM32F103 片内 Bootloader 串口 ISP 下载仅支持 USART1（PA9/PA10），当前 {comp.designator}({comp.device_name}) 接在 {pin_list_s}，仅可作普通串口日志调试；烧录程序请改接 PA9/PA10 或使用 ST-Link SWD。",
                        datasheet_ref="ST AN2606 — STM32F10xxx Bootloader (USART1 PA9/PA10 only)",
                    )
                )

    # Rule 12: Detect available Programming / Debugging Channels & Build flash_health summary
    flash_channels: list[str] = []
    if detected_uart_bridge:
        flash_channels.append(f"USB-UART 串口下载 ({detected_uart_bridge})")

    # Native USB D+/D- on MCU
    has_usb_native = False
    for mp, mn in mcu_comp.pins.items():
        spec = resolve_pin_spec(chip_data, mp) or {}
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
        spec = resolve_pin_spec(chip_data, mp) or {}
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

    fam = normalize_family(chip_data.get("family"))
    chip_id_up = (chip_data.get("chip_id") or ir.mcu_chip or "").upper()
    if chip_data.get("parse_only") or "ESP32-S31" in chip_id_up:
        rec_tool, rec_cmd = "仅解析/审板（parse-only）", "—（禁止编译与上传）"
    elif "ESP32-S3" in chip_id_up or "ESP32-C3" in chip_id_up:
        rec_tool, rec_cmd = "PlatformIO / esptool", "pio run -t upload  (或按构建生成的 flash_args/分区偏移烧录；单 app 不可硬编码偏移)"
    elif "ESP8266" in chip_id_up:
        rec_tool, rec_cmd = "PlatformIO / esptool", "pio run -t upload  (或按构建生成的 flash_args/分区偏移烧录)"
    elif fam == "esp32":
        rec_tool, rec_cmd = "PlatformIO / esptool", "pio run -t upload  (或按构建生成的 flash_args/分区偏移烧录；单 app 不可硬编码偏移)"
    elif fam == "ch32v" or "CH32" in chip_id_up:
        rec_tool, rec_cmd = "WCH-LinkE / wchisp", "wchisp flash .pio/build/*/firmware.bin  (或 WCH-LinkUtility SWD 烧录)"
    elif fam == "rp2040":
        rec_tool, rec_cmd = "BOOTSEL UF2 / picotool", "按住 BOOTSEL 插入 USB 拖入 firmware.uf2  (或 picotool load -f firmware.uf2)"
    elif fam == "stm32":
        rec_tool, rec_cmd = "ST-Link SWD / PlatformIO", "pio run -t upload  (或 STM32_Programmer_CLI -c port=SWD -w firmware.bin 0x08000000)"
    elif fam == "nrf52":
        rec_tool, rec_cmd = "Adafruit UF2 / adafruit-nrfutil", "双击 RESET 进入 UF2 拖入 firmware.uf2  (或 adafruit-nrfutil dfu serial --package firmware.zip --port COMx --baudrate 115200)"
    else:
        rec_tool, rec_cmd = "PlatformIO CLI", "pio run -t upload"

    flash_blocker_codes = {
        "PB-USBC-CC-009",
        "PB-RST-010",
        "PB-UART-SWAP-011",
        "PB-STRAP-001",
        "PB-STRAP-002",
        "PB-RSV-001",
        "PB-PWR-SHORT-007",
        "PB-LDO-VIN-013",
    }
    has_flash_blocker = any(c.severity == "CRITICAL" and c.code in flash_blocker_codes for c in conflicts)
    flash_health: dict[str, Any] = {
        "status": "blocked" if has_flash_blocker else ("ready" if flash_channels else "minimal_module"),
        "channels": flash_channels,
        "usbc_connectors": usbc_connectors,
        "usbc_cc_status": usbc_cc_status,
        "usbc_cc_role": usbc_cc_role,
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
