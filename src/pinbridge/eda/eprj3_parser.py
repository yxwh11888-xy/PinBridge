from __future__ import annotations

import json
import math
import re
import zipfile
from collections import defaultdict
from pathlib import Path
from typing import Any

from pinbridge.core.chips import ChipRegistry, resolve_pin_name_in_pins
from pinbridge.core.models import (
    ComponentInfo,
    CrystalTopology,
    PeripheralBinding,
    PinConnection,
    SemanticNetlistIR,
)

MIL_TO_MM = 0.0254


def parse_record_stream(text: str) -> list[dict[str, Any]]:
    """Parse EasyEDA Pro .esch2 / .epcb2 line-oriented record streams.

    Grammar: {"type":"TYPE","ticket":N,"id":"..."}||{body}|
    Splits ONLY on the first '||' so '||' inside JSON strings never corrupts parsing.
    """
    docs: list[dict[str, Any]] = []
    current_doc: dict[str, Any] | None = None

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        sep = line.find("||")
        if sep == -1:
            continue
        head_str = line[:sep]
        rest = line[sep + 2 :]
        rest = rest.removesuffix("|")
        try:
            head = json.loads(head_str)
        except json.JSONDecodeError:
            continue
        if not isinstance(head, dict):
            continue
        body: Any = None
        if rest.strip():
            try:
                body = json.loads(rest)
            except json.JSONDecodeError:
                body = {}
        if body is not None and not isinstance(body, dict):
            body = {}
        rec = {"head": head, "body": body if body is not None else {}, "deleted": body is None}
        if head.get("type") == "DOCHEAD":
            current_doc = {"dochead": rec["body"], "records": []}
            docs.append(current_doc)
        elif current_doc is not None:
            current_doc["records"].append(rec)
    return docs


def _transform_pin(
    comp_x: float,
    comp_y: float,
    rotation_deg: float,
    is_mirror: bool,
    dot_x: float,
    dot_y: float,
) -> tuple[float, float]:
    # EasyEDA Pro schematic coordinates (Y-axis UP) use clockwise rotation, then horizontal mirror!
    rad = math.radians(-rotation_deg)
    c, s = math.cos(rad), math.sin(rad)
    rx = dot_x * c - dot_y * s
    ry = dot_x * s + dot_y * c
    if is_mirror:
        rx = -rx
    return (round(comp_x + rx, 2), round(comp_y + ry, 2))


def _is_crystal_component(designator: str, device_name: str) -> bool:
    d_up = (designator or "").upper().strip()
    dev_up = (device_name or "").upper()
    dev_raw = device_name or ""
    if re.match(r"^(?:XTAL|OSC|X|Y)(?:[_-]?\d+)$", d_up) or d_up.startswith("XTAL"):
        return True
    return any(tok in dev_up for tok in ("CRYSTAL", "XTAL", "OSCILLATOR", "RESONATOR", "HC-49", "HC49")) or (
        "晶振" in dev_raw or "谐振器" in dev_raw
    )


def _parse_frequency_hz(*texts: str) -> tuple[float | None, str]:
    """Parse crystal frequency like 8MHz / 32.768kHz / 12M / 32.768 into (Hz, label)."""
    for raw in texts:
        s = (raw or "").strip()
        if not s:
            continue
        m = re.search(r"(\d+(?:\.\d+)?)\s*(GHz|MHz|kHz|Hz|M|K)(?![A-Za-z])", s, flags=re.IGNORECASE)
        if m:
            val = float(m.group(1))
            unit = m.group(2).lower()
            mult = 1e9 if unit.startswith("g") else 1e6 if unit.startswith("m") else 1e3 if unit.startswith("k") else 1.0
            hz = val * mult
            if hz >= 1000:
                return (float(hz), m.group(0).replace(" ", ""))
        # Bare canonical RTC crystal notation (e.g. Value = 32.768 meaning 32.768 kHz)
        if re.fullmatch(r"32\.768\d*", s):
            return (32768.0, f"{s}kHz")
    return (None, "")


def _extract_crystal_topologies(
    components: list[ComponentInfo],
    mcu_comp: ComponentInfo | None,
) -> list[CrystalTopology]:
    """Build crystal/oscillator topology: pin nets, MCU pin mapping (incl. 1-hop series R), load caps, domain."""
    osc_pins = [c for c in components if c.role == "crystal"]
    if not osc_pins:
        return []

    _pwr_pin_re = re.compile(r"^(GND|VSS|VSSA|VSSD|VDD|VDDA|VDDD|VBAT|VCC|3V3|5V|VBUS|AGND|PGND|EN|NRST|RESET|CHIP_PU)(?:[_0-9].*)?$")
    _pwr_net_re = re.compile(r"^(GND|AGND|PGND|VSS|VSSA|3V3|5V|VBUS|VCC|VDD|VBAT|.*_3V3|.*_5V|.*_GND|.*_VCC|.*_VDD)$")

    def _is_pwr_net(n: str) -> bool:
        u = (n or "").strip().upper()
        return bool(_pwr_net_re.match(u) or u.startswith(("GND", "VSS", "3V3", "5V", "VCC", "VDD")))

    def _is_gnd_net(n: str) -> bool:
        u = (n or "").strip().upper()
        return u.startswith("GND") or u in ("VSS", "VSSA", "AGND", "PGND", "VSSD")

    mcu_by_net: dict[str, list[str]] = defaultdict(list)
    if mcu_comp:
        for pname, nname in mcu_comp.pins.items():
            if _is_pwr_net(nname) or _pwr_pin_re.match(pname.upper()):
                continue
            mcu_by_net[nname].append(pname)

    # 1-hop non-power resistor bridges (series damping resistors on XTAL_OUT -> OSC_IN)
    bridge: dict[str, list[tuple[ComponentInfo, str]]] = defaultdict(list)
    for comp in components:
        if comp.role != "resistor":
            continue
        r_nets = list(dict.fromkeys(n for n in comp.pins.values() if n and not _is_pwr_net(n)))
        if len(r_nets) == 2:
            bridge[r_nets[0]].append((comp, r_nets[1]))
            bridge[r_nets[1]].append((comp, r_nets[0]))

    result: list[CrystalTopology] = []
    for c in sorted(osc_pins, key=lambda x: x.designator):
        dev_up = (c.device_name or "").upper()
        desig_up = (c.designator or "").upper()
        pin_names_up = {p.upper().strip() for p in c.pins}
        if "RESONATOR" in dev_up or ("谐振器" in (c.device_name or "") and "晶振" not in (c.device_name or "")):
            kind = "resonator"
        elif (
            desig_up.startswith("OSC")
            or "OSCILLATOR" in dev_up
            or "有源" in (c.device_name or "")
            or bool(pin_names_up & {"VCC", "VDD", "VDDO", "OE", "ENABLE", "EN"})
        ):
            kind = "oscillator"
        else:
            kind = "crystal"

        pin_nets = dict(c.pins)
        mcu_pin_map: dict[str, str] = {}
        series_resistors: list[str] = []
        for pname, net in pin_nets.items():
            if _is_pwr_net(net):
                continue
            direct = mcu_by_net.get(net, [])
            if direct:
                mcu_pin_map[pname] = direct[0]
                continue
            for r_comp, other_net in bridge.get(net, []):
                via = mcu_by_net.get(other_net, [])
                if via:
                    mcu_pin_map[pname] = via[0]
                    if r_comp.designator not in series_resistors:
                        series_resistors.append(r_comp.designator)
                    break

        signal_nets = {n for n in pin_nets.values() if n and not _is_pwr_net(n)}
        load_caps: list[str] = []
        load_cap_vals: list[str] = []
        for cap in sorted(components, key=lambda x: x.designator):
            if cap.role != "capacitor":
                continue
            cnets = set(cap.pins.values())
            if (cnets & signal_nets) and any(_is_gnd_net(cn) for cn in cnets) and cap.designator not in load_caps:
                load_caps.append(cap.designator)
                load_cap_vals.append(cap.value or cap.device_name)

        freq_hz, freq_label = _parse_frequency_hz(c.value, c.device_name)
        net_ctx = " ".join(n.upper() for n in pin_nets.values() if n)
        mcu_ctx = " ".join(m.upper() for m in mcu_pin_map.values())
        ctx = f"{net_ctx} {mcu_ctx}".strip()
        if kind == "oscillator":
            domain = "lse" if ("LSE" in ctx or "OSC32" in ctx) else "clock_in"
        elif "LSE" in ctx or "OSC32" in ctx or "32K" in ctx or (freq_hz is not None and 32000 <= freq_hz <= 33000):
            domain = "lse"
        elif any(tok in ctx for tok in ("OSC_IN", "OSC_OUT", "HSE", "PD0", "PD1", "PH0", "PH1")):
            domain = "hse"
        elif mcu_pin_map or "XTAL" in ctx or "XIN" in ctx or "XOUT" in ctx:
            domain = "xtal"
        else:
            domain = "unknown"

        kind_label = {"crystal": "无源晶体", "oscillator": "有源晶振/时钟模块", "resonator": "谐振器"}[kind]
        notes = kind_label
        if kind == "crystal" and not load_caps:
            notes += "；未检出外接对地负载电容（可能由芯片内部负载电容提供或未贴装）"

        result.append(
            CrystalTopology(
                designator=c.designator,
                device_name=c.device_name,
                value=c.value,
                kind=kind,  # type: ignore[arg-type]
                frequency_hz=freq_hz,
                frequency_label=freq_label,
                oscillator_domain=domain,  # type: ignore[arg-type]
                pin_nets=pin_nets,
                mcu_pin_map=mcu_pin_map,
                load_capacitors=load_caps,
                load_capacitance_values=load_cap_vals,
                series_resistors=series_resistors,
                notes=notes,
            )
        )
    return result


def _classify_role(designator: str, device_name: str, registry: ChipRegistry) -> str:
    d_up = designator.upper()
    dev_up = device_name.upper()
    if d_up.startswith("TP") or "TEST_POINT" in dev_up or "TEST-POINT" in dev_up:
        return "other"
    if registry.resolve(device_name):
        return "mcu"
    if re.match(r"^R(?:\d+|_)", d_up):
        return "resistor"
    if re.match(r"^C(?:\d+|_)", d_up):
        return "capacitor"
    if _is_crystal_component(designator, device_name):
        return "crystal"
    if d_up.startswith("LED") or "WS2812" in dev_up or "LED" in dev_up:
        return "led"
    if d_up.startswith(("J", "CN", "CON", "CARD", "P", "USB")) or "TYPE-C" in dev_up or "TF PUSH" in dev_up:
        return "connector"
    if any(k in dev_up for k in ["AMS1117", "LDO", "ME6211", "BUCK", "TPS", "MP2315", "SY8089"]):
        return "power"
    if d_up.startswith(("U", "IC", "M", "OLED", "LCD")):
        return "peripheral"
    return "other"


def _detect_peripheral_bus(comp: ComponentInfo, mcu_pins_by_net: dict[str, list[str]]) -> PeripheralBinding | None:
    sig_to_pin: dict[str, str] = {}
    sig_to_net: dict[str, str] = {}
    for pin_name, net_name in comp.pins.items():
        up_pin = pin_name.upper()
        if up_pin in ("3V3", "5V", "PGND", "AGND", "EP", "PAD", "EH") or up_pin.startswith(
            ("VCC", "VDD", "VBUS", "GND", "VSS", "VIO", "VBAT", "VSYS")
        ):
            continue
        mcu_pins = mcu_pins_by_net.get(net_name, [])
        if mcu_pins:
            sig_to_pin[pin_name] = mcu_pins[0]
            sig_to_net[pin_name] = net_name
    if not sig_to_pin:
        return None

    keys_up = {k.upper() for k in sig_to_pin}
    nets_up = {v.upper() for v in sig_to_net.values()}
    dev_up = comp.device_name.upper()

    if "WS2812" in dev_up or any("WS2812" in n or "NEOPIXEL" in n for n in nets_up):
        bus = "WS2812"
    elif any(k in ("SCK", "BCLK", "SCLK", "MCLK", "WS", "LRCK", "SD", "DIN", "DOUT", "DSDIN", "SDOUT1") or "SCLK" in k or "SDOUT" in k for k in keys_up) and any(
        w in dev_up for w in ("INMP441", "MAX98357", "I2S", "ES8311", "ES7210", "MIC", "AMP", "CODEC")
    ):
        bus = "I2S"
    elif (
        any(k in ("MOSI", "MISO", "SCLK", "CS", "NSS") for k in keys_up)
        or any("SPI" in n or "SDA0" in n or "SDA1" in n or "SDA2" in n or "SDA3" in n for n in nets_up)
        or any("SDA0" in k or "SDA1" in k for k in keys_up)
    ):
        bus = "SPI"
    elif any(k in ("SDA", "SCL") or k.endswith(("_SDA", "_SCL")) for k in keys_up) or any(
        "I2C" in n or n.endswith(("_SDA", "_SCL")) for n in nets_up
    ):
        bus = "I2C"
    elif any(k in ("TX", "RX", "TXD", "RXD") for k in keys_up) or any("UART" in n for n in nets_up):
        bus = "UART"
    elif any("PWM" in k for k in keys_up) or any("PWM" in n for n in nets_up) or comp.role == "led":
        bus = "PWM"
    elif any("ADC" in k or "AIN" in k for k in keys_up) or any("ADC" in n for n in nets_up):
        bus = "ADC"
    else:
        bus = "GPIO"

    i2c_addr = None
    if bus == "I2C":
        # Inspect actual hardware address-select pin (SA0 / ADDR / AD0 / SDO / DC) when wired to VCC vs GND!
        def _addr_pin_is_high(pin_names: tuple[str, ...]) -> bool:
            for p_k, p_net in comp.pins.items():
                pk_up = p_k.upper().strip()
                if pk_up in pin_names or any(pk_up.startswith(f"{pn}_") or pk_up.endswith(f"/{pn}") for pn in pin_names):
                    nu = (p_net or "").strip().upper().lstrip("+")
                    if any(nu == t or nu.startswith(t) for t in ("3V3", "3.3V", "VCC", "VDD", "5V", "VIO", "1V8")):
                        return True
            return False

        if "SSD1306" in dev_up or "OLED" in dev_up:
            i2c_addr = "0x3D" if _addr_pin_is_high(("SA0", "ADDR", "DC", "D/C")) else "0x3C"
        elif "SHT30" in dev_up or "SHT31" in dev_up:
            i2c_addr = "0x45" if _addr_pin_is_high(("ADDR", "AD0")) else "0x44"
        elif "BME280" in dev_up or "BMP280" in dev_up:
            i2c_addr = "0x77" if _addr_pin_is_high(("SDO", "ADDR", "SA0")) else "0x76"
        elif "MPU6050" in dev_up or "ICM20948" in dev_up:
            i2c_addr = "0x69" if _addr_pin_is_high(("AD0", "SDO", "ADDR")) else "0x68"

    return PeripheralBinding(
        designator=comp.designator,
        device_name=comp.device_name,
        bus_type=bus,  # type: ignore[arg-type]
        signal_to_mcu_pin=sig_to_pin,
        signal_to_net=sig_to_net,
        i2c_address=i2c_addr,
    )


class _UnionFind:
    def __init__(self) -> None:
        self.parent: dict[Any, Any] = {}

    def find(self, x: Any) -> Any:
        if x not in self.parent:
            self.parent[x] = x
            return x
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a: Any, b: Any) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[rb] = ra


def _normalize_mcu_pin_name(raw_name: str, chip_pins: dict[str, Any]) -> str:
    """Map real community symbol pin labels (e.g. 'IO8/SUBSPICS1', 'PB6/I2C1_SCL') to canonical chip pin IDs.

    Canonical pin keys and per-pin ``aliases`` (same physical pad mux names) both resolve to the
    canonical key so one physical pad is never counted twice.
    """
    name = raw_name.strip()
    if not name:
        return name
    resolved = resolve_pin_name_in_pins(chip_pins, name)
    if resolved:
        return resolved
    up = name.upper()
    # Split slash/space/paren aliases like "IO8/ADC1_CH7" or "PA5 (SPI1_SCK)"
    tokens = [t.strip() for t in re.split(r"[/\s()]+", up) if t.strip()]
    for tok in tokens:
        resolved = resolve_pin_name_in_pins(chip_pins, tok)
        if resolved:
            return resolved
        # ESP32 community symbols commonly label GPIOx as IOx
        m_io = re.fullmatch(r"IO(\d+)", tok)
        if m_io:
            resolved = resolve_pin_name_in_pins(chip_pins, f"GPIO{m_io.group(1)}")
            if resolved:
                return resolved
        # STM32 / CH32 pins like PA5-WKUP or PB6_SCL
        m_port = re.fullmatch(r"(P[A-G]\d+)(?:[_-].*)?", tok)
        if m_port:
            resolved = resolve_pin_name_in_pins(chip_pins, m_port.group(1))
            if resolved:
                return resolved
    return name


def _pick_canonical_net_label(cand_names: list[str]) -> str:
    """Choose the most informative canonical net label when a wire carries multiple aliases."""
    pwr = [n for n in cand_names if n.upper() in ("GND", "3V3", "5V", "VCC", "VBUS", "VDD")]
    if pwr:
        return pwr[0]
    bus_tokens = (
        "I2C", "SDA", "SCL", "SPI", "MOSI", "MISO", "SCLK", "CS", "I2S",
        "MCLK", "BCLK", "LRCK", "UART", "TX", "RX", "PWM", "WS2812", "ADC", "CAN", "USB",
    )
    semantic = [n for n in cand_names if any(tok in n.upper() for tok in bus_tokens)]
    if semantic:
        return semantic[0]
    generic_re = re.compile(r"^(GPIO|IO|GP)\d+$|^P[A-G]\d+$")
    non_generic = [n for n in cand_names if not generic_re.match(n.upper())]
    if non_generic:
        return non_generic[0]
    return cand_names[0]


def _is_low_ohm_series_resistor(comp: ComponentInfo) -> bool:
    """Detect <=100 ohm series damping / 0-ohm jumper resistors (never k/M pull-ups)."""
    for raw in (comp.value, comp.device_name):
        s = (raw or "").strip().upper()
        if not s:
            continue
        # Match explicit ohm values like 0R, 0Ω, 22R, 33R, 47R, 100R, 22_OHM, 0R0
        m = re.search(r"(?<![0-9.])(\d+(?:\.\d+)?)\s*(?:R\b|R0\b|Ω|OHM)", s)
        if m:
            try:
                if float(m.group(1)) <= 100.0:
                    return True
            except ValueError:
                pass
        # Match bare "0" or "22" or "33" in Value field (not part numbers)
        if raw == comp.value and re.fullmatch(r"\d+(?:\.\d+)?", s):
            try:
                if float(s) <= 100.0:
                    return True
            except ValueError:
                pass
    return False


def _normalize_power_net_name(raw_name: str) -> str:
    s = raw_name.strip()
    for prefix in ("Ground-", "Power-", "Netport-", "Port-"):
        if s.startswith(prefix) and len(s) > len(prefix):
            s = s[len(prefix) :]
    if s in ("3.3", "+3.3V", "+3V3", "3.3V", "VCC3V3", "VDD3V3"):
        return "3V3"
    if s in ("+5V", "5.0V", "VCC5V"):
        return "5V"
    return s


def _index_symbol_and_device_docs(
    docs: list[dict[str, Any]],
    symbol_pins: dict[str, list[dict[str, Any]]],
    symbol_is_special: dict[str, bool],
    symbol_titles: dict[str, str],
    device_meta: dict[str, dict[str, Any]],
) -> None:
    """Extract SYMBOL pin geometry and DEVICE metadata from any record-stream doc list."""
    for doc in docs:
        dh = doc["dochead"]
        dtype = dh.get("docType")
        uuid = dh.get("uuid", "")
        if dtype == "DEVICE":
            for rec in doc["records"]:
                if rec["head"].get("type") == "META" and not rec.get("deleted"):
                    device_meta[uuid] = rec["body"]
        elif dtype == "SYMBOL":
            pins: dict[str, dict[str, Any]] = {}
            attrs_by_parent: dict[str, dict[str, Any]] = defaultdict(dict)
            is_spec = False
            stitle = ""
            for rec in doc["records"]:
                rtype = rec["head"].get("type")
                rid = rec["head"].get("id", "")
                body = rec["body"]
                if rec.get("deleted"):
                    pins.pop(rid, None)
                    continue
                if rtype == "META":
                    stitle = str(body.get("title") or "")
                    tags = body.get("tags") or []
                    if (
                        "特殊器件" in tags
                        or body.get("docType") in (8, 18, 19)
                        or stitle.startswith(("Ground-", "Power-", "Netport-"))
                        or stitle.upper() in ("GND", "3V3", "3.3", "+3V3", "+5V", "5V", "VCC", "VDD")
                    ):
                        is_spec = True
                elif rtype == "PIN":
                    pins[rid] = {
                        "dotX": float(body.get("x", body.get("dotX", 0))),
                        "dotY": float(body.get("y", body.get("dotY", 0))),
                        "partId": str(body.get("partId") or ""),
                        "name": "",
                        "num": "",
                    }
                elif rtype == "ATTR":
                    pid = body.get("parentId")
                    if pid:
                        attrs_by_parent[pid][body.get("key", "")] = body.get("value")
            for pid, pinfo in pins.items():
                pa = attrs_by_parent.get(pid, {})
                pinfo["name"] = str(pa.get("Pin Name") or pa.get("Name") or pa.get("NAME") or pid)
                pinfo["num"] = str(pa.get("Pin Number") or pa.get("Number") or "")
            symbol_pins[uuid] = list(pins.values())
            symbol_is_special[uuid] = is_spec
            symbol_titles[uuid] = stitle


def parse_eprj3_project(project_dir: str | Path, registry: ChipRegistry | None = None) -> SemanticNetlistIR:
    """Parse an authentic EasyEDA Pro .eprj3 folder OR V3 .epro2 / .epru archive into a SemanticNetlistIR."""
    reg = registry or ChipRegistry()
    proj_path = Path(project_dir).resolve()
    unified_docs: list[dict[str, Any]] | None = None
    project_name = proj_path.stem

    if proj_path.is_file():
        suf = proj_path.suffix.lower()
        if suf == ".eprj2":
            raise ValueError(
                f"检测到旧版单文件工程 `{proj_path.name}` (.eprj2 SQLite 格式)。"
                "请在嘉立创EDA专业版 v4.1+ 中打开该工程并选择「文件 → 另存为工程文件夹 (.eprj3)」或导出 `.epro2` (V3格式) 后再导入 PinBridge。"
            )
        if suf == ".eprj3":
            index_data = json.loads(proj_path.read_text(encoding="utf-8"))
            project_name = index_data.get("name") or proj_path.stem
            proj_path = proj_path.parent
        elif suf == ".epro2":
            head = proj_path.read_bytes()[:64]
            if head.startswith(b"version https://git-lfs"):
                raise ValueError(
                    f"`{proj_path.name}` 是 Git LFS 文本指针文件（仅约 130 字节），并非真实的嘉立创 `.epro2` 压缩工程。"
                    "请先执行 `git lfs pull` 或在网页端下载 Raw/LFS 完整文件后再导入。"
                )
            try:
                zf_ctx = zipfile.ZipFile(proj_path, "r")
            except zipfile.BadZipFile as exc:
                raise ValueError(
                    f"`{proj_path.name}` 不是有效的 `.epro2` ZIP 工程包（文件可能已损坏或下载不完整），请在嘉立创EDA专业版重新导出后再试。"
                ) from exc
            with zf_ctx as zf:
                max_uncompressed = 80 * 1024 * 1024  # 80MB zip-bomb guard

                def _safe_zip_read(member_name: str, limit: int = max_uncompressed) -> bytes:
                    info = zf.getinfo(member_name)
                    if info.file_size > limit:
                        raise ValueError(
                            f"压缩包成员 `{member_name}` 声明解压体积过大（{info.file_size} bytes > {limit} bytes），已触发防炸弹保护！"
                        )
                    with zf.open(info, "r") as stream:
                        data = stream.read(limit + 1)
                    if len(data) > limit:
                        raise ValueError(
                            f"压缩包成员 `{member_name}` 实际解压体积超出安全上限（>{limit} bytes），已拦截！"
                        )
                    return data

                epru_names = [n for n in zf.namelist() if n.lower().endswith(".epru")]
                if not epru_names:
                    raise ValueError(f"压缩包 `{proj_path.name}` 中未找到 V3 `.epru` 工程数据流。")
                if "project2.json" in zf.namelist():
                    try:
                        p2 = json.loads(_safe_zip_read("project2.json", limit=4 * 1024 * 1024).decode("utf-8", errors="replace"))
                        if isinstance(p2, dict) and p2.get("title"):
                            project_name = str(p2["title"])
                    except json.JSONDecodeError:
                        pass
                unified_docs = parse_record_stream(_safe_zip_read(epru_names[0]).decode("utf-8", errors="replace"))
        elif suf == ".epru":
            p2_file = proj_path.parent / "project2.json"
            if p2_file.is_file():
                try:
                    p2 = json.loads(p2_file.read_text(encoding="utf-8", errors="replace"))
                    if p2.get("title"):
                        project_name = str(p2["title"])
                except json.JSONDecodeError:
                    pass
            unified_docs = parse_record_stream(proj_path.read_text(encoding="utf-8", errors="replace"))
        else:
            raise ValueError(f"不支持的文件类型 `{proj_path.suffix}`，请选择 .eprj3 工程目录或 .epro2 / .epru 工程文件。")
    else:
        eprj_files = list(proj_path.glob("*.eprj3"))
        epru_files = list(proj_path.glob("*.epru"))
        if eprj_files:
            index_file = eprj_files[0]
            index_data = json.loads(index_file.read_text(encoding="utf-8"))
            raw_name = str(index_data.get("name") or index_file.stem)
            project_name = re.sub(r"[\x00-\x1f\x7f]+", " ", raw_name).strip() or index_file.stem
        elif epru_files:
            p2_file = proj_path / "project2.json"
            if p2_file.is_file():
                try:
                    p2 = json.loads(p2_file.read_text(encoding="utf-8", errors="replace"))
                    if p2.get("title"):
                        project_name = str(p2["title"])
                except json.JSONDecodeError:
                    pass
            if not project_name or project_name == proj_path.name:
                project_name = epru_files[0].stem
            unified_docs = parse_record_stream(epru_files[0].read_text(encoding="utf-8", errors="replace"))
        else:
            eprj2_files = list(proj_path.glob("*.eprj2"))
            if eprj2_files:
                raise ValueError(
                    f"目录 `{proj_path.name}` 中只有旧版 .eprj2 文件。请在嘉立创EDA专业版 v4.1+ 中另存为 .eprj3 或 .epro2 后再导入。"
                )
            raise FileNotFoundError(f"在目录 {proj_path} 中未找到 .eprj3 或 .epru 工程文件")

    warnings: list[str] = []

    # 1. Collect schematic sheets and embedded symbol/device tables
    symbol_pins: dict[str, list[dict[str, Any]]] = {}
    symbol_is_special: dict[str, bool] = {}
    symbol_titles: dict[str, str] = {}
    device_meta: dict[str, dict[str, Any]] = {}
    sheet_entries: list[tuple[str, dict[str, Any]]] = []
    pcb_docs_list: list[dict[str, Any]] = []

    if unified_docs is not None:
        _index_symbol_and_device_docs(unified_docs, symbol_pins, symbol_is_special, symbol_titles, device_meta)
        all_pages = [d for d in unified_docs if d["dochead"].get("docType") == "SCH_PAGE"]
        # In multi-board .epru projects, group pages by parent schematic UUID and select the primary MCU schematic
        pages_by_sch: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for pg in all_pages:
            sch_uid = next(
                (str(r["body"].get("schematic") or "default") for r in pg["records"] if r["head"].get("type") == "META"),
                "default",
            )
            pages_by_sch[sch_uid].append(pg)

        selected_pages = all_pages
        if len(pages_by_sch) > 1:
            best_sch = None
            best_score = -1
            for sch_uid, pgs in pages_by_sch.items():
                score = 0
                for pg in pgs:
                    for r in pg["records"]:
                        if r.get("deleted") or r["head"].get("type") != "ATTR":
                            continue
                        k, v = r["body"].get("key"), r["body"].get("value")
                        if k == "Device" and v in device_meta:
                            dm = device_meta[v]
                            cand_nm = str(dm.get("title") or (dm.get("attributes") or {}).get("Manufacturer Part") or "")
                            if reg.resolve(cand_nm):
                                score += 100
                        elif k in ("Name", "Manufacturer Part") and isinstance(v, str) and reg.resolve(v):
                            score += 100
                score += len(pgs)
                if score > best_score:
                    best_score = score
                    best_sch = sch_uid
            if best_sch is not None:
                selected_pages = pages_by_sch[best_sch]
                if len(pages_by_sch) > 1:
                    warnings.append(f"多板工程包含 {len(pages_by_sch)} 套原理图，已自动聚焦主控所在原理图（{len(selected_pages)} 页）。")

        for idx, pg in enumerate(selected_pages):
            sheet_entries.append((f"S{idx}:{pg['dochead'].get('uuid', idx)}", pg))
        pcb_docs_list = [d for d in unified_docs if d["dochead"].get("docType") == "PCB"]
    else:
        esch_files = sorted(proj_path.glob("sch/**/*.esch2"))
        if not esch_files:
            warnings.append("工程中未找到 sch/**/*.esch2 原理图文件")
        for sheet_idx, esch in enumerate(esch_files):
            docs = parse_record_stream(esch.read_text(encoding="utf-8", errors="replace"))
            _index_symbol_and_device_docs(docs, symbol_pins, symbol_is_special, symbol_titles, device_meta)
            for pg_i, pg in enumerate(d for d in docs if d["dochead"].get("docType") == "SCH_PAGE"):
                sheet_entries.append((f"S{sheet_idx}_{pg_i}:{esch.stem}", pg))
        for epcb in sorted(proj_path.glob("pcb/**/*.epcb2")):
            pdocs = parse_record_stream(epcb.read_text(encoding="utf-8", errors="replace"))
            pcb_docs_list.extend(d for d in pdocs if d["dochead"].get("docType") == "PCB")

    uf = _UnionFind()
    point_to_net_names: dict[tuple[str, float, float], set[str]] = defaultdict(set)
    pin_instances: list[tuple[str, str, str, str, str, tuple[str, float, float]]] = []
    components_map: dict[str, ComponentInfo] = {}

    for sheet_key, page in sheet_entries:
        raw_attrs: dict[str, dict[str, Any]] = {}
        raw_comps: dict[str, dict[str, Any]] = {}
        raw_lines: dict[str, dict[str, Any]] = {}
        raw_wires: set[str] = set()

        for rec in page["records"]:
            rtype = rec["head"].get("type")
            rid = rec["head"].get("id", "")
            body = rec["body"]
            if rec.get("deleted"):
                if rtype == "ATTR":
                    raw_attrs.pop(rid, None)
                elif rtype == "COMPONENT":
                    raw_comps.pop(rid, None)
                elif rtype == "LINE":
                    raw_lines.pop(rid, None)
                elif rtype == "WIRE":
                    raw_wires.discard(rid)
                continue
            if rtype == "ATTR":
                raw_attrs[rid] = body
            elif rtype == "COMPONENT":
                raw_comps[rid] = body
            elif rtype == "WIRE":
                raw_wires.add(rid)
            elif rtype == "LINE" and body.get("lineGroup"):
                raw_lines[rid] = body

        page_attrs: dict[str, dict[str, Any]] = defaultdict(dict)
        standalone_net_labels: list[tuple[tuple[float, float], str]] = []
        for abody in raw_attrs.values():
            pid = abody.get("parentId")
            k = abody.get("key")
            v = abody.get("value")
            if pid and k:
                if v is not None:
                    page_attrs[pid][k] = v
            elif k == "NET" and v and abody.get("x") is not None and abody.get("y") is not None:
                standalone_net_labels.append(((round(float(abody["x"]), 2), round(float(abody["y"]), 2)), str(v)))

        wire_lines: dict[str, list[tuple[tuple[str, float, float], tuple[str, float, float]]]] = defaultdict(list)
        horiz_segs: dict[float, list[tuple[float, float, tuple[str, float, float]]]] = defaultdict(list)
        vert_segs: dict[float, list[tuple[float, float, tuple[str, float, float]]]] = defaultdict(list)

        for lbody in raw_lines.values():
            wg = lbody.get("lineGroup")
            if wg and (not raw_wires or wg in raw_wires):
                x1, y1 = round(float(lbody["startX"]), 2), round(float(lbody["startY"]), 2)
                x2, y2 = round(float(lbody["endX"]), 2), round(float(lbody["endY"]), 2)
                p1 = (sheet_key, x1, y1)
                p2 = (sheet_key, x2, y2)
                wire_lines[wg].append((p1, p2))
                if y1 == y2 and x1 != x2:
                    horiz_segs[y1].append((min(x1, x2), max(x1, x2), p1))
                elif x1 == x2 and y1 != y2:
                    vert_segs[x1].append((min(y1, y2), max(y1, y2), p1))

        def _stitch_point_to_wires(
            pt: tuple[str, float, float],
            h_map: dict[float, list[tuple[float, float, tuple[str, float, float]]]] = horiz_segs,
            v_map: dict[float, list[tuple[float, float, tuple[str, float, float]]]] = vert_segs,
        ) -> None:
            _, px, py = pt
            for lo_x, hi_x, anchor in h_map.get(py, ()):
                if lo_x <= px <= hi_x:
                    uf.union(pt, anchor)
            for lo_y, hi_y, anchor in v_map.get(px, ()):
                if lo_y <= py <= hi_y:
                    uf.union(pt, anchor)

        for wg_id, segs in wire_lines.items():
            net_label = page_attrs.get(wg_id, {}).get("NET")
            norm_net = _normalize_power_net_name(str(net_label)) if net_label else ""
            for p1, p2 in segs:
                uf.union(p1, p2)
                _stitch_point_to_wires(p1)
                _stitch_point_to_wires(p2)
                if norm_net:
                    point_to_net_names[p1].add(norm_net)
                    point_to_net_names[p2].add(norm_net)

        for (lx, ly), nval in standalone_net_labels:
            lpt = (sheet_key, lx, ly)
            point_to_net_names[lpt].add(_normalize_power_net_name(nval))
            _stitch_point_to_wires(lpt)

        # Process components (regular + power/port symbols)
        for cid, cbody in raw_comps.items():
            cattrs = page_attrs.get(cid, {})
            dev_uuid = str(cattrs.get("Device") or "")
            dev_info = device_meta.get(dev_uuid) or {}
            dev_attrs = dev_info.get("attributes") or {}
            sym_uuid = str(cattrs.get("Symbol") or dev_attrs.get("Symbol") or "")
            cx = float(cbody.get("x", 0))
            cy = float(cbody.get("y", 0))
            rot = float(cbody.get("rotation", 0))
            mir = bool(cbody.get("isMirror", False))
            comp_part_id = str(cbody.get("partId") or "")

            dev_name_raw = (cbody.get("attrs") or {}).get("DeviceName")
            dev_name = ""
            if isinstance(dev_name_raw, str) and dev_name_raw.strip().startswith("{"):
                try:
                    dev_name = json.loads(dev_name_raw).get("name", "")
                except json.JSONDecodeError:
                    dev_name = dev_name_raw
            elif isinstance(dev_name_raw, str):
                dev_name = dev_name_raw

            # Prefer authentic LCSC Manufacturer Part / Device title over placeholder "={Manufacturer Part}"
            if not dev_name or dev_name.startswith("="):
                dev_name = str(
                    cattrs.get("Manufacturer Part")
                    or dev_attrs.get("Manufacturer Part")
                    or dev_info.get("title")
                    or symbol_titles.get(sym_uuid)
                    or ""
                )
            stitle = symbol_titles.get(sym_uuid, "")

            # Skip drawing frames / title blocks
            desig_raw = str(cattrs.get("Designator") or "")
            if (
                "Border" in cattrs
                or any(tok in dev_name or tok in stitle for tok in ("Drawing-Symbol", "Sheet-Symbol", "Espressif-Symbol"))
                or desig_raw.startswith("Frame")
            ):
                continue

            # Power symbol / Ground / Netport block
            global_net = cattrs.get("Global Net Name")
            sym_pin_list = symbol_pins.get(sym_uuid, [])
            is_power_or_port = bool(
                global_net
                or symbol_is_special.get(sym_uuid, False)
                or (not desig_raw and len(sym_pin_list) == 1)
            )
            if is_power_or_port:
                raw_gname = str(global_net or cattrs.get("Name") or dev_name or stitle or "")
                gname = _normalize_power_net_name(raw_gname)
                if gname and not gname.startswith("="):
                    pt = (sheet_key, round(cx, 2), round(cy, 2))
                    point_to_net_names[pt].add(gname)
                    _stitch_point_to_wires(pt)
                    for pdef in sym_pin_list:
                        px, py = _transform_pin(cx, cy, rot, mir, pdef["dotX"], pdef["dotY"])
                        ppt = (sheet_key, px, py)
                        uf.union(pt, ppt)
                        _stitch_point_to_wires(ppt)
                        point_to_net_names[ppt].add(gname)
                continue

            # Net-Tie / Short-Symbol (e.g. Espressif Short-Symbol bridging GPIOx <-> peripheral net):
            # Electrically short all its pins together in Union-Find and omit from BOM components!
            if any(tok in dev_name or tok in stitle for tok in ("Short-Symbol", "NetTie", "NET_TIE", "SHORT_SYMBOL")):
                tie_pts: list[tuple[str, float, float]] = []
                for pdef in sym_pin_list:
                    px, py = _transform_pin(cx, cy, rot, mir, pdef["dotX"], pdef["dotY"])
                    ppt = (sheet_key, px, py)
                    uf.find(ppt)
                    _stitch_point_to_wires(ppt)
                    tie_pts.append(ppt)
                for p_extra in tie_pts[1:]:
                    uf.union(tie_pts[0], p_extra)
                continue

            desig = desig_raw or cid[:6]
            raw_val = str(cattrs.get("Value") or cattrs.get("Name") or dev_attrs.get("Value") or dev_attrs.get("Name") or "")
            val = "" if raw_val.startswith("=") else raw_val
            if not dev_name or dev_name.startswith("="):
                dev_name = val or desig
            role = _classify_role(desig, dev_name, reg)
            chip_spec = reg.resolve(dev_name) if role == "mcu" else None

            # Merge multi-unit schematic components sharing the same Designator (e.g. U1.1 + U1.2)
            existing_key = next((k for k, c in components_map.items() if c.designator == desig), None)
            if existing_key is not None:
                comp_key = existing_key
            else:
                comp_key = f"{sheet_key}:{cid}" if cid in components_map else cid
                components_map[comp_key] = ComponentInfo(
                    id=comp_key,
                    designator=desig,
                    device_name=dev_name,
                    value=val,
                    role=role,  # type: ignore[arg-type]
                )

            # Filter pins to matching multi-part unit if applicable
            if comp_part_id and any(p.get("partId") == comp_part_id for p in sym_pin_list):
                active_pins = [p for p in sym_pin_list if p.get("partId") == comp_part_id]
            else:
                active_pins = sym_pin_list

            for pdef in active_pins:
                px, py = _transform_pin(cx, cy, rot, mir, pdef["dotX"], pdef["dotY"])
                ppt = (sheet_key, px, py)
                uf.find(ppt)
                _stitch_point_to_wires(ppt)
                pname = pdef["name"]
                if chip_spec:
                    pname = _normalize_mcu_pin_name(pname, chip_spec.get("pins", {}))
                pin_instances.append((comp_key, desig, dev_name, pdef["num"], pname, ppt))

    # Resolve canonical net name per connected component (plus merge same-named global nets!)
    root_to_names: dict[Any, set[str]] = defaultdict(set)
    for pt, names in point_to_net_names.items():
        root_to_names[uf.find(pt)].update(names)

    # Global net names merge disjoint wire islands sharing the same label
    name_to_root: dict[str, Any] = {}
    for root, names in list(root_to_names.items()):
        for nm in names:
            if nm in name_to_root:
                uf.union(name_to_root[nm], root)
            else:
                name_to_root[nm] = root

    final_root_names: dict[Any, set[str]] = defaultdict(set)
    for pt, names in point_to_net_names.items():
        final_root_names[uf.find(pt)].update(names)

    nets_dict: dict[str, list[PinConnection]] = defaultdict(list)
    unnamed_counter = 1
    root_final_label: dict[Any, str] = {}

    for cid, desig, dev_name, pin_num, pin_name, pt in pin_instances:
        r = uf.find(pt)
        if r not in root_final_label:
            cand_names = sorted(final_root_names.get(r, set()))
            if cand_names:
                root_final_label[r] = _pick_canonical_net_label(cand_names)
            else:
                root_final_label[r] = f"NET_{unnamed_counter}"
                unnamed_counter += 1
        net_name = root_final_label[r]
        components_map[cid].pins[pin_name] = net_name
        nets_dict[net_name].append(
            PinConnection(
                designator=desig,
                device_name=dev_name,
                pin_num=pin_num,
                pin_name=pin_name,
                net_name=net_name,
            )
        )

    # 2. Parse PCB (.epcb2 or unified .epru PCB docs) read-only for board size & physical coordinates
    board_size_mm: tuple[float, float] | None = None
    test_points: list[dict[str, Any]] = []
    comp_by_desig = {c.designator: c for c in components_map.values()}

    # Pick the PCB doc that matches the most components (critical for multi-board .epru archives)
    best_pcb = None
    best_overlap = -1
    for pdoc in pcb_docs_list:
        p_desigs = {
            str(r["body"].get("value") or "")
            for r in pdoc["records"]
            if not r.get("deleted") and r["head"].get("type") == "ATTR" and r["body"].get("key") == "Designator"
        }
        ov = len(p_desigs & set(comp_by_desig.keys()))
        if ov > best_overlap:
            best_overlap = ov
            best_pcb = pdoc

    for pdoc in ([best_pcb] if best_pcb is not None else []):
        pattrs: dict[str, dict[str, Any]] = defaultdict(dict)
        pcomps: dict[str, dict[str, Any]] = {}
        pad_nets: dict[str, list[str]] = defaultdict(list)
        outline_pts: list[tuple[float, float]] = []
        rect_outlines: list[tuple[float, float, float, float]] = []
        for rec in pdoc["records"]:
            if rec.get("deleted"):
                continue
            rtype = rec["head"].get("type")
            rid = rec["head"].get("id", "")
            body = rec["body"]
            if rtype == "POLY" and (body.get("polyType") == "BOARD_OUTLINE" or body.get("layerId") == 11):
                path = body.get("path") or []
                if len(path) >= 5 and path[0] == "R":
                    ox, oy = float(path[1]), float(path[2])
                    w_mil, h_mil = float(path[3]), float(path[4])
                    rect_outlines.append((ox, oy, w_mil, h_mil))
                    board_size_mm = (round(abs(w_mil) * MIL_TO_MM, 2), round(abs(h_mil) * MIL_TO_MM, 2))
                else:
                    # Extract endpoint coordinate pairs from EasyEDA Pro POLY paths (e.g. [x1, y1, 'L', x2, y2] or 'CARC', r, x2, y2)
                    idx = 0
                    while idx < len(path):
                        tok = path[idx]
                        if isinstance(tok, (int, float)) and idx + 1 < len(path) and isinstance(path[idx + 1], (int, float)):
                            outline_pts.append((float(tok), float(path[idx + 1])))
                            idx += 2
                        elif isinstance(tok, str) and tok.upper() in ("CARC", "ARC"):
                            idx += 2  # skip command token and arc angle/radius parameter
                        else:
                            idx += 1
            elif rtype == "LINE" and body.get("layerId") == 11:
                outline_pts.append((float(body.get("startX", 0)), float(body.get("startY", 0))))
                outline_pts.append((float(body.get("endX", 0)), float(body.get("endY", 0))))
            elif rtype == "COMPONENT":
                pcomps[rid] = body
            elif rtype == "ATTR":
                pid = body.get("parentId")
                if pid and body.get("key"):
                    pattrs[pid][body["key"]] = body.get("value")
            elif rtype == "PAD_NET":
                try:
                    pid_arr = json.loads(rid)
                    if isinstance(pid_arr, list) and len(pid_arr) >= 2:
                        pad_nets[pid_arr[1]].append(str(body.get("padNet") or ""))
                except (json.JSONDecodeError, TypeError, ValueError):
                    continue

        # Resolve JLCEDA Pro POLY ["R", ox, oy, w, h] direction:
        # In JLCEDA Pro Cartesian Y-up coords, ["R", ox, oy, w, h] uses (ox, oy) as top-left
        # and spans Y in [oy - h, oy]; cross-check against component Y positions to handle both conventions.
        if rect_outlines:
            comp_ys = [float(c.get("y", 0)) for c in pcomps.values()]
            for ox, oy, w_mil, h_mil in rect_outlines:
                lo_down, hi_down = min(oy, oy - h_mil), max(oy, oy - h_mil)
                lo_up, hi_up = min(oy, oy + h_mil), max(oy, oy + h_mil)
                if comp_ys:
                    cnt_down = sum(1 for y in comp_ys if lo_down - 60 <= y <= hi_down + 60)
                    cnt_up = sum(1 for y in comp_ys if lo_up - 60 <= y <= hi_up + 60)
                    y_a, y_b = (lo_down, hi_down) if cnt_down >= cnt_up else (lo_up, hi_up)
                else:
                    y_a, y_b = (lo_down, hi_down)
                outline_pts.extend([(ox, y_a), (ox + w_mil, y_b)])

        # Normalize PCB coordinates relative to board origin (handles negative/offset real-world origins!)
        if outline_pts:
            all_x = [pt[0] for pt in outline_pts]
            all_y = [pt[1] for pt in outline_pts]
            if pcomps:
                comp_xs = [float(c.get("x", 0)) for c in pcomps.values()]
                comp_ys = [float(c.get("y", 0)) for c in pcomps.values()]
                # Expand slightly when overhanging connectors (e.g. direct-plug USB-C) extend past board edge
                min_x_mil = min(min(all_x), min(comp_xs) - 40.0)
                max_x_mil = max(max(all_x), max(comp_xs) + 40.0)
                min_y_mil = min(min(all_y), min(comp_ys) - 40.0)
                max_y_mil = max(max(all_y), max(comp_ys) + 40.0)
            else:
                min_x_mil, max_x_mil = min(all_x), max(all_x)
                min_y_mil, max_y_mil = min(all_y), max(all_y)
            if board_size_mm is None and max_x_mil > min_x_mil and max_y_mil > min_y_mil:
                board_size_mm = (
                    round((max_x_mil - min_x_mil) * MIL_TO_MM, 2),
                    round((max_y_mil - min_y_mil) * MIL_TO_MM, 2),
                )
        elif pcomps:
            xs = [float(c.get("x", 0)) for c in pcomps.values()]
            ys = [float(c.get("y", 0)) for c in pcomps.values()]
            min_x_mil = min(xs) - 80.0
            max_x_mil = max(xs) + 80.0
            min_y_mil = min(ys) - 80.0
            max_y_mil = max(ys) + 80.0
            board_size_mm = (
                round(max(10.0, (max_x_mil - min_x_mil) * MIL_TO_MM), 2),
                round(max(10.0, (max_y_mil - min_y_mil) * MIL_TO_MM), 2),
            )
        else:
            min_x_mil, min_y_mil = 0.0, 0.0

        for pcid, pcbody in pcomps.items():
            desig = str(pattrs.get(pcid, {}).get("Designator") or "")
            x_mm = round((float(pcbody.get("x", 0)) - min_x_mil) * MIL_TO_MM, 2)
            y_mm = round((float(pcbody.get("y", 0)) - min_y_mil) * MIL_TO_MM, 2)
            layer = "Top" if pcbody.get("layerId", 1) == 1 else "Bottom"
            if desig in comp_by_desig:
                comp_by_desig[desig].pcb_x_mm = x_mm
                comp_by_desig[desig].pcb_y_mm = y_mm
                comp_by_desig[desig].pcb_layer = layer
            if desig.upper().startswith("TP"):
                net_n = next((n for n in pad_nets.get(pcid, []) if n), "")
                test_points.append(
                    {"designator": desig, "net": net_n, "x_mm": x_mm, "y_mm": y_mm, "layer": layer}
                )

    # 3. Identify primary MCU (with multi-MCU awareness), power rails, and peripherals
    _pwr_pin_re = re.compile(r"^(GND|VSS|VSSA|VSSD|VDD|VDDA|VDDD|VBAT|VCC|3V3|5V|VBUS|AGND|PGND|EN|NRST|RESET|CHIP_PU)(?:[_0-9].*)?$")
    _pwr_net_re = re.compile(r"^(GND|AGND|PGND|VSS|3V3|5V|VBUS|VCC|VDD|VBAT|.*_3V3|.*_5V|.*_GND|.*_VCC|.*_VDD)$")

    mcu_candidates = [c for c in components_map.values() if c.role == "mcu"]
    mcu_comp: ComponentInfo | None = None
    if mcu_candidates:
        # Select the MCU with the largest number of connected pins as the primary host MCU
        mcu_candidates.sort(key=lambda c: len(c.pins), reverse=True)
        mcu_comp = mcu_candidates[0]
        if len(mcu_candidates) > 1:
            co_desc = ", ".join(
                f"{c.designator}({(reg.resolve(c.device_name) or {}).get('chip_id', c.device_name)})"
                for c in mcu_candidates[1:]
            )
            warnings.append(
                f"检测到多主控架构（共 {len(mcu_candidates)} 颗 MCU）：已选定主控 {mcu_comp.designator}，协处理器：{co_desc}。"
            )
    else:
        # Core-board socket detection: aggregate 1-2 multi-pin headers carrying STM32 (PA/PB/PC) or ESP32 (GPIO) nets!
        stm32_pin_re = re.compile(r"^P[A-C](?:1[0-5]|[0-9])$")
        esp_pin_re = re.compile(r"^(?:GPIO|IO)\d+$")
        stm32_hdrs: list[ComponentInfo] = []
        stm32_pin_map: dict[str, str] = {}
        esp_hdrs: list[ComponentInfo] = []
        esp_pin_map: dict[str, str] = {}
        for c in components_map.values():
            if len(c.pins) < 8:
                continue
            s_hits = {n.upper(): n for n in c.pins.values() if stm32_pin_re.match(n.upper())}
            if len(s_hits) >= 6:
                stm32_hdrs.append(c)
                for k, v in s_hits.items():
                    stm32_pin_map[k] = v
                for n in c.pins.values():
                    nu = n.upper()
                    if nu in ("3V3", "VDD", "VDDA", "GND", "VBAT", "NRST", "RESET"):
                        stm32_pin_map.setdefault("3V3" if nu in ("3V3", "VDD") else nu, n)
            e_hits = {n.upper(): n for n in c.pins.values() if esp_pin_re.match(n.upper())}
            if len(e_hits) >= 6:
                esp_hdrs.append(c)
                for k, v in e_hits.items():
                    canon = k if k.startswith("GPIO") else f"GPIO{k[2:]}"
                    esp_pin_map[canon] = v
                for n in c.pins.values():
                    nu = n.upper()
                    if nu in ("3V3", "GND", "EN"):
                        esp_pin_map.setdefault(nu, n)

        if len(stm32_pin_map) >= 12 and reg.resolve("STM32F103C8T6"):
            hdr_names = "+".join(h.designator for h in stm32_hdrs[:3])
            mcu_comp = ComponentInfo(
                id="virtual_stm32_core_socket",
                designator=f"STM32核心板({hdr_names})",
                device_name="STM32F103C8T6",
                role="mcu",
                value="CoreBoardSocket",
                pins=stm32_pin_map,
            )
            components_map[mcu_comp.id] = mcu_comp
            warnings.append(
                f"检测到 STM32 核心板排母插槽（{hdr_names}，共 {len(stm32_pin_map)} 路引脚），已自动聚合为 STM32F103C8T6 核心板模式。"
            )
        elif len(esp_pin_map) >= 12 and reg.resolve("ESP32-S3"):
            hdr_names = "+".join(h.designator for h in esp_hdrs[:3])
            mcu_comp = ComponentInfo(
                id="virtual_esp_core_socket",
                designator=f"ESP核心板({hdr_names})",
                device_name="ESP32-S3",
                role="mcu",
                value="CoreBoardSocket",
                pins=esp_pin_map,
            )
            components_map[mcu_comp.id] = mcu_comp
            warnings.append(
                f"检测到 ESP 核心板排母插槽（{hdr_names}，共 {len(esp_pin_map)} 路引脚），已自动聚合为 ESP32-S3 核心板模式。"
            )

    mcu_chip_data = reg.resolve(mcu_comp.device_name) if mcu_comp else None
    mcu_chip_id = mcu_chip_data["chip_id"] if mcu_chip_data else (mcu_comp.device_name if mcu_comp else None)

    mcu_pins_by_net: dict[str, list[str]] = defaultdict(list)
    if mcu_comp:
        for pname, nname in mcu_comp.pins.items():
            pup = pname.upper()
            nup = nname.upper()
            if _pwr_pin_re.match(pup) or _pwr_net_re.match(nup):
                continue
            mcu_pins_by_net[nname].append(pname)

    # Trace 1-hop low-ohm series damping / 0R jumper resistors (<=100R) between MCU and peripherals
    if mcu_pins_by_net:
        bridged_additions: list[tuple[str, list[str]]] = []
        for c in components_map.values():
            if c.role != "resistor" or not _is_low_ohm_series_resistor(c):
                continue
            p_nets = list(dict.fromkeys(c.pins.values()))
            if len(p_nets) != 2:
                continue
            na, nb = p_nets[0], p_nets[1]
            if _pwr_net_re.match(na.upper()) or _pwr_net_re.match(nb.upper()):
                continue
            if na in mcu_pins_by_net and nb not in mcu_pins_by_net:
                bridged_additions.append((nb, list(mcu_pins_by_net[na])))
            elif nb in mcu_pins_by_net and na not in mcu_pins_by_net:
                bridged_additions.append((na, list(mcu_pins_by_net[nb])))
        for target_net, pins_list in bridged_additions:
            for p in pins_list:
                if p not in mcu_pins_by_net[target_net]:
                    mcu_pins_by_net[target_net].append(p)

    peripherals: list[PeripheralBinding] = []
    for c in components_map.values():
        if c.role in ("peripheral", "led", "connector"):
            pb = _detect_peripheral_bus(c, mcu_pins_by_net)
            if pb:
                peripherals.append(pb)

    power_rails = sorted(
        n
        for n in nets_dict
        if any(k in n.upper() for k in ("3V3", "5V", "VBUS", "VCC", "VDD", "GND", "VBAT"))
    )

    return SemanticNetlistIR(
        project_name=project_name,
        project_path=str(proj_path).replace("\\", "/"),
        mcu_designator=mcu_comp.designator if mcu_comp else None,
        mcu_chip=mcu_chip_id,
        power_rails=power_rails,
        components=sorted(components_map.values(), key=lambda c: c.designator),
        nets={k: v for k, v in sorted(nets_dict.items())},
        peripherals=peripherals,
        crystals=_extract_crystal_topologies(list(components_map.values()), mcu_comp),
        pcb_board_size_mm=board_size_mm,
        test_points=sorted(test_points, key=lambda t: t["designator"]),
        parse_warnings=warnings,
    )
