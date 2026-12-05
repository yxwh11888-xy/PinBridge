"""Deterministic builder for PinBridge's 4 authentic EasyEDA Pro .eprj3/.esch2/.epcb2 demo projects.

Record grammar strictly follows EasyEDA Pro format-reference.md:
  {"type":"TYPE","ticket":N,"id":"..."}||{body}|
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any


def _hex16(seed: str) -> str:
    return hashlib.md5(seed.encode("utf-8")).hexdigest()[:16]


def _hex32(seed: str) -> str:
    return hashlib.md5(seed.encode("utf-8")).hexdigest()


def _emit_symbol_doc(sym_uuid: str, title: str, pin_names: list[str], client_id: str) -> list[str]:
    lines = [
        f'{{"type":"DOCHEAD","ticket":1}}||{{"docType":"SYMBOL","client":"{client_id}","uuid":"{sym_uuid}","updateTime":1796400000000,"version":"1796400000000","editVersion":"4.1.126"}}|',
        f'{{"type":"META","ticket":2,"id":"META"}}||{{"title":"{title}","docType":2,"tags":[]}}|',
        '{"type":"CANVAS","ticket":3,"id":"CANVAS"}||{"originX":0,"originY":0}|',
    ]
    t = 4
    for idx, pname in enumerate(pin_names, 1):
        pid = f"p_{idx}"
        dot_x = -20 if idx <= (len(pin_names) + 1) // 2 else 20
        dot_y = (idx - 1) * -20 if idx <= (len(pin_names) + 1) // 2 else (idx - (len(pin_names) + 1) // 2 - 1) * -20
        lines.append(f'{{"type":"PIN","ticket":{t},"id":"{pid}"}}||{{"partId":"pid1","dotX":{dot_x},"dotY":{dot_y},"rotation":0,"length":10,"display":true}}|')
        t += 1
        lines.append(f'{{"type":"ATTR","ticket":{t},"id":"{pid}_nm"}}||{{"parentId":"{pid}","key":"Pin Name","value":"{pname}"}}|')
        t += 1
        lines.append(f'{{"type":"ATTR","ticket":{t},"id":"{pid}_no"}}||{{"parentId":"{pid}","key":"Pin Number","value":"{idx}"}}|')
        t += 1
    return lines


def _build_eprj3_project(
    base_dir: Path,
    name: str,
    components: list[dict[str, Any]],
    board_w_mil: int = 2000,
    board_h_mil: int = 1400,
    test_points: list[dict[str, Any]] | None = None,
) -> None:
    proj_dir = base_dir / name
    sch_dir = proj_dir / "sch" / "Schematic1"
    pcb_dir = proj_dir / "pcb"
    sch_dir.mkdir(parents=True, exist_ok=True)
    pcb_dir.mkdir(parents=True, exist_ok=True)

    owner_uuid = _hex32(f"pinbridge-owner-{name}")
    client_id = _hex16(owner_uuid)
    board_uuid = _hex16(f"board-{name}")
    sch_uuid = _hex16(f"sch-{name}")
    sheet_uuid = _hex16(f"sheet-{name}")
    pcb_uuid = _hex16(f"pcb-{name}")

    # 1. Index file <name>.eprj3
    index_obj = {
        "name": name,
        "format": "folder",
        "owner_uuid": owner_uuid,
        "creator_uuid": owner_uuid,
        "modifier_uuid": owner_uuid,
        "created_at": "2026-12-05 16:00:00",
        "updated_at": "2026-12-05 16:00:00",
        "pcb_count": 1,
        "profile": {
            "boards": {board_uuid: {"uuid": board_uuid, "title": "Board1", "zIndex": 1}},
            "schematics": {sch_uuid: {"uuid": sch_uuid, "name": "Schematic1", "board": board_uuid, "version": "1796400000000", "updateTime": 1796400000000}},
            "sheets": {sheet_uuid: {"uuid": sheet_uuid, "title": "P1", "schematic_uuid": sch_uuid, "zIndex": 1, "version": "1796400000000", "updateTime": 1796400000000}},
            "pcbs": {pcb_uuid: {"uuid": pcb_uuid, "title": "PCB1", "board": board_uuid, "version": "1796400000000", "updateTime": 1796400000000}},
            "panels": {},
            "blockSymbols": {},
            "simSchematics": {},
            "simulations": {},
            "owner": {"uuid": owner_uuid},
        },
    }
    (proj_dir / f"{name}.eprj3").write_text(json.dumps(index_obj, ensure_ascii=False, indent=2), encoding="utf-8")
    (sch_dir / "Schematic1.ecfg").write_text(
        f'{{"type":"DOCHEAD","ticket":1}}||{{"docType":"SCH","client":"{client_id}","uuid":"{sch_uuid}"}}|\n',
        encoding="utf-8",
    )
    (sch_dir / "Schematic1.evar").write_text("", encoding="utf-8")

    # 2. Schematic container P1.esch2
    esch_lines: list[str] = []
    sym_uuids: dict[str, str] = {}
    sym_pin_offsets: dict[str, dict[str, tuple[int, int]]] = {}

    for comp in components:
        skey = comp["symbol_key"]
        if skey not in sym_uuids:
            suuid = _hex16(f"sym-{name}-{skey}")
            sym_uuids[skey] = suuid
            pin_names = comp["symbol_pins"]
            esch_lines.extend(_emit_symbol_doc(suuid, skey, pin_names, client_id))
            offsets = {}
            half = (len(pin_names) + 1) // 2
            for idx, pn in enumerate(pin_names, 1):
                dx = -20 if idx <= half else 20
                dy = (idx - 1) * -20 if idx <= half else (idx - half - 1) * -20
                offsets[pn] = (dx, dy)
            sym_pin_offsets[skey] = offsets

    # Main SCH_PAGE doc
    esch_lines.append(
        f'{{"type":"DOCHEAD","ticket":1}}||{{"docType":"SCH_PAGE","client":"{client_id}","uuid":"{sheet_uuid}","updateTime":1796400000000,"version":"1796400000000","editVersion":"4.1.126"}}|'
    )
    esch_lines.append(f'{{"type":"META","ticket":2,"id":"META"}}||{{"title":"P1","schematic":"{sch_uuid}","source":"","zIndex":1}}|')
    esch_lines.append('{"type":"CANVAS","ticket":3,"id":"CANVAS"}||{"originX":0,"originY":0}|')

    t = 10
    for idx, comp in enumerate(components, 1):
        cid = _hex16(f"comp-{name}-{comp['designator']}")
        cx, cy = comp["sch_x"], comp["sch_y"]
        suuid = sym_uuids[comp["symbol_key"]]
        dev_attr = json.dumps({"uuid": _hex16(comp["device"]), "name": comp["device"], "source": ""}, ensure_ascii=False)
        comp_body = {
            "partId": "pid1",
            "x": cx,
            "y": cy,
            "rotation": 0,
            "isMirror": False,
            "attrs": {"DeviceName": dev_attr},
            "zIndex": 20 + idx,
        }
        esch_lines.append(f'{{"type":"COMPONENT","ticket":{t},"id":"{cid}"}}||{json.dumps(comp_body, ensure_ascii=False)}|')
        t += 1
        for ak, av in [
            ("Symbol", suuid),
            ("Designator", comp["designator"]),
            ("Value", comp.get("value", comp["device"])),
            ("Unique ID", f"gge{idx}"),
        ]:
            esch_lines.append(
                f'{{"type":"ATTR","ticket":{t},"id":"{cid}_{ak}"}}||{{"parentId":"{cid}","key":"{ak}","value":"{av}"}}|'
            )
            t += 1

        # Emit authentic WIRE + LINE + NET ATTR anchored at exact pin coordinates!
        offsets = sym_pin_offsets[comp["symbol_key"]]
        for pin_name, net_name in comp["pin_nets"].items():
            dx, dy = offsets[pin_name]
            px, py = cx + dx, cy + dy
            ex = px - 15 if dx < 0 else px + 15
            wid = _hex16(f"wire-{name}-{comp['designator']}-{pin_name}")
            esch_lines.append(f'{{"type":"WIRE","ticket":{t},"id":"{wid}"}}||{{"zIndex":80}}|')
            t += 1
            esch_lines.append(
                f'{{"type":"LINE","ticket":{t},"id":"{wid}_l"}}||{{"startX":{px},"startY":{py},"endX":{ex},"endY":{py},"lineGroup":"{wid}"}}|'
            )
            t += 1
            esch_lines.append(
                f'{{"type":"ATTR","ticket":{t},"id":"{wid}_n"}}||{{"parentId":"{wid}","key":"NET","value":"{net_name}"}}|'
            )
            t += 1

    (sch_dir / "P1.esch2").write_text("\n".join(esch_lines) + "\n", encoding="utf-8")

    # 3. PCB container PCB1.epcb2
    epcb_lines = [
        f'{{"type":"DOCHEAD","ticket":1}}||{{"docType":"PCB","client":"{client_id}","uuid":"{pcb_uuid}","updateTime":1796400000000,"version":"1796400000000","editVersion":"4.1.126"}}|',
        '{"type":"META","ticket":2,"id":"META"}||{"title":"PCB1"}|',
        '{"type":"LAYER","ticket":3,"id":"[\\"LAYER\\",1]"}||{"layerId":1,"layerType":"TOP","layerName":"Top Layer","use":true,"show":true}|',
        '{"type":"NET","ticket":4,"id":"[\\"NET\\",\\"\\"]"}||{}|',
        f'{{"type":"POLY","ticket":5,"id":"outline1"}}||{{"partitionId":"","groupId":0,"netName":"","layerId":11,"width":10,"path":["R",0,{board_h_mil},{board_w_mil},{board_h_mil},0,0],"locked":false,"zIndex":-1,"polyType":"BOARD_OUTLINE"}}|',
    ]
    pt = 10
    for comp in components:
        pcid = _hex16(f"pcbcomp-{name}-{comp['designator']}")
        px_mil = comp.get("pcb_x_mil", 500)
        py_mil = comp.get("pcb_y_mil", 500)
        epcb_lines.append(
            f'{{"type":"COMPONENT","ticket":{pt},"id":"{pcid}"}}||{{"partitionId":"","groupId":0,"layerId":1,"x":{px_mil},"y":{py_mil},"angle":0,"attrs":{{"Designator":"{comp["designator"]}"}},"locked":false,"zIndex":-1}}|'
        )
        pt += 1
        epcb_lines.append(
            f'{{"type":"ATTR","ticket":{pt},"id":"{pcid}_des"}}||{{"parentId":"{pcid}","key":"Designator","value":"{comp["designator"]}"}}|'
        )
        pt += 1

    for tp in test_points or []:
        tpid = _hex16(f"tp-{name}-{tp['designator']}")
        epcb_lines.append(
            f'{{"type":"COMPONENT","ticket":{pt},"id":"{tpid}"}}||{{"partitionId":"","groupId":0,"layerId":1,"x":{tp["x_mil"]},"y":{tp["y_mil"]},"angle":0,"attrs":{{}},"locked":false,"zIndex":-1}}|'
        )
        pt += 1
        epcb_lines.append(
            f'{{"type":"ATTR","ticket":{pt},"id":"{tpid}_des"}}||{{"parentId":"{tpid}","key":"Designator","value":"{tp["designator"]}"}}|'
        )
        pt += 1
        epcb_lines.append(
            f'{{"type":"PAD_NET","ticket":{pt},"id":"[\\"PAD_NET\\",\\"{tpid}\\",\\"1\\",\\"e1\\"]"}}||{{"partitionId":"","padNet":"{tp["net"]}"}}|'
        )
        pt += 1

    (pcb_dir / "PCB1.epcb2").write_text("\n".join(epcb_lines) + "\n", encoding="utf-8")


def build_all_demos(examples_root: Path) -> list[str]:
    esp32s3_pins = [
        "3V3", "GND", "EN", "GPIO0", "GPIO1", "GPIO2", "GPIO4", "GPIO5", "GPIO6", "GPIO7",
        "GPIO8", "GPIO9", "GPIO10", "GPIO11", "GPIO12", "GPIO13", "GPIO14",
        "GPIO15", "GPIO16", "GPIO17", "GPIO18", "GPIO21", "GPIO38", "GPIO45", "GPIO46", "GPIO48",
    ]
    res_pins = ["1", "2"]

    # Case 1: Clean ESP32-S3 AI Badge (Normal end-to-end)
    case1_comps = [
        {
            "designator": "U1", "device": "ESP32-S3-WROOM-1", "symbol_key": "ESP32-S3", "symbol_pins": esp32s3_pins,
            "sch_x": 300, "sch_y": -300, "pcb_x_mil": 1000, "pcb_y_mil": 700,
            "pin_nets": {
                "3V3": "3V3", "GND": "GND", "GPIO8": "I2C0_SDA", "GPIO9": "I2C0_SCL",
                "GPIO4": "I2S_MIC_SCK", "GPIO5": "I2S_MIC_WS", "GPIO6": "I2S_MIC_SD",
                "GPIO15": "I2S_AMP_BCLK", "GPIO16": "I2S_AMP_LRC", "GPIO7": "I2S_AMP_DIN",
                "GPIO48": "RGB_LED_DIN",
            },
        },
        {
            "designator": "U2", "device": "SSD1306_OLED_096", "symbol_key": "OLED_I2C", "symbol_pins": ["VCC", "GND", "SCL", "SDA"],
            "sch_x": 620, "sch_y": -260, "pcb_x_mil": 1450, "pcb_y_mil": 950,
            "pin_nets": {"VCC": "3V3", "GND": "GND", "SCL": "I2C0_SCL", "SDA": "I2C0_SDA"},
        },
        {
            "designator": "U3", "device": "INMP441_MIC", "symbol_key": "INMP441", "symbol_pins": ["VDD", "GND", "SCK", "WS", "SD"],
            "sch_x": 620, "sch_y": -420, "pcb_x_mil": 480, "pcb_y_mil": 1020,
            "pin_nets": {"VDD": "3V3", "GND": "GND", "SCK": "I2S_MIC_SCK", "WS": "I2S_MIC_WS", "SD": "I2S_MIC_SD"},
        },
        {
            "designator": "U4", "device": "MAX98357A_AMP", "symbol_key": "MAX98357A", "symbol_pins": ["VDD", "GND", "BCLK", "LRCK", "DIN"],
            "sch_x": 620, "sch_y": -580, "pcb_x_mil": 1520, "pcb_y_mil": 380,
            "pin_nets": {"VDD": "3V3", "GND": "GND", "BCLK": "I2S_AMP_BCLK", "LRCK": "I2S_AMP_LRC", "DIN": "I2S_AMP_DIN"},
        },
        {
            "designator": "LED1", "device": "WS2812B-2020", "symbol_key": "WS2812", "symbol_pins": ["VDD", "GND", "DIN"],
            "sch_x": 620, "sch_y": -720, "pcb_x_mil": 380, "pcb_y_mil": 360,
            "pin_nets": {"VDD": "3V3", "GND": "GND", "DIN": "RGB_LED_DIN"},
        },
        {
            "designator": "R1", "device": "R0402_4.7k", "value": "4.7k", "symbol_key": "RES", "symbol_pins": res_pins,
            "sch_x": 480, "sch_y": -200, "pcb_x_mil": 1220, "pcb_y_mil": 880,
            "pin_nets": {"1": "I2C0_SDA", "2": "3V3"},
        },
        {
            "designator": "R2", "device": "R0402_4.7k", "value": "4.7k", "symbol_key": "RES", "symbol_pins": res_pins,
            "sch_x": 480, "sch_y": -260, "pcb_x_mil": 1220, "pcb_y_mil": 820,
            "pin_nets": {"1": "I2C0_SCL", "2": "3V3"},
        },
    ]
    _build_eprj3_project(
        examples_root,
        "esp32s3_ai_badge",
        case1_comps,
        board_w_mil=2165,  # ~55mm
        board_h_mil=1575,  # ~40mm
        test_points=[
            {"designator": "TP1", "net": "3V3", "x_mil": 280, "y_mil": 1320},
            {"designator": "TP2", "net": "GND", "x_mil": 280, "y_mil": 1180},
            {"designator": "TP3", "net": "I2C0_SDA", "x_mil": 1260, "y_mil": 960},
            {"designator": "TP4", "net": "I2C0_SCL", "x_mil": 1260, "y_mil": 860},
        ],
    )

    # Case 2: Faulty ESP32-S3 Board (3 injected realistic fatal bugs!)
    # Fault 1: GPIO0 Strapping pin pulled down by R_BAD1 to GND -> never boots!
    # Fault 2: I2C0_SDA & I2C0_SCL missing pull-up resistors -> I2C scan fails!
    # Fault 3: GPIO46 (input_only/strapping) driving WS2812/PWM LED output!
    case2_comps = [
        {
            "designator": "U1", "device": "ESP32-S3-WROOM-1", "symbol_key": "ESP32-S3", "symbol_pins": esp32s3_pins,
            "sch_x": 300, "sch_y": -300, "pcb_x_mil": 1000, "pcb_y_mil": 700,
            "pin_nets": {
                "3V3": "3V3", "GND": "GND",
                "GPIO0": "MOTOR_EN",          # Strapping pulled down!
                "GPIO8": "I2C0_SDA",          # Missing pull-up!
                "GPIO9": "I2C0_SCL",          # Missing pull-up!
                "GPIO46": "RGB_LED_DIN",      # input_only driven as WS2812 output!
            },
        },
        {
            "designator": "U2", "device": "SSD1306_OLED_096", "symbol_key": "OLED_I2C", "symbol_pins": ["VCC", "GND", "SCL", "SDA"],
            "sch_x": 620, "sch_y": -260, "pcb_x_mil": 1450, "pcb_y_mil": 950,
            "pin_nets": {"VCC": "3V3", "GND": "GND", "SCL": "I2C0_SCL", "SDA": "I2C0_SDA"},
        },
        {
            "designator": "LED1", "device": "WS2812B-2020", "symbol_key": "WS2812", "symbol_pins": ["VDD", "GND", "DIN"],
            "sch_x": 620, "sch_y": -440, "pcb_x_mil": 420, "pcb_y_mil": 400,
            "pin_nets": {"VDD": "3V3", "GND": "GND", "DIN": "RGB_LED_DIN"},
        },
        {
            "designator": "R_BAD1", "device": "R0402_10k", "value": "10k", "symbol_key": "RES", "symbol_pins": res_pins,
            "sch_x": 480, "sch_y": -380, "pcb_x_mil": 750, "pcb_y_mil": 520,
            "pin_nets": {"1": "MOTOR_EN", "2": "GND"},
        },
    ]
    _build_eprj3_project(
        examples_root,
        "esp32s3_fault_strapping_i2c",
        case2_comps,
        test_points=[
            {"designator": "TP1", "net": "3V3", "x_mil": 280, "y_mil": 1200},
            {"designator": "TP2", "net": "MOTOR_EN", "x_mil": 720, "y_mil": 620},
        ],
    )

    # Case 3: Hardware Revision (Pin Swap I2C GPIO8/9 -> GPIO17/18 + Added SPI Flash W25Q64)
    case3_comps = json.loads(json.dumps(case1_comps))
    case3_comps[0]["pin_nets"]["GPIO17"] = case3_comps[0]["pin_nets"].pop("GPIO8")
    case3_comps[0]["pin_nets"]["GPIO18"] = case3_comps[0]["pin_nets"].pop("GPIO9")
    case3_comps[0]["pin_nets"]["GPIO10"] = "SPI_CS"
    case3_comps[0]["pin_nets"]["GPIO11"] = "SPI_MOSI"
    case3_comps[0]["pin_nets"]["GPIO12"] = "SPI_SCLK"
    case3_comps[0]["pin_nets"]["GPIO13"] = "SPI_MISO"
    case3_comps.append(
        {
            "designator": "U5", "device": "W25Q64_SPI_FLASH", "symbol_key": "W25Q64",
            "symbol_pins": ["VCC", "GND", "CS", "MOSI", "MISO", "SCLK"],
            "sch_x": 620, "sch_y": -860, "pcb_x_mil": 900, "pcb_y_mil": 320,
            "pin_nets": {
                "VCC": "3V3", "GND": "GND",
                "CS": "SPI_CS", "MOSI": "SPI_MOSI", "MISO": "SPI_MISO", "SCLK": "SPI_SCLK",
            },
        }
    )
    _build_eprj3_project(
        examples_root,
        "esp32s3_ai_badge_rev2",
        case3_comps,
        board_w_mil=2165,
        board_h_mil=1575,
        test_points=[
            {"designator": "TP1", "net": "3V3", "x_mil": 280, "y_mil": 1320},
            {"designator": "TP3", "net": "I2C0_SDA", "x_mil": 1280, "y_mil": 960},
            {"designator": "TP4", "net": "I2C0_SCL", "x_mil": 1280, "y_mil": 860},
            {"designator": "TP5", "net": "SPI_CS", "x_mil": 920, "y_mil": 360},
        ],
    )

    # Case 4: STM32F103C8T6 Sensor Node (for Cross-MCU migration to ESP32-C3)
    stm32_pins = ["3V3", "GND", "NRST", "BOOT0", "PA0", "PA1", "PA2", "PA3", "PA4", "PA5", "PA6", "PA7", "PB6", "PB7", "PC13"]
    case4_comps = [
        {
            "designator": "U1", "device": "STM32F103C8T6", "symbol_key": "STM32F103", "symbol_pins": stm32_pins,
            "sch_x": 300, "sch_y": -300, "pcb_x_mil": 900, "pcb_y_mil": 650,
            "pin_nets": {
                "3V3": "3V3", "GND": "GND",
                "PB6": "I2C1_SCL", "PB7": "I2C1_SDA",
                "PA2": "UART2_TX", "PA3": "UART2_RX",
                "PA0": "STATUS_LED_PWM",
            },
        },
        {
            "designator": "U2", "device": "SHT30_TEMP_HUM", "symbol_key": "SHT30", "symbol_pins": ["VDD", "GND", "SCL", "SDA"],
            "sch_x": 620, "sch_y": -260, "pcb_x_mil": 1400, "pcb_y_mil": 850,
            "pin_nets": {"VDD": "3V3", "GND": "GND", "SCL": "I2C1_SCL", "SDA": "I2C1_SDA"},
        },
        {
            "designator": "LED1", "device": "LED_GREEN_0603", "symbol_key": "LED", "symbol_pins": ["A", "K"],
            "sch_x": 620, "sch_y": -420, "pcb_x_mil": 400, "pcb_y_mil": 400,
            "pin_nets": {"A": "STATUS_LED_PWM", "K": "GND"},
        },
        {
            "designator": "R1", "device": "R0402_4.7k", "value": "4.7k", "symbol_key": "RES", "symbol_pins": res_pins,
            "sch_x": 480, "sch_y": -200, "pcb_x_mil": 1150, "pcb_y_mil": 800,
            "pin_nets": {"1": "I2C1_SDA", "2": "3V3"},
        },
        {
            "designator": "R2", "device": "R0402_4.7k", "value": "4.7k", "symbol_key": "RES", "symbol_pins": res_pins,
            "sch_x": 480, "sch_y": -260, "pcb_x_mil": 1150, "pcb_y_mil": 740,
            "pin_nets": {"1": "I2C1_SCL", "2": "3V3"},
        },
    ]
    _build_eprj3_project(
        examples_root,
        "stm32f103_sensor_node",
        case4_comps,
        test_points=[
            {"designator": "TP1", "net": "3V3", "x_mil": 240, "y_mil": 1100},
            {"designator": "TP2", "net": "I2C1_SDA", "x_mil": 1200, "y_mil": 860},
        ],
    )

    return [
        "esp32s3_ai_badge",
        "esp32s3_fault_strapping_i2c",
        "esp32s3_ai_badge_rev2",
        "stm32f103_sensor_node",
    ]


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1] / "examples"
    built = build_all_demos(root)
    print("Built 4 authentic .eprj3 demo projects:", built)
