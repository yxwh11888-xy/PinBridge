"""Regression tests for `verify-log` bus-index-0 ACK false negative (real `smoke_test.cpp` output)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from pinbridge.agents.firmware_gen import generate_firmware_project
from pinbridge.cli import app as cli_app
from pinbridge.core.flash_bringup import parse_bringup_serial_log
from pinbridge.eda.eprj3_parser import parse_eprj3_project

ROOT = Path(__file__).resolve().parents[1]
BADGE = ROOT / "examples" / "esp32s3_ai_badge"
runner = CliRunner()


def _u2_check(rep: dict) -> dict:
    return next(p for p in rep["peripheral_checks"] if p["designator"] == "U2")


def test_generated_smoke_cpp_bus0_device_ack_line_passes_verify_log(tmp_path: Path) -> None:
    ir = parse_eprj3_project(BADGE)
    fw = generate_firmware_project(ir, tmp_path / "fw", run_compile=False)
    smoke_cpp = (Path(fw.output_dir) / "src" / "smoke_test.cpp").read_text(encoding="utf-8")
    assert 'Serial.print("  [PASS] I2C bus 0 device ACK at 0x");' in smoke_cpp

    ack_line = "  [PASS] I2C bus 0 device ACK at 0x3C"
    serial_log = (
        "rst:0x1 (POWERON_RESET),boot:0x8 (SPI_FAST_FLASH_BOOT)\n"
        "=== PinBridge BSP Init: esp32s3_ai_badge (ESP32-S3) ===\n"
        "[BSP] I2C initialized (ESP32/ESP8266 explicit SDA/SCL)\n"
        "[BSP] All safe GPIO outputs initialized LOW and inputs INPUT_PULLUP\n"
        "=== PinBridge Power-On Smoke Self-Test ===\n"
        "[SMOKE] Scanning I2C bus 0 (expected: U2@0x3C)...\n"
        f"{ack_line}\n"
        "[SMOKE] Safe output pulse check -> LED1.DIN (GPIO48)\n"
        "=== Smoke Self-Test Finished ==="
    )

    rep = parse_bringup_serial_log(ir, serial_log)
    assert rep["passed"] is True
    assert _u2_check(rep)["status"] == "PASS"
    assert _u2_check(rep)["expected"] == "0X3C"

    log_path = tmp_path / "bringup_serial.log"
    log_path.write_text(serial_log + "\n", encoding="utf-8")
    cli_res = runner.invoke(cli_app, ["verify-log", str(BADGE), "--log", str(log_path)])
    assert cli_res.exit_code == 0, cli_res.output
    assert json.loads(cli_res.output)["passed"] is True


@pytest.mark.parametrize(
    "neg_line",
    [
        "Found 0 device",
        "0 devices found",
        "No device ACK",
        "0 device found",
        "found 0 devices",
        "0 device(s) found",
        "  [WARN] No I2C device responded on bus 0. Check 3V3 rail & pull-ups!",
    ],
)
def test_true_negative_device_lines_still_fail_verify_log(tmp_path: Path, neg_line: str) -> None:
    ir = parse_eprj3_project(BADGE)
    serial_log = (
        "=== PinBridge Power-On Smoke Self-Test ===\n"
        "[SMOKE] Scanning I2C bus 0 (expected: U2@0x3C)...\n"
        f"{neg_line}\n"
        "[PASS] GPIO safe output pulse check ok\n"
        "=== Smoke Self-Test Finished ==="
    )

    rep = parse_bringup_serial_log(ir, serial_log)
    assert rep["passed"] is False
    assert _u2_check(rep)["status"] != "PASS"

    log_path = tmp_path / "negative_serial.log"
    log_path.write_text(serial_log + "\n", encoding="utf-8")
    cli_res = runner.invoke(cli_app, ["verify-log", str(BADGE), "--log", str(log_path)])
    assert cli_res.exit_code != 0
    assert cli_res.exit_code == 1


@pytest.mark.parametrize(
    "neg_line",
    [
        "I2C scan summary: 0 device found, last ACK probe 0x3C",
        "I2C scan summary: 0 devices found, last ACK probe 0x3C",
    ],
)
def test_zero_device_line_cannot_smuggle_ack_address(tmp_path: Path, neg_line: str) -> None:
    ir = parse_eprj3_project(BADGE)
    serial_log = f"{neg_line}\n[PASS] GPIO safe output pulse check ok\n"

    rep = parse_bringup_serial_log(ir, serial_log)
    assert rep["passed"] is False
    assert _u2_check(rep)["status"] != "PASS"

    log_path = tmp_path / "smuggle_serial.log"
    log_path.write_text(serial_log, encoding="utf-8")
    cli_res = runner.invoke(cli_app, ["verify-log", str(BADGE), str(log_path)])
    assert cli_res.exit_code != 0
