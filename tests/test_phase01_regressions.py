"""Phase 0/1 regression tests: alignment/version fixes, migration pin safety, family branching & Studio sync."""
from __future__ import annotations

import json
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from pinbridge import __version__
from pinbridge.agents.firmware_gen import (
    USER_BEGIN,
    USER_END,
    _pin_macro_value,
    generate_firmware_project,
)
from pinbridge.agents.review_report import (
    _fault_impact,
    generate_pre_tapeout_html_report,
)
from pinbridge.cli import app as cli_app
from pinbridge.core.chips import ChipRegistry, normalize_family
from pinbridge.core.diff_engine import plan_cross_mcu_migration
from pinbridge.core.firmware_audit import audit_firmware_against_schematic
from pinbridge.core.flash_bringup import (
    build_flash_plan,
    make_demo_bringup_log,
    parse_bringup_serial_log,
)
from pinbridge.core.models import ComponentInfo, SemanticNetlistIR
from pinbridge.core.solver import check_hardware_conflicts
from pinbridge.eda.eprj3_parser import parse_eprj3_project
from pinbridge.studio.app import _SESSION_CSRF_TOKEN as _PB_TEST_CSRF
from pinbridge.studio.app import app as studio_app

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"
runner = CliRunner()


def test_cli_check_epro2_fix_uses_readonly_script_fallback(tmp_path: Path) -> None:
    src_esch = EXAMPLES / "esp32s3_fault_strapping_i2c" / "sch" / "Schematic1" / "P1.esch2"
    epro2 = tmp_path / "fault_board.epro2"
    with zipfile.ZipFile(epro2, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("project2.json", json.dumps({"title": "fault_board"}))
        zf.writestr("board.epru", src_esch.read_text(encoding="utf-8"))

    res = runner.invoke(cli_app, ["check", str(epro2), "--fix"])
    assert res.exit_code == 0, res.output
    assert "eco_script_only" in res.output
    assert "SCH_Source" in res.output
    assert '"planned_actions"' in res.output
    assert '"recheck": "skipped_read_only"' in res.output
    assert '"applied_actions"' not in res.output
    # Must never copy or mutate the single-file .epro2 archive / create a sibling copy directory
    assert sorted(p.name for p in tmp_path.iterdir()) == ["fault_board.epro2"]


def test_migration_assigns_real_i2c_pins_for_stm32f103_and_ch32v307() -> None:
    src_ir = parse_eprj3_project(EXAMPLES / "stm32f103_sensor_node")
    reg = ChipRegistry()
    for target in ("STM32F103C8T6", "CH32V307VCT6"):
        mig_ir, _ = plan_cross_mcu_migration(src_ir, target)
        chip = reg.resolve(target)
        assert chip is not None
        i2c_periph = next(p for p in mig_ir.peripherals if p.bus_type == "I2C")
        pins = list(i2c_periph.signal_to_mcu_pin.values())
        assert len(pins) == 2
        assert not (set(pins) & {"PA0", "PA1"}), f"{target} I2C fell back to non-I2C pins: {pins}"
        for pin in pins:
            funcs = {f.upper() for f in chip["pins"][pin]["functions"]}
            assert "I2C" in funcs, f"{target} pin {pin} lacks I2C function: {funcs}"
        assert check_hardware_conflicts(mig_ir).passed is True


def test_migration_fails_cleanly_when_target_lacks_required_bus_pins(tmp_path: Path) -> None:
    src_ir = parse_eprj3_project(EXAMPLES / "esp32s3_ai_badge")
    with pytest.raises(ValueError, match="I2S|复用引脚"):
        plan_cross_mcu_migration(src_ir, "STM32F103C8T6")

    res = runner.invoke(
        cli_app,
        [
            "migrate",
            str(EXAMPLES / "esp32s3_ai_badge"),
            "--target",
            "STM32F103C8T6",
            "--out",
            str(tmp_path / "fw_fail"),
        ],
    )
    assert res.exit_code == 1
    assert "跨主控迁移失败" in res.output
    assert not (tmp_path / "fw_fail" / "platformio.ini").exists()


def test_family_branching_covers_stm32f4_esp8266_ch32v_and_nrf52(tmp_path: Path) -> None:
    src_ir = parse_eprj3_project(EXAMPLES / "stm32f103_sensor_node")
    assert normalize_family("stm32f4") == "stm32"
    assert normalize_family("esp8266") == "esp32"

    # 1. STM32F411 must take the STM32 branch in solver + firmware_gen + flash plan (and catch BOOT0 floating).
    f411_ir, _ = plan_cross_mcu_migration(src_ir, "STM32F411CEU6")
    f411_fw = generate_firmware_project(f411_ir, tmp_path / "fw_f411", run_compile=False)
    assert f411_fw.board == "blackpill_f411ce"
    f411_bsp = (tmp_path / "fw_f411" / "src" / "bsp_init.cpp").read_text(encoding="utf-8")
    assert "Wire.setSDA(" in f411_bsp and "Wire.setSCL(" in f411_bsp
    f411_plan = build_flash_plan(f411_ir)
    assert "STM32_Programmer_CLI" in f411_plan["native_flash_cmd"]
    f411_chk = check_hardware_conflicts(f411_ir)
    assert "STM32_Programmer_CLI" in f411_chk.flash_health["recommended_cmd"]

    extra_parts = [
        ComponentInfo(
            id=f"r{i}",
            designator=f"R{i + 10}",
            device_name="R0402",
            value="10k",
            role="resistor",
            pins={"1": f"N{i}", "2": "GND"},
        )
        for i in range(15)
    ]
    f411_boot0_ir = SemanticNetlistIR(
        project_name="f411_boot0_float",
        project_path="mem",
        mcu_designator="U1",
        mcu_chip="STM32F411CEU6",
        components=[
            ComponentInfo(
                id="1",
                designator="U1",
                device_name="STM32F411CEU6",
                role="mcu",
                pins={"VDD": "3V3", "GND": "GND", "BOOT0": "NET_FLOAT_BOOT0"},
            ),
            ComponentInfo(
                id="2",
                designator="C1",
                device_name="C0402",
                value="100nF",
                role="capacitor",
                pins={"1": "3V3", "2": "GND"},
            ),
            *extra_parts,
        ],
    )
    assert any(c.code == "PB-BOOT0-FLOAT-020" for c in check_hardware_conflicts(f411_boot0_ir).conflicts)

    # 2. ESP8266 must take the ESP branch (esptool esp8266 + explicit Wire.begin(SDA, SCL)).
    esp_ir, _ = plan_cross_mcu_migration(src_ir, "ESP8266")
    esp_fw = generate_firmware_project(esp_ir, tmp_path / "fw_esp8266", run_compile=False)
    assert esp_fw.board == "nodemcuv2"
    esp_bsp = (tmp_path / "fw_esp8266" / "src" / "bsp_init.cpp").read_text(encoding="utf-8")
    assert "Wire.begin(PIN_U2_I2C_SDA" in esp_bsp
    esp_plan = build_flash_plan(esp_ir)
    assert esp_plan["family"] == "esp32"
    assert "esptool --chip esp8266" in esp_plan["native_flash_cmd"]
    esp_chk = check_hardware_conflicts(esp_ir)
    assert "pio run -t upload" in esp_chk.flash_health["recommended_cmd"]

    # 3. CH32V307 must emit explicit I2C pin remapping instead of a bare Wire.begin().
    ch32_ir = parse_eprj3_project(EXAMPLES / "ch32v307_industrial_gateway")
    generate_firmware_project(ch32_ir, tmp_path / "fw_ch32", run_compile=False)
    ch32_bsp = (tmp_path / "fw_ch32" / "src" / "bsp_init.cpp").read_text(encoding="utf-8")
    assert "Wire.setSDA(PIN_U4_I2C_SDA)" in ch32_bsp
    assert "Wire.setSCL(PIN_U4_I2C_SCL)" in ch32_bsp
    assert "CH32V explicit SDA/SCL" in ch32_bsp

    # 4. nRF52840 dotted pins map to Feather board D macros + explicit Wire.setPins + reverse audit + flash plan.
    assert _pin_macro_value("P0.02", "nrf52") == "D18"
    assert _pin_macro_value("P0.04", "nrf52") == "D14"
    assert _pin_macro_value("P1.00", "nrf52") == "D0"
    assert "." not in _pin_macro_value("P0.02", "nrf52")
    nrf_ir, _ = plan_cross_mcu_migration(src_ir, "nRF52840")
    generate_firmware_project(nrf_ir, tmp_path / "fw_nrf", run_compile=False)
    nrf_pins = (tmp_path / "fw_nrf" / "include" / "board_pins.h").read_text(encoding="utf-8")
    nrf_bsp = (tmp_path / "fw_nrf" / "src" / "bsp_init.cpp").read_text(encoding="utf-8")
    assert "#define PIN_U2_I2C_SCL D14" in nrf_pins
    assert "#define PIN_U2_I2C_SDA D13" in nrf_pins
    assert "P0_02" not in nrf_pins
    assert "Wire.setPins(PIN_U2_I2C_SDA, PIN_U2_I2C_SCL)" in nrf_bsp
    assert "nRF52 explicit SDA/SCL" in nrf_bsp
    nrf_audit = audit_firmware_against_schematic(nrf_ir, nrf_pins, filename="board_pins.h")
    assert nrf_audit.passed is True
    assert nrf_audit.extracted_bindings >= 2
    assert nrf_audit.drift_count == 0
    dotted_audit = audit_firmware_against_schematic(
        nrf_ir,
        "#define PIN_U2_I2C_SCL P0.04\n#define PIN_U2_I2C_SDA P0.05\n",
        filename="board_pins.h",
    )
    assert dotted_audit.extracted_bindings == 2
    assert dotted_audit.passed is True
    nrf_plan = build_flash_plan(nrf_ir)
    assert "adafruit-nrfutil" in nrf_plan["native_flash_cmd"]
    nrf_chk = check_hardware_conflicts(nrf_ir)
    assert "UF2" in nrf_chk.flash_health["recommended_tool"]


def test_demo_bringup_log_uses_mcu_appropriate_banner() -> None:
    cases = [
        ("esp32s3_ai_badge", "rst:0x1"),
        ("stm32f103_sensor_node", "STM32F103C8T6"),
        ("ch32v307_industrial_gateway", "CH32V307VCT6"),
        ("rp2040_robot_controller", "RP2040"),
    ]
    for project_name, expected in cases:
        ir = parse_eprj3_project(EXAMPLES / project_name)
        log = make_demo_bringup_log(ir)
        assert expected in log
        if project_name != "esp32s3_ai_badge":
            assert "rst:0x1" not in log
        assert parse_bringup_serial_log(ir, log)["passed"] is True

    src_ir = parse_eprj3_project(EXAMPLES / "stm32f103_sensor_node")
    nrf_ir, _ = plan_cross_mcu_migration(src_ir, "nRF52840")
    nrf_log = make_demo_bringup_log(nrf_ir)
    assert "rst:0x1" not in nrf_log and "nRF52840" in nrf_log
    assert parse_bringup_serial_log(nrf_ir, nrf_log)["passed"] is True

    esp_ir, _ = plan_cross_mcu_migration(src_ir, "ESP8266")
    esp_log = make_demo_bringup_log(esp_ir)
    assert "rst:0x1" not in esp_log and "ets Jan" in esp_log
    assert parse_bringup_serial_log(esp_ir, esp_log)["passed"] is True


def test_studio_sync_preserves_real_custom_user_app_and_avoids_fixed_dir_collision(tmp_path: Path) -> None:
    client = TestClient(studio_app, headers={"X-PinBridge-Token": _PB_TEST_CSRF})

    # 1. Existing custom marked user block is preserved byte-for-byte; new board_pins.h is refreshed.
    fw_dir = tmp_path / "existing_fw"
    user_fp = fw_dir / "src" / "user_app.cpp"
    user_fp.parent.mkdir(parents=True)
    custom_block = (
        "\nvoid pinbridge_user_setup() {\n"
        "    // REAL_CUSTOM_USER_LOGIC_KEEP_ME\n"
        "    digitalWrite(PIN_LED1_WS2812_DIN, HIGH);\n"
        "}\nvoid pinbridge_user_loop() {}\n"
    )
    user_fp.write_text(f"#include <Arduino.h>\n{USER_BEGIN}{custom_block}{USER_END}\n", encoding="utf-8")
    r = client.post(
        "/api/sync",
        json={
            "base_project": "esp32s3_ai_badge",
            "new_project": "esp32s3_ai_badge_rev2",
            "firmware_dir": str(fw_dir),
        },
    )
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["user_app_preserved"] is True
    assert data["user_app_preservation_mode"] == "marked_block"
    assert "REAL_CUSTOM_USER_LOGIC_KEEP_ME" in user_fp.read_text(encoding="utf-8")
    assert "#define PIN_U2_I2C_SDA 17" in data["board_pins_after"]

    # 2. Unmarked handwritten user_app.cpp is left 100% untouched (no forced overwrite).
    unmarked_dir = tmp_path / "unmarked_fw"
    unmarked_fp = unmarked_dir / "src" / "user_app.cpp"
    unmarked_fp.parent.mkdir(parents=True)
    custom_unmarked = "// handwritten without PinBridge markers\nvoid setup() {}\nvoid loop() {}\n"
    unmarked_fp.write_text(custom_unmarked, encoding="utf-8")
    r2 = client.post(
        "/api/sync",
        json={
            "base_project": "esp32s3_ai_badge",
            "new_project": "esp32s3_ai_badge_rev2",
            "firmware_dir": str(unmarked_dir),
        },
    )
    assert r2.status_code == 200, r2.text
    assert r2.json()["user_app_preserved"] is True
    assert r2.json()["user_app_preservation_mode"] == "unmarked_file_untouched"
    assert unmarked_fp.read_text(encoding="utf-8") == custom_unmarked

    # 3. Calls without firmware_dir use unique timestamped output directories (no fixed-dir collision).
    badge_path = str(EXAMPLES / "esp32s3_ai_badge")
    rev2_path = str(EXAMPLES / "esp32s3_ai_badge_rev2")
    with patch("pinbridge.studio.app.get_project_root", return_value=tmp_path):
        r3 = client.post("/api/sync", json={"base_project": badge_path, "new_project": rev2_path})
        r4 = client.post("/api/sync", json={"base_project": badge_path, "new_project": rev2_path})
    assert r3.status_code == 200, r3.text
    assert r4.status_code == 200, r4.text
    assert r3.json()["user_app_created"] is True
    assert r4.json()["user_app_created"] is True
    assert r3.json()["user_app_preserved"] is False
    assert r4.json()["user_app_preserved"] is False
    assert r3.json()["user_app_preservation_mode"] == "created"
    assert r3.json()["firmware_dir"] != r4.json()["firmware_dir"]


def test_review_report_dynamic_version_and_complete_rule_mapping() -> None:
    ir = parse_eprj3_project(EXAMPLES / "esp32s3_fault_strapping_i2c")
    chk = check_hardware_conflicts(ir)
    html = generate_pre_tapeout_html_report(ir, chk)
    assert f"PinBridge v{__version__}" in html
    assert "PinBridge v0.3" not in html

    mapped_codes = [
        "PB-BOOT0-FLOAT-020",
        "PB-STM32-ISP-011",
        "PB-AUTODL-FEAS-015",
        "PB-LDO-VIN-013",
        "PB-LDO-CUR-017",
        "PB-LED-CUR-014",
        "PB-FLASH-PORT-012",
        "PB-PWR-DECAP-008",
        "PB-USBC-CC-SHARED",
    ]
    for code in mapped_codes:
        assert "存在电气或烧录约束冲突" not in _fault_impact(code), f"missing mapping for {code}"
    assert "BOOT0" in _fault_impact("PB-BOOT0-FLOAT-020")


def test_build_compile_distinguishes_missing_platformio_from_compile_failure(tmp_path: Path) -> None:
    with patch("pinbridge.agents.firmware_gen.find_pio_executable", return_value=(False, None, "not found")):
        res = runner.invoke(
            cli_app,
            [
                "build",
                str(EXAMPLES / "esp32s3_ai_badge"),
                "--out",
                str(tmp_path / "fw_no_pio"),
                "--compile",
            ],
        )
    assert res.exit_code == 1
    assert "未安装" in res.output
    assert "不是编译失败" in res.output


def test_esp32_s31_target_is_marked_parse_and_audit_only(tmp_path: Path) -> None:
    chip = ChipRegistry().resolve("ESP32-S31")
    assert chip is not None
    assert chip.get("parse_only") is True
    assert "parse-only" in chip["notes"] and "禁止编译" in chip["notes"]
    assert chip["pins"]["GPIO0"]["pin_num"] == "5"
    assert chip["pins"]["CHIP_PU"]["pin_num"] == "4"
    assert chip["pins"]["USB_DP"]["pin_num"] == "44"
    assert chip["pins"]["USB_DM"]["pin_num"] == "45"
    assert chip["pins"]["GND"]["pin_num"] == "81"
    assert "ADC" not in chip["pins"]["GPIO0"]["functions"]
    assert "ADC1" in chip["pins"]["GPIO42"]["functions"]

    ir = parse_eprj3_project(EXAMPLES / "esp32s3_ai_badge")
    ir.mcu_chip = "ESP32-S31"
    with pytest.raises(ValueError, match="parse-only|禁止"):
        generate_firmware_project(ir, tmp_path / "fw_s31", run_compile=False)
    assert not (tmp_path / "fw_s31" / "flash_board.bat").exists()
