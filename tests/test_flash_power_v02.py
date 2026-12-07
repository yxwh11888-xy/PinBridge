"""Unit & end-to-end tests for PinBridge v0.2.0 Power-On & Flashing Bring-Up Loop."""
from __future__ import annotations

from pathlib import Path

from pinbridge.agents.firmware_gen import generate_firmware_project
from pinbridge.agents.review_report import generate_pre_tapeout_html_report
from pinbridge.core.flash_bringup import (
    build_flash_plan,
    make_demo_bringup_log,
    parse_bringup_serial_log,
)
from pinbridge.core.models import ComponentInfo, SemanticNetlistIR
from pinbridge.core.solver import check_hardware_conflicts
from pinbridge.eda.eprj3_parser import parse_eprj3_project
from pinbridge.mcp_server import TOOLS, call_tool

ROOT = Path(__file__).resolve().parents[1]


def test_flash_power_fault_board_intercepts_all_three_disasters():
    ir = parse_eprj3_project(ROOT / "examples" / "esp32s3_flash_power_fault")
    rep = check_hardware_conflicts(ir)
    assert rep.passed is False
    codes = {c.code for c in rep.conflicts}
    assert "PB-USBC-CC-009" in codes
    assert "PB-RST-010" in codes
    assert "PB-UART-SWAP-011" in codes
    assert rep.flash_health["status"] == "blocked"
    assert rep.flash_health["usbc_cc_status"] == "missing_5k1"
    assert rep.flash_health["reset_circuit_status"] == "shorted_gnd"
    assert "CH340C" in (rep.flash_health.get("uart_bridge") or "")


def test_usbc_proper_independent_5k1_passes_cleanly():
    ir = SemanticNetlistIR(
        project_name="usbc_clean_board",
        project_path="mem",
        mcu_designator="U1",
        mcu_chip="ESP32-S3",
        power_rails=["3V3", "5V_VBUS", "GND"],
        components=[
            ComponentInfo(
                id="1", designator="U1", device_name="ESP32-S3-WROOM-1", role="mcu",
                pins={"3V3": "3V3", "GND": "GND", "EN": "MCU_EN", "GPIO43": "MCU_TX", "GPIO44": "MCU_RX"},
            ),
            ComponentInfo(
                id="2", designator="J1", device_name="USB_TYPE_C_16P", role="connector",
                pins={"VBUS": "5V_VBUS", "GND": "GND", "CC1": "CC1_NET", "CC2": "CC2_NET"},
            ),
            ComponentInfo(id="3", designator="R_CC1", device_name="R0603_5.1k", value="5.1k", role="resistor", pins={"1": "CC1_NET", "2": "GND"}),
            ComponentInfo(id="4", designator="R_CC2", device_name="R0603_5.1k", value="5.1k", role="resistor", pins={"1": "CC2_NET", "2": "GND"}),
            ComponentInfo(id="5", designator="R_EN", device_name="R0603_10k", value="10k", role="resistor", pins={"1": "MCU_EN", "2": "3V3"}),
            ComponentInfo(id="6", designator="C_EN", device_name="C0603_1uF", value="1uF", role="capacitor", pins={"1": "MCU_EN", "2": "GND"}),
            ComponentInfo(
                id="7", designator="U2", device_name="CH340C", role="other",
                pins={"VCC": "3V3", "GND": "GND", "TXD": "MCU_RX", "RXD": "MCU_TX"},
            ),
        ],
    )
    rep = check_hardware_conflicts(ir)
    assert rep.passed is True
    assert rep.critical_count == 0
    assert rep.flash_health["usbc_cc_status"] == "ok"
    assert rep.flash_health["reset_circuit_status"] == "ok"
    assert rep.flash_health["status"] == "ready"


def test_usbc_shared_cc_emits_warning():
    ir = SemanticNetlistIR(
        project_name="usbc_shared_cc",
        project_path="mem",
        mcu_designator="U1",
        mcu_chip="ESP32-S3",
        components=[
            ComponentInfo(id="1", designator="U1", device_name="ESP32-S3", role="mcu", pins={"3V3": "3V3", "GND": "GND"}),
            ComponentInfo(id="2", designator="J1", device_name="TYPE-C", role="connector", pins={"CC1": "CC_SHARED", "CC2": "CC_SHARED"}),
            ComponentInfo(id="3", designator="R1", device_name="R0603_5.1k", value="5.1k", role="resistor", pins={"1": "CC_SHARED", "2": "GND"}),
        ],
    )
    rep = check_hardware_conflicts(ir)
    assert rep.passed is True
    assert any(c.code == "PB-USBC-CC-SHARED" and c.severity == "WARNING" for c in rep.conflicts)


def test_bringup_serial_log_verifier_pass_and_fault(tmp_path: Path):
    ir = parse_eprj3_project(ROOT / "examples" / "esp32s3_ai_badge")
    ok_log = make_demo_bringup_log(ir, inject_fault=False)
    ok_res = parse_bringup_serial_log(ir, ok_log)
    assert ok_res["passed"] is True
    assert ok_res["critical_count"] == 0
    assert any(p["expected"] == "0X3C" and p["status"] == "PASS" for p in ok_res["peripheral_checks"])

    bad_log = make_demo_bringup_log(ir, inject_fault=True)
    bad_res = parse_bringup_serial_log(ir, bad_log)
    assert bad_res["passed"] is False
    diag_codes = {d["code"] for d in bad_res["diagnostics"]}
    assert "BRINGUP-PWR-001" in diag_codes
    assert "BRINGUP-I2C-NACK" in diag_codes

    # Verify flash_board.bat is bundled into generated firmware
    fw = generate_firmware_project(ir, tmp_path / "fw_badge", run_compile=False)
    assert "flash_board.bat" in fw.generated_files
    assert (tmp_path / "fw_badge" / "flash_board.bat").is_file()

    # Verify A4 HTML review report includes flash_health section
    chk = check_hardware_conflicts(ir)
    html = generate_pre_tapeout_html_report(ir, chk, smoke_checklist=fw.smoke_checklist)
    assert "Type-C CC" in html
    assert "推荐烧录工具与命令" in html


def test_mcp_tenth_tool_flash_bringup():
    assert len(TOOLS) == 10
    assert any(t["name"] == "pinbridge_flash_bringup" for t in TOOLS)
    res = call_tool(
        "pinbridge_flash_bringup",
        {
            "project_path": "esp32s3_ai_badge",
            "serial_log": "[PASS] I2C Scan 0x3C ACK -> U2 Online\n[PASS] Bring-up complete",
        },
    )
    assert res["plan"]["mcu_chip"] == "ESP32-S3"
    assert res["log_verification"]["passed"] is True
    plan = build_flash_plan(parse_eprj3_project(ROOT / "examples" / "ch32v307_industrial_gateway"))
    assert "wchisp" in plan["native_flash_cmd"]
