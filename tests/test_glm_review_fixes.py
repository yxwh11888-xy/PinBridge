"""Regression tests for the GLM-5.4 blind-review P1 findings (role-aware migration + /api/sync safety)."""
from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from pinbridge.agents.firmware_gen import USER_BEGIN, USER_END
from pinbridge.core.chips import ChipRegistry
from pinbridge.core.diff_engine import plan_cross_mcu_migration
from pinbridge.core.models import ComponentInfo, PeripheralBinding, SemanticNetlistIR
from pinbridge.core.solver import check_hardware_conflicts
from pinbridge.eda.eprj3_parser import parse_eprj3_project
from pinbridge.studio.app import _SESSION_CSRF_TOKEN as _PB_TEST_CSRF
from pinbridge.studio.app import app as studio_app

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"
TARGETS = [
    "STM32F103C8T6",
    "CH32V307VCT6",
    "STM32F411CEU6",
    "ESP32-C3",
    "ESP32-S3",
    "RP2040",
    "nRF52840",
]


def _source_ir(
    bus_type: str,
    signals: dict[str, str],
    mcu_chip: str = "ESP32-S3",
) -> SemanticNetlistIR:
    mcu = ComponentInfo(id="1", designator="U1", device_name=mcu_chip, role="mcu", pins={})
    nets = {sig: f"NET_{bus_type}_{sig}" for sig in signals}
    periph = PeripheralBinding(
        designator="U2",
        device_name=f"TEST_{bus_type}_DEVICE",
        bus_type=bus_type,  # type: ignore[arg-type]
        signal_to_mcu_pin=dict(signals),
        signal_to_net=nets,
    )
    return SemanticNetlistIR(
        project_name=f"src_{bus_type.lower()}",
        project_path="mem",
        mcu_designator="U1",
        mcu_chip=mcu_chip,
        components=[mcu],
        peripherals=[periph],
    )


def _matching_instance(chip: dict, bus_type: str, pin_roles: dict[str, str]) -> str | None:
    instances = (chip.get("bus_roles") or {}).get(bus_type) or {}
    for inst, roles in instances.items():
        if all(pin in roles.get(role, []) for role, pin in pin_roles.items()):
            return str(inst)
    return None


def _assert_safe_pin(chip: dict, pin: str) -> None:
    spec = chip["pins"][pin]
    assert spec["direction"] == "io", f"{pin} is not an IO pin"
    assert not spec.get("strapping"), f"{pin} is a strapping pin"
    notes = str(spec.get("notes") or "")
    assert not any(tok in notes for tok in ("禁止", "上限", "3mA", "3 mA")), f"{pin} is a restricted pin: {notes}"


def test_migration_role_matched_i2c_all_7_targets() -> None:
    reg = ChipRegistry()
    src = _source_ir("I2C", {"SCL": "PB6", "SDA": "PB7"}, mcu_chip="STM32F103C8T6")
    for target in TARGETS:
        mig_ir, _ = plan_cross_mcu_migration(src, target)
        pins = mig_ir.peripherals[0].signal_to_mcu_pin
        chip = reg.resolve(target)
        assert chip is not None
        assert pins["SCL"] != pins["SDA"]
        _assert_safe_pin(chip, pins["SCL"])
        _assert_safe_pin(chip, pins["SDA"])
        inst = _matching_instance(chip, "I2C", {"SCL": pins["SCL"], "SDA": pins["SDA"]})
        assert inst is not None, f"{target}: I2C SCL/SDA are not role-matched on one instance: {pins}"
        if target == "RP2040":
            # RP2040 even GP = SDA, odd GP = SCL. Never swap roles.
            assert pins["SCL"] in {"GP1", "GP5", "GP9", "GP13", "GP17"}
            assert pins["SDA"] in {"GP0", "GP4", "GP8", "GP12", "GP16"}
        if target == "STM32F411CEU6":
            # DS10314: I2C1 pair PB6/PB7; never I2C3_SCL PA8 + non-I2C PB3.
            assert pins == {"SCL": "PB6", "SDA": "PB7"}
            assert "PA8" not in pins.values() and "PB3" not in pins.values()


def test_migration_role_matched_spi_all_7_targets_and_cs_is_flexible_gpio() -> None:
    reg = ChipRegistry()
    src = _source_ir(
        "SPI",
        {"CS": "GPIO10", "MISO": "GPIO13", "MOSI": "GPIO11", "SCLK": "GPIO12"},
        mcu_chip="ESP32-S3",
    )
    for target in TARGETS:
        mig_ir, _ = plan_cross_mcu_migration(src, target)
        pins = mig_ir.peripherals[0].signal_to_mcu_pin
        chip = reg.resolve(target)
        assert chip is not None
        assert len(set(pins.values())) == 4, f"{target}: SPI pins collided: {pins}"
        for role in ("SCLK", "MOSI", "MISO", "CS"):
            _assert_safe_pin(chip, pins[role])
        inst = _matching_instance(
            chip,
            "SPI",
            {"SCLK": pins["SCLK"], "MOSI": pins["MOSI"], "MISO": pins["MISO"]},
        )
        assert inst is not None, f"{target}: SPI SCLK/MOSI/MISO not role-matched on one instance: {pins}"
        # CS is a flexible GPIO output, not required to be a dedicated SPI-role pin.
        assert "GPIO" in {f.upper() for f in chip["pins"][pins["CS"]]["functions"]}
        if target == "RP2040":
            assert pins["SCLK"] in {"GP2", "GP6", "GP18"}
            assert pins["MOSI"] in {"GP3", "GP7", "GP19"}
            assert pins["MISO"] in {"GP0", "GP4", "GP16"}
        if target == "STM32F411CEU6":
            assert pins["SCLK"] == "PA5"
            assert pins["MOSI"] == "PA7"
            assert pins["MISO"] == "PA6"


def test_migration_role_matched_uart_all_7_targets() -> None:
    reg = ChipRegistry()
    src = _source_ir("UART", {"TX": "GP0", "RX": "GP1"}, mcu_chip="RP2040")
    for target in TARGETS:
        mig_ir, _ = plan_cross_mcu_migration(src, target)
        pins = mig_ir.peripherals[0].signal_to_mcu_pin
        chip = reg.resolve(target)
        assert chip is not None
        assert pins["TX"] != pins["RX"]
        _assert_safe_pin(chip, pins["TX"])
        _assert_safe_pin(chip, pins["RX"])
        # External UART device TX -> MCU RX; device RX -> MCU TX (full-duplex crossover).
        inst = _matching_instance(chip, "UART", {"RX": pins["TX"], "TX": pins["RX"]})
        assert inst is not None, f"{target}: UART TX/RX not endpoint/role-matched on one instance: {pins}"


def test_migration_fails_cleanly_when_no_role_matched_pair_exists() -> None:
    src = _source_ir("I2C", {"SCL": "PB6", "SDA": "PB7"}, mcu_chip="STM32F103C8T6")
    with pytest.raises(ValueError, match="bus_roles|角色配对|盲配"):
        plan_cross_mcu_migration(src, "CH32V003F4P6")

    # Two independent I2C buses cannot share the single STM32F103 I2C1 instance.
    mcu = ComponentInfo(id="1", designator="U1", device_name="STM32F103C8T6", role="mcu", pins={})
    two_i2c = SemanticNetlistIR(
        project_name="two_i2c_buses",
        project_path="mem",
        mcu_designator="U1",
        mcu_chip="STM32F103C8T6",
        components=[mcu],
        peripherals=[
            PeripheralBinding(
                designator="U2",
                device_name="SENSOR_A",
                bus_type="I2C",
                signal_to_mcu_pin={"SCL": "PB6", "SDA": "PB7"},
                signal_to_net={"SCL": "I2C_A_SCL", "SDA": "I2C_A_SDA"},
            ),
            PeripheralBinding(
                designator="U3",
                device_name="SENSOR_B",
                bus_type="I2C",
                signal_to_mcu_pin={"SCL": "PB8", "SDA": "PB9"},
                signal_to_net={"SCL": "I2C_B_SCL", "SDA": "I2C_B_SDA"},
            ),
        ],
    )
    with pytest.raises(ValueError, match="同实例角色配对|角色配对|没有可用"):
        plan_cross_mcu_migration(two_i2c, "STM32F103C8T6")


def test_migration_same_chip_rp2040_i2c_keeps_scl_sda_roles() -> None:
    src = parse_eprj3_project(EXAMPLES / "rp2040_robot_controller")
    mig_ir, _ = plan_cross_mcu_migration(src, "RP2040")
    i2c = next(p for p in mig_ir.peripherals if p.bus_type == "I2C")
    assert i2c.signal_to_mcu_pin == {"SCL": "GP5", "SDA": "GP4"}


def test_migration_stm32f103_pwm_led_never_routed_to_pc13_backup_pin() -> None:
    src = parse_eprj3_project(EXAMPLES / "stm32f103_sensor_node")
    mig_ir, _ = plan_cross_mcu_migration(src, "STM32F103C8T6")
    led = next(p for p in mig_ir.peripherals if p.bus_type == "PWM")
    assert led.signal_to_mcu_pin["A"] == "PA0"
    assert led.signal_to_mcu_pin["A"] != "PC13"

    # Cross-chip PWM signal named single-letter "A" must not match notes containing "...3MA...".
    src_pwm = _source_ir("PWM", {"A": "GPIO3"}, mcu_chip="ESP32-S3")
    mig_pwm, _ = plan_cross_mcu_migration(src_pwm, "STM32F103C8T6")
    pin = mig_pwm.peripherals[0].signal_to_mcu_pin["A"]
    assert pin == "PA0"
    assert pin != "PC13"


def test_migration_same_chip_ch32v307_keeps_cs_as_gpio_and_succeeds() -> None:
    src = parse_eprj3_project(EXAMPLES / "ch32v307_industrial_gateway")
    mig_ir, _ = plan_cross_mcu_migration(src, "CH32V307VCT6")
    # Non-UART peripherals keep identical pins; UART endpoints are corrected to device TX->MCU RX / device RX->MCU TX.
    for src_pb, mig_pb in zip(src.peripherals, mig_ir.peripherals, strict=True):
        if src_pb.bus_type == "UART":
            assert mig_pb.signal_to_mcu_pin == {"TX": "PA10", "RX": "PA9"}
        else:
            assert mig_pb.signal_to_mcu_pin == src_pb.signal_to_mcu_pin
    spi = [p for p in mig_ir.peripherals if p.bus_type == "SPI"]
    assert spi[0].signal_to_mcu_pin["CS"] == "PA4"
    assert spi[1].signal_to_mcu_pin["CS"] == "PA1"
    assert check_hardware_conflicts(mig_ir).passed is True

    # CS is any safe GPIO, so this multi-SPI board can also migrate to STM32F103C8T6.
    mig_stm, _ = plan_cross_mcu_migration(src, "STM32F103C8T6")
    stm_spi = [p for p in mig_stm.peripherals if p.bus_type == "SPI"]
    assert {p.signal_to_mcu_pin["CS"] for p in stm_spi} == {"PA4", "PA1"}


def test_studio_sync_preserves_entire_user_app_including_outside_markers(tmp_path: Path) -> None:
    client = TestClient(studio_app, headers={"X-PinBridge-Token": _PB_TEST_CSRF})
    fw_dir = tmp_path / "existing_fw_outside"
    user_fp = fw_dir / "src" / "user_app.cpp"
    user_fp.parent.mkdir(parents=True)
    custom = (
        "#include <Arduino.h>\n"
        "#include <WiFi.h>   // USER ADDED INCLUDE\n"
        "int g_my_counter = 7;   // USER GLOBAL\n"
        f"{USER_BEGIN}\n"
        "void pinbridge_user_setup() {\n"
        '    Serial.println("// === PINBRIDGE:USER_CODE_END ===");  // marker-like user string\n'
        "    pinMode(6, OUTPUT);\n"
        "}\n"
        "void pinbridge_user_loop() { /* TAIL_OF_USER_CODE */ }\n"
        f"{USER_END}\n"
        "void my_helper_function() { digitalWrite(5, HIGH); }   // USER HELPER OUTSIDE MARKERS\n"
    )
    user_fp.write_text(custom, encoding="utf-8")
    r = client.post(
        "/api/sync",
        json={
            "base_project": str(EXAMPLES / "esp32s3_ai_badge"),
            "new_project": str(EXAMPLES / "esp32s3_ai_badge_rev2"),
            "firmware_dir": str(fw_dir),
        },
    )
    assert r.status_code == 200, r.text
    data = r.json()
    assert user_fp.read_text(encoding="utf-8") == custom
    assert data["user_app_preserved"] is True
    assert data["user_app_preservation_mode"] == "marked_block"
    assert data["user_app_outside_marker_preserved"] is True
    for marker in ("WiFi.h", "g_my_counter", "TAIL_OF_USER_CODE", "my_helper_function"):
        assert marker in data["user_app_after"]


def test_studio_sync_reports_false_when_outside_marker_code_changes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import pinbridge.studio.app as studio_module

    client = TestClient(studio_app, headers={"X-PinBridge-Token": _PB_TEST_CSRF})
    fw_dir = tmp_path / "existing_fw_changed"
    user_fp = fw_dir / "src" / "user_app.cpp"
    user_fp.parent.mkdir(parents=True)
    custom = (
        "#include <Arduino.h>\n"
        f"{USER_BEGIN}\n"
        "void pinbridge_user_setup() {}\n"
        "void pinbridge_user_loop() {}\n"
        f"{USER_END}\n"
        "void OUTSIDE_HELPER_KEEP() {}\n"
    )
    user_fp.write_text(custom, encoding="utf-8")
    real_gen = studio_module.generate_firmware_project

    def mutating_gen(ir, out, **kwargs):
        res = real_gen(ir, out, **kwargs)
        fp = Path(out) / "src" / "user_app.cpp"
        if fp.is_file():
            fp.write_text(fp.read_text(encoding="utf-8").replace("OUTSIDE_HELPER_KEEP", "LOST_OUTSIDE"), encoding="utf-8")
        return res

    monkeypatch.setattr(studio_module, "generate_firmware_project", mutating_gen)
    r = client.post(
        "/api/sync",
        json={
            "base_project": str(EXAMPLES / "esp32s3_ai_badge"),
            "new_project": str(EXAMPLES / "esp32s3_ai_badge_rev2"),
            "firmware_dir": str(fw_dir),
        },
    )
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["user_app_preserved"] is False
    assert data["user_app_preservation_mode"] == "outside_marker_changed"
    assert data["user_app_outside_marker_preserved"] is False
    assert "LOST_OUTSIDE" in data["user_app_after"]


def test_studio_sync_rejects_firmware_dir_traversal_and_outside_roots(tmp_path: Path) -> None:
    import pinbridge.studio.app as studio_module

    client = TestClient(studio_app, headers={"X-PinBridge-Token": _PB_TEST_CSRF})
    base = str(EXAMPLES / "esp32s3_ai_badge")
    new = str(EXAMPLES / "esp32s3_ai_badge_rev2")

    # 1. Absolute path pointing at a source .eprj3 project directory must be rejected without writing.
    source_dir = EXAMPLES / "esp32s3_ai_badge"
    before_entries = sorted(p.name for p in source_dir.iterdir())
    r1 = client.post("/api/sync", json={"base_project": base, "new_project": new, "firmware_dir": str(source_dir)})
    assert r1.status_code == 400
    assert sorted(p.name for p in source_dir.iterdir()) == before_entries
    assert not (source_dir / "platformio.ini").exists()

    # 2. Relative path traversal must be rejected.
    r2 = client.post("/api/sync", json={"base_project": base, "new_project": new, "firmware_dir": "../escape_fw"})
    assert r2.status_code == 400
    assert "firmware_dir" in r2.text

    # 3. Absolute path outside allowed roots (repo src dir, not .pinbridge_tmp) must be rejected.
    r3 = client.post("/api/sync", json={"base_project": base, "new_project": new, "firmware_dir": str(ROOT / "src")})
    assert r3.status_code == 400
    assert "firmware_dir" in r3.text

    # 4. Path inside a project-like directory under temp must be rejected.
    fake_proj = tmp_path / "fake_eda_project"
    fake_proj.mkdir()
    (fake_proj / "demo.eprj3").write_text("{}", encoding="utf-8")
    r4 = client.post(
        "/api/sync",
        json={"base_project": base, "new_project": new, "firmware_dir": str(fake_proj / "fw_out")},
    )
    assert r4.status_code == 400
    assert not (fake_proj / "fw_out").exists()

    # 5. Valid path inside managed <project_root>/.pinbridge_tmp is accepted.
    with patch.object(studio_module, "get_project_root", return_value=tmp_path):
        valid_dir = tmp_path / ".pinbridge_tmp" / "custom_fw"
        r5 = client.post(
            "/api/sync",
            json={"base_project": base, "new_project": new, "firmware_dir": str(valid_dir)},
        )
    assert r5.status_code == 200, r5.text
    assert r5.json()["user_app_created"] is True
    assert r5.json()["user_app_preserved"] is False
    assert r5.json()["user_app_preservation_mode"] == "created"
    assert (valid_dir / "platformio.ini").is_file()
