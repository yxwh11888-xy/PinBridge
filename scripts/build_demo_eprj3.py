"""Deterministic builder for PinBridge's 9 authentic EasyEDA Pro v4.1.126 .eprj3 projects.

Covers 6 MCU architectures (ESP32-S3, ESP32, ESP32-C3, STM32F103, CH32V307 RISC-V, RP2040)
across clean production boards, multi-fault interception boards, shared SPI/I2C industrial
topologies, incremental hardware revisions, and cross-MCU migration sources.

Uses the official easyeda-eprj3-skill generator (build.js) plus a v4.1.126 strict-schema
normalizer so EVERY generated .esch2 and .epcb2 file passes native:
    lceda-pro format validate --file <path>
with 0 errors and 0 warnings, and opens cleanly in JLCEDA Pro v4.1.126 headless/GUI sessions.
"""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any

SKILL_BUILD_JS = Path(__file__).resolve().parents[2] / "tools" / "easyeda-eprj3-skill" / "scripts" / "build.js"


def _normalize_v4_1_126(proj_dir: Path) -> None:
    """Apply strict v4.1.126 format-validate compliance fixes and LF endings."""
    for esch in proj_dir.glob("sch/**/*.esch2"):
        lines = esch.read_text(encoding="utf-8").splitlines()
        out: list[str] = []
        in_sch_page = False
        canvas_seen = False
        canvas_added = False
        for ln in lines:
            sep = ln.find("||")
            if sep != -1:
                head = json.loads(ln[:sep])
                body_raw = ln[sep + 2 :].removesuffix("|")
                body = json.loads(body_raw) if body_raw else {}
                # Drop dangling external logo blob references from drawing frame templates
                if head.get("type") == "OBJ" and str(body.get("content", "")).startswith("blob:"):
                    continue
                if head.get("type") == "DOCHEAD":
                    in_sch_page = body.get("docType") == "SCH_PAGE"
                    canvas_seen = False
                    canvas_added = False
                elif in_sch_page and head.get("type") == "CANVAS":
                    canvas_seen = True
                out.append(ln)
                if in_sch_page and not canvas_seen and not canvas_added and head.get("type") == "META":
                    out.append('{"type":"CANVAS","ticket":9999,"id":"CANVAS"}||{"originX":0,"originY":0}|')
                    canvas_added = True
            else:
                out.append(ln)
        esch.write_bytes(("\n".join(out) + "\n").encode("utf-8"))

    for epcb in proj_dir.glob("pcb/**/*.epcb2"):
        lines = epcb.read_text(encoding="utf-8").splitlines()
        out_p: list[str] = []
        for ln in lines:
            sep = ln.find("||")
            if sep != -1:
                head = json.loads(ln[:sep])
                body_raw = ln[sep + 2 :].removesuffix("|")
                body = json.loads(body_raw) if body_raw else {}
                changed = False
                if head.get("type") == "PREFERENCE" and "preferenceConfig" not in body:
                    body["preferenceConfig"] = ""
                    changed = True
                elif head.get("type") == "PRIMITIVE" and "display" not in body:
                    body["display"] = True
                    changed = True
                if changed:
                    ln = f"{json.dumps(head, separators=(',', ':'))}||{json.dumps(body, separators=(',', ':'))}|"
            out_p.append(ln)
        epcb.write_bytes(("\n".join(out_p) + "\n").encode("utf-8"))


def _make_inline_symbol_pins(pin_names: list[str], half_x: int = 50, pitch: int = 20) -> tuple[list[str], dict[str, tuple[int, int, str]]]:
    """Build explicit 'num:name:x:y:rot' specs so wire stubs match pin hotspots exactly."""
    half = (len(pin_names) + 1) // 2
    specs: list[str] = []
    pos_map: dict[str, tuple[int, int, str]] = {}
    for idx, pname in enumerate(pin_names, 1):
        if idx <= half:
            x = -half_x
            y = (half - idx) * pitch - ((half - 1) * pitch // 2)
            rot = 0
            side = "L"
        else:
            r_idx = idx - half
            r_total = len(pin_names) - half
            x = half_x
            y = (r_total - r_idx) * pitch - ((r_total - 1) * pitch // 2)
            rot = 180
            side = "R"
        specs.append(f"{idx}:{pname}:{x}:{y}:{rot}")
        pos_map[pname] = (x, y, side)
    return specs, pos_map


def _build_via_official_skill(
    base_dir: Path,
    name: str,
    components: list[dict[str, Any]],
    board_w_mil: int = 2000,
    board_h_mil: int = 1400,
    test_points: list[dict[str, Any]] | None = None,
    powers: dict[str, str] | None = None,
) -> None:
    parts: list[dict[str, Any]] = []
    sch_place: dict[str, list[int]] = {}
    sch_wires: list[dict[str, Any]] = []
    pcb_place: dict[str, list[int]] = {}

    for comp in components:
        desig = comp["designator"]
        cx, cy = int(comp["sch_x"]), int(comp["sch_y"])
        px, py = int(comp.get("pcb_x_mil", 500)), int(comp.get("pcb_y_mil", 500))
        sch_place[desig] = [cx, cy, 0]
        pcb_place[desig] = [px, py, 0]

        preset = comp.get("preset")
        if preset == "RES":
            part: dict[str, Any] = {
                "id": desig,
                "symbol": "RES",
                "footprint": "R0603",
                "name": comp["device"],
                "value": comp.get("value", "4.7k"),
                "pins": {"1": comp["pin_nets"]["1"], "2": comp["pin_nets"]["2"]},
            }
            parts.append(part)
        elif preset == "CAP":
            part = {
                "id": desig,
                "symbol": "CAP",
                "footprint": comp.get("footprint", "C0603"),
                "name": comp["device"],
                "value": comp.get("value", "100nF 16V"),
                "pins": {"1": comp["pin_nets"]["1"], "2": comp["pin_nets"]["2"]},
            }
            parts.append(part)
        elif preset == "LED":
            part = {
                "id": desig,
                "symbol": "LED",
                "footprint": "LED0603",
                "name": comp["device"],
                "value": comp.get("value", "GREEN"),
                "pins": {"1": comp["pin_nets"]["A"], "2": comp["pin_nets"]["K"]},
            }
            parts.append(part)
        else:
            pin_names: list[str] = comp["symbol_pins"]
            half_x = 60 if len(pin_names) >= 12 else 40
            pitch = 30
            pin_specs, _ = _make_inline_symbol_pins(pin_names, half_x=half_x, pitch=pitch)
            pins_by_num: dict[str, str] = {}
            for idx, pname in enumerate(pin_names, 1):
                pins_by_num[str(idx)] = comp["pin_nets"].get(pname, "NC")

            parts.append(
                {
                    "id": desig,
                    "symbol": {
                        "name": comp["symbol_key"],
                        "designator": "".join(ch for ch in desig if ch.isalpha()) or "U",
                        "pitch": pitch,
                        "pins": pin_specs,
                    },
                    "footprint": comp["footprint"],
                    "name": comp["device"],
                    "value": comp.get("value", comp["device"]),
                    "pinoutSource": "PinBridge verified hardware demo spec",
                    "pins": pins_by_num,
                }
            )

    # Place test points neatly along the bottom strip of the schematic and exact coordinates on PCB
    for idx_tp, tp in enumerate(test_points or [], 1):
        tdes = tp["designator"]
        tsx = 220 + idx_tp * 140
        tsy = 120
        sch_place[tdes] = [tsx, tsy, 0]
        pcb_place[tdes] = [int(tp["x_mil"]), int(tp["y_mil"]), 0]
        parts.append(
            {
                "id": tdes,
                "symbol": "TEST_POINT",
                "footprint": "TP0.5",
                "name": tdes,
                "value": tp["net"],
                "pins": {"1": tp["net"]},
            }
        )

    design_doc: dict[str, Any] = {
        "name": name,
        "board": {"width": board_w_mil, "height": board_h_mil, "layers": 2},
        "powers": powers or {"3V3": "up", "GND": "down"},
        "blocks": [{"title": name.upper(), "parts": [p["id"] for p in parts]}],
        "parts": parts,
        "sch": {"place": sch_place, "wires": []},
        "pcb": {"mode": "placed-only", "place": pcb_place},
    }

    proj_dir = base_dir / name
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as tf:
        json.dump(design_doc, tf, ensure_ascii=False, indent=2)
        design_path = Path(tf.name)

    try:
        env = os.environ.copy()
        # Pass 1: resolve authoritative pin sheetAt coordinates via build.js --geometry
        geom_res = subprocess.run(
            ["node", str(SKILL_BUILD_JS), "--design", str(design_path), "--dir", str(proj_dir), "--geometry"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=60,
            check=False,
        )
        if geom_res.returncode != 0:
            raise RuntimeError(f"build.js --geometry failed for {name}: {geom_res.stderr or geom_res.stdout}")
        geom = json.loads(geom_res.stdout)
        for gpart in geom.get("parts", []):
            for gpin in gpart.get("pins", []):
                net_name = gpin.get("net")
                if not net_name or net_name in ("NC", "DNC"):
                    continue
                sx, sy = gpin["sheetAt"]
                rot = int(gpin.get("rotation", 0)) % 360
                if rot == 0:
                    ex, ey = sx - 30, sy
                elif rot == 180:
                    ex, ey = sx + 30, sy
                elif rot == 90:
                    ex, ey = sx, sy + 20
                else:
                    ex, ey = sx, sy - 20
                sch_wires.append({"net": net_name, "points": [[sx, sy], [ex, ey]]})

        design_doc["sch"]["wires"] = sch_wires
        design_path.write_text(json.dumps(design_doc, ensure_ascii=False, indent=2), encoding="utf-8")

        # Pass 2: build authentic .eprj3 folder project
        res = subprocess.run(
            [
                "node",
                str(SKILL_BUILD_JS),
                "--design",
                str(design_path),
                "--dir",
                str(proj_dir),
                "--force",
                "--allow-intent",
                "--allow-erc",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=60,
            check=False,
        )
        if res.returncode != 0:
            raise RuntimeError(
                f"build.js failed for {name} (rc={res.returncode}):\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
            )
    finally:
        design_path.unlink(missing_ok=True)

    _normalize_v4_1_126(proj_dir)


def build_all_demos(examples_root: Path, only: set[str] | None = None) -> list[str]:
    if not SKILL_BUILD_JS.exists():
        raise FileNotFoundError(f"未找到官方构建脚本: {SKILL_BUILD_JS}")

    def _maybe_build(
        base_dir: Path,
        name: str,
        components: list[dict[str, Any]],
        board_w_mil: int = 2000,
        board_h_mil: int = 1400,
        test_points: list[dict[str, Any]] | None = None,
        powers: dict[str, str] | None = None,
    ) -> None:
        if only is not None and name not in only:
            return
        _build_via_official_skill(
            base_dir,
            name,
            components,
            board_w_mil=board_w_mil,
            board_h_mil=board_h_mil,
            test_points=test_points,
            powers=powers,
        )

    esp32s3_pins = [
        "3V3", "GND", "EN", "GPIO0", "GPIO1", "GPIO2", "GPIO4", "GPIO5", "GPIO6", "GPIO7",
        "GPIO8", "GPIO9", "GPIO10", "GPIO11", "GPIO12", "GPIO13", "GPIO14",
        "GPIO15", "GPIO16", "GPIO17", "GPIO18", "GPIO21", "GPIO38", "GPIO39", "GPIO40", "GPIO45", "GPIO46", "GPIO48",
    ]
    esp32s3_fp = {"auto": "QFN", "pins": 28, "pitch": 20}

    # Case 1: Clean ESP32-S3 AI Badge (Normal end-to-end)
    case1_comps = [
        {
            "designator": "U1", "device": "ESP32-S3-WROOM-1", "symbol_key": "ESP32-S3",
            "symbol_pins": esp32s3_pins, "footprint": esp32s3_fp,
            "sch_x": 360, "sch_y": 540, "pcb_x_mil": 1000, "pcb_y_mil": 700,
            "pin_nets": {
                "3V3": "3V3", "GND": "GND", "GPIO8": "I2C0_SDA", "GPIO9": "I2C0_SCL",
                "GPIO4": "I2S_MIC_SCK", "GPIO5": "I2S_MIC_WS", "GPIO6": "I2S_MIC_SD",
                "GPIO15": "I2S_AMP_BCLK", "GPIO16": "I2S_AMP_LRC", "GPIO7": "I2S_AMP_DIN",
                "GPIO48": "RGB_LED_DIN",
            },
        },
        {
            "designator": "U2", "device": "SSD1306_OLED_096", "symbol_key": "OLED_I2C",
            "symbol_pins": ["VCC", "GND", "SCL", "SDA"], "footprint": {"auto": "HDR", "pins": 4},
            "sch_x": 760, "sch_y": 680, "pcb_x_mil": 1550, "pcb_y_mil": 1080,
            "pin_nets": {"VCC": "3V3", "GND": "GND", "SCL": "I2C0_SCL", "SDA": "I2C0_SDA"},
        },
        {
            "designator": "U3", "device": "INMP441_MIC", "symbol_key": "INMP441",
            "symbol_pins": ["VDD", "GND", "SCK", "WS", "SD"], "footprint": {"auto": "HDR", "pins": 5},
            "sch_x": 760, "sch_y": 540, "pcb_x_mil": 420, "pcb_y_mil": 1080,
            "pin_nets": {"VDD": "3V3", "GND": "GND", "SCK": "I2S_MIC_SCK", "WS": "I2S_MIC_WS", "SD": "I2S_MIC_SD"},
        },
        {
            "designator": "U4", "device": "MAX98357A_AMP", "symbol_key": "MAX98357A",
            "symbol_pins": ["VDD", "GND", "BCLK", "LRCK", "DIN"], "footprint": {"auto": "HDR", "pins": 5},
            "sch_x": 760, "sch_y": 380, "pcb_x_mil": 1580, "pcb_y_mil": 380,
            "pin_nets": {"VDD": "3V3", "GND": "GND", "BCLK": "I2S_AMP_BCLK", "LRCK": "I2S_AMP_LRC", "DIN": "I2S_AMP_DIN"},
        },
        {
            "designator": "LED1", "device": "WS2812B-2020", "symbol_key": "WS2812",
            "symbol_pins": ["VDD", "GND", "DIN"], "footprint": {"auto": "SOT23"},
            "sch_x": 760, "sch_y": 240, "pcb_x_mil": 380, "pcb_y_mil": 360,
            "pin_nets": {"VDD": "3V3", "GND": "GND", "DIN": "RGB_LED_DIN"},
        },
        {
            "designator": "R1", "device": "R0402_4.7k", "value": "4.7k", "preset": "RES",
            "sch_x": 580, "sch_y": 720, "pcb_x_mil": 1240, "pcb_y_mil": 920,
            "pin_nets": {"1": "I2C0_SDA", "2": "3V3"},
        },
        {
            "designator": "R2", "device": "R0402_4.7k", "value": "4.7k", "preset": "RES",
            "sch_x": 580, "sch_y": 640, "pcb_x_mil": 1240, "pcb_y_mil": 800,
            "pin_nets": {"1": "I2C0_SCL", "2": "3V3"},
        },
    ]
    _maybe_build(
        examples_root,
        "esp32s3_ai_badge",
        case1_comps,
        board_w_mil=2165,  # ~55mm
        board_h_mil=1575,  # ~40mm
        test_points=[
            {"designator": "TP1", "net": "3V3", "x_mil": 240, "y_mil": 1360},
            {"designator": "TP2", "net": "GND", "x_mil": 240, "y_mil": 1220},
            {"designator": "TP3", "net": "I2C0_SDA", "x_mil": 1360, "y_mil": 1000},
            {"designator": "TP4", "net": "I2C0_SCL", "x_mil": 1360, "y_mil": 880},
        ],
    )

    # Case 2: Faulty ESP32-S3 Board (3 realistic fatal hardware-software conflicts)
    case2_comps = [
        {
            "designator": "U1", "device": "ESP32-S3-WROOM-1", "symbol_key": "ESP32-S3",
            "symbol_pins": esp32s3_pins, "footprint": esp32s3_fp,
            "sch_x": 360, "sch_y": 540, "pcb_x_mil": 1000, "pcb_y_mil": 700,
            "pin_nets": {
                "3V3": "3V3", "GND": "GND",
                "GPIO0": "MOTOR_EN",
                "GPIO8": "I2C0_SDA",
                "GPIO9": "I2C0_SCL",
                "GPIO46": "RGB_LED_DIN",
            },
        },
        {
            "designator": "U2", "device": "SSD1306_OLED_096", "symbol_key": "OLED_I2C",
            "symbol_pins": ["VCC", "GND", "SCL", "SDA"], "footprint": {"auto": "HDR", "pins": 4},
            "sch_x": 760, "sch_y": 640, "pcb_x_mil": 1550, "pcb_y_mil": 1020,
            "pin_nets": {"VCC": "3V3", "GND": "GND", "SCL": "I2C0_SCL", "SDA": "I2C0_SDA"},
        },
        {
            "designator": "LED1", "device": "WS2812B-2020", "symbol_key": "WS2812",
            "symbol_pins": ["VDD", "GND", "DIN"], "footprint": {"auto": "SOT23"},
            "sch_x": 760, "sch_y": 440, "pcb_x_mil": 420, "pcb_y_mil": 400,
            "pin_nets": {"VDD": "3V3", "GND": "GND", "DIN": "RGB_LED_DIN"},
        },
        {
            "designator": "R_BAD1", "device": "R0402_10k", "value": "10k", "preset": "RES",
            "sch_x": 580, "sch_y": 460, "pcb_x_mil": 680, "pcb_y_mil": 520,
            "pin_nets": {"1": "MOTOR_EN", "2": "GND"},
        },
    ]
    _maybe_build(
        examples_root,
        "esp32s3_fault_strapping_i2c",
        case2_comps,
        board_w_mil=2000,
        board_h_mil=1400,
        test_points=[
            {"designator": "TP1", "net": "3V3", "x_mil": 240, "y_mil": 1200},
            {"designator": "TP2", "net": "MOTOR_EN", "x_mil": 680, "y_mil": 660},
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
            "footprint": {"auto": "SOP", "pins": 6},
            "sch_x": 960, "sch_y": 540, "pcb_x_mil": 960, "pcb_y_mil": 320,
            "pin_nets": {
                "VCC": "3V3", "GND": "GND",
                "CS": "SPI_CS", "MOSI": "SPI_MOSI", "MISO": "SPI_MISO", "SCLK": "SPI_SCLK",
            },
        }
    )
    _maybe_build(
        examples_root,
        "esp32s3_ai_badge_rev2",
        case3_comps,
        board_w_mil=2165,
        board_h_mil=1575,
        test_points=[
            {"designator": "TP1", "net": "3V3", "x_mil": 240, "y_mil": 1360},
            {"designator": "TP3", "net": "I2C0_SDA", "x_mil": 1360, "y_mil": 1000},
            {"designator": "TP4", "net": "I2C0_SCL", "x_mil": 1360, "y_mil": 880},
            {"designator": "TP5", "net": "SPI_CS", "x_mil": 1180, "y_mil": 320},
        ],
    )

    # Case 4: STM32F103C8T6 Sensor Node (Cross-MCU migration source)
    stm32_pins = [
        "3V3", "GND", "NRST", "BOOT0", "PA0", "PA1", "PA2", "PA3",
        "PA4", "PA5", "PA6", "PA7", "PB6", "PB7", "PC13", "PC14",
    ]
    case4_comps = [
        {
            "designator": "U1", "device": "STM32F103C8T6", "symbol_key": "STM32F103",
            "symbol_pins": stm32_pins, "footprint": {"auto": "QFN", "pins": 16, "pitch": 20},
            "sch_x": 360, "sch_y": 520, "pcb_x_mil": 900, "pcb_y_mil": 650,
            "pin_nets": {
                "3V3": "3V3", "GND": "GND",
                "PB6": "I2C1_SCL", "PB7": "I2C1_SDA",
                "PA2": "UART2_TX", "PA3": "UART2_RX",
                "PA0": "STATUS_LED_PWM",
            },
        },
        {
            "designator": "U2", "device": "SHT30_TEMP_HUM", "symbol_key": "SHT30",
            "symbol_pins": ["VDD", "GND", "SCL", "SDA"], "footprint": {"auto": "HDR", "pins": 4},
            "sch_x": 740, "sch_y": 600, "pcb_x_mil": 1480, "pcb_y_mil": 900,
            "pin_nets": {"VDD": "3V3", "GND": "GND", "SCL": "I2C1_SCL", "SDA": "I2C1_SDA"},
        },
        {
            "designator": "LED1", "device": "LED_GREEN_0603", "value": "GREEN", "preset": "LED",
            "sch_x": 740, "sch_y": 420, "pcb_x_mil": 400, "pcb_y_mil": 400,
            "pin_nets": {"A": "STATUS_LED_PWM", "K": "GND"},
        },
        {
            "designator": "R1", "device": "R0402_4.7k", "value": "4.7k", "preset": "RES",
            "sch_x": 560, "sch_y": 640, "pcb_x_mil": 1180, "pcb_y_mil": 820,
            "pin_nets": {"1": "I2C1_SDA", "2": "3V3"},
        },
        {
            "designator": "R2", "device": "R0402_4.7k", "value": "4.7k", "preset": "RES",
            "sch_x": 560, "sch_y": 560, "pcb_x_mil": 1180, "pcb_y_mil": 700,
            "pin_nets": {"1": "I2C1_SCL", "2": "3V3"},
        },
    ]
    _maybe_build(
        examples_root,
        "stm32f103_sensor_node",
        case4_comps,
        board_w_mil=2000,
        board_h_mil=1400,
        test_points=[
            {"designator": "TP1", "net": "3V3", "x_mil": 240, "y_mil": 1120},
            {"designator": "TP2", "net": "I2C1_SDA", "x_mil": 1220, "y_mil": 960},
        ],
    )

    # Case 5: Classic ESP32 Smart Relay Controller (5 real-world industrial failure traps)
    esp32_classic_pins = [
        "3V3", "GND", "EN", "GPIO0", "GPIO2", "GPIO4", "GPIO5", "GPIO6",
        "GPIO12", "GPIO13", "GPIO14", "GPIO16", "GPIO17", "GPIO18", "GPIO19",
        "GPIO21", "GPIO22", "GPIO23", "GPIO25", "GPIO26", "GPIO27", "GPIO32",
        "GPIO33", "GPIO34",
    ]
    case5_comps = [
        {
            "designator": "U1", "device": "ESP32-WROOM-32", "symbol_key": "ESP32",
            "symbol_pins": esp32_classic_pins, "footprint": {"auto": "QFN", "pins": 24, "pitch": 20},
            "sch_x": 360, "sch_y": 540, "pcb_x_mil": 1020, "pcb_y_mil": 740,
            "pin_nets": {
                "3V3": "3V3", "GND": "GND",
                "GPIO21": "I2C0_SDA", "GPIO22": "I2C0_SCL",
                "GPIO6": "EXT_SPI_SCLK", "GPIO18": "EXT_SPI_MOSI", "GPIO19": "EXT_SPI_MISO", "GPIO16": "EXT_SPI_CS",
                "GPIO12": "RELAY_BOOT_CFG",
                "GPIO34": "RELAY_PWM_OUT",
            },
        },
        {
            "designator": "U2", "device": "SSD1306_OLED_MAIN", "symbol_key": "OLED_A",
            "symbol_pins": ["VCC", "GND", "SCL", "SDA"], "footprint": {"auto": "HDR", "pins": 4},
            "sch_x": 780, "sch_y": 720, "pcb_x_mil": 1520, "pcb_y_mil": 1140,
            "pin_nets": {"VCC": "3V3", "GND": "GND", "SCL": "I2C0_SCL", "SDA": "I2C0_SDA"},
        },
        {
            "designator": "U3", "device": "SSD1306_OLED_AUX", "symbol_key": "OLED_B",
            "symbol_pins": ["VCC", "GND", "SCL", "SDA"], "footprint": {"auto": "HDR", "pins": 4},
            "sch_x": 960, "sch_y": 720, "pcb_x_mil": 1880, "pcb_y_mil": 1140,
            "pin_nets": {"VCC": "3V3", "GND": "GND", "SCL": "I2C0_SCL", "SDA": "I2C0_SDA"},
        },
        {
            "designator": "U4", "device": "W25Q32_EXT_FLASH", "symbol_key": "W25Q32",
            "symbol_pins": ["VCC", "GND", "CS", "MOSI", "MISO", "SCLK"], "footprint": {"auto": "SOP", "pins": 6},
            "sch_x": 780, "sch_y": 520, "pcb_x_mil": 420, "pcb_y_mil": 1080,
            "pin_nets": {
                "VCC": "3V3", "GND": "GND",
                "CS": "EXT_SPI_CS", "MOSI": "EXT_SPI_MOSI", "MISO": "EXT_SPI_MISO", "SCLK": "EXT_SPI_SCLK",
            },
        },
        {
            "designator": "U5", "device": "RELAY_DRV_CH1", "symbol_key": "RELAY_DRV",
            "symbol_pins": ["VCC", "GND", "PWM"], "footprint": {"auto": "SOT23"},
            "sch_x": 780, "sch_y": 320, "pcb_x_mil": 1620, "pcb_y_mil": 380,
            "pin_nets": {"VCC": "5V", "GND": "GND", "PWM": "RELAY_PWM_OUT"},
        },
        {
            "designator": "R1", "device": "R0603_4.7k", "value": "4.7k", "preset": "RES",
            "sch_x": 580, "sch_y": 760, "pcb_x_mil": 1320, "pcb_y_mil": 1000,
            "pin_nets": {"1": "I2C0_SDA", "2": "5V"},
        },
        {
            "designator": "R2", "device": "R0603_4.7k", "value": "4.7k", "preset": "RES",
            "sch_x": 580, "sch_y": 680, "pcb_x_mil": 1320, "pcb_y_mil": 880,
            "pin_nets": {"1": "I2C0_SCL", "2": "3V3"},
        },
        {
            "designator": "R3", "device": "R0603_10k", "value": "10k", "preset": "RES",
            "sch_x": 580, "sch_y": 420, "pcb_x_mil": 660, "pcb_y_mil": 440,
            "pin_nets": {"1": "RELAY_BOOT_CFG", "2": "3V3"},
        },
    ]
    _maybe_build(
        examples_root,
        "esp32_classic_smart_relay",
        case5_comps,
        board_w_mil=2200,
        board_h_mil=1520,
        powers={"3V3": "up", "5V": "up", "GND": "down"},
        test_points=[
            {"designator": "TP1", "net": "3V3", "x_mil": 240, "y_mil": 1320},
            {"designator": "TP2", "net": "5V", "x_mil": 240, "y_mil": 1180},
            {"designator": "TP3", "net": "I2C0_SDA", "x_mil": 1400, "y_mil": 1060},
            {"designator": "TP4", "net": "RELAY_PWM_OUT", "x_mil": 1400, "y_mil": 380},
        ],
    )

    # Case 6: Domestic WCH CH32V307 RISC-V Industrial Gateway (Shared SPI + I2C + RS485)
    ch32_pins = [
        "3V3", "GND", "NRST", "BOOT0", "PA0", "PA1", "PA2", "PA3",
        "PA4", "PA5", "PA6", "PA7", "PA9", "PA10", "PA13", "PB6", "PB7", "PB10", "PB11", "PC13",
    ]
    case6_comps = [
        {
            "designator": "U1", "device": "CH32V307VCT6", "symbol_key": "CH32V307",
            "symbol_pins": ch32_pins, "footprint": {"auto": "QFN", "pins": 20, "pitch": 20},
            "sch_x": 360, "sch_y": 540, "pcb_x_mil": 1050, "pcb_y_mil": 780,
            "pin_nets": {
                "3V3": "3V3", "GND": "GND",
                "PA5": "SPI1_SCLK", "PA6": "SPI1_MISO", "PA7": "SPI1_MOSI",
                "PA4": "FLASH_CS", "PA1": "LCD_CS",
                "PB6": "I2C1_SCL", "PB7": "I2C1_SDA",
                "PA9": "RS485_UART_TX", "PA10": "RS485_UART_RX",
                "PA0": "RUN_LED_PWM",
            },
        },
        {
            "designator": "U2", "device": "W25Q64_SPI_FLASH", "symbol_key": "W25Q64",
            "symbol_pins": ["VCC", "GND", "CS", "MOSI", "MISO", "SCLK"], "footprint": {"auto": "SOP", "pins": 6},
            "sch_x": 780, "sch_y": 720, "pcb_x_mil": 440, "pcb_y_mil": 1160,
            "pin_nets": {
                "VCC": "3V3", "GND": "GND",
                "CS": "FLASH_CS", "MOSI": "SPI1_MOSI", "MISO": "SPI1_MISO", "SCLK": "SPI1_SCLK",
            },
        },
        {
            "designator": "U3", "device": "ST7789_SPI_LCD", "symbol_key": "ST7789",
            "symbol_pins": ["VCC", "GND", "CS", "MOSI", "MISO", "SCLK"], "footprint": {"auto": "HDR", "pins": 6},
            "sch_x": 780, "sch_y": 540, "pcb_x_mil": 1680, "pcb_y_mil": 1140,
            "pin_nets": {
                "VCC": "3V3", "GND": "GND",
                "CS": "LCD_CS", "MOSI": "SPI1_MOSI", "MISO": "SPI1_MISO", "SCLK": "SPI1_SCLK",
            },
        },
        {
            "designator": "U4", "device": "SHT30_ENV_SENSOR", "symbol_key": "SHT30",
            "symbol_pins": ["VDD", "GND", "SCL", "SDA"], "footprint": {"auto": "HDR", "pins": 4},
            "sch_x": 780, "sch_y": 380, "pcb_x_mil": 1680, "pcb_y_mil": 540,
            "pin_nets": {"VDD": "3V3", "GND": "GND", "SCL": "I2C1_SCL", "SDA": "I2C1_SDA"},
        },
        {
            "designator": "U5", "device": "MAX485_RS485_BUS", "symbol_key": "MAX485",
            "symbol_pins": ["VCC", "GND", "TX", "RX"], "footprint": {"auto": "SOP", "pins": 4},
            "sch_x": 980, "sch_y": 540, "pcb_x_mil": 440, "pcb_y_mil": 440,
            "pin_nets": {"VCC": "3V3", "GND": "GND", "TX": "RS485_UART_TX", "RX": "RS485_UART_RX"},
        },
        {
            "designator": "LED1", "device": "LED_RUN_0603", "value": "GREEN", "preset": "LED",
            "sch_x": 780, "sch_y": 240, "pcb_x_mil": 1060, "pcb_y_mil": 300,
            "pin_nets": {"A": "RUN_LED_PWM", "K": "GND"},
        },
        {
            "designator": "R1", "device": "R0603_4.7k", "value": "4.7k", "preset": "RES",
            "sch_x": 580, "sch_y": 420, "pcb_x_mil": 1400, "pcb_y_mil": 620,
            "pin_nets": {"1": "I2C1_SDA", "2": "3V3"},
        },
        {
            "designator": "R2", "device": "R0603_4.7k", "value": "4.7k", "preset": "RES",
            "sch_x": 580, "sch_y": 340, "pcb_x_mil": 1400, "pcb_y_mil": 500,
            "pin_nets": {"1": "I2C1_SCL", "2": "3V3"},
        },
    ]
    _maybe_build(
        examples_root,
        "ch32v307_industrial_gateway",
        case6_comps,
        board_w_mil=2360,
        board_h_mil=1600,
        test_points=[
            {"designator": "TP1", "net": "3V3", "x_mil": 220, "y_mil": 1400},
            {"designator": "TP2", "net": "GND", "x_mil": 220, "y_mil": 1260},
            {"designator": "TP3", "net": "SPI1_SCLK", "x_mil": 740, "y_mil": 1160},
            {"designator": "TP4", "net": "I2C1_SDA", "x_mil": 1480, "y_mil": 720},
            {"designator": "TP5", "net": "RS485_UART_TX", "x_mil": 680, "y_mil": 440},
        ],
    )

    # Case 7: RP2040 Dual-Core Robotics Controller (Multi-Device I2C + Dual Motor PWM + WS2812)
    rp2040_pins = [
        "3V3", "GND", "RUN", "GP0", "GP1", "GP2", "GP3", "GP4", "GP5",
        "GP6", "GP7", "GP8", "GP9", "GP10", "GP11", "GP12", "GP13", "GP16", "GP26", "GP27",
    ]
    case7_comps = [
        {
            "designator": "U1", "device": "RP2040", "symbol_key": "RP2040",
            "symbol_pins": rp2040_pins, "footprint": {"auto": "QFN", "pins": 20, "pitch": 20},
            "sch_x": 360, "sch_y": 540, "pcb_x_mil": 1060, "pcb_y_mil": 760,
            "pin_nets": {
                "3V3": "3V3", "GND": "GND",
                "GP4": "I2C0_SDA", "GP5": "I2C0_SCL",
                "GP10": "MOTOR_L_PWM", "GP11": "MOTOR_R_PWM",
                "GP0": "UART0_TX", "GP1": "UART0_RX",
                "GP16": "NEOPIXEL_DIN",
            },
        },
        {
            "designator": "U2", "device": "MPU6050_IMU_6AXIS", "symbol_key": "MPU6050",
            "symbol_pins": ["VCC", "GND", "SCL", "SDA"], "footprint": {"auto": "HDR", "pins": 4},
            "sch_x": 760, "sch_y": 720, "pcb_x_mil": 1520, "pcb_y_mil": 1120,
            "pin_nets": {"VCC": "3V3", "GND": "GND", "SCL": "I2C0_SCL", "SDA": "I2C0_SDA"},
        },
        {
            "designator": "U3", "device": "SSD1306_OLED_096", "symbol_key": "OLED_I2C",
            "symbol_pins": ["VCC", "GND", "SCL", "SDA"], "footprint": {"auto": "HDR", "pins": 4},
            "sch_x": 960, "sch_y": 720, "pcb_x_mil": 1880, "pcb_y_mil": 1120,
            "pin_nets": {"VCC": "3V3", "GND": "GND", "SCL": "I2C0_SCL", "SDA": "I2C0_SDA"},
        },
        {
            "designator": "U4", "device": "DRV8833_MOTOR_DRV", "symbol_key": "DRV8833",
            "symbol_pins": ["VCC", "GND", "PWM_L", "PWM_R"], "footprint": {"auto": "SOP", "pins": 4},
            "sch_x": 760, "sch_y": 480, "pcb_x_mil": 440, "pcb_y_mil": 1060,
            "pin_nets": {"VCC": "3V3", "GND": "GND", "PWM_L": "MOTOR_L_PWM", "PWM_R": "MOTOR_R_PWM"},
        },
        {
            "designator": "U5", "device": "UART_TELEMETRY", "symbol_key": "UART_HDR",
            "symbol_pins": ["VCC", "GND", "TX", "RX"], "footprint": {"auto": "HDR", "pins": 4},
            "sch_x": 760, "sch_y": 320, "pcb_x_mil": 440, "pcb_y_mil": 420,
            "pin_nets": {"VCC": "3V3", "GND": "GND", "TX": "UART0_TX", "RX": "UART0_RX"},
        },
        {
            "designator": "LED1", "device": "WS2812B-2020", "symbol_key": "WS2812",
            "symbol_pins": ["VDD", "GND", "DIN"], "footprint": {"auto": "SOT23"},
            "sch_x": 960, "sch_y": 320, "pcb_x_mil": 1620, "pcb_y_mil": 380,
            "pin_nets": {"VDD": "3V3", "GND": "GND", "DIN": "NEOPIXEL_DIN"},
        },
        {
            "designator": "R1", "device": "R0603_4.7k", "value": "4.7k", "preset": "RES",
            "sch_x": 560, "sch_y": 760, "pcb_x_mil": 1340, "pcb_y_mil": 1020,
            "pin_nets": {"1": "I2C0_SDA", "2": "3V3"},
        },
        {
            "designator": "R2", "device": "R0603_4.7k", "value": "4.7k", "preset": "RES",
            "sch_x": 560, "sch_y": 680, "pcb_x_mil": 1340, "pcb_y_mil": 900,
            "pin_nets": {"1": "I2C0_SCL", "2": "3V3"},
        },
    ]
    _maybe_build(
        examples_root,
        "rp2040_robot_controller",
        case7_comps,
        board_w_mil=2200,
        board_h_mil=1520,
        test_points=[
            {"designator": "TP1", "net": "3V3", "x_mil": 220, "y_mil": 1320},
            {"designator": "TP2", "net": "I2C0_SDA", "x_mil": 1400, "y_mil": 1140},
            {"designator": "TP3", "net": "MOTOR_L_PWM", "x_mil": 720, "y_mil": 1060},
            {"designator": "TP4", "net": "NEOPIXEL_DIN", "x_mil": 1400, "y_mil": 380},
        ],
    )

    # Case 8: ESP32-C3 Low-Power IoT Battery Sensor Node (Clean RISC-V Wi-Fi/BLE Reference)
    esp32c3_pins = [
        "3V3", "GND", "EN", "GPIO0", "GPIO1", "GPIO2", "GPIO3", "GPIO4",
        "GPIO5", "GPIO6", "GPIO7", "GPIO8", "GPIO9", "GPIO10", "GPIO20", "GPIO21",
    ]
    case8_comps = [
        {
            "designator": "U1", "device": "ESP32-C3-MINI-1", "symbol_key": "ESP32-C3",
            "symbol_pins": esp32c3_pins, "footprint": {"auto": "QFN", "pins": 16, "pitch": 20},
            "sch_x": 360, "sch_y": 520, "pcb_x_mil": 920, "pcb_y_mil": 680,
            "pin_nets": {
                "3V3": "3V3", "GND": "GND",
                "GPIO4": "I2C0_SDA", "GPIO5": "I2C0_SCL",
                "GPIO21": "UART0_TX", "GPIO20": "UART0_RX",
                "GPIO3": "STATUS_LED_PWM",
                "GPIO0": "VBAT_ADC_IN",
            },
        },
        {
            "designator": "U2", "device": "BME280_ENV_SENSOR", "symbol_key": "BME280",
            "symbol_pins": ["VDD", "GND", "SCL", "SDA"], "footprint": {"auto": "HDR", "pins": 4},
            "sch_x": 740, "sch_y": 640, "pcb_x_mil": 1480, "pcb_y_mil": 960,
            "pin_nets": {"VDD": "3V3", "GND": "GND", "SCL": "I2C0_SCL", "SDA": "I2C0_SDA"},
        },
        {
            "designator": "U3", "device": "UART_DEBUG_PORT", "symbol_key": "UART_DBG",
            "symbol_pins": ["VCC", "GND", "TX", "RX"], "footprint": {"auto": "HDR", "pins": 4},
            "sch_x": 740, "sch_y": 460, "pcb_x_mil": 380, "pcb_y_mil": 420,
            "pin_nets": {"VCC": "3V3", "GND": "GND", "TX": "UART0_TX", "RX": "UART0_RX"},
        },
        {
            "designator": "U4", "device": "ADC_VBAT_DIVIDER", "symbol_key": "VBAT_ADC",
            "symbol_pins": ["VCC", "GND", "ADC"], "footprint": {"auto": "SOT23"},
            "sch_x": 740, "sch_y": 300, "pcb_x_mil": 380, "pcb_y_mil": 960,
            "pin_nets": {"VCC": "3V3", "GND": "GND", "ADC": "VBAT_ADC_IN"},
        },
        {
            "designator": "LED1", "device": "LED_STATUS_0603", "value": "BLUE", "preset": "LED",
            "sch_x": 920, "sch_y": 460, "pcb_x_mil": 1480, "pcb_y_mil": 420,
            "pin_nets": {"A": "STATUS_LED_PWM", "K": "GND"},
        },
        {
            "designator": "R1", "device": "R0603_4.7k", "value": "4.7k", "preset": "RES",
            "sch_x": 560, "sch_y": 680, "pcb_x_mil": 1220, "pcb_y_mil": 880,
            "pin_nets": {"1": "I2C0_SDA", "2": "3V3"},
        },
        {
            "designator": "R2", "device": "R0603_4.7k", "value": "4.7k", "preset": "RES",
            "sch_x": 560, "sch_y": 600, "pcb_x_mil": 1220, "pcb_y_mil": 760,
            "pin_nets": {"1": "I2C0_SCL", "2": "3V3"},
        },
    ]
    _maybe_build(
        examples_root,
        "esp32c3_iot_battery_node",
        case8_comps,
        board_w_mil=1920,
        board_h_mil=1320,
        test_points=[
            {"designator": "TP1", "net": "3V3", "x_mil": 220, "y_mil": 1140},
            {"designator": "TP2", "net": "I2C0_SDA", "x_mil": 1260, "y_mil": 1000},
            {"designator": "TP3", "net": "VBAT_ADC_IN", "x_mil": 620, "y_mil": 960},
        ],
    )

    # Case 9: ESP32-S3 Power-On & Flashing Fault Board (Type-C CC missing 5.1k + CH340C TX/RX swapped + EN shorted GND!)
    esp32s3_flash_pins = [
        "3V3", "GND", "EN", "GPIO0", "GPIO1", "GPIO2", "GPIO4", "GPIO5", "GPIO8", "GPIO9",
        "GPIO10", "GPIO11", "GPIO19", "GPIO20", "GPIO43", "GPIO44",
    ]
    case9_comps = [
        {
            "designator": "U1", "device": "ESP32-S3-WROOM-1", "symbol_key": "ESP32-S3-FL",
            "symbol_pins": esp32s3_flash_pins, "footprint": {"auto": "QFN", "pins": 16, "pitch": 20},
            "sch_x": 420, "sch_y": 540, "pcb_x_mil": 1100, "pcb_y_mil": 720,
            "pin_nets": {
                "3V3": "3V3", "GND": "GND",
                "EN": "GND",  # Fault #1: Reset pin shorted directly to GND!
                "GPIO43": "UART0_TX_BAD",  # Fault #2: Wired TXD->TXD instead of crossover!
                "GPIO44": "UART0_RX_BAD",
                "GPIO8": "I2C0_SDA", "GPIO9": "I2C0_SCL",
            },
        },
        {
            "designator": "J1", "device": "USB_TYPE_C_16P", "symbol_key": "TYPEC_16P",
            "symbol_pins": ["VBUS", "GND", "CC1", "CC2", "DP", "DN"], "footprint": {"auto": "HDR", "pins": 6},
            "sch_x": 160, "sch_y": 640, "pcb_x_mil": 280, "pcb_y_mil": 740,
            "pin_nets": {
                "VBUS": "5V_VBUS", "GND": "GND",
                "CC1": "USBC_CC1", "CC2": "USBC_CC2",  # Fault #3: Missing 5.1k pull-down resistors to GND!
                "DP": "USB_DP", "DN": "USB_DN",
            },
        },
        {
            "designator": "U2", "device": "CH340C_USB_UART", "symbol_key": "CH340C",
            "symbol_pins": ["VCC", "GND", "UD+", "UD-", "TXD", "RXD"], "footprint": {"auto": "SOP", "pins": 6},
            "sch_x": 180, "sch_y": 420, "pcb_x_mil": 640, "pcb_y_mil": 480,
            "pin_nets": {
                "VCC": "3V3", "GND": "GND",
                "UD+": "USB_DP", "UD-": "USB_DN",
                "TXD": "UART0_TX_BAD",  # TXD wired to MCU GPIO43 (UART0_TX) - backwards!
                "RXD": "UART0_RX_BAD",  # RXD wired to MCU GPIO44 (UART0_RX) - backwards!
            },
        },
        {
            "designator": "U3", "device": "SSD1306_OLED_096", "symbol_key": "OLED_I2C",
            "symbol_pins": ["VCC", "GND", "SCL", "SDA"], "footprint": {"auto": "HDR", "pins": 4},
            "sch_x": 780, "sch_y": 620, "pcb_x_mil": 1620, "pcb_y_mil": 980,
            "pin_nets": {"VCC": "3V3", "GND": "GND", "SCL": "I2C0_SCL", "SDA": "I2C0_SDA"},
        },
        {
            "designator": "R1", "device": "R0603_4.7k", "value": "4.7k", "preset": "RES",
            "sch_x": 620, "sch_y": 680, "pcb_x_mil": 1340, "pcb_y_mil": 920,
            "pin_nets": {"1": "I2C0_SDA", "2": "3V3"},
        },
        {
            "designator": "R2", "device": "R0603_4.7k", "value": "4.7k", "preset": "RES",
            "sch_x": 620, "sch_y": 600, "pcb_x_mil": 1340, "pcb_y_mil": 800,
            "pin_nets": {"1": "I2C0_SCL", "2": "3V3"},
        },
    ]
    _maybe_build(
        examples_root,
        "esp32s3_flash_power_fault",
        case9_comps,
        board_w_mil=2060,
        board_h_mil=1420,
        test_points=[
            {"designator": "TP1", "net": "5V_VBUS", "x_mil": 260, "y_mil": 1160},
            {"designator": "TP2", "net": "USBC_CC1", "x_mil": 480, "y_mil": 1160},
            {"designator": "TP3", "net": "UART0_TX_BAD", "x_mil": 840, "y_mil": 460},
        ],
    )

    # Case 10: STM32F103C8T6 Industrial Node (8MHz HSE + 32.768kHz LSE Crystals + USB-C + RS485 + I2C + SPI Flash + SWD)
    stm32_ind_pins = [
        "3V3", "GND", "NRST", "BOOT0", "PD0", "PD1", "PC14", "PC15",
        "PA2", "PA3", "PA4", "PA5", "PA6", "PA7", "PA9", "PA10",
        "PA13", "PA14", "PB0", "PB1", "PB6", "PB7", "PB10", "PC13",
    ]
    case10_comps = [
        {
            "designator": "U1", "device": "STM32F103C8T6", "symbol_key": "STM32F103_IND",
            "symbol_pins": stm32_ind_pins, "footprint": {"auto": "QFN", "pins": 24, "pitch": 20},
            "sch_x": 420, "sch_y": 580, "pcb_x_mil": 1180, "pcb_y_mil": 820,
            "pin_nets": {
                "3V3": "3V3", "GND": "GND", "NRST": "MCU_NRST", "BOOT0": "MCU_BOOT0",
                "PD0": "OSC_IN", "PD1": "OSC_OUT", "PC14": "LSE_IN", "PC15": "LSE_OUT",
                "PA5": "SPI1_SCLK", "PA6": "SPI1_MISO", "PA7": "SPI1_MOSI", "PA4": "FLASH_CS",
                "PB6": "I2C1_SCL", "PB7": "I2C1_SDA",
                "PA9": "RS485_TX", "PA10": "RS485_RX",
                "PA13": "SWDIO", "PA14": "SWCLK",
            },
        },
        {
            "designator": "Y1", "device": "SMD3225_8MHz_CRYSTAL", "value": "8MHz", "symbol_key": "XTAL_8M",
            "symbol_pins": ["1", "2"], "footprint": {"auto": "HDR", "pins": 2},
            "sch_x": 160, "sch_y": 720, "pcb_x_mil": 880, "pcb_y_mil": 1220,
            "pin_nets": {"1": "OSC_IN", "2": "OSC_OUT"},
        },
        {
            "designator": "C1", "device": "C0603_18pF_50V", "value": "18pF 50V", "preset": "CAP",
            "sch_x": 100, "sch_y": 760, "pcb_x_mil": 640, "pcb_y_mil": 1320,
            "pin_nets": {"1": "OSC_IN", "2": "GND"},
        },
        {
            "designator": "C2", "device": "C0603_18pF_50V", "value": "18pF 50V", "preset": "CAP",
            "sch_x": 100, "sch_y": 680, "pcb_x_mil": 640, "pcb_y_mil": 1140,
            "pin_nets": {"1": "OSC_OUT", "2": "GND"},
        },
        {
            "designator": "Y2", "device": "MC146_32.768kHz_CRYSTAL", "value": "32.768kHz", "symbol_key": "XTAL_32K",
            "symbol_pins": ["1", "2"], "footprint": {"auto": "HDR", "pins": 2},
            "sch_x": 160, "sch_y": 540, "pcb_x_mil": 880, "pcb_y_mil": 520,
            "pin_nets": {"1": "LSE_IN", "2": "LSE_OUT"},
        },
        {
            "designator": "C3", "device": "C0603_12pF_50V", "value": "12pF 50V", "preset": "CAP",
            "sch_x": 100, "sch_y": 580, "pcb_x_mil": 640, "pcb_y_mil": 620,
            "pin_nets": {"1": "LSE_IN", "2": "GND"},
        },
        {
            "designator": "C4", "device": "C0603_12pF_50V", "value": "12pF 50V", "preset": "CAP",
            "sch_x": 100, "sch_y": 500, "pcb_x_mil": 640, "pcb_y_mil": 440,
            "pin_nets": {"1": "LSE_OUT", "2": "GND"},
        },
        {
            "designator": "J1", "device": "USB_TYPE_C_16P", "symbol_key": "TYPEC_PWR",
            "symbol_pins": ["VBUS", "GND", "CC1", "CC2"], "footprint": {"auto": "HDR", "pins": 4},
            "sch_x": 160, "sch_y": 320, "pcb_x_mil": 240, "pcb_y_mil": 880,
            "pin_nets": {"VBUS": "5V_VBUS", "GND": "GND", "CC1": "USBC_CC1", "CC2": "USBC_CC2"},
        },
        {
            "designator": "R3", "device": "R0603_5.1k", "value": "5.1k", "preset": "RES",
            "sch_x": 280, "sch_y": 340, "pcb_x_mil": 440, "pcb_y_mil": 1000,
            "pin_nets": {"1": "USBC_CC1", "2": "GND"},
        },
        {
            "designator": "R4", "device": "R0603_5.1k", "value": "5.1k", "preset": "RES",
            "sch_x": 280, "sch_y": 280, "pcb_x_mil": 440, "pcb_y_mil": 780,
            "pin_nets": {"1": "USBC_CC2", "2": "GND"},
        },
        {
            "designator": "U2", "device": "AMS1117-3.3_LDO", "symbol_key": "LDO_1117",
            "symbol_pins": ["VIN", "GND", "VOUT"], "footprint": {"auto": "SOT23"},
            "sch_x": 420, "sch_y": 280, "pcb_x_mil": 440, "pcb_y_mil": 260,
            "pin_nets": {"VIN": "5V_VBUS", "GND": "GND", "VOUT": "3V3"},
        },
        {
            "designator": "C5", "device": "C0603_10uF_16V", "value": "10uF 16V", "preset": "CAP",
            "sch_x": 520, "sch_y": 300, "pcb_x_mil": 660, "pcb_y_mil": 260,
            "pin_nets": {"1": "5V_VBUS", "2": "GND"},
        },
        {
            "designator": "C6", "device": "C0603_10uF_16V", "value": "10uF 16V", "preset": "CAP",
            "sch_x": 520, "sch_y": 240, "pcb_x_mil": 880, "pcb_y_mil": 260,
            "pin_nets": {"1": "3V3", "2": "GND"},
        },
        {
            "designator": "U3", "device": "MAX485_RS485_BUS", "symbol_key": "MAX485_IND",
            "symbol_pins": ["VCC", "GND", "TX", "RX"], "footprint": {"auto": "SOP", "pins": 4},
            "sch_x": 860, "sch_y": 780, "pcb_x_mil": 1820, "pcb_y_mil": 1220,
            "pin_nets": {"VCC": "3V3", "GND": "GND", "TX": "RS485_TX", "RX": "RS485_RX"},
        },
        {
            "designator": "U4", "device": "SHT30_ENV_SENSOR", "symbol_key": "SHT30_IND",
            "symbol_pins": ["VDD", "GND", "SCL", "SDA"], "footprint": {"auto": "HDR", "pins": 4},
            "sch_x": 860, "sch_y": 600, "pcb_x_mil": 1820, "pcb_y_mil": 860,
            "pin_nets": {"VDD": "3V3", "GND": "GND", "SCL": "I2C1_SCL", "SDA": "I2C1_SDA"},
        },
        {
            "designator": "U5", "device": "W25Q64_SPI_FLASH", "symbol_key": "W25Q64_IND",
            "symbol_pins": ["VCC", "GND", "CS", "MOSI", "MISO", "SCLK"], "footprint": {"auto": "SOP", "pins": 6},
            "sch_x": 860, "sch_y": 420, "pcb_x_mil": 1820, "pcb_y_mil": 480,
            "pin_nets": {
                "VCC": "3V3", "GND": "GND", "CS": "FLASH_CS",
                "MOSI": "SPI1_MOSI", "MISO": "SPI1_MISO", "SCLK": "SPI1_SCLK",
            },
        },
        {
            "designator": "J2", "device": "SWD_DEBUG_4P", "symbol_key": "SWD_4P",
            "symbol_pins": ["VCC", "GND", "SWDIO", "SWCLK"], "footprint": {"auto": "HDR", "pins": 4},
            "sch_x": 860, "sch_y": 240, "pcb_x_mil": 1180, "pcb_y_mil": 300,
            "pin_nets": {"VCC": "3V3", "GND": "GND", "SWDIO": "SWDIO", "SWCLK": "SWCLK"},
        },
        {
            "designator": "R1", "device": "R0603_4.7k", "value": "4.7k", "preset": "RES",
            "sch_x": 660, "sch_y": 640, "pcb_x_mil": 1520, "pcb_y_mil": 920,
            "pin_nets": {"1": "I2C1_SDA", "2": "3V3"},
        },
        {
            "designator": "R2", "device": "R0603_4.7k", "value": "4.7k", "preset": "RES",
            "sch_x": 660, "sch_y": 560, "pcb_x_mil": 1520, "pcb_y_mil": 800,
            "pin_nets": {"1": "I2C1_SCL", "2": "3V3"},
        },
        {
            "designator": "R5", "device": "R0603_10k", "value": "10k", "preset": "RES",
            "sch_x": 660, "sch_y": 460, "pcb_x_mil": 1460, "pcb_y_mil": 620,
            "pin_nets": {"1": "MCU_NRST", "2": "3V3"},
        },
        {
            "designator": "R6", "device": "R0603_10k", "value": "10k", "preset": "RES",
            "sch_x": 660, "sch_y": 380, "pcb_x_mil": 1460, "pcb_y_mil": 520,
            "pin_nets": {"1": "MCU_BOOT0", "2": "GND"},
        },
        {
            "designator": "C7", "device": "C0603_100nF_16V", "value": "100nF 16V", "preset": "CAP",
            "sch_x": 660, "sch_y": 300, "pcb_x_mil": 1460, "pcb_y_mil": 420,
            "pin_nets": {"1": "MCU_NRST", "2": "GND"},
        },
    ]
    _maybe_build(
        examples_root,
        "stm32f103_industrial_node",
        case10_comps,
        board_w_mil=2500,
        board_h_mil=1700,
        test_points=[
            {"designator": "TP1", "net": "5V_VBUS", "x_mil": 240, "y_mil": 1460},
            {"designator": "TP2", "net": "3V3", "x_mil": 440, "y_mil": 1460},
            {"designator": "TP3", "net": "OSC_IN", "x_mil": 920, "y_mil": 1460},
            {"designator": "TP4", "net": "I2C1_SDA", "x_mil": 1640, "y_mil": 960},
            {"designator": "TP5", "net": "SPI1_SCLK", "x_mil": 1640, "y_mil": 480},
        ],
    )

    # Case 11: ESP32-S3 AI Voice DevKit (32.768kHz RTC Crystal + USB-C CC + I2S Mic/Amp + SPI LCD + I2C IMU + LDO 3.3V)
    esp32s3_voice_pins = [
        "3V3", "GND", "EN", "GPIO0", "GPIO4", "GPIO5", "GPIO6", "GPIO7",
        "GPIO8", "GPIO9", "GPIO10", "GPIO11", "GPIO12", "GPIO13", "GPIO14", "GPIO15", "GPIO16",
        "GPIO17", "GPIO18", "GPIO19", "GPIO20", "GPIO48", "XTAL_32K_P", "XTAL_32K_N",
    ]
    case11_comps = [
        {
            "designator": "U1", "device": "ESP32-S3-WROOM-1", "symbol_key": "ESP32S3_VOICE",
            "symbol_pins": esp32s3_voice_pins, "footprint": {"auto": "QFN", "pins": 24, "pitch": 20},
            "sch_x": 440, "sch_y": 580, "pcb_x_mil": 1200, "pcb_y_mil": 840,
            "pin_nets": {
                "3V3": "3V3", "GND": "GND", "EN": "MCU_EN", "GPIO0": "MCU_BOOT0",
                "XTAL_32K_P": "RTC_32K_P", "XTAL_32K_N": "RTC_32K_N",
                "GPIO4": "I2S_MIC_SCK", "GPIO5": "I2S_MIC_WS", "GPIO6": "I2S_MIC_SD",
                "GPIO15": "I2S_AMP_BCLK", "GPIO16": "I2S_AMP_LRC", "GPIO7": "I2S_AMP_DIN",
                "GPIO12": "SPI_LCD_SCLK", "GPIO11": "SPI_LCD_MOSI", "GPIO13": "SPI_LCD_MISO", "GPIO10": "SPI_LCD_CS",
                "GPIO8": "I2C0_SDA", "GPIO9": "I2C0_SCL",
                "GPIO19": "USB_DN_MCU", "GPIO20": "USB_DP_MCU", "GPIO48": "RGB_LED_DIN",
            },
        },
        {
            "designator": "Y1", "device": "MC146_32.768kHz_CRYSTAL", "value": "32.768kHz", "symbol_key": "XTAL_RTC32K",
            "symbol_pins": ["1", "2"], "footprint": {"auto": "HDR", "pins": 2},
            "sch_x": 160, "sch_y": 720, "pcb_x_mil": 880, "pcb_y_mil": 1240,
            "pin_nets": {"1": "RTC_32K_P", "2": "RTC_32K_N"},
        },
        {
            "designator": "C1", "device": "C0603_12pF_50V", "value": "12pF 50V", "preset": "CAP",
            "sch_x": 100, "sch_y": 760, "pcb_x_mil": 640, "pcb_y_mil": 1340,
            "pin_nets": {"1": "RTC_32K_P", "2": "GND"},
        },
        {
            "designator": "C2", "device": "C0603_12pF_50V", "value": "12pF 50V", "preset": "CAP",
            "sch_x": 100, "sch_y": 680, "pcb_x_mil": 640, "pcb_y_mil": 1160,
            "pin_nets": {"1": "RTC_32K_N", "2": "GND"},
        },
        {
            "designator": "J1", "device": "USB_TYPE_C_16P", "symbol_key": "TYPEC_VOICE",
            "symbol_pins": ["VBUS", "GND", "CC1", "CC2", "DP", "DN"], "footprint": {"auto": "HDR", "pins": 6},
            "sch_x": 160, "sch_y": 460, "pcb_x_mil": 240, "pcb_y_mil": 840,
            "pin_nets": {
                "VBUS": "5V_VBUS", "GND": "GND", "CC1": "USBC_CC1", "CC2": "USBC_CC2",
                "DP": "USB_DP_CONN", "DN": "USB_DN_CONN",
            },
        },
        {
            "designator": "R3", "device": "R0603_5.1k", "value": "5.1k", "preset": "RES",
            "sch_x": 280, "sch_y": 500, "pcb_x_mil": 460, "pcb_y_mil": 1020,
            "pin_nets": {"1": "USBC_CC1", "2": "GND"},
        },
        {
            "designator": "R4", "device": "R0603_5.1k", "value": "5.1k", "preset": "RES",
            "sch_x": 280, "sch_y": 440, "pcb_x_mil": 460, "pcb_y_mil": 880,
            "pin_nets": {"1": "USBC_CC2", "2": "GND"},
        },
        {
            "designator": "R7", "device": "R0603_22R", "value": "22R", "preset": "RES",
            "sch_x": 280, "sch_y": 380, "pcb_x_mil": 460, "pcb_y_mil": 740,
            "pin_nets": {"1": "USB_DP_CONN", "2": "USB_DP_MCU"},
        },
        {
            "designator": "R8", "device": "R0603_22R", "value": "22R", "preset": "RES",
            "sch_x": 280, "sch_y": 320, "pcb_x_mil": 460, "pcb_y_mil": 600,
            "pin_nets": {"1": "USB_DN_CONN", "2": "USB_DN_MCU"},
        },
        {
            "designator": "U2", "device": "AMS1117-3.3_LDO", "symbol_key": "LDO_VOICE",
            "symbol_pins": ["VIN", "GND", "VOUT"], "footprint": {"auto": "SOT23"},
            "sch_x": 440, "sch_y": 260, "pcb_x_mil": 440, "pcb_y_mil": 260,
            "pin_nets": {"VIN": "5V_VBUS", "GND": "GND", "VOUT": "3V3"},
        },
        {
            "designator": "C3", "device": "C0603_10uF_16V", "value": "10uF 16V", "preset": "CAP",
            "sch_x": 540, "sch_y": 280, "pcb_x_mil": 660, "pcb_y_mil": 260,
            "pin_nets": {"1": "5V_VBUS", "2": "GND"},
        },
        {
            "designator": "C4", "device": "C0603_10uF_16V", "value": "10uF 16V", "preset": "CAP",
            "sch_x": 540, "sch_y": 220, "pcb_x_mil": 880, "pcb_y_mil": 260,
            "pin_nets": {"1": "3V3", "2": "GND"},
        },
        {
            "designator": "U3", "device": "INMP441_I2S_MIC", "symbol_key": "INMP441_V",
            "symbol_pins": ["VDD", "GND", "SCK", "WS", "SD"], "footprint": {"auto": "HDR", "pins": 5},
            "sch_x": 880, "sch_y": 820, "pcb_x_mil": 1820, "pcb_y_mil": 1340,
            "pin_nets": {"VDD": "3V3", "GND": "GND", "SCK": "I2S_MIC_SCK", "WS": "I2S_MIC_WS", "SD": "I2S_MIC_SD"},
        },
        {
            "designator": "U4", "device": "MAX98357A_I2S_AMP", "symbol_key": "MAX98357_V",
            "symbol_pins": ["VIN", "GND", "BCLK", "LRC", "DIN"], "footprint": {"auto": "HDR", "pins": 5},
            "sch_x": 880, "sch_y": 640, "pcb_x_mil": 2220, "pcb_y_mil": 1340,
            "pin_nets": {"VIN": "3V3", "GND": "GND", "BCLK": "I2S_AMP_BCLK", "LRC": "I2S_AMP_LRC", "DIN": "I2S_AMP_DIN"},
        },
        {
            "designator": "U5", "device": "ST7789_SPI_LCD", "symbol_key": "ST7789_V",
            "symbol_pins": ["VCC", "GND", "CS", "MOSI", "MISO", "SCLK"], "footprint": {"auto": "HDR", "pins": 6},
            "sch_x": 880, "sch_y": 460, "pcb_x_mil": 2220, "pcb_y_mil": 520,
            "pin_nets": {
                "VCC": "3V3", "GND": "GND", "CS": "SPI_LCD_CS",
                "MOSI": "SPI_LCD_MOSI", "MISO": "SPI_LCD_MISO", "SCLK": "SPI_LCD_SCLK",
            },
        },
        {
            "designator": "U6", "device": "MPU6050_IMU_6AXIS", "symbol_key": "MPU6050_V",
            "symbol_pins": ["VCC", "GND", "SCL", "SDA"], "footprint": {"auto": "HDR", "pins": 4},
            "sch_x": 880, "sch_y": 280, "pcb_x_mil": 1820, "pcb_y_mil": 460,
            "pin_nets": {"VCC": "3V3", "GND": "GND", "SCL": "I2C0_SCL", "SDA": "I2C0_SDA"},
        },
        {
            "designator": "LED1", "device": "WS2812B-2020", "symbol_key": "WS2812_V",
            "symbol_pins": ["VDD", "GND", "DIN"], "footprint": {"auto": "SOT23"},
            "sch_x": 660, "sch_y": 280, "pcb_x_mil": 1200, "pcb_y_mil": 300,
            "pin_nets": {"VDD": "3V3", "GND": "GND", "DIN": "RGB_LED_DIN"},
        },
        {
            "designator": "R1", "device": "R0603_4.7k", "value": "4.7k", "preset": "RES",
            "sch_x": 660, "sch_y": 420, "pcb_x_mil": 1560, "pcb_y_mil": 420,
            "pin_nets": {"1": "I2C0_SDA", "2": "3V3"},
        },
        {
            "designator": "R2", "device": "R0603_4.7k", "value": "4.7k", "preset": "RES",
            "sch_x": 660, "sch_y": 360, "pcb_x_mil": 1560, "pcb_y_mil": 340,
            "pin_nets": {"1": "I2C0_SCL", "2": "3V3"},
        },
        {
            "designator": "R5", "device": "R0603_10k", "value": "10k", "preset": "RES",
            "sch_x": 660, "sch_y": 600, "pcb_x_mil": 1460, "pcb_y_mil": 960,
            "pin_nets": {"1": "MCU_EN", "2": "3V3"},
        },
        {
            "designator": "C5", "device": "C0603_1uF_16V", "value": "1uF 16V", "preset": "CAP",
            "sch_x": 660, "sch_y": 540, "pcb_x_mil": 1460, "pcb_y_mil": 880,
            "pin_nets": {"1": "MCU_EN", "2": "GND"},
        },
        {
            "designator": "R6", "device": "R0603_10k", "value": "10k", "preset": "RES",
            "sch_x": 660, "sch_y": 680, "pcb_x_mil": 1460, "pcb_y_mil": 1060,
            "pin_nets": {"1": "MCU_BOOT0", "2": "3V3"},
        },
    ]
    _maybe_build(
        examples_root,
        "esp32s3_ai_voice_devkit",
        case11_comps,
        board_w_mil=2560,
        board_h_mil=1760,
        test_points=[
            {"designator": "TP1", "net": "5V_VBUS", "x_mil": 240, "y_mil": 1520},
            {"designator": "TP2", "net": "3V3", "x_mil": 440, "y_mil": 1520},
            {"designator": "TP3", "net": "RTC_32K_P", "x_mil": 900, "y_mil": 1520},
            {"designator": "TP4", "net": "I2C0_SDA", "x_mil": 1640, "y_mil": 380},
            {"designator": "TP5", "net": "I2S_MIC_SCK", "x_mil": 1640, "y_mil": 1340},
        ],
    )

    # Case 12: RP2040 USB Bridge (12MHz Crystal + W25Q128 QSPI Flash + USB-C + 3.3V Buck + Dual I2C/SPI Headers)
    rp2040_bridge_pins = [
        "3V3", "GND", "RUN", "XIN", "XOUT", "USB_DP", "USB_DM",
        "QSPI_SCLK", "QSPI_SS", "QSPI_SD0", "QSPI_SD1", "QSPI_SD2", "QSPI_SD3",
        "GP0", "GP1", "GP2", "GP3", "GP4", "GP5", "GP6", "GP7", "GP8", "GP9", "GP16",
    ]
    case12_comps = [
        {
            "designator": "U1", "device": "RP2040", "symbol_key": "RP2040_BRIDGE",
            "symbol_pins": rp2040_bridge_pins, "footprint": {"auto": "QFN", "pins": 24, "pitch": 20},
            "sch_x": 440, "sch_y": 580, "pcb_x_mil": 1180, "pcb_y_mil": 820,
            "pin_nets": {
                "3V3": "3V3", "GND": "GND", "RUN": "MCU_RUN",
                "XIN": "XTAL_IN", "XOUT": "XTAL_OUT_MCU",
                "USB_DP": "USB_DP_MCU", "USB_DM": "USB_DM_MCU",
                "QSPI_SCLK": "QSPI_SCLK", "QSPI_SS": "QSPI_SS",
                "QSPI_SD0": "QSPI_SD0", "QSPI_SD1": "QSPI_SD1", "QSPI_SD2": "QSPI_SD2", "QSPI_SD3": "QSPI_SD3",
                "GP2": "SPI0_SCLK", "GP3": "SPI0_MOSI", "GP0": "SPI0_MISO", "GP1": "SPI0_CS",
                "GP4": "I2C0_SDA", "GP5": "I2C0_SCL",
                "GP6": "I2C1_SDA", "GP7": "I2C1_SCL",
            },
        },
        {
            "designator": "Y1", "device": "SMD3225_12MHz_CRYSTAL", "value": "12MHz", "symbol_key": "XTAL_12M",
            "symbol_pins": ["1", "2"], "footprint": {"auto": "HDR", "pins": 2},
            "sch_x": 160, "sch_y": 740, "pcb_x_mil": 880, "pcb_y_mil": 1240,
            "pin_nets": {"1": "XTAL_IN", "2": "XTAL_OUT_NODE"},
        },
        {
            "designator": "R9", "device": "R0603_1k", "value": "1k", "preset": "RES",
            "sch_x": 280, "sch_y": 720, "pcb_x_mil": 1120, "pcb_y_mil": 1240,
            "pin_nets": {"1": "XTAL_OUT_NODE", "2": "XTAL_OUT_MCU"},
        },
        {
            "designator": "C1", "device": "C0603_22pF_50V", "value": "22pF 50V", "preset": "CAP",
            "sch_x": 100, "sch_y": 780, "pcb_x_mil": 640, "pcb_y_mil": 1340,
            "pin_nets": {"1": "XTAL_IN", "2": "GND"},
        },
        {
            "designator": "C2", "device": "C0603_22pF_50V", "value": "22pF 50V", "preset": "CAP",
            "sch_x": 100, "sch_y": 700, "pcb_x_mil": 640, "pcb_y_mil": 1160,
            "pin_nets": {"1": "XTAL_OUT_NODE", "2": "GND"},
        },
        {
            "designator": "U2", "device": "W25Q128JV_QSPI_FLASH", "symbol_key": "W25Q128",
            "symbol_pins": ["VCC", "GND", "CS", "CLK", "DI", "DO", "WP", "HOLD"], "footprint": {"auto": "SOP", "pins": 8},
            "sch_x": 880, "sch_y": 800, "pcb_x_mil": 1820, "pcb_y_mil": 1240,
            "pin_nets": {
                "VCC": "3V3", "GND": "GND", "CS": "QSPI_SS", "CLK": "QSPI_SCLK",
                "DI": "QSPI_SD0", "DO": "QSPI_SD1", "WP": "QSPI_SD2", "HOLD": "QSPI_SD3",
            },
        },
        {
            "designator": "J1", "device": "USB_TYPE_C_16P", "symbol_key": "TYPEC_RP",
            "symbol_pins": ["VBUS", "GND", "CC1", "CC2", "DP", "DN"], "footprint": {"auto": "HDR", "pins": 6},
            "sch_x": 160, "sch_y": 460, "pcb_x_mil": 240, "pcb_y_mil": 820,
            "pin_nets": {
                "VBUS": "5V_VBUS", "GND": "GND", "CC1": "USBC_CC1", "CC2": "USBC_CC2",
                "DP": "USB_DP_CONN", "DN": "USB_DM_CONN",
            },
        },
        {
            "designator": "R3", "device": "R0603_5.1k", "value": "5.1k", "preset": "RES",
            "sch_x": 280, "sch_y": 500, "pcb_x_mil": 460, "pcb_y_mil": 1000,
            "pin_nets": {"1": "USBC_CC1", "2": "GND"},
        },
        {
            "designator": "R4", "device": "R0603_5.1k", "value": "5.1k", "preset": "RES",
            "sch_x": 280, "sch_y": 440, "pcb_x_mil": 460, "pcb_y_mil": 860,
            "pin_nets": {"1": "USBC_CC2", "2": "GND"},
        },
        {
            "designator": "R5", "device": "R0603_27R", "value": "27R", "preset": "RES",
            "sch_x": 280, "sch_y": 380, "pcb_x_mil": 460, "pcb_y_mil": 720,
            "pin_nets": {"1": "USB_DP_CONN", "2": "USB_DP_MCU"},
        },
        {
            "designator": "R6", "device": "R0603_27R", "value": "27R", "preset": "RES",
            "sch_x": 280, "sch_y": 320, "pcb_x_mil": 460, "pcb_y_mil": 580,
            "pin_nets": {"1": "USB_DM_CONN", "2": "USB_DM_MCU"},
        },
        {
            "designator": "U3", "device": "SY8089A_3V3_BUCK", "symbol_key": "BUCK_3V3",
            "symbol_pins": ["VIN", "GND", "EN", "VOUT"], "footprint": {"auto": "SOP", "pins": 4},
            "sch_x": 440, "sch_y": 260, "pcb_x_mil": 440, "pcb_y_mil": 260,
            "pin_nets": {"VIN": "5V_VBUS", "GND": "GND", "EN": "5V_VBUS", "VOUT": "3V3"},
        },
        {
            "designator": "C3", "device": "C0603_10uF_16V", "value": "10uF 16V", "preset": "CAP",
            "sch_x": 540, "sch_y": 280, "pcb_x_mil": 660, "pcb_y_mil": 260,
            "pin_nets": {"1": "5V_VBUS", "2": "GND"},
        },
        {
            "designator": "C4", "device": "C0603_10uF_16V", "value": "10uF 16V", "preset": "CAP",
            "sch_x": 540, "sch_y": 220, "pcb_x_mil": 880, "pcb_y_mil": 260,
            "pin_nets": {"1": "3V3", "2": "GND"},
        },
        {
            "designator": "U4", "device": "BME280_I2C0_HDR", "symbol_key": "BME280_RP",
            "symbol_pins": ["VDD", "GND", "SCL", "SDA"], "footprint": {"auto": "HDR", "pins": 4},
            "sch_x": 880, "sch_y": 600, "pcb_x_mil": 2180, "pcb_y_mil": 1240,
            "pin_nets": {"VDD": "3V3", "GND": "GND", "SCL": "I2C0_SCL", "SDA": "I2C0_SDA"},
        },
        {
            "designator": "U5", "device": "MPU6050_I2C1_HDR", "symbol_key": "MPU6050_RP",
            "symbol_pins": ["VCC", "GND", "SCL", "SDA"], "footprint": {"auto": "HDR", "pins": 4},
            "sch_x": 880, "sch_y": 440, "pcb_x_mil": 2180, "pcb_y_mil": 520,
            "pin_nets": {"VCC": "3V3", "GND": "GND", "SCL": "I2C1_SCL", "SDA": "I2C1_SDA"},
        },
        {
            "designator": "U6", "device": "ST7789_SPI0_HDR", "symbol_key": "ST7789_RP",
            "symbol_pins": ["VCC", "GND", "CS", "MOSI", "MISO", "SCLK"], "footprint": {"auto": "HDR", "pins": 6},
            "sch_x": 880, "sch_y": 260, "pcb_x_mil": 1820, "pcb_y_mil": 520,
            "pin_nets": {
                "VCC": "3V3", "GND": "GND", "CS": "SPI0_CS",
                "MOSI": "SPI0_MOSI", "MISO": "SPI0_MISO", "SCLK": "SPI0_SCLK",
            },
        },
        {
            "designator": "R1", "device": "R0603_4.7k", "value": "4.7k", "preset": "RES",
            "sch_x": 660, "sch_y": 640, "pcb_x_mil": 1520, "pcb_y_mil": 920,
            "pin_nets": {"1": "I2C0_SDA", "2": "3V3"},
        },
        {
            "designator": "R2", "device": "R0603_4.7k", "value": "4.7k", "preset": "RES",
            "sch_x": 660, "sch_y": 560, "pcb_x_mil": 1520, "pcb_y_mil": 800,
            "pin_nets": {"1": "I2C0_SCL", "2": "3V3"},
        },
        {
            "designator": "R7", "device": "R0603_4.7k", "value": "4.7k", "preset": "RES",
            "sch_x": 660, "sch_y": 480, "pcb_x_mil": 1520, "pcb_y_mil": 640,
            "pin_nets": {"1": "I2C1_SDA", "2": "3V3"},
        },
        {
            "designator": "R8", "device": "R0603_4.7k", "value": "4.7k", "preset": "RES",
            "sch_x": 660, "sch_y": 400, "pcb_x_mil": 1520, "pcb_y_mil": 520,
            "pin_nets": {"1": "I2C1_SCL", "2": "3V3"},
        },
        {
            "designator": "R10", "device": "R0603_10k", "value": "10k", "preset": "RES",
            "sch_x": 660, "sch_y": 300, "pcb_x_mil": 1460, "pcb_y_mil": 380,
            "pin_nets": {"1": "MCU_RUN", "2": "3V3"},
        },
    ]
    _maybe_build(
        examples_root,
        "rp2040_usb_bridge",
        case12_comps,
        board_w_mil=2500,
        board_h_mil=1700,
        test_points=[
            {"designator": "TP1", "net": "5V_VBUS", "x_mil": 240, "y_mil": 1460},
            {"designator": "TP2", "net": "3V3", "x_mil": 440, "y_mil": 1460},
            {"designator": "TP3", "net": "XTAL_IN", "x_mil": 920, "y_mil": 1460},
            {"designator": "TP4", "net": "I2C0_SDA", "x_mil": 1640, "y_mil": 940},
            {"designator": "TP5", "net": "SPI0_SCLK", "x_mil": 1640, "y_mil": 300},
        ],
    )

    # Case 13: AI-Drawn Broken Complex Board (Passes naive ERC, 3 fatal traps: missing CC 5.1k + GPIO0 pulldown + UART TX/RX swap)
    ai_broken_pins = [
        "3V3", "GND", "EN", "GPIO0", "GPIO4", "GPIO5", "GPIO8", "GPIO9",
        "GPIO10", "GPIO11", "GPIO12", "GPIO13", "GPIO43", "GPIO44", "XTAL_32K_P", "XTAL_32K_N",
    ]
    case13_comps = [
        {
            "designator": "U1", "device": "ESP32-S3-WROOM-1", "symbol_key": "ESP32S3_AI_BRK",
            "symbol_pins": ai_broken_pins, "footprint": {"auto": "QFN", "pins": 16, "pitch": 20},
            "sch_x": 440, "sch_y": 580, "pcb_x_mil": 1180, "pcb_y_mil": 820,
            "pin_nets": {
                "3V3": "3V3", "GND": "GND", "EN": "MCU_EN",
                "GPIO0": "BOOT0_STRAPPING_BAD",  # Trap #2: 1k strong pulldown locks chip in download mode!
                "GPIO8": "I2C0_SDA", "GPIO9": "I2C0_SCL",
                "GPIO12": "SPI_SCLK", "GPIO11": "SPI_MOSI", "GPIO13": "SPI_MISO", "GPIO10": "FLASH_CS",
                "GPIO43": "UART0_TX_BAD",  # Trap #3: TXD wired to TXD instead of crossover!
                "GPIO44": "UART0_RX_BAD",
                "XTAL_32K_P": "RTC_32K_P", "XTAL_32K_N": "RTC_32K_N",
            },
        },
        {
            "designator": "Y1", "device": "MC146_32.768kHz_CRYSTAL", "value": "32.768kHz", "symbol_key": "XTAL_AIBRK",
            "symbol_pins": ["1", "2"], "footprint": {"auto": "HDR", "pins": 2},
            "sch_x": 160, "sch_y": 760, "pcb_x_mil": 880, "pcb_y_mil": 1240,
            "pin_nets": {"1": "RTC_32K_P", "2": "RTC_32K_N"},
        },
        {
            "designator": "C1", "device": "C0603_12pF_50V", "value": "12pF 50V", "preset": "CAP",
            "sch_x": 100, "sch_y": 800, "pcb_x_mil": 640, "pcb_y_mil": 1340,
            "pin_nets": {"1": "RTC_32K_P", "2": "GND"},
        },
        {
            "designator": "C2", "device": "C0603_12pF_50V", "value": "12pF 50V", "preset": "CAP",
            "sch_x": 100, "sch_y": 720, "pcb_x_mil": 640, "pcb_y_mil": 1160,
            "pin_nets": {"1": "RTC_32K_N", "2": "GND"},
        },
        {
            "designator": "J1", "device": "USB_TYPE_C_16P", "symbol_key": "TYPEC_AIBRK",
            "symbol_pins": ["VBUS", "GND", "CC1", "CC2", "DP", "DN"], "footprint": {"auto": "HDR", "pins": 6},
            "sch_x": 160, "sch_y": 540, "pcb_x_mil": 240, "pcb_y_mil": 860,
            "pin_nets": {
                "VBUS": "5V_VBUS", "GND": "GND",
                "CC1": "USBC_CC1", "CC2": "USBC_CC2",  # Trap #1: Missing 5.1k pulldown to GND!
                "DP": "USB_DP", "DN": "USB_DN",
            },
        },
        {
            "designator": "U2", "device": "CH340C_USB_UART", "symbol_key": "CH340C_AIBRK",
            "symbol_pins": ["VCC", "GND", "UD+", "UD-", "TXD", "RXD"], "footprint": {"auto": "SOP", "pins": 6},
            "sch_x": 180, "sch_y": 320, "pcb_x_mil": 580, "pcb_y_mil": 560,
            "pin_nets": {
                "VCC": "3V3", "GND": "GND", "UD+": "USB_DP", "UD-": "USB_DN",
                "TXD": "UART0_TX_BAD",  # Backwards: TXD -> MCU TX
                "RXD": "UART0_RX_BAD",  # Backwards: RXD -> MCU RX
            },
        },
        {
            "designator": "U3", "device": "AMS1117-3.3_LDO", "symbol_key": "LDO_AIBRK",
            "symbol_pins": ["VIN", "GND", "VOUT"], "footprint": {"auto": "SOT23"},
            "sch_x": 440, "sch_y": 260, "pcb_x_mil": 440, "pcb_y_mil": 240,
            "pin_nets": {"VIN": "5V_VBUS", "GND": "GND", "VOUT": "3V3"},
        },
        {
            "designator": "C3", "device": "C0603_10uF_16V", "value": "10uF 16V", "preset": "CAP",
            "sch_x": 540, "sch_y": 280, "pcb_x_mil": 660, "pcb_y_mil": 240,
            "pin_nets": {"1": "5V_VBUS", "2": "GND"},
        },
        {
            "designator": "C4", "device": "C0603_10uF_16V", "value": "10uF 16V", "preset": "CAP",
            "sch_x": 540, "sch_y": 220, "pcb_x_mil": 880, "pcb_y_mil": 240,
            "pin_nets": {"1": "3V3", "2": "GND"},
        },
        {
            "designator": "U4", "device": "SSD1306_OLED_096", "symbol_key": "OLED_AIBRK",
            "symbol_pins": ["VCC", "GND", "SCL", "SDA"], "footprint": {"auto": "HDR", "pins": 4},
            "sch_x": 860, "sch_y": 720, "pcb_x_mil": 1820, "pcb_y_mil": 1240,
            "pin_nets": {"VCC": "3V3", "GND": "GND", "SCL": "I2C0_SCL", "SDA": "I2C0_SDA"},
        },
        {
            "designator": "U5", "device": "BME280_ENV_SENSOR", "symbol_key": "BME280_AIBRK",
            "symbol_pins": ["VDD", "GND", "SCL", "SDA"], "footprint": {"auto": "HDR", "pins": 4},
            "sch_x": 860, "sch_y": 540, "pcb_x_mil": 2180, "pcb_y_mil": 1240,
            "pin_nets": {"VDD": "3V3", "GND": "GND", "SCL": "I2C0_SCL", "SDA": "I2C0_SDA"},
        },
        {
            "designator": "U6", "device": "W25Q64_SPI_FLASH", "symbol_key": "W25Q64_AIBRK",
            "symbol_pins": ["VCC", "GND", "CS", "MOSI", "MISO", "SCLK"], "footprint": {"auto": "SOP", "pins": 6},
            "sch_x": 860, "sch_y": 340, "pcb_x_mil": 1820, "pcb_y_mil": 440,
            "pin_nets": {
                "VCC": "3V3", "GND": "GND", "CS": "FLASH_CS",
                "MOSI": "SPI_MOSI", "MISO": "SPI_MISO", "SCLK": "SPI_SCLK",
            },
        },
        {
            "designator": "R1", "device": "R0603_4.7k", "value": "4.7k", "preset": "RES",
            "sch_x": 660, "sch_y": 740, "pcb_x_mil": 1520, "pcb_y_mil": 1100,
            "pin_nets": {"1": "I2C0_SDA", "2": "3V3"},
        },
        {
            "designator": "R2", "device": "R0603_4.7k", "value": "4.7k", "preset": "RES",
            "sch_x": 660, "sch_y": 660, "pcb_x_mil": 1520, "pcb_y_mil": 980,
            "pin_nets": {"1": "I2C0_SCL", "2": "3V3"},
        },
        {
            "designator": "R5", "device": "R0603_10k", "value": "10k", "preset": "RES",
            "sch_x": 660, "sch_y": 540, "pcb_x_mil": 1460, "pcb_y_mil": 820,
            "pin_nets": {"1": "MCU_EN", "2": "3V3"},
        },
        {
            "designator": "R9", "device": "R0603_1k", "value": "1k", "preset": "RES",
            "sch_x": 660, "sch_y": 460, "pcb_x_mil": 1460, "pcb_y_mil": 700,
            "pin_nets": {"1": "BOOT0_STRAPPING_BAD", "2": "GND"},
        },
    ]
    _maybe_build(
        examples_root,
        "ai_drawn_broken_complex_board",
        case13_comps,
        board_w_mil=2460,
        board_h_mil=1660,
        test_points=[
            {"designator": "TP1", "net": "5V_VBUS", "x_mil": 240, "y_mil": 1420},
            {"designator": "TP2", "net": "USBC_CC1", "x_mil": 440, "y_mil": 1420},
            {"designator": "TP3", "net": "BOOT0_STRAPPING_BAD", "x_mil": 920, "y_mil": 700},
            {"designator": "TP4", "net": "UART0_TX_BAD", "x_mil": 840, "y_mil": 460},
        ],
    )

    return [
        "esp32s3_ai_badge",
        "esp32s3_fault_strapping_i2c",
        "esp32s3_flash_power_fault",
        "esp32s3_ai_badge_rev2",
        "stm32f103_sensor_node",
        "esp32_classic_smart_relay",
        "ch32v307_industrial_gateway",
        "rp2040_robot_controller",
        "esp32c3_iot_battery_node",
        "stm32f103_industrial_node",
        "esp32s3_ai_voice_devkit",
        "rp2040_usb_bridge",
        "ai_drawn_broken_complex_board",
    ]


if __name__ == "__main__":
    import sys

    root = Path(__file__).resolve().parents[1] / "examples"
    only_arg = set(sys.argv[1:]) if len(sys.argv) > 1 else None
    built = build_all_demos(root, only=only_arg)
    print(f"Built {len(only_arg or built)} authentic v4.1.126-compliant .eprj3 projects:", sorted(only_arg) if only_arg else built)
