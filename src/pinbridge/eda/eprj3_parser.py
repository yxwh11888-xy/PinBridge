from __future__ import annotations

import json
import math
from collections import defaultdict
from pathlib import Path
from typing import Any

from pinbridge.core.chips import ChipRegistry
from pinbridge.core.models import (
    ComponentInfo,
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
        body: Any = None
        if rest.strip():
            try:
                body = json.loads(rest)
            except json.JSONDecodeError:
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
    px = -dot_x if is_mirror else dot_x
    py = dot_y
    rad = math.radians(rotation_deg)
    c, s = math.cos(rad), math.sin(rad)
    rx = px * c - py * s
    ry = px * s + py * c
    return (round(comp_x + rx, 2), round(comp_y + ry, 2))


def _classify_role(designator: str, device_name: str, registry: ChipRegistry) -> str:
    d_up = designator.upper()
    dev_up = device_name.upper()
    if d_up.startswith("TP") or "TEST_POINT" in dev_up or "TEST-POINT" in dev_up:
        return "other"
    if registry.resolve(device_name):
        return "mcu"
    if d_up.startswith("R") and not d_up.startswith("RN"):
        return "resistor"
    if d_up.startswith("C"):
        return "capacitor"
    if d_up.startswith("LED") or "WS2812" in dev_up or "LED" in dev_up:
        return "led"
    if d_up.startswith(("J", "CN", "P", "USB")) or "TYPE-C" in dev_up or "USB" in dev_up:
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
        if up_pin in ("VCC", "VDD", "3V3", "5V", "VBUS", "GND", "VSS", "PGND", "AGND"):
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
    elif any(k in ("SCK", "BCLK", "WS", "LRCK", "SD", "DIN", "DOUT") for k in keys_up) and any(
        w in dev_up for w in ("INMP441", "MAX98357", "I2S", "ES8311", "MIC", "AMP")
    ):
        bus = "I2S"
    elif any(k in ("MOSI", "MISO", "SCLK", "CS", "NSS") for k in keys_up) or any("SPI" in n for n in nets_up):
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
        if "SSD1306" in dev_up or "OLED" in dev_up:
            i2c_addr = "0x3C"
        elif "SHT30" in dev_up or "SHT31" in dev_up:
            i2c_addr = "0x44"
        elif "BME280" in dev_up or "BMP280" in dev_up:
            i2c_addr = "0x76"
        elif "MPU6050" in dev_up:
            i2c_addr = "0x68"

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


def parse_eprj3_project(project_dir: str | Path, registry: ChipRegistry | None = None) -> SemanticNetlistIR:
    """Parse an authentic EasyEDA Pro .eprj3 folder project into a SemanticNetlistIR."""
    reg = registry or ChipRegistry()
    proj_path = Path(project_dir).resolve()
    if proj_path.is_file():
        if proj_path.suffix.lower() == ".eprj2":
            raise ValueError(
                f"检测到旧版单文件工程 `{proj_path.name}` (.eprj2 SQLite 格式)。"
                "请在嘉立创EDA专业版 v4.1+ 中打开该工程并选择「文件 → 另存为工程文件夹 (.eprj3)」后再导入 PinBridge。"
            )
        if proj_path.suffix.lower() == ".eprj3":
            index_file = proj_path
            proj_path = proj_path.parent
        else:
            raise ValueError(f"不支持的文件类型 `{proj_path.suffix}`，请选择 .eprj3 工程目录或 .eprj3 索引文件。")
    else:
        eprj_files = list(proj_path.glob("*.eprj3"))
        if not eprj_files:
            eprj2_files = list(proj_path.glob("*.eprj2"))
            if eprj2_files:
                raise ValueError(
                    f"目录 `{proj_path.name}` 中只有旧版 .eprj2 文件。请在嘉立创EDA专业版 v4.1+ 中另存为 .eprj3 工程文件夹后再导入。"
                )
            raise FileNotFoundError(f"在目录 {proj_path} 中未找到 .eprj3 工程索引文件")
        index_file = eprj_files[0]

    index_data = json.loads(index_file.read_text(encoding="utf-8"))
    project_name = index_data.get("name") or index_file.stem
    warnings: list[str] = []

    # 1. Parse all schematic sheets (.esch2) with strict per-sheet geometric coordinate isolation
    esch_files = sorted(proj_path.glob("sch/**/*.esch2"))
    if not esch_files:
        warnings.append("工程中未找到 sch/**/*.esch2 原理图文件")

    uf = _UnionFind()
    point_to_net_names: dict[tuple[str, float, float], set[str]] = defaultdict(set)
    pin_instances: list[tuple[str, str, str, str, str, tuple[str, float, float]]] = []
    components_map: dict[str, ComponentInfo] = {}

    for sheet_idx, esch in enumerate(esch_files):
        sheet_key = f"S{sheet_idx}:{esch.stem}"
        docs = parse_record_stream(esch.read_text(encoding="utf-8"))
        # Index embedded SYMBOL & DEVICE docs by uuid
        symbol_pins: dict[str, list[dict[str, Any]]] = {}
        symbol_is_special: dict[str, bool] = {}
        device_meta: dict[str, dict[str, Any]] = {}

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
                for rec in doc["records"]:
                    rtype = rec["head"].get("type")
                    rid = rec["head"].get("id", "")
                    body = rec["body"]
                    if rec.get("deleted"):
                        pins.pop(rid, None)
                        continue
                    if rtype == "META":
                        tags = body.get("tags") or []
                        if "特殊器件" in tags or body.get("docType") in (8, 18, 19):
                            is_spec = True
                    elif rtype == "PIN":
                        pins[rid] = {
                            "dotX": float(body.get("x", body.get("dotX", 0))),
                            "dotY": float(body.get("y", body.get("dotY", 0))),
                            "name": "",
                            "num": "",
                        }
                    elif rtype == "ATTR":
                        pid = body.get("parentId")
                        if pid:
                            attrs_by_parent[pid][body.get("key", "")] = body.get("value")
                for pid, pinfo in pins.items():
                    pa = attrs_by_parent.get(pid, {})
                    pinfo["name"] = str(pa.get("Pin Name") or pa.get("Name") or pid)
                    pinfo["num"] = str(pa.get("Pin Number") or "")
                symbol_pins[uuid] = list(pins.values())
                symbol_is_special[uuid] = is_spec

        # Parse main SCH_PAGE doc (with tombstone replay!)
        page_docs = [d for d in docs if d["dochead"].get("docType") == "SCH_PAGE"]
        for page in page_docs:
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

            # Connect wire segments, stitch T-junctions, and apply wire NET labels
            for wg_id, segs in wire_lines.items():
                net_label = page_attrs.get(wg_id, {}).get("NET")
                for p1, p2 in segs:
                    uf.union(p1, p2)
                    _stitch_point_to_wires(p1)
                    _stitch_point_to_wires(p2)
                    if net_label:
                        point_to_net_names[p1].add(str(net_label))
                        point_to_net_names[p2].add(str(net_label))

            # Apply standalone net labels (e.g., created via SCH_SourcePrimitiveAttribute.addNetLabel)
            for (lx, ly), nval in standalone_net_labels:
                lpt = (sheet_key, lx, ly)
                point_to_net_names[lpt].add(nval)
                _stitch_point_to_wires(lpt)

            # Process components (regular + power/port symbols)
            for cid, cbody in raw_comps.items():
                cattrs = page_attrs.get(cid, {})
                sym_uuid = str(cattrs.get("Symbol") or "")
                dev_uuid = str(cattrs.get("Device") or "")
                cx = float(cbody.get("x", 0))
                cy = float(cbody.get("y", 0))
                rot = float(cbody.get("rotation", 0))
                mir = bool(cbody.get("isMirror", False))

                dev_name_raw = (cbody.get("attrs") or {}).get("DeviceName")
                dev_name = ""
                if isinstance(dev_name_raw, str) and dev_name_raw.strip().startswith("{"):
                    try:
                        dev_name = json.loads(dev_name_raw).get("name", "")
                    except json.JSONDecodeError:
                        dev_name = dev_name_raw
                elif isinstance(dev_name_raw, str):
                    dev_name = dev_name_raw
                if not dev_name and dev_uuid in device_meta:
                    dev_name = str(device_meta[dev_uuid].get("title") or "")

                # Skip drawing frame
                if "Drawing-Symbol" in dev_name or str(cattrs.get("Designator") or "").startswith("Frame"):
                    continue

                # Power symbol / Port block
                global_net = cattrs.get("Global Net Name")
                if global_net or symbol_is_special.get(sym_uuid, False):
                    gname = str(global_net or cattrs.get("Name") or "")
                    if gname:
                        pt = (sheet_key, round(cx, 2), round(cy, 2))
                        point_to_net_names[pt].add(gname)
                        _stitch_point_to_wires(pt)
                        for pdef in symbol_pins.get(sym_uuid, []):
                            px, py = _transform_pin(cx, cy, rot, mir, pdef["dotX"], pdef["dotY"])
                            ppt = (sheet_key, px, py)
                            uf.union(pt, ppt)
                            _stitch_point_to_wires(ppt)
                            point_to_net_names[ppt].add(gname)
                    continue

                desig = str(cattrs.get("Designator") or cid[:6])
                dev_attrs = (device_meta.get(dev_uuid) or {}).get("attributes") or {}
                val = str(cattrs.get("Value") or cattrs.get("Name") or dev_attrs.get("Value") or dev_attrs.get("Name") or "")
                if not dev_name:
                    dev_name = val or desig
                role = _classify_role(desig, dev_name, reg)
                comp_key = f"{sheet_key}:{cid}" if cid in components_map else cid
                components_map[comp_key] = ComponentInfo(
                    id=comp_key,
                    designator=desig,
                    device_name=dev_name,
                    value=val,
                    role=role,  # type: ignore[arg-type]
                )
                for pdef in symbol_pins.get(sym_uuid, []):
                    px, py = _transform_pin(cx, cy, rot, mir, pdef["dotX"], pdef["dotY"])
                    ppt = (sheet_key, px, py)
                    uf.find(ppt)
                    _stitch_point_to_wires(ppt)
                    pin_instances.append((comp_key, desig, dev_name, pdef["num"], pdef["name"], ppt))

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
                # Prefer power rail name if present
                pwr = [n for n in cand_names if n.upper() in ("GND", "3V3", "5V", "VCC", "VBUS", "VDD")]
                root_final_label[r] = pwr[0] if pwr else cand_names[0]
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

    # 2. Parse PCB (.epcb2) read-only for board size & component/test-point coordinates
    epcb_files = sorted(proj_path.glob("pcb/**/*.epcb2"))
    board_size_mm: tuple[float, float] | None = None
    test_points: list[dict[str, Any]] = []
    comp_by_desig = {c.designator: c for c in components_map.values()}

    for epcb in epcb_files:
        pdocs = parse_record_stream(epcb.read_text(encoding="utf-8"))
        pcb_main = [d for d in pdocs if d["dochead"].get("docType") == "PCB"]
        for pdoc in pcb_main:
            pattrs: dict[str, dict[str, Any]] = defaultdict(dict)
            pcomps: dict[str, dict[str, Any]] = {}
            pad_nets: dict[str, list[str]] = defaultdict(list)
            for rec in pdoc["records"]:
                rtype = rec["head"].get("type")
                rid = rec["head"].get("id", "")
                body = rec["body"]
                if rtype == "POLY" and body.get("polyType") == "BOARD_OUTLINE":
                    path = body.get("path") or []
                    if len(path) >= 5 and path[0] == "R":
                        w_mm = round(float(path[3]) * MIL_TO_MM, 2)
                        h_mm = round(float(path[4]) * MIL_TO_MM, 2)
                        board_size_mm = (w_mm, h_mm)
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

            for pcid, pcbody in pcomps.items():
                desig = str(pattrs.get(pcid, {}).get("Designator") or "")
                x_mm = round(float(pcbody.get("x", 0)) * MIL_TO_MM, 2)
                y_mm = round(float(pcbody.get("y", 0)) * MIL_TO_MM, 2)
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

    # 3. Identify MCU, power rails, and peripherals
    mcu_comp = next((c for c in components_map.values() if c.role == "mcu"), None)
    mcu_chip_data = reg.resolve(mcu_comp.device_name) if mcu_comp else None
    mcu_chip_id = mcu_chip_data["chip_id"] if mcu_chip_data else (mcu_comp.device_name if mcu_comp else None)

    mcu_pins_by_net: dict[str, list[str]] = defaultdict(list)
    if mcu_comp:
        for pname, nname in mcu_comp.pins.items():
            if pname.upper() not in ("GND", "3V3", "5V", "VCC", "VDD", "EN", "NRST"):
                mcu_pins_by_net[nname].append(pname)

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
        pcb_board_size_mm=board_size_mm,
        test_points=sorted(test_points, key=lambda t: t["designator"]),
        parse_warnings=warnings,
    )
