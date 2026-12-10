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


def test_flash_power_fault_offline_eco_roundtrip_3_to_0(tmp_path: Path):
    """Verify esp32s3_flash_power_fault goes from 3 fatal flashing/power conflicts -> 0 conflicts after ECO."""
    from pinbridge.eda.cli_eco import apply_eco_to_project_copy

    src = ROOT / "examples" / "esp32s3_flash_power_fault"
    ir0 = parse_eprj3_project(src)
    chk0 = check_hardware_conflicts(ir0)
    assert chk0.critical_count == 3
    assert len(chk0.eco_plan) == 4  # CC1 5.1k + CC2 5.1k + EN 10k pullup + CH340C TX/RX swap

    res = apply_eco_to_project_copy(src, chk0.eco_plan, output_dir=tmp_path / "fixed_flash", prefer_live_cli=False)
    ir1 = parse_eprj3_project(res["output_project_dir"])
    chk1 = check_hardware_conflicts(ir1)
    assert chk1.passed is True
    assert chk1.critical_count == 0
    assert chk1.flash_health["status"] == "ready"
    assert chk1.flash_health["usbc_cc_status"] == "ok"
    assert chk1.flash_health["reset_circuit_status"] == "ok"


def test_realworld_pmic_rail_pd_ic_series_damping_and_card_slot_regressions():
    """Regression suite for real-world 292-part JLCEDA Candis-ESP32S31 findings."""
    ir = SemanticNetlistIR(
        project_name="realworld_pmic_pd_pattern",
        project_path="mem",
        mcu_designator="U4",
        mcu_chip="ESP32-S31",
        power_rails=["TG28_DCDC1", "GND"],
        components=[
            ComponentInfo(
                id="1", designator="U4", device_name="ESP32-S31_QFN80", role="mcu",
                pins={"VDDPST_1": "TG28_DCDC1", "GND": "GND", "CHIP_PU": "MCU_EN", "GPIO6": "LP_I2C_SCL", "GPIO7": "LP_I2C_SDA", "GPIO59": "ESP32S31_UART0_RXD"},
            ),
            # USB1: Passive 5.1k CC pull-down on CC1 & CC2 (designator starts with USB!)
            ComponentInfo(id="2", designator="USB1", device_name="TYPE-C 16PIN", role="connector", pins={"CC1": "NET_76", "CC2": "NET_78", "GND": "GND"}),
            ComponentInfo(id="3", designator="R33", device_name="R0201", value="5.1kΩ", role="resistor", pins={"1": "NET_76", "2": "GND"}),
            ComponentInfo(id="4", designator="R34", device_name="R0201", value="5.1kΩ", role="resistor", pins={"1": "NET_78", "2": "GND"}),
            # USB2: Active USB-C PD controller IC (U17 FUSB303BTMX) managing OTG_CC1/OTG_CC2
            ComponentInfo(id="5", designator="USB2", device_name="TYPE-C 16PIN", role="connector", pins={"CC1": "OTG_CC1", "CC2": "OTG_CC2", "GND": "GND"}),
            ComponentInfo(id="6", designator="U17", device_name="FUSB303BTMX", role="peripheral", pins={"CC1": "OTG_CC1", "CC2": "OTG_CC2", "VDD": "TG28_DCDC1", "GND": "GND"}),
            # CARD1 TF slot must NEVER be counted as a decoupling capacitor
            ComponentInfo(id="7", designator="CARD1", device_name="TF PUSH", role="connector", pins={"VDD": "TG28_DCDC1", "VSS": "GND"}),
            ComponentInfo(id="8", designator="C1", device_name="C0402", value="100nF", role="capacitor", pins={"1": "TG28_DCDC1", "2": "GND"}),
            # CH343P UART bridge wired through 499R damping resistors to ESP32S31_UART0_RXD / TXD
            ComponentInfo(id="9", designator="U13", device_name="CH343P", role="peripheral", pins={"TXD": "CH343P_TXD", "RXD": "CH343P_RXD", "GND": "GND"}),
            ComponentInfo(id="10", designator="R36", device_name="R0201", value="499Ω", role="resistor", pins={"1": "ESP32S31_UART0_RXD", "2": "CH343P_TXD"}),
            ComponentInfo(id="11", designator="R37", device_name="R0201", value="499Ω", role="resistor", pins={"1": "ESP32S31_UART0_TXD", "2": "CH343P_RXD"}),
        ],
    )
    rep = check_hardware_conflicts(ir)
    assert rep.passed is True
    assert rep.critical_count == 0
    assert not any(c["designator"] == "CARD1" for c in rep.power_health["decoupling_caps"])
    assert rep.flash_health["usbc_cc_status"] == "ok"

    # Sabotage 1: Remove R33 -> USB1 must NOT self-whitelist; must trigger PB-USBC-CC-009!
    ir_no_cc = ir.model_copy(deep=True)
    ir_no_cc.components = [c for c in ir_no_cc.components if c.designator != "R33"]
    assert any(c.code == "PB-USBC-CC-009" and c.designator == "USB1" for c in check_hardware_conflicts(ir_no_cc).conflicts)

    # Sabotage 2: Swap CH343P TXD/RXD across 499R damping resistors -> must trigger PB-UART-SWAP-011!
    ir_swap = ir.model_copy(deep=True)
    for c in ir_swap.components:
        if c.designator == "U13":
            c.pins["TXD"], c.pins["RXD"] = c.pins["RXD"], c.pins["TXD"]
    assert any(c.code == "PB-UART-SWAP-011" and c.designator == "U13" for c in check_hardware_conflicts(ir_swap).conflicts)


def test_engineering_feasibility_ldo_led_autodl_cap_derating_and_expansion_mode():
    """Verify Rules 13-16 (LDO Vin/Dropout, LED current limit, CH340E DTR feasibility, Cap derating) + non-MCU expansion mode."""
    # 1. Healthy standalone expansion board (like ESP-Ditto expansion board: Type-C 5.1k + LED w/ 2kΩ, no MCU)
    exp_ir = SemanticNetlistIR(
        project_name="esp_ditto_expansion_clean",
        project_path="mem",
        components=[
            ComponentInfo(id="1", designator="USB1", device_name="TYPE-C 16PIN", role="connector", pins={"CC1": "NET_2", "CC2": "NET_4", "VBUS": "VBUS", "GND": "GND"}),
            ComponentInfo(id="2", designator="R1", device_name="R0402", value="5.1kΩ", role="resistor", pins={"1": "NET_2", "2": "GND"}),
            ComponentInfo(id="3", designator="R2", device_name="R0402", value="5.1kΩ", role="resistor", pins={"1": "NET_4", "2": "GND"}),
            ComponentInfo(id="4", designator="LED1", device_name="XL-1608UBC-04", role="led", pins={"A": "VOUT", "K": "NET_5"}),
            ComponentInfo(id="5", designator="R5", device_name="R0402", value="2kΩ", role="resistor", pins={"1": "NET_5", "2": "GND"}),
            ComponentInfo(id="6", designator="U_LDO", device_name="AMS1117-3.3", role="power", pins={"VIN": "VBUS", "VOUT": "3V3", "GND": "GND"}),
            ComponentInfo(id="7", designator="C1", device_name="C0603_10uF_16V", value="10uF 16V", role="capacitor", pins={"1": "VBUS", "2": "GND"}),
        ],
    )
    rep_ok = check_hardware_conflicts(exp_ir)
    assert rep_ok.passed is True
    assert rep_ok.critical_count == 0
    assert rep_ok.flash_health["usbc_cc_status"] == "ok"

    # 2. Faulty board triggering all 4 new Rules 13-16 simultaneously!
    bad_ir = SemanticNetlistIR(
        project_name="feasibility_faults_board",
        project_path="mem",
        mcu_designator="U1",
        mcu_chip="ESP32-S3",
        components=[
            ComponentInfo(id="1", designator="U1", device_name="ESP32-S3", role="mcu", pins={"3V3": "3V3", "GND": "GND"}),
            # Rule 13: 12V into ME6211 (max 6V!) + 3V3 into AMS1117-3.3 (dropout!)
            ComponentInfo(id="2", designator="U2", device_name="ME6211C33M5G", role="power", pins={"VIN": "12V_IN", "VOUT": "3V3", "GND": "GND"}),
            ComponentInfo(id="3", designator="U3", device_name="AMS1117-3.3", role="power", pins={"VIN": "3V3", "VOUT": "3V3_B", "GND": "GND"}),
            # Rule 14: LED direct across VOUT-GND + LED with tiny 10Ω resistor
            ComponentInfo(id="4", designator="LED1", device_name="LED_BLUE", role="led", pins={"A": "VOUT", "K": "GND"}),
            ComponentInfo(id="5", designator="LED2", device_name="LED_RED", role="led", pins={"A": "VOUT", "K": "NET_L2"}),
            ComponentInfo(id="6", designator="R_TINY", device_name="R0402", value="10Ω", role="resistor", pins={"1": "NET_L2", "2": "GND"}),
            # Rule 15: CH340E (no DTR# pin) paired with ESP32-S3
            ComponentInfo(id="7", designator="U4", device_name="CH340E", role="peripheral", pins={"TXD": "N1", "RXD": "N2", "RTS#": "N3", "GND": "GND"}),
            # Rule 16: 10V cap on 12V rail (CRITICAL) + 6.3V cap on 5V rail (WARNING)
            ComponentInfo(id="8", designator="C1", device_name="C0603", value="10uF 10V", role="capacitor", pins={"1": "12V_IN", "2": "GND"}),
            ComponentInfo(id="9", designator="C2", device_name="C0603", value="10uF 6.3V", role="capacitor", pins={"1": "5V", "2": "GND"}),
        ],
    )
    rep_bad = check_hardware_conflicts(bad_ir)
    assert rep_bad.passed is False
    codes = {c.code for c in rep_bad.conflicts}
    assert {"PB-LDO-VIN-013", "PB-LED-CUR-014", "PB-AUTODL-FEAS-015", "PB-CAP-DERATE-016"}.issubset(codes)
    assert sum(1 for c in rep_bad.conflicts if c.code == "PB-LDO-VIN-013") == 2
    assert sum(1 for c in rep_bad.conflicts if c.code == "PB-LED-CUR-014" and c.severity == "CRITICAL") == 2
    assert any(c.code == "PB-CAP-DERATE-016" and c.severity == "CRITICAL" for c in rep_bad.conflicts)
    assert any(c.code == "PB-CAP-DERATE-016" and c.severity == "WARNING" for c in rep_bad.conflicts)


def test_rules_17_to_20_rf_ldo_ch340_v3_usb_dpdm_boot0_and_lfs_guard(tmp_path: Path):
    """Verify Rules 17-20 (ESP32 weak LDO, CH340 V3 trap, USB D+/D- swap across 22R, STM32 BOOT0 floating) + Git LFS error."""
    import pytest

    # 1. Git LFS pointer .epro2 raises friendly ValueError (never raw BadZipFile)
    lfs_file = tmp_path / "fake_lfs.epro2"
    lfs_file.write_text("version https://git-lfs.github.com/spec/v1\noid sha256:0000\nsize 12345\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Git LFS"):
        parse_eprj3_project(lfs_file)

    # 2. ESP32-S3 with XC6206 (200mA) + CH340C V3 shorted to 5V + USB D+/D- swapped across 22Ω resistors
    ir_esp = SemanticNetlistIR(
        project_name="rf_ldo_ch340_dpdm_traps",
        project_path="mem",
        mcu_designator="U1",
        mcu_chip="ESP32-S3",
        components=[
            ComponentInfo(id="1", designator="U1", device_name="ESP32-S3", role="mcu", pins={"3V3": "3V3", "GND": "GND"}),
            ComponentInfo(id="2", designator="U2", device_name="XC6206P332MR", role="power", pins={"VIN": "5V", "VOUT": "3V3", "GND": "GND"}),
            ComponentInfo(id="3", designator="U3", device_name="CH340C", role="peripheral", pins={"VCC": "5V", "V3": "5V", "GND": "GND", "UD+": "USB_D_A", "UD-": "USB_D_B"}),
            ComponentInfo(id="4", designator="USB1", device_name="TYPE-C-16P", role="connector", pins={"VBUS": "5V", "GND": "GND", "D+": "CONN_DP", "D-": "CONN_DM", "CC1": "CC1", "CC2": "CC2"}),
            ComponentInfo(id="5", designator="R1", device_name="R0402", value="5.1kΩ", role="resistor", pins={"1": "CC1", "2": "GND"}),
            ComponentInfo(id="6", designator="R2", device_name="R0402", value="5.1kΩ", role="resistor", pins={"1": "CC2", "2": "GND"}),
            # Swapped across 22Ω damping resistors: CONN_DP -> USB_D_B (UD-) and CONN_DM -> USB_D_A (UD+)!
            ComponentInfo(id="7", designator="R3", device_name="R0402", value="22Ω", role="resistor", pins={"1": "CONN_DP", "2": "USB_D_B"}),
            ComponentInfo(id="8", designator="R4", device_name="R0402", value="22Ω", role="resistor", pins={"1": "CONN_DM", "2": "USB_D_A"}),
        ],
    )
    rep_esp = check_hardware_conflicts(ir_esp)
    codes_esp = {c.code for c in rep_esp.conflicts}
    assert "PB-LDO-CUR-017" in codes_esp
    assert "PB-CH340-V3-018" in codes_esp
    assert "PB-USB-DPDM-019" in codes_esp
    assert rep_esp.passed is False

    # 3. STM32F072 (newly added MCU #16) with floating BOOT0 on a 16-part board -> catches PB-BOOT0-FLOAT-020
    extra_parts = [
        ComponentInfo(id=f"p{i}", designator=f"R{i+10}", device_name="R0402", value="10k", role="resistor", pins={"1": f"N{i}", "2": "GND"})
        for i in range(15)
    ]
    ir_stm = SemanticNetlistIR(
        project_name="stm32f072_boot0_float",
        project_path="mem",
        mcu_designator="U1",
        mcu_chip="STM32F072C8T6",
        components=[
            ComponentInfo(id="1", designator="U1", device_name="STM32F072C8T6", role="mcu", pins={"VDD": "3V3", "VSS": "GND", "BOOT0": "NET_FLOAT_BOOT0"}),
            ComponentInfo(id="2", designator="C1", device_name="C0402", value="100nF", role="capacitor", pins={"1": "3V3", "2": "GND"}),
            *extra_parts,
        ],
    )
    rep_stm = check_hardware_conflicts(ir_stm)
    assert any(c.code == "PB-BOOT0-FLOAT-020" for c in rep_stm.conflicts)


def test_cross_model_audit_regressions_plus_rails_milliohm_interrail_cap_and_expansion_flash_plan():
    """Regression test for real bugs uncovered by adversarial fuzzing & cross-model audit."""
    from pinbridge.core.solver import (
        _is_5v_net,
        _is_power_net,
        _parse_ohms,
        _parse_rail_voltage,
    )

    # 1. Leading '+' power rails (+5V, +3.3V, +12V_IN) and non-prefix HV nets (IN_5V, PWR_12V)
    assert _parse_rail_voltage("+3.3V") == 3.3
    assert _parse_rail_voltage("+5V") == 5.0
    assert _parse_rail_voltage("+12V_IN") == 12.0
    assert _parse_rail_voltage("V5_USB") == 5.0
    assert _parse_rail_voltage("VBAT") == 3.7
    assert _parse_rail_voltage("GPIO12") is None
    assert _parse_rail_voltage("UART5_TX") is None
    assert _is_5v_net("+5V") is True
    assert _is_5v_net("IN_5V") is True
    assert _is_5v_net("PWR_12V") is True
    assert _is_power_net("+3.3V") is True
    assert _is_power_net("+5V") is False

    # 2. Milliohms (100mR = 0.1Ω, NOT 100MΩ!), tolerance & package suffixes, European 0R0/4R7
    assert _parse_ohms("100mR") == 0.1
    assert _parse_ohms("50mΩ") == 0.05
    assert _parse_ohms("10k±1%") == 10000.0
    assert _parse_ohms("5.1K_0402") == 5100.0
    assert _parse_ohms("R0402_10K") == 10000.0
    assert _parse_ohms("0R0") == 0.0
    assert _parse_ohms("4R7") == 4.7
    assert _parse_ohms("1M") == 1_000_000.0
    assert _parse_ohms("100nF") is None

    # 3. Inter-rail capacitor (10V rated across +12V and +5V -> differential 7V < 10V, NOT CRITICAL!)
    #    vs +12V-to-GND 10V cap (12V >= 10V -> CRITICAL!) + +12V into ME6211 (6V max -> CRITICAL!)
    ir = SemanticNetlistIR(
        project_name="plus_rail_and_interrail_cap",
        project_path="mem",
        components=[
            ComponentInfo(id="1", designator="U_LDO", device_name="ME6211C33", role="power", pins={"VIN": "+12V_IN", "VOUT": "+3.3V", "GND": "GND"}),
            ComponentInfo(id="2", designator="C_INTER", device_name="C0603", value="1uF 10V", role="capacitor", pins={"1": "+12V_IN", "2": "+5V"}),
            ComponentInfo(id="3", designator="C_BLOW", device_name="C0603", value="10uF 10V", role="capacitor", pins={"1": "+12V_IN", "2": "GND"}),
            ComponentInfo(id="4", designator="C_BST", device_name="C0402", value="100nF 10V", role="capacitor", pins={"1": "+12V_IN", "2": "SW_NODE"}),
            ComponentInfo(id="5", designator="LED1", device_name="LED_0603", role="led", pins={"A": "+5V", "K": "NET_L"}),
            ComponentInfo(id="6", designator="R_SENSE", device_name="R0603", value="100mR", role="resistor", pins={"1": "NET_L", "2": "GND"}),
        ],
    )
    rep = check_hardware_conflicts(ir)
    assert any(c.code == "PB-LDO-VIN-013" and c.designator == "U_LDO" for c in rep.conflicts)
    assert any(c.code == "PB-CAP-DERATE-016" and c.designator == "C_BLOW" and c.severity == "CRITICAL" for c in rep.conflicts)
    assert not any(c.code == "PB-CAP-DERATE-016" and c.designator == "C_INTER" and c.severity == "CRITICAL" for c in rep.conflicts)
    assert not any(c.code == "PB-CAP-DERATE-016" and c.designator == "C_BST" for c in rep.conflicts)
    assert any(c.code == "PB-LED-CUR-014" and c.designator == "LED1" for c in rep.conflicts)

    # 4. Standalone non-MCU expansion board flash plan must NOT fake esp32-s3-devkitc-1
    plan = build_flash_plan(ir, rep)
    assert plan["family"] == "none"
    assert plan["pio_board"] == "N/A"
