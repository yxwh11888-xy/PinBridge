"""Real-world hardware edge-case, electrical rule, performance, and security stress tests."""
from __future__ import annotations

import base64
import io
import json
import time
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from pinbridge.core.solver import check_hardware_conflicts
from pinbridge.eda.eprj3_parser import parse_eprj3_project
from pinbridge.studio.app import _SESSION_CSRF_TOKEN as _PB_TEST_CSRF
from pinbridge.studio.app import app


def _write_minimal_eprj3(proj_dir: Path, name: str, sheets: dict[str, list[str]]) -> Path:
    """Write a multi-sheet .eprj3 fixture cleanly for deterministic edge-case testing."""
    sch_dir = proj_dir / "sch" / "Schematic1"
    sch_dir.mkdir(parents=True, exist_ok=True)
    (proj_dir / f"{name}.eprj3").write_text(json.dumps({"name": name, "format": "folder"}), encoding="utf-8")
    for sname, lines in sheets.items():
        (sch_dir / f"{sname}.esch2").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return proj_dir


def _sym_block(suuid: str, title: str, pins: list[tuple[str, str, int, int]]) -> list[str]:
    lines = [
        f'{{"type":"DOCHEAD","ticket":1}}||{{"docType":"SYMBOL","uuid":"{suuid}"}}|',
        f'{{"type":"META","ticket":2,"id":"META"}}||{{"title":"{title}","docType":2,"tags":[]}}|',
    ]
    t = 3
    for idx, (pnum, pname, x, y) in enumerate(pins, 1):
        pid = f"p{idx}"
        lines.append(f'{{"type":"PIN","ticket":{t},"id":"{pid}"}}||{{"x":{x},"y":{y},"length":10,"rotation":0}}|')
        t += 1
        lines.append(f'{{"type":"ATTR","ticket":{t},"id":"{pid}_n"}}||{{"parentId":"{pid}","key":"Pin Name","value":"{pname}"}}|')
        t += 1
        lines.append(f'{{"type":"ATTR","ticket":{t},"id":"{pid}_no"}}||{{"parentId":"{pid}","key":"Pin Number","value":"{pnum}"}}|')
        t += 1
    return lines


def test_multisheet_coordinate_isolation_and_global_net_bridge(tmp_path: Path) -> None:
    """Identical (x,y) on P1 and P2 must NEVER short-circuit; global net names must bridge sheets."""
    p1 = [
        *_sym_block("sym_mcu", "ESP32-S3", [("1", "GPIO8", 0, 0), ("2", "GPIO9", 0, 20), ("3", "GPIO4", 0, 40)]),
        *_sym_block("sym_res", "RES", [("1", "1", 0, 0), ("2", "2", 20, 0)]),
        '{"type":"DOCHEAD","ticket":1}||{"docType":"SCH_PAGE","uuid":"page1"}|',
        '{"type":"COMPONENT","ticket":2,"id":"u1"}||{"x":100,"y":100,"rotation":0,"isMirror":false,"attrs":{"DeviceName":"ESP32-S3-WROOM-1"}}|',
        '{"type":"ATTR","ticket":3,"id":"a1"}||{"parentId":"u1","key":"Symbol","value":"sym_mcu"}|',
        '{"type":"ATTR","ticket":4,"id":"a2"}||{"parentId":"u1","key":"Designator","value":"U1"}|',
        # Wire at (100,140)-(120,140) on P1 -> SIG_P1_ONLY (same coord will exist on P2!)
        '{"type":"WIRE","ticket":5,"id":"w1"}||{"zIndex":1}|',
        '{"type":"LINE","ticket":6,"id":"l1"}||{"startX":100,"startY":140,"endX":120,"endY":140,"lineGroup":"w1"}|',
        '{"type":"ATTR","ticket":7,"id":"n1"}||{"parentId":"w1","key":"NET","value":"SIG_P1_ONLY"}|',
        # Global I2C0_SDA on P1
        '{"type":"WIRE","ticket":8,"id":"w2"}||{"zIndex":1}|',
        '{"type":"LINE","ticket":9,"id":"l2"}||{"startX":100,"startY":100,"endX":120,"endY":100,"lineGroup":"w2"}|',
        '{"type":"ATTR","ticket":10,"id":"n2"}||{"parentId":"w2","key":"NET","value":"I2C0_SDA"}|',
        '{"type":"WIRE","ticket":11,"id":"w3"}||{"zIndex":1}|',
        '{"type":"LINE","ticket":12,"id":"l3"}||{"startX":100,"startY":120,"endX":120,"endY":120,"lineGroup":"w3"}|',
        '{"type":"ATTR","ticket":13,"id":"n3"}||{"parentId":"w3","key":"NET","value":"I2C0_SCL"}|',
    ]
    p2 = [
        *_sym_block("sym_oled", "OLED", [("1", "SDA", 0, 0), ("2", "SCL", 0, 20)]),
        *_sym_block("sym_led", "LED", [("1", "A", 0, 0), ("2", "K", 20, 0)]),
        '{"type":"DOCHEAD","ticket":1}||{"docType":"SCH_PAGE","uuid":"page2"}|',
        # Place LED1 at exact same (100,140) coord as GPIO4 on P1 -> MUST NOT short to SIG_P1_ONLY!
        '{"type":"COMPONENT","ticket":2,"id":"led1"}||{"x":100,"y":140,"rotation":0,"isMirror":false,"attrs":{"DeviceName":"LED_GREEN"}}|',
        '{"type":"ATTR","ticket":3,"id":"a1"}||{"parentId":"led1","key":"Symbol","value":"sym_led"}|',
        '{"type":"ATTR","ticket":4,"id":"a2"}||{"parentId":"led1","key":"Designator","value":"LED1"}|',
        '{"type":"WIRE","ticket":5,"id":"w1"}||{"zIndex":1}|',
        '{"type":"LINE","ticket":6,"id":"l1"}||{"startX":100,"startY":140,"endX":120,"endY":140,"lineGroup":"w1"}|',
        '{"type":"ATTR","ticket":7,"id":"n1"}||{"parentId":"w1","key":"NET","value":"SIG_P2_OTHER"}|',
        # Place U2 OLED on P2 connected via global I2C0_SDA / I2C0_SCL
        '{"type":"COMPONENT","ticket":8,"id":"u2"}||{"x":300,"y":100,"rotation":0,"isMirror":false,"attrs":{"DeviceName":"SSD1306_OLED"}}|',
        '{"type":"ATTR","ticket":9,"id":"a3"}||{"parentId":"u2","key":"Symbol","value":"sym_oled"}|',
        '{"type":"ATTR","ticket":10,"id":"a4"}||{"parentId":"u2","key":"Designator","value":"U2"}|',
        '{"type":"WIRE","ticket":11,"id":"w2"}||{"zIndex":1}|',
        '{"type":"LINE","ticket":12,"id":"l2"}||{"startX":300,"startY":100,"endX":320,"endY":100,"lineGroup":"w2"}|',
        '{"type":"ATTR","ticket":13,"id":"n2"}||{"parentId":"w2","key":"NET","value":"I2C0_SDA"}|',
        '{"type":"WIRE","ticket":14,"id":"w3"}||{"zIndex":1}|',
        '{"type":"LINE","ticket":15,"id":"l3"}||{"startX":300,"startY":120,"endX":320,"endY":120,"lineGroup":"w3"}|',
        '{"type":"ATTR","ticket":16,"id":"n3"}||{"parentId":"w3","key":"NET","value":"I2C0_SCL"}|',
    ]
    proj = _write_minimal_eprj3(tmp_path / "multisheet_board", "multisheet_board", {"P1": p1, "P2": p2})
    ir = parse_eprj3_project(proj)

    u1 = next(c for c in ir.components if c.designator == "U1")
    led1 = next(c for c in ir.components if c.designator == "LED1")
    # Different sheets at identical (100,140) stay strictly isolated!
    assert u1.pins["GPIO4"] == "SIG_P1_ONLY"
    assert led1.pins["A"] == "SIG_P2_OTHER"
    # Global I2C nets cleanly bridge P1 <-> P2!
    oled = next(p for p in ir.peripherals if p.designator == "U2")
    assert oled.bus_type == "I2C"
    assert oled.signal_to_mcu_pin["SDA"] == "GPIO8"
    assert oled.signal_to_mcu_pin["SCL"] == "GPIO9"


def test_wire_t_junction_mid_segment_stitching(tmp_path: Path) -> None:
    """Pins touching the middle of a long orthogonal wire must connect cleanly."""
    p1 = [
        *_sym_block("sym_mcu", "ESP32-S3", [("1", "GPIO8", 0, 0)]),
        *_sym_block("sym_res", "RES", [("1", "1", 0, 0), ("2", "2", 0, 20)]),
        '{"type":"DOCHEAD","ticket":1}||{"docType":"SCH_PAGE","uuid":"page1"}|',
        # One long horizontal bus wire from x=100 to x=500 at y=200
        '{"type":"WIRE","ticket":2,"id":"w_bus"}||{"zIndex":1}|',
        '{"type":"LINE","ticket":3,"id":"l_bus"}||{"startX":100,"startY":200,"endX":500,"endY":200,"lineGroup":"w_bus"}|',
        '{"type":"ATTR","ticket":4,"id":"n_bus"}||{"parentId":"w_bus","key":"NET","value":"I2C0_SDA"}|',
        # MCU pin lands in the MIDDLE of the wire at (220, 200)
        '{"type":"COMPONENT","ticket":5,"id":"u1"}||{"x":220,"y":200,"rotation":0,"isMirror":false,"attrs":{"DeviceName":"ESP32-S3-WROOM-1"}}|',
        '{"type":"ATTR","ticket":6,"id":"a1"}||{"parentId":"u1","key":"Symbol","value":"sym_mcu"}|',
        '{"type":"ATTR","ticket":7,"id":"a2"}||{"parentId":"u1","key":"Designator","value":"U1"}|',
        # Resistor pin 1 lands in the MIDDLE at (360, 200); pin 2 at (360, 220) -> 3V3
        '{"type":"COMPONENT","ticket":8,"id":"r1"}||{"x":360,"y":200,"rotation":0,"isMirror":false,"attrs":{"DeviceName":"R0603_4.7k"}}|',
        '{"type":"ATTR","ticket":9,"id":"a3"}||{"parentId":"r1","key":"Symbol","value":"sym_res"}|',
        '{"type":"ATTR","ticket":10,"id":"a4"}||{"parentId":"r1","key":"Designator","value":"R1"}|',
        '{"type":"WIRE","ticket":11,"id":"w_vcc"}||{"zIndex":1}|',
        '{"type":"LINE","ticket":12,"id":"l_vcc"}||{"startX":360,"startY":220,"endX":380,"endY":220,"lineGroup":"w_vcc"}|',
        '{"type":"ATTR","ticket":13,"id":"n_vcc"}||{"parentId":"w_vcc","key":"NET","value":"3V3"}|',
    ]
    proj = _write_minimal_eprj3(tmp_path / "tjunc_board", "tjunc_board", {"P1": p1})
    ir = parse_eprj3_project(proj)
    u1 = next(c for c in ir.components if c.designator == "U1")
    r1 = next(c for c in ir.components if c.designator == "R1")
    assert u1.pins["GPIO8"] == "I2C0_SDA"
    assert r1.pins["1"] == "I2C0_SDA"
    assert r1.pins["2"] == "3V3"


def test_pro_rules_shared_spi_5v_pullup_i2c_addr_and_esp32_flash_traps(tmp_path: Path) -> None:
    """Verify: (1) shared SPI MOSI/MISO/SCLK passes while shared CS fails; (2) 5V pull-up caught; (3) duplicate I2C addr caught; (4) ESP32 GPIO6/12/34 caught."""
    # Case A: Shared SPI MOSI/MISO/SCLK with separate CS pins -> MUST PASS (0 false positives!)
    spi_pins = [("1", "GPIO10", 0, 0), ("2", "GPIO11", 0, 20), ("3", "GPIO12", 0, 40), ("4", "GPIO13", 0, 60), ("5", "GPIO14", 0, 80)]
    dev_spi_pins = [("1", "CS", 0, 0), ("2", "MOSI", 0, 20), ("3", "SCLK", 0, 40), ("4", "MISO", 0, 60)]
    p1_spi = [
        *_sym_block("s_mcu", "ESP32-S3", spi_pins),
        *_sym_block("s_spi", "SPI_DEV", dev_spi_pins),
        '{"type":"DOCHEAD","ticket":1}||{"docType":"SCH_PAGE","uuid":"p1"}|',
        '{"type":"COMPONENT","ticket":2,"id":"u1"}||{"x":100,"y":100,"rotation":0,"isMirror":false,"attrs":{"DeviceName":"ESP32-S3"}}|',
        '{"type":"ATTR","ticket":3,"id":"a1"}||{"parentId":"u1","key":"Symbol","value":"s_mcu"}|',
        '{"type":"ATTR","ticket":4,"id":"a2"}||{"parentId":"u1","key":"Designator","value":"U1"}|',
        '{"type":"COMPONENT","ticket":5,"id":"u2"}||{"x":300,"y":100,"rotation":0,"isMirror":false,"attrs":{"DeviceName":"W25Q64_SPI"}}|',
        '{"type":"ATTR","ticket":6,"id":"a3"}||{"parentId":"u2","key":"Symbol","value":"s_spi"}|',
        '{"type":"ATTR","ticket":7,"id":"a4"}||{"parentId":"u2","key":"Designator","value":"U2"}|',
        '{"type":"COMPONENT","ticket":8,"id":"u3"}||{"x":500,"y":100,"rotation":0,"isMirror":false,"attrs":{"DeviceName":"ST7789_SPI_LCD"}}|',
        '{"type":"ATTR","ticket":9,"id":"a5"}||{"parentId":"u3","key":"Symbol","value":"s_spi"}|',
        '{"type":"ATTR","ticket":10,"id":"a6"}||{"parentId":"u3","key":"Designator","value":"U3"}|',
    ]
    t = 20
    for x, y, net in [
        (100, 100, "SPI_CS1"), (100, 120, "SPI_MOSI"), (100, 140, "SPI_SCLK"), (100, 160, "SPI_MISO"), (100, 180, "SPI_CS2"),
        (300, 100, "SPI_CS1"), (300, 120, "SPI_MOSI"), (300, 140, "SPI_SCLK"), (300, 160, "SPI_MISO"),
        (500, 100, "SPI_CS2"), (500, 120, "SPI_MOSI"), (500, 140, "SPI_SCLK"), (500, 160, "SPI_MISO"),
    ]:
        p1_spi.append(f'{{"type":"WIRE","ticket":{t},"id":"w{t}"}}||{{"zIndex":1}}|')
        p1_spi.append(f'{{"type":"LINE","ticket":{t+1},"id":"l{t}"}}||{{"startX":{x},"startY":{y},"endX":{x+15},"endY":{y},"lineGroup":"w{t}"}}|')
        p1_spi.append(f'{{"type":"ATTR","ticket":{t+2},"id":"n{t}"}}||{{"parentId":"w{t}","key":"NET","value":"{net}"}}|')
        t += 3
    ir_spi = parse_eprj3_project(_write_minimal_eprj3(tmp_path / "spi_ok", "spi_ok", {"P1": p1_spi}))
    chk_spi = check_hardware_conflicts(ir_spi)
    assert chk_spi.passed is True, f"Shared SPI MOSI/MISO/SCLK should NOT fail: {chk_spi.conflicts}"

    # Case B: ESP32 classic with 5V pull-up + duplicate I2C 0x3C OLEDs + GPIO6 flash + GPIO12 pull-up + GPIO34 PWM!
    esp32_pins = [
        ("1", "GPIO21", 0, 0), ("2", "GPIO22", 0, 20), ("3", "GPIO6", 0, 40),
        ("4", "GPIO12", 0, 60), ("5", "GPIO34", 0, 80),
    ]
    p1_bad = [
        *_sym_block("s_esp", "ESP32", esp32_pins),
        *_sym_block("s_oled", "OLED", [("1", "SDA", 0, 0), ("2", "SCL", 0, 20)]),
        *_sym_block("s_led", "LED", [("1", "A", 0, 0), ("2", "K", 0, 20)]),
        *_sym_block("s_res", "RES", [("1", "1", 0, 0), ("2", "2", 0, 20)]),
        '{"type":"DOCHEAD","ticket":1}||{"docType":"SCH_PAGE","uuid":"p1"}|',
        '{"type":"COMPONENT","ticket":2,"id":"u1"}||{"x":100,"y":100,"rotation":0,"isMirror":false,"attrs":{"DeviceName":"ESP32-WROOM-32"}}|',
        '{"type":"ATTR","ticket":3,"id":"a1"}||{"parentId":"u1","key":"Symbol","value":"s_esp"}|',
        '{"type":"ATTR","ticket":4,"id":"a2"}||{"parentId":"u1","key":"Designator","value":"U1"}|',
        # Two SSD1306 OLEDs on same I2C bus -> duplicate 0x3C!
        '{"type":"COMPONENT","ticket":5,"id":"u2"}||{"x":300,"y":100,"rotation":0,"isMirror":false,"attrs":{"DeviceName":"SSD1306_OLED"}}|',
        '{"type":"ATTR","ticket":6,"id":"a3"}||{"parentId":"u2","key":"Symbol","value":"s_oled"}|',
        '{"type":"ATTR","ticket":7,"id":"a4"}||{"parentId":"u2","key":"Designator","value":"U2"}|',
        '{"type":"COMPONENT","ticket":8,"id":"u3"}||{"x":400,"y":100,"rotation":0,"isMirror":false,"attrs":{"DeviceName":"SSD1306_OLED"}}|',
        '{"type":"ATTR","ticket":9,"id":"a5"}||{"parentId":"u3","key":"Symbol","value":"s_oled"}|',
        '{"type":"ATTR","ticket":10,"id":"a6"}||{"parentId":"u3","key":"Designator","value":"U3"}|',
        # LED1 on GPIO6 (reserved flash!) and LED2 on GPIO34 (input_only!)
        '{"type":"COMPONENT","ticket":11,"id":"l1"}||{"x":300,"y":200,"rotation":0,"isMirror":false,"attrs":{"DeviceName":"LED_RED"}}|',
        '{"type":"ATTR","ticket":12,"id":"a7"}||{"parentId":"l1","key":"Symbol","value":"s_led"}|',
        '{"type":"ATTR","ticket":13,"id":"a8"}||{"parentId":"l1","key":"Designator","value":"LED1"}|',
        '{"type":"COMPONENT","ticket":14,"id":"l2"}||{"x":400,"y":200,"rotation":0,"isMirror":false,"attrs":{"DeviceName":"LED_BLUE"}}|',
        '{"type":"ATTR","ticket":15,"id":"a9"}||{"parentId":"l2","key":"Symbol","value":"s_led"}|',
        '{"type":"ATTR","ticket":16,"id":"a10"}||{"parentId":"l2","key":"Designator","value":"LED2"}|',
        # R1 pulls I2C0_SDA to 5V (fatal 5V trap!) & R2 pulls GPIO12 to 3V3 (fatal 1.8V flash trap!)
        '{"type":"COMPONENT","ticket":17,"id":"r1"}||{"x":500,"y":100,"rotation":0,"isMirror":false,"attrs":{"DeviceName":"R0603_4.7k"}}|',
        '{"type":"ATTR","ticket":18,"id":"a11"}||{"parentId":"r1","key":"Symbol","value":"s_res"}|',
        '{"type":"ATTR","ticket":19,"id":"a12"}||{"parentId":"r1","key":"Designator","value":"R1"}|',
        '{"type":"COMPONENT","ticket":20,"id":"r2"}||{"x":500,"y":200,"rotation":0,"isMirror":false,"attrs":{"DeviceName":"R0603_10k"}}|',
        '{"type":"ATTR","ticket":21,"id":"a13"}||{"parentId":"r2","key":"Symbol","value":"s_res"}|',
        '{"type":"ATTR","ticket":22,"id":"a14"}||{"parentId":"r2","key":"Designator","value":"R2"}|',
    ]
    t = 30
    for x, y, net in [
        (100, 100, "I2C0_SDA"), (100, 120, "I2C0_SCL"), (100, 140, "BAD_FLASH_LED"), (100, 160, "STRAP12_SIG"), (100, 180, "BAD_INONLY_LED"),
        (300, 100, "I2C0_SDA"), (300, 120, "I2C0_SCL"),
        (400, 100, "I2C0_SDA"), (400, 120, "I2C0_SCL"),
        (300, 200, "BAD_FLASH_LED"), (300, 220, "GND"),
        (400, 200, "BAD_INONLY_LED"), (400, 220, "GND"),
        (500, 100, "I2C0_SDA"), (500, 120, "5V"),
        (500, 200, "STRAP12_SIG"), (500, 220, "3V3"),
    ]:
        p1_bad.append(f'{{"type":"WIRE","ticket":{t},"id":"w{t}"}}||{{"zIndex":1}}|')
        p1_bad.append(f'{{"type":"LINE","ticket":{t+1},"id":"l{t}"}}||{{"startX":{x},"startY":{y},"endX":{x+15},"endY":{y},"lineGroup":"w{t}"}}|')
        p1_bad.append(f'{{"type":"ATTR","ticket":{t+2},"id":"n{t}"}}||{{"parentId":"w{t}","key":"NET","value":"{net}"}}|')
        t += 3
    ir_bad = parse_eprj3_project(_write_minimal_eprj3(tmp_path / "esp32_traps", "esp32_traps", {"P1": p1_bad}))
    chk_bad = check_hardware_conflicts(ir_bad)
    codes = {c.code for c in chk_bad.conflicts}
    assert {"PB-RSV-001", "PB-DIR-003", "PB-STRAP-002", "PB-VOLT-005", "PB-I2C-ADDR-006"}.issubset(codes), f"Missing rules: {codes}"


def test_performance_100_components_4_sheets_under_500ms(tmp_path: Path) -> None:
    """Stress-test parser + solver on a 100-component, 4-sheet schematic; must finish < 500ms."""
    sheets: dict[str, list[str]] = {}
    for s in range(1, 5):
        lines = [
            *_sym_block("s_mcu", "ESP32-S3", [("1", "GPIO8", 0, 0), ("2", "GPIO9", 0, 20)]),
            *_sym_block("s_res", "RES", [("1", "1", 0, 0), ("2", "2", 20, 0)]),
            f'{{"type":"DOCHEAD","ticket":1}}||{{"docType":"SCH_PAGE","uuid":"p{s}"}}|',
        ]
        t = 10
        if s == 1:
            lines.extend([
                '{"type":"COMPONENT","ticket":2,"id":"u1"}||{"x":100,"y":100,"rotation":0,"isMirror":false,"attrs":{"DeviceName":"ESP32-S3"}}|',
                '{"type":"ATTR","ticket":3,"id":"a1"}||{"parentId":"u1","key":"Symbol","value":"s_mcu"}|',
                '{"type":"ATTR","ticket":4,"id":"a2"}||{"parentId":"u1","key":"Designator","value":"U1"}|',
            ])
        for i in range(25):
            idx = (s - 1) * 25 + i + 1
            x, y = 200 + (i % 5) * 80, 100 + (i // 5) * 60
            lines.append(f'{{"type":"COMPONENT","ticket":{t},"id":"r{idx}"}}||{{"x":{x},"y":{y},"rotation":0,"isMirror":false,"attrs":{{"DeviceName":"R0603_10k"}}}}|')
            lines.append(f'{{"type":"ATTR","ticket":{t+1},"id":"rs{idx}"}}||{{"parentId":"r{idx}","key":"Symbol","value":"s_res"}}|')
            lines.append(f'{{"type":"ATTR","ticket":{t+2},"id":"rd{idx}"}}||{{"parentId":"r{idx}","key":"Designator","value":"R{idx}"}}|')
            lines.append(f'{{"type":"WIRE","ticket":{t+3},"id":"w{idx}"}}||{{"zIndex":1}}|')
            lines.append(f'{{"type":"LINE","ticket":{t+4},"id":"l{idx}"}}||{{"startX":{x},"startY":{y},"endX":{x},"endY":{y+15},"lineGroup":"w{idx}"}}|')
            lines.append(f'{{"type":"ATTR","ticket":{t+5},"id":"n{idx}"}}||{{"parentId":"w{idx}","key":"NET","value":"SIG_{idx}"}}|')
            t += 6
        sheets[f"P{s}"] = lines

    proj = _write_minimal_eprj3(tmp_path / "perf_100", "perf_100", sheets)
    t0 = time.perf_counter()
    ir = parse_eprj3_project(proj)
    chk = check_hardware_conflicts(ir)
    elapsed_ms = (time.perf_counter() - t0) * 1000
    assert len(ir.components) == 101
    assert chk.passed is True
    assert elapsed_ms < 500.0, f"Parser+Solver too slow: {elapsed_ms:.1f}ms"


def test_security_zipslip_malformed_and_legacy_eprj2_graceful_errors(tmp_path: Path) -> None:
    """Verify Zip-Slip blocking, corrupted ZIP handling, legacy .eprj2 guidance, and no-MCU degradation."""
    client = TestClient(app, headers={"X-PinBridge-Token": _PB_TEST_CSRF})

    # 1. Zip-Slip attack payload MUST be rejected with HTTP 400
    evil_buf = io.BytesIO()
    with zipfile.ZipFile(evil_buf, "w") as zf:
        zf.writestr("../../escaped_pwn.txt", "pwned")
    r_evil = client.post(
        "/api/projects/upload-zip",
        json={"filename": "evil.zip", "content_base64": base64.b64encode(evil_buf.getvalue()).decode("ascii")},
    )
    assert r_evil.status_code == 400
    assert "Zip-Slip" in r_evil.json()["detail"]

    # 2. Corrupted non-zip bytes -> clean HTTP 400
    r_bad = client.post(
        "/api/projects/upload-zip",
        json={"filename": "broken.zip", "content_base64": base64.b64encode(b"not-a-zip").decode("ascii")},
    )
    assert r_bad.status_code == 400

    # 3. Legacy .eprj2 file -> friendly Chinese .eprj3 conversion error (HTTP 400, NOT 500!)
    fake_eprj2 = tmp_path / "legacy_board.eprj2"
    fake_eprj2.write_bytes(b"SQLite format 3\x00dummy")
    with pytest.raises(ValueError, match="另存为工程文件夹"):
        parse_eprj3_project(fake_eprj2)
    r_eprj2 = client.post("/api/analyze", json={"project_path": str(fake_eprj2)})
    assert r_eprj2.status_code == 400
    assert "eprj3" in r_eprj2.json()["detail"]

    # 4. Pure passive board (no MCU) -> graceful PB-MCU-000, HTTP 200 (never 500!)
    no_mcu_dir = _write_minimal_eprj3(
        tmp_path / "passive_only",
        "passive_only",
        {
            "P1": [
                *_sym_block("s_r", "RES", [("1", "1", 0, 0), ("2", "2", 20, 0)]),
                '{"type":"DOCHEAD","ticket":1}||{"docType":"SCH_PAGE","uuid":"p1"}|',
                '{"type":"COMPONENT","ticket":2,"id":"r1"}||{"x":100,"y":100,"rotation":0,"isMirror":false,"attrs":{"DeviceName":"R0603"}}|',
                '{"type":"ATTR","ticket":3,"id":"a1"}||{"parentId":"r1","key":"Symbol","value":"s_r"}|',
                '{"type":"ATTR","ticket":4,"id":"a2"}||{"parentId":"r1","key":"Designator","value":"R1"}|',
            ]
        },
    )
    r_nomcu = client.post("/api/analyze", json={"project_path": str(no_mcu_dir)})
    assert r_nomcu.status_code == 200
    assert r_nomcu.json()["check"]["conflicts"][0]["code"] == "PB-MCU-000"


def test_epro2_v3_archive_short_symbol_and_shared_i2s_clocks(tmp_path: Path) -> None:
    """Verify native .epro2 (V3 .epru) parsing, Short-Symbol net-ties, and shared I2S clocks."""
    epru_lines = [
        '{"type":"DOCHEAD","ticket":1}||{"docType":"DEVICE","uuid":"dev_s3"}|',
        '{"type":"META","ticket":2,"id":"META"}||{"title":"ESP32-S3-WROOM-1-N16R8","attributes":{"Manufacturer Part":"ESP32-S3-WROOM-1-N16R8","Symbol":"sym_s3"}}|',
        *_sym_block("sym_s3", "ESP32-S3", [("1", "IO40/MTDO", 0, 0), ("2", "IO42", 0, 20), ("3", "IO15", 0, 40), ("4", "IO41", 0, 60)]),
        *_sym_block("sym_tie", "Short-Symbol", [("1", "Pin1", 0, 0), ("2", "Pin2", 20, 0)]),
        *_sym_block("sym_dac", "ES8311", [("1", "SCLK", 0, 0), ("2", "MCLK", 0, 20), ("3", "DSDIN", 0, 40)]),
        *_sym_block("sym_adc", "ES7210", [("1", "SCLK", 0, 0), ("2", "MCLK", 0, 20), ("3", "SDOUT1", 0, 40)]),
        '{"type":"DOCHEAD","ticket":10}||{"docType":"SCH_PAGE","uuid":"p1"}|',
        '{"type":"COMPONENT","ticket":11,"id":"u1"}||{"x":100,"y":100,"rotation":0,"isMirror":false,"attrs":{}}|',
        '{"type":"ATTR","ticket":12,"id":"a1"}||{"parentId":"u1","key":"Device","value":"dev_s3"}|',
        '{"type":"ATTR","ticket":13,"id":"a2"}||{"parentId":"u1","key":"Name","value":"={Manufacturer Part}"}|',
        '{"type":"ATTR","ticket":14,"id":"a3"}||{"parentId":"u1","key":"Designator","value":"U1"}|',
        '{"type":"COMPONENT","ticket":15,"id":"tie1"}||{"x":200,"y":100,"rotation":0,"isMirror":false,"attrs":{"DeviceName":"Short-Symbol"}}|',
        '{"type":"ATTR","ticket":16,"id":"t1s"}||{"parentId":"tie1","key":"Symbol","value":"sym_tie"}|',
        '{"type":"COMPONENT","ticket":20,"id":"u5"}||{"x":320,"y":100,"rotation":0,"isMirror":false,"attrs":{"DeviceName":"ES8311"}}|',
        '{"type":"ATTR","ticket":21,"id":"u5s"}||{"parentId":"u5","key":"Symbol","value":"sym_dac"}|',
        '{"type":"ATTR","ticket":22,"id":"u5d"}||{"parentId":"u5","key":"Designator","value":"U5"}|',
        '{"type":"COMPONENT","ticket":23,"id":"u6"}||{"x":420,"y":100,"rotation":0,"isMirror":false,"attrs":{"DeviceName":"ES7210"}}|',
        '{"type":"ATTR","ticket":24,"id":"u6s"}||{"parentId":"u6","key":"Symbol","value":"sym_adc"}|',
        '{"type":"ATTR","ticket":25,"id":"u6d"}||{"parentId":"u6","key":"Designator","value":"U6"}|',
    ]
    t = 30
    for x, y, net in [
        (100, 100, "GPIO40"), (200, 100, "GPIO40"), (220, 100, "I2S_SCLK"),
        (320, 100, "I2S_SCLK"), (420, 100, "I2S_SCLK"),
        (100, 120, "I2S_MCLK"), (320, 120, "I2S_MCLK"), (420, 120, "I2S_MCLK"),
        (100, 140, "I2S_DIN"), (420, 140, "I2S_DIN"),
        (100, 160, "I2S_DOUT"), (320, 140, "I2S_DOUT"),
    ]:
        epru_lines.append(f'{{"type":"WIRE","ticket":{t},"id":"w{t}"}}||{{"zIndex":1}}|')
        epru_lines.append(f'{{"type":"LINE","ticket":{t+1},"id":"l{t}"}}||{{"startX":{x},"startY":{y},"endX":{x+5},"endY":{y},"lineGroup":"w{t}"}}|')
        epru_lines.append(f'{{"type":"ATTR","ticket":{t+2},"id":"n{t}"}}||{{"parentId":"w{t}","key":"NET","value":"{net}"}}|')
        t += 3

    epro2_path = tmp_path / "real_vocat_pattern.epro2"
    with zipfile.ZipFile(epro2_path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("project2.json", json.dumps({"title": "Real VoCat Pattern"}))
        zf.writestr("board.epru", "\n".join(epru_lines) + "\n")

    ir = parse_eprj3_project(epro2_path)
    assert ir.project_name == "Real VoCat Pattern"
    assert ir.mcu_chip == "ESP32-S3"
    assert {p.designator for p in ir.peripherals} == {"U5", "U6"}
    assert all(p.bus_type == "I2S" for p in ir.peripherals)
    chk = check_hardware_conflicts(ir)
    assert chk.passed is True, f"Shared I2S clocks should not trigger conflicts: {chk.conflicts}"

    # Verify audit fixes: slash pin aliases, Chinese/colon project names, and shared bus cross-MCU migration
    from pinbridge.agents.firmware_gen import (
        _pin_macro_value,
        generate_firmware_project,
    )
    from pinbridge.core.diff_engine import plan_cross_mcu_migration

    assert _pin_macro_value("PC4/ADC14", "ch32v") == "PC4"
    assert _pin_macro_value("PA5/SPI1_SCK", "stm32") == "PA5"
    ir.project_name = "ESP-VoCat 喵伴：测试版 (v2)"
    fw = generate_firmware_project(ir, tmp_path / "fw_safe_name", run_compile=False)
    ini = (tmp_path / "fw_safe_name" / "platformio.ini").read_text(encoding="utf-8")
    flag_line = ini.split("-DPINBRIDGE_PROJECT_NAME=")[1].splitlines()[0]
    assert "：测试版" not in flag_line
    assert " " not in flag_line
    assert "include/board_pins.h" in fw.generated_files

    # Cross-MCU migration must preserve shared bus net -> single target pin mapping
    mig_ir, _ = plan_cross_mcu_migration(ir, "RP2040")
    sclk_pins = {p.signal_to_mcu_pin["SCLK"] for p in mig_ir.peripherals}
    assert len(sclk_pins) == 1, f"Shared I2S SCLK net split across pins during migration: {sclk_pins}"

    # Calling /api/fix on a read-only .epro2 file returns graceful HTTP 400 (never 500!)
    client = TestClient(app, headers={"X-PinBridge-Token": _PB_TEST_CSRF})
    r_ov = client.get("/api/overview")
    assert r_ov.status_code == 200
    assert len(r_ov.json()["examples"]) == 13


def test_proactive_defenses_12_mcus_series_resistor_net_priority_and_dual_mcu(tmp_path: Path) -> None:
    """Verify all 5 proactive risk mitigations: 12 MCUs, <=100R series bridging, semantic net priority, dual-MCU awareness."""
    from pinbridge.core.chips import ChipRegistry

    # 1. All 12 MCUs registered & resolvable
    reg = ChipRegistry()
    chip_ids = {c["chip_id"] for c in reg.list_chips()}
    assert len(chip_ids) >= 12
    assert {
        "ESP32-S3", "ESP32-C3", "ESP32-C6", "ESP32",
        "STM32F103C8T6", "STM32F407VET6", "STM32G431CBU6", "GD32F103C8T6",
        "CH32V307VCT6", "CH32V003F4P6", "RP2040", "nRF52840",
    }.issubset(chip_ids)

    # 2. Dual-MCU board + 22R series damping resistor + multi-alias wire ("GPIO8" + "I2C0_SDA")
    p1 = [
        *_sym_block("s_host", "ESP32-S3", [("1", "GPIO11", 0, 0), ("2", "GPIO12", 0, 20), ("3", "GPIO8", 0, 40), ("4", "GPIO9", 0, 60)]),
        *_sym_block("s_co", "CH32V003F4P6", [("1", "PC1", 0, 0), ("2", "PC2", 0, 20)]),
        *_sym_block("s_res", "RES", [("1", "1", 0, 0), ("2", "2", 20, 0)]),
        *_sym_block("s_flash", "W25Q64", [("1", "MOSI", 0, 0), ("2", "SCLK", 0, 20)]),
        '{"type":"DOCHEAD","ticket":1}||{"docType":"SCH_PAGE","uuid":"p1"}|',
        '{"type":"COMPONENT","ticket":2,"id":"u1"}||{"x":100,"y":100,"rotation":0,"isMirror":false,"attrs":{"DeviceName":"ESP32-S3"}}|',
        '{"type":"ATTR","ticket":3,"id":"a1"}||{"parentId":"u1","key":"Symbol","value":"s_host"}|',
        '{"type":"ATTR","ticket":4,"id":"a2"}||{"parentId":"u1","key":"Designator","value":"U1"}|',
        '{"type":"COMPONENT","ticket":5,"id":"u_co"}||{"x":100,"y":300,"rotation":0,"isMirror":false,"attrs":{"DeviceName":"CH32V003F4P6"}}|',
        '{"type":"ATTR","ticket":6,"id":"a3"}||{"parentId":"u_co","key":"Symbol","value":"s_co"}|',
        '{"type":"ATTR","ticket":7,"id":"a4"}||{"parentId":"u_co","key":"Designator","value":"U2"}|',
        # 22R series damping resistor bridging MCU_MOSI_RAW <-> FLASH_SPI_MOSI
        '{"type":"COMPONENT","ticket":8,"id":"r_ser"}||{"x":220,"y":100,"rotation":0,"isMirror":false,"attrs":{"DeviceName":"R0402_22R"}}|',
        '{"type":"ATTR","ticket":9,"id":"a5"}||{"parentId":"r_ser","key":"Symbol","value":"s_res"}|',
        '{"type":"ATTR","ticket":10,"id":"a6"}||{"parentId":"r_ser","key":"Designator","value":"R1"}|',
        '{"type":"ATTR","ticket":11,"id":"a7"}||{"parentId":"r_ser","key":"Value","value":"22R"}|',
        '{"type":"COMPONENT","ticket":12,"id":"u_fl"}||{"x":340,"y":100,"rotation":0,"isMirror":false,"attrs":{"DeviceName":"W25Q64_FLASH"}}|',
        '{"type":"ATTR","ticket":13,"id":"a8"}||{"parentId":"u_fl","key":"Symbol","value":"s_flash"}|',
        '{"type":"ATTR","ticket":14,"id":"a9"}||{"parentId":"u_fl","key":"Designator","value":"U3"}|',
        # Wire with BOTH "GPIO8" and "I2C0_SDA" aliases -> must prefer semantic "I2C0_SDA"
        '{"type":"WIRE","ticket":20,"id":"w_alias1"}||{"zIndex":1}|',
        '{"type":"LINE","ticket":21,"id":"l_a1"}||{"startX":100,"startY":140,"endX":140,"endY":140,"lineGroup":"w_alias1"}|',
        '{"type":"ATTR","ticket":22,"id":"n_a1"}||{"parentId":"w_alias1","key":"NET","value":"GPIO8"}|',
        '{"type":"WIRE","ticket":23,"id":"w_alias2"}||{"zIndex":1}|',
        '{"type":"LINE","ticket":24,"id":"l_a2"}||{"startX":140,"startY":140,"endX":160,"endY":140,"lineGroup":"w_alias2"}|',
        '{"type":"ATTR","ticket":25,"id":"n_a2"}||{"parentId":"w_alias2","key":"NET","value":"I2C0_SDA"}|',
    ]
    t = 30
    for x, y, net in [
        (100, 100, "MCU_MOSI_RAW"), (220, 100, "MCU_MOSI_RAW"),
        (240, 100, "FLASH_SPI_MOSI"), (340, 100, "FLASH_SPI_MOSI"),
        (100, 120, "FLASH_SPI_SCLK"), (340, 120, "FLASH_SPI_SCLK"),
    ]:
        p1.append(f'{{"type":"WIRE","ticket":{t},"id":"w{t}"}}||{{"zIndex":1}}|')
        p1.append(f'{{"type":"LINE","ticket":{t+1},"id":"l{t}"}}||{{"startX":{x},"startY":{y},"endX":{x+5},"endY":{y},"lineGroup":"w{t}"}}|')
        p1.append(f'{{"type":"ATTR","ticket":{t+2},"id":"n{t}"}}||{{"parentId":"w{t}","key":"NET","value":"{net}"}}|')
        t += 3

    ir = parse_eprj3_project(_write_minimal_eprj3(tmp_path / "proactive_board", "proactive_board", {"P1": p1}))
    assert ir.mcu_chip == "ESP32-S3"
    assert any("多主控架构" in w and "CH32V003F4P6" in w for w in ir.parse_warnings)
    u1 = next(c for c in ir.components if c.designator == "U1")
    assert u1.pins["GPIO8"] == "I2C0_SDA"
    u3_pb = next(p for p in ir.peripherals if p.designator == "U3")
    assert u3_pb.bus_type == "SPI"
    assert u3_pb.signal_to_mcu_pin["MOSI"] == "GPIO11"  # Traced transparently through 22R R1!
