"""Permanent regression tests for GPT-6.2-Astra final audit findings (M1-M4, S1-S2, E1-E4, F1-F4, D1-D2)."""
from __future__ import annotations

import os
import subprocess
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from pinbridge.agents.firmware_gen import (
    _pin_macro_value,
    generate_firmware_project,
)
from pinbridge.core.chips import ChipRegistry
from pinbridge.core.diff_engine import plan_cross_mcu_migration
from pinbridge.core.firmware_audit import audit_firmware_against_schematic
from pinbridge.core.flash_bringup import (
    build_flash_plan,
    make_demo_bringup_log,
    parse_bringup_serial_log,
)
from pinbridge.core.models import ComponentInfo, PeripheralBinding, SemanticNetlistIR
from pinbridge.core.solver import _pick_safe_replacement_pin, check_hardware_conflicts
from pinbridge.eda.eprj3_parser import parse_eprj3_project
from pinbridge.studio.app import _SESSION_CSRF_TOKEN as _PB_TEST_CSRF
from pinbridge.studio.app import app as studio_app

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"


def _simple_ir(
    name: str,
    mcu_chip: str,
    mcu_pins: dict[str, str],
    peripherals: list[PeripheralBinding] | None = None,
    extra_components: list[ComponentInfo] | None = None,
) -> SemanticNetlistIR:
    comps = [ComponentInfo(id="1", designator="U1", device_name=mcu_chip, role="mcu", pins=dict(mcu_pins))]
    if extra_components:
        comps.extend(extra_components)
    return SemanticNetlistIR(
        project_name=name,
        project_path="mem",
        mcu_designator="U1",
        mcu_chip=mcu_chip,
        components=comps,
        peripherals=peripherals or [],
    )


def _make_junction(link: Path, target: Path) -> bool:
    link.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        res = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)],
            capture_output=True,
            text=True,
            check=False,
        )
        return res.returncode == 0
    try:
        os.symlink(target, link, target_is_directory=True)
        return True
    except OSError:
        return False


# ----------------------------- M1 / M2 / M3 / M4 -----------------------------
def test_m1_stm32f103_i2c1_remap_variants_are_atomic_and_metadata_written_back() -> None:
    reg = ChipRegistry()
    chip = reg.resolve("STM32F103C8T6")
    assert chip is not None
    variants = chip["bus_remap_variants"]["I2C"]["I2C1"]
    assert {"SCL": "PB6", "SDA": "PB7"} in variants
    assert {"SCL": "PB8", "SDA": "PB9"} in variants

    # Mixed source PB6(SCL)/PB9(SDA) must never be accepted as a mixed remap pair.
    ir = _simple_ir(
        "f103_mixed_remap",
        "STM32F103C8T6",
        {"PB6": "I2C_SCL", "PB9": "I2C_SDA"},
        [
            PeripheralBinding(
                designator="U2",
                device_name="SENSOR",
                bus_type="I2C",
                signal_to_mcu_pin={"SCL": "PB6", "SDA": "PB9"},
                signal_to_net={"SCL": "I2C_SCL", "SDA": "I2C_SDA"},
            )
        ],
    )
    mig_ir, _ = plan_cross_mcu_migration(ir, "STM32F103C8T6")
    pb = mig_ir.peripherals[0]
    assert pb.signal_to_mcu_pin in ({"SCL": "PB6", "SDA": "PB7"}, {"SCL": "PB8", "SDA": "PB9"})
    assert pb.bus_instance == "I2C1"
    assert pb.bus_remap in ("PB6/PB7", "PB8/PB9")
    assert mig_ir.migration_metadata["bus_instances"]["U2"] == "I2C1"
    assert mig_ir.migration_metadata["bus_remaps"]["U2"] == pb.bus_remap

    # Remapped source PB8/PB9 stays atomically on PB8/PB9.
    ir2 = _simple_ir(
        "f103_remapped",
        "STM32F103C8T6",
        {"PB8": "I2C_SCL", "PB9": "I2C_SDA"},
        [
            PeripheralBinding(
                designator="U2",
                device_name="SENSOR",
                bus_type="I2C",
                signal_to_mcu_pin={"SCL": "PB8", "SDA": "PB9"},
                signal_to_net={"SCL": "I2C_SCL", "SDA": "I2C_SDA"},
            )
        ],
    )
    mig2, _ = plan_cross_mcu_migration(ir2, "STM32F103C8T6")
    assert mig2.peripherals[0].signal_to_mcu_pin == {"SCL": "PB8", "SDA": "PB9"}
    assert mig2.peripherals[0].bus_remap == "PB8/PB9"


def test_m1_nrf_shared_peripheral_blocks_prevent_twim0_spim0_collision() -> None:
    chip = ChipRegistry().resolve("nRF52840")
    assert chip is not None
    blocks = chip["shared_peripheral_blocks"]
    assert blocks["I2C:TWIM0"] == blocks["SPI:SPIM0"] == blocks["UART:UARTE0"]
    assert "SPI:SPIM2" in blocks and "SPI:SPIM3" in blocks

    src = parse_eprj3_project(EXAMPLES / "ch32v307_industrial_gateway")
    mig_ir, _ = plan_cross_mcu_migration(src, "nRF52840")
    active = [pb for pb in mig_ir.peripherals if pb.bus_instance]
    assert active
    block_to_bus_type: dict[str, str] = {}
    for pb in active:
        blk = blocks[f"{pb.bus_type}:{pb.bus_instance}"]
        assert blk not in block_to_bus_type or block_to_bus_type[blk] == pb.bus_type, (
            f"shared peripheral block {blk} allocated to conflicting bus types: {block_to_bus_type[blk]} + {pb.bus_type}"
        )
        block_to_bus_type[blk] = pb.bus_type
        assert mig_ir.migration_metadata["bus_instances"][pb.designator] == pb.bus_instance
    # I2C, SPI and UART must all land on distinct hardware blocks.
    by_type = {pb.bus_type: blocks[f"{pb.bus_type}:{pb.bus_instance}"] for pb in active}
    assert len(set(by_type.values())) == len(by_type)


def test_m2_uart_device_txd_maps_to_mcu_rx_and_rxd_to_tx_cp2102() -> None:
    mcu = ComponentInfo(
        id="1",
        designator="U1",
        device_name="STM32F103C8T6",
        role="mcu",
        pins={"PA9": "MCU_TX", "PA10": "MCU_RX", "3V3": "3V3", "GND": "GND"},
    )
    cp = ComponentInfo(
        id="2",
        designator="U2",
        device_name="CP2102",
        role="peripheral",
        pins={"TXD": "MCU_RX", "RXD": "MCU_TX", "GND": "GND"},
    )
    pb = PeripheralBinding(
        designator="U2",
        device_name="CP2102",
        bus_type="UART",
        signal_to_mcu_pin={"TXD": "PA10", "RXD": "PA9"},
        signal_to_net={"TXD": "MCU_RX", "RXD": "MCU_TX"},
    )
    ir = SemanticNetlistIR(
        project_name="cp2102_probe",
        project_path="mem",
        mcu_designator="U1",
        mcu_chip="STM32F103C8T6",
        components=[mcu, cp],
        peripherals=[pb],
    )
    mig_ir, _ = plan_cross_mcu_migration(ir, "STM32F103C8T6")
    mpb = mig_ir.peripherals[0]
    # Device TXD -> MCU RX (PA10); device RXD -> MCU TX (PA9). Must remain correctly crossed.
    assert mpb.signal_to_mcu_pin == {"TXD": "PA10", "RXD": "PA9"}
    assert mpb.signal_roles == {"TXD": "RX", "RXD": "TX"}
    chk = check_hardware_conflicts(mig_ir)
    assert not any(c.code == "PB-UART-SWAP-011" for c in chk.conflicts)
    assert chk.passed is True


def test_m3_pc13_weak_current_pin_never_selected_even_when_preserving_source() -> None:
    reg = ChipRegistry()
    for chip_id in ("STM32F411CEU6", "CH32V307VCT6", "STM32F103C8T6"):
        chip = reg.resolve(chip_id)
        assert chip is not None
        assert chip["pins"]["PC13"].get("max_ma", 99) <= 3
        assert "禁止" in chip["pins"]["PC13"].get("notes", "")

    for src_chip in ("STM32F103C8T6", "STM32F411CEU6"):
        src = _simple_ir(
            f"led_pc13_{src_chip}",
            src_chip,
            {"PC13": "LED_A"},
            [
                PeripheralBinding(
                    designator="LED1",
                    device_name="LED",
                    bus_type="PWM",
                    signal_to_mcu_pin={"A": "PC13"},
                    signal_to_net={"A": "LED_A"},
                )
            ],
        )
        for target in ("STM32F411CEU6", "CH32V307VCT6", "STM32F103C8T6"):
            mig_ir, _ = plan_cross_mcu_migration(src, target)
            led_pin = mig_ir.peripherals[0].signal_to_mcu_pin["A"]
            assert led_pin != "PC13", f"{src_chip}->{target} preserved weak PC13 LED pin"
            assert led_pin == "PA0"


def test_m4_migration_preserves_power_boot_evidence_unmapped_pins_and_package_pins() -> None:
    src = parse_eprj3_project(EXAMPLES / "stm32f103_sensor_node")
    src_mcu = next(c for c in src.components if c.designator == src.mcu_designator)
    src_mcu.pins["3V3"] = "5V"  # injected fault rail: must be preserved, never replaced with fake 3V3->3V3
    src_mcu.pins["NRST"] = "MCU_NRST"
    src_mcu.pins["BOOT0"] = "MCU_BOOT0"

    mig_ir, _ = plan_cross_mcu_migration(src, "STM32F103C8T6")
    mig_mcu = next(c for c in mig_ir.components if c.designator == mig_ir.mcu_designator)
    assert mig_mcu.pins["3V3"] == "5V"
    assert mig_mcu.pins["NRST"] == "MCU_NRST"
    assert mig_mcu.pins["BOOT0"] == "MCU_BOOT0"
    meta = mig_ir.migration_metadata
    assert meta["preserved_dedicated_pins"]["NRST"] == "NRST"
    assert meta["preserved_dedicated_pins"]["BOOT0"] == "BOOT0"
    assert "PC14" in meta["unmapped_dedicated_pins"]
    assert any(str(k).startswith("UNMAPPED:") for k in mig_mcu.pins)

    # Real target package pin numbers (STM32F103C8T6 PB6=42, PB7=43), not enumeration indices 3/4.
    pb6_conns = [pc for pc in mig_ir.nets.get("I2C1_SCL", []) if pc.designator == "U1"]
    pb7_conns = [pc for pc in mig_ir.nets.get("I2C1_SDA", []) if pc.designator == "U1"]
    assert pb6_conns and pb6_conns[0].pin_num == "42"
    assert pb7_conns and pb7_conns[0].pin_num == "43"

    # Preserved 5V fault rail must be visible to the power overvoltage gate.
    chk = check_hardware_conflicts(mig_ir)
    assert any(c.code == "PB-VOLT-005" and c.mcu_pin == "3V3" for c in chk.conflicts)

    # Cross-package power pin mapping: source 3V3 (5V fault) maps onto F411 VDD and remains a fault.
    mig_f411, _ = plan_cross_mcu_migration(src, "STM32F411CEU6")
    f411_mcu = next(c for c in mig_f411.components if c.designator == mig_f411.mcu_designator)
    assert f411_mcu.pins.get("VDD") == "5V"


# --------------------------------- S1 / S2 ----------------------------------
def test_s1_sync_raw_byte_equality_and_created_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import pinbridge.studio.app as studio_module

    client = TestClient(studio_app, headers={"X-PinBridge-Token": _PB_TEST_CSRF})
    base = str(EXAMPLES / "esp32s3_ai_badge")
    new = str(EXAMPLES / "esp32s3_ai_badge_rev2")

    # 1. Brand-new firmware_dir -> distinct created state (not falsely "preserved").
    fresh_dir = tmp_path / "fresh_created_fw"
    r_created = client.post("/api/sync", json={"base_project": base, "new_project": new, "firmware_dir": str(fresh_dir)})
    assert r_created.status_code == 200, r_created.text
    data_created = r_created.json()
    assert data_created["user_app_created"] is True
    assert data_created["user_app_preservation_mode"] == "created"
    assert data_created["user_app_preserved"] is False

    # 2. CRLF -> LF byte change with identical decoded text must report preserved=False.
    crlf_dir = tmp_path / "crlf_fw"
    user_fp = crlf_dir / "src" / "user_app.cpp"
    user_fp.parent.mkdir(parents=True)
    original = (
        b"#include <Arduino.h>\r\n"
        b"// === PINBRIDGE:USER_CODE_BEGIN (code) ===\r\n"
        b"void pinbridge_user_setup() {}\r\n"
        b"void pinbridge_user_loop() {}\r\n"
        b"// === PINBRIDGE:USER_CODE_END ===\r\n"
    )
    user_fp.write_bytes(original)
    real_gen = studio_module.generate_firmware_project

    def newline_mutating_gen(ir, out, **kwargs):
        res = real_gen(ir, out, **kwargs)
        fp = Path(out) / "src" / "user_app.cpp"
        if fp.is_file():
            fp.write_bytes(fp.read_bytes().replace(b"\r\n", b"\n"))
        return res

    monkeypatch.setattr(studio_module, "generate_firmware_project", newline_mutating_gen)
    r_crlf = client.post("/api/sync", json={"base_project": base, "new_project": new, "firmware_dir": str(crlf_dir)})
    assert r_crlf.status_code == 200, r_crlf.text
    data_crlf = r_crlf.json()
    assert user_fp.read_bytes() != original
    assert data_crlf["user_app_preserved"] is False
    assert data_crlf["user_app_preservation_mode"] in ("changed", "outside_marker_changed")


def test_s2_firmware_gen_and_sync_reject_junction_escape(tmp_path: Path) -> None:
    badge = parse_eprj3_project(EXAMPLES / "esp32s3_ai_badge")
    outside = tmp_path / "outside_target"
    outside.mkdir()
    fw_root = tmp_path / "fw_with_junction"
    fw_root.mkdir()
    link = fw_root / "src"
    if not _make_junction(link, outside):
        pytest.skip("cannot create junction/symlink on this platform")

    with pytest.raises(ValueError, match="符号链接|目录联接|根目录"):
        generate_firmware_project(badge, fw_root, run_compile=False)
    assert list(outside.iterdir()) == []

    # Studio /api/sync must also reject the junction escape before writing anything outside.
    client = TestClient(studio_app, headers={"X-PinBridge-Token": _PB_TEST_CSRF})
    r = client.post(
        "/api/sync",
        json={
            "base_project": str(EXAMPLES / "esp32s3_ai_badge"),
            "new_project": str(EXAMPLES / "esp32s3_ai_badge_rev2"),
            "firmware_dir": str(fw_root),
        },
    )
    assert r.status_code == 400
    assert list(outside.iterdir()) == []


# --------------------------------- E1-E4 -----------------------------------
def test_e1_power_rail_overvoltage_and_divider_recognition() -> None:
    # 3V3 power pin tied to 5V rail -> CRITICAL (power pins are not skipped).
    ir_5v = _simple_ir("pwr_3v3_to_5v", "ESP32-S3", {"3V3": "5V", "GND": "GND"})
    chk_5v = check_hardware_conflicts(ir_5v)
    assert chk_5v.passed is False
    assert any(c.code == "PB-VOLT-005" and c.mcu_pin == "3V3" for c in chk_5v.conflicts)

    # 5V-tolerant PB6 tied to 12V -> still exceeds absolute maximum and must be flagged.
    ir_12v = _simple_ir("pb6_to_12v", "STM32F411CEU6", {"VDD": "3V3", "GND": "GND", "PB6": "12V"})
    chk_12v = check_hardware_conflicts(ir_12v)
    assert chk_12v.passed is False
    assert any(c.code == "PB-VOLT-005" and c.mcu_pin == "PB6" for c in chk_12v.conflicts)

    # Valid 5V -> 10k -> node -> 10k -> GND divider (~2.5V) into C3 ADC must NOT be flagged as direct 5V overvoltage.
    divider_ir = _simple_ir(
        "c3_adc_divider",
        "ESP32-C3",
        {"3V3": "3V3", "GND": "GND", "GPIO4": "ADC_DIV_NODE"},
        [
            PeripheralBinding(
                designator="U2",
                device_name="VBAT_SENSE",
                bus_type="ADC",
                signal_to_mcu_pin={"ADC": "GPIO4"},
                signal_to_net={"ADC": "ADC_DIV_NODE"},
            )
        ],
        extra_components=[
            ComponentInfo(id="2", designator="R1", device_name="R0402", value="10k", role="resistor", pins={"1": "5V", "2": "ADC_DIV_NODE"}),
            ComponentInfo(id="3", designator="R2", device_name="R0402", value="10k", role="resistor", pins={"1": "ADC_DIV_NODE", "2": "GND"}),
        ],
    )
    chk_div = check_hardware_conflicts(divider_ir)
    assert not any(c.code == "PB-VOLT-005" for c in chk_div.conflicts)
    assert chk_div.passed is True


def test_e2_reset_cap_only_small_board_boot0_and_ldo_en_output_checks() -> None:
    # ESP32-C3 EN with only a capacitor to GND (no DC pull-up bias) -> never "ok".
    en_cap_ir = _simple_ir(
        "c3_en_cap_only",
        "ESP32-C3",
        {"3V3": "3V3", "GND": "GND", "EN": "EN_NET"},
        extra_components=[
            ComponentInfo(id="2", designator="C1", device_name="C0402", value="1uF", role="capacitor", pins={"1": "EN_NET", "2": "GND"})
        ],
    )
    chk_cap = check_hardware_conflicts(en_cap_ir)
    assert chk_cap.passed is False
    assert chk_cap.flash_health["reset_circuit_status"] == "missing_dc_bias"
    assert any(c.code == "PB-RST-010" and c.severity == "CRITICAL" for c in chk_cap.conflicts)

    # Small F103 board (no 15-component bypass) with floating BOOT0 must still warn.
    boot_ir = _simple_ir(
        "small_f103_boot0",
        "STM32F103C8T6",
        {"3V3": "3V3", "GND": "GND", "NRST": "NRST_NET", "BOOT0": "BOOT_FLOAT"},
    )
    chk_boot = check_hardware_conflicts(boot_ir)
    assert any(c.code == "PB-BOOT0-FLOAT-020" for c in chk_boot.conflicts)

    # AP2112K-1.8 with VIN=5V, OUT=3V3 and EN=GND -> fixed-output mismatch + EN disabled.
    ldo_ir = _simple_ir(
        "ap2112_faults",
        "ESP32-S3",
        {"3V3": "3V3", "GND": "GND"},
        extra_components=[
            ComponentInfo(
                id="2",
                designator="U2",
                device_name="AP2112K-1.8",
                role="power",
                pins={"VIN": "5V", "VOUT": "3V3", "EN": "GND", "GND": "GND"},
            )
        ],
    )
    chk_ldo = check_hardware_conflicts(ldo_ir)
    assert chk_ldo.passed is False
    ldo_conflicts = [c for c in chk_ldo.conflicts if c.code == "PB-LDO-VIN-013"]
    assert len(ldo_conflicts) >= 2
    assert any("1.8" in c.title or "固定输出" in c.title for c in ldo_conflicts)
    assert any("EN" in c.title or "EN" in c.detail for c in ldo_conflicts)

    # Incomplete LDO schematic -> explicit unknown status, never silently ok.
    incomplete_ir = _simple_ir(
        "incomplete_ldo",
        "ESP32-S3",
        {"3V3": "3V3", "GND": "GND"},
        extra_components=[
            ComponentInfo(id="2", designator="U2", device_name="AP2112K-3.3", role="power", pins={"VIN": "5V", "GND": "GND"})
        ],
    )
    chk_inc = check_hardware_conflicts(incomplete_ir)
    assert any(x.get("status") == "unknown" for x in chk_inc.power_health.get("ldo_checks", []))


def test_e3_usbc_cc_parallel_rd_and_source_role() -> None:
    # Sink with two 5.1k in parallel on CC1 -> effective 2.55k, must fail.
    par_ir = _simple_ir(
        "cc_parallel_rd",
        "ESP32-S3",
        {"3V3": "3V3", "GND": "GND"},
        extra_components=[
            ComponentInfo(id="2", designator="USB1", device_name="TYPE-C-16P", role="connector", pins={"CC1": "CC1", "CC2": "CC2", "GND": "GND"}),
            ComponentInfo(id="3", designator="R1", device_name="R0402", value="5.1k", role="resistor", pins={"1": "CC1", "2": "GND"}),
            ComponentInfo(id="4", designator="R2", device_name="R0402", value="5.1k", role="resistor", pins={"1": "CC1", "2": "GND"}),
            ComponentInfo(id="5", designator="R3", device_name="R0402", value="5.1k", role="resistor", pins={"1": "CC2", "2": "GND"}),
        ],
    )
    chk_par = check_hardware_conflicts(par_ir)
    assert chk_par.passed is False
    assert any(c.code == "PB-USBC-CC-009" for c in chk_par.conflicts)
    assert "2550" in " ".join(c.detail for c in chk_par.conflicts)

    # Fixed Source with 56k Rp pull-ups to 5V on CC1/CC2 must NOT be demanded to add Sink Rd.
    src_ir = _simple_ir(
        "cc_source_rp",
        "ESP32-S3",
        {"3V3": "3V3", "GND": "GND"},
        extra_components=[
            ComponentInfo(id="2", designator="USB1", device_name="TYPE-C-16P", role="connector", pins={"CC1": "CC1", "CC2": "CC2", "GND": "GND"}),
            ComponentInfo(id="3", designator="R1", device_name="R0402", value="56k", role="resistor", pins={"1": "CC1", "2": "5V"}),
            ComponentInfo(id="4", designator="R2", device_name="R0402", value="56k", role="resistor", pins={"1": "CC2", "2": "5V"}),
        ],
    )
    chk_src = check_hardware_conflicts(src_ir)
    assert chk_src.passed is True
    assert chk_src.flash_health["usbc_cc_status"] == "source_ok"
    assert chk_src.flash_health.get("usbc_cc_role") == "source"
    assert not any(c.code == "PB-USBC-CC-009" for c in chk_src.conflicts)


def test_e4_input_only_uart_rx_allowed_generic_gpio_output_flagged_and_eco_strict() -> None:
    # ESP32 classic GPIO34 (input-only) may receive an external transmitter's TX.
    rx_ir = _simple_ir(
        "gpio34_uart_rx",
        "ESP32",
        {"3V3": "3V3", "GND": "GND", "GPIO34": "EXT_TX"},
        [
            PeripheralBinding(
                designator="U2",
                device_name="EXT_TRANSMITTER",
                bus_type="UART",
                signal_to_mcu_pin={"TX": "GPIO34"},
                signal_to_net={"TX": "EXT_TX"},
            )
        ],
        extra_components=[
            ComponentInfo(id="2", designator="U2", device_name="EXT_TRANSMITTER", role="peripheral", pins={"TX": "EXT_TX", "GND": "GND"})
        ],
    )
    chk_rx = check_hardware_conflicts(rx_ir)
    assert not any(c.code == "PB-DIR-003" for c in chk_rx.conflicts)
    assert chk_rx.passed is True

    # Generic GPIO output use on the same input-only pin must be flagged.
    out_ir = _simple_ir(
        "gpio34_gpio_out",
        "ESP32",
        {"3V3": "3V3", "GND": "GND", "GPIO34": "DRV_OUT"},
        [
            PeripheralBinding(
                designator="U2",
                device_name="LED_DRIVER",
                bus_type="GPIO",
                signal_to_mcu_pin={"OUT": "GPIO34"},
                signal_to_net={"OUT": "DRV_OUT"},
            )
        ],
    )
    chk_out = check_hardware_conflicts(out_ir)
    assert any(c.code == "PB-DIR-003" and c.mcu_pin == "GPIO34" for c in chk_out.conflicts)

    # ECO replacement must require a real I2C-capable pin, never plain GPIO fallback.
    chip = ChipRegistry().resolve("ESP32-S3")
    assert chip is not None
    repl = _pick_safe_replacement_pin(chip, set(), "I2C", None)
    assert repl is not None
    assert "I2C" in {f.upper() for f in chip["pins"][repl]["functions"]}


def test_e4_fixed_mux_wrong_af_rejected_by_solver() -> None:
    # STM32F103 I2C1 mixed remap PB6/PB9 is not a valid same-instance pair -> PB-AF-021 CRITICAL.
    f103_bad = _simple_ir(
        "f103_bad_af",
        "STM32F103C8T6",
        {"PB6": "I2C_SCL", "PB9": "I2C_SDA"},
        [
            PeripheralBinding(
                designator="U2",
                device_name="SENSOR",
                bus_type="I2C",
                signal_to_mcu_pin={"SCL": "PB6", "SDA": "PB9"},
                signal_to_net={"SCL": "I2C_SCL", "SDA": "I2C_SDA"},
            )
        ],
    )
    chk_bad = check_hardware_conflicts(f103_bad)
    assert chk_bad.passed is False
    assert any(c.code == "PB-AF-021" for c in chk_bad.conflicts)

    # STM32F411 PA8=I2C3_SCL + PB3=I2C2_SDA cross-instance pair must be rejected.
    f411_bad = _simple_ir(
        "f411_cross_instance",
        "STM32F411CEU6",
        {"PA8": "I2C_SCL", "PB3": "I2C_SDA"},
        [
            PeripheralBinding(
                designator="U2",
                device_name="SENSOR",
                bus_type="I2C",
                signal_to_mcu_pin={"SCL": "PA8", "SDA": "PB3"},
                signal_to_net={"SCL": "I2C_SCL", "SDA": "I2C_SDA"},
            )
        ],
    )
    assert any(c.code == "PB-AF-021" for c in check_hardware_conflicts(f411_bad).conflicts)

    # Valid F411 I2C3 pair PA8/PB4 and I2C2 pair PB10/PB3 must not trigger PB-AF-021.
    for scl, sda in (("PA8", "PB4"), ("PB10", "PB3")):
        good = _simple_ir(
            f"f411_good_{scl}",
            "STM32F411CEU6",
            {scl: "I2C_SCL", sda: "I2C_SDA"},
            [
                PeripheralBinding(
                    designator="U2",
                    device_name="SENSOR",
                    bus_type="I2C",
                    signal_to_mcu_pin={"SCL": scl, "SDA": sda},
                    signal_to_net={"SCL": "I2C_SCL", "SDA": "I2C_SDA"},
                )
            ],
        )
        assert not any(c.code == "PB-AF-021" for c in check_hardware_conflicts(good).conflicts)

    # F411 PB5 is a TC pin (not 5V tolerant): PB5=5V must flag while PB6=5V (FT) is allowed.
    pb5 = _simple_ir("f411_pb5_5v", "STM32F411CEU6", {"VDD": "3V3", "GND": "GND", "PB5": "5V"})
    assert any(c.code == "PB-VOLT-005" and c.mcu_pin == "PB5" for c in check_hardware_conflicts(pb5).conflicts)
    pb6 = _simple_ir("f411_pb6_5v", "STM32F411CEU6", {"VDD": "3V3", "GND": "GND", "PB6": "5V"})
    assert not any(c.code == "PB-VOLT-005" and c.mcu_pin == "PB6" for c in check_hardware_conflicts(pb6).conflicts)


# --------------------------- Silicon data accuracy ---------------------------
def test_silicon_chip_table_astra_corrections() -> None:
    reg = ChipRegistry()

    s3 = reg.resolve("ESP32-S3")
    assert s3 is not None
    assert s3["pins"]["GPIO46"]["direction"] == "io"
    assert s3["pins"]["GPIO46"]["strapping"] is True
    assert "PWM" in s3["pins"]["GPIO46"]["functions"]
    assert "ADC2" in s3["pins"]["GPIO19"]["functions"] and "ADC2" in s3["pins"]["GPIO20"]["functions"]
    for pin in ("GPIO35", "GPIO36", "GPIO37"):
        assert "Quad" in s3["pins"][pin].get("notes", "") and "Octal" in s3["pins"][pin].get("notes", "")

    c3 = reg.resolve("ESP32-C3")
    assert c3 is not None
    assert c3["pins"]["GPIO3"]["pin_num"] == "8"
    assert c3["pins"]["EN"]["pin_num"] == "7"
    for gpio in range(12, 18):
        assert c3["pins"][f"GPIO{gpio}"]["direction"] == "reserved"
    assert "ADC-183" in c3["pins"]["GPIO5"].get("notes", "")
    assert "GPIO9" in c3["pins"]["GPIO8"].get("strapping_rule", "")

    esp32 = reg.resolve("ESP32")
    assert esp32 is not None
    assert esp32["pins"]["GPIO9"]["direction"] == "reserved"
    assert esp32["pins"]["GPIO10"]["direction"] == "reserved"
    assert esp32["pins"]["GPIO15"]["strapping"] is True
    assert "WROVER" in esp32["pins"]["GPIO16"].get("notes", "")
    assert "PSRAM" in esp32["pins"]["GPIO17"].get("notes", "")
    for pin in ("GPIO0", "GPIO4", "GPIO13", "GPIO14", "GPIO15", "GPIO25", "GPIO26", "GPIO27"):
        assert "ADC2" in esp32["pins"][pin]["functions"]

    esp8266 = reg.resolve("ESP8266")
    assert esp8266 is not None
    assert esp8266["bus_roles"]["SPI"]["SPI0"] == {"SCLK": ["GPIO14"], "MOSI": ["GPIO13"], "MISO": ["GPIO12"]}
    assert esp8266["pins"]["ADC0"]["pin_num"] == "2"
    assert _pin_macro_value("ADC0", "esp8266") == "0"
    adc_src = _simple_ir(
        "adc_to_esp8266",
        "ESP32-C3",
        {"GPIO0": "VBAT_ADC"},
        [
            PeripheralBinding(
                designator="U2",
                device_name="ADC_SRC",
                bus_type="ADC",
                signal_to_mcu_pin={"ADC": "GPIO0"},
                signal_to_net={"ADC": "VBAT_ADC"},
            )
        ],
    )
    mig_adc, _ = plan_cross_mcu_migration(adc_src, "ESP8266")
    assert mig_adc.peripherals[0].signal_to_mcu_pin == {"ADC": "ADC0"}

    f411 = reg.resolve("STM32F411CEU6")
    assert f411 is not None
    assert f411["pins"]["PB5"]["five_volt_tolerant"] is False
    assert "I2C" in f411["pins"]["PB3"]["functions"]
    assert "I2C" in f411["pins"]["PB4"]["functions"]
    assert f411["bus_roles"]["I2C"]["I2C2"] == {"SCL": ["PB10"], "SDA": ["PB3"]}
    assert f411["bus_roles"]["I2C"]["I2C3"] == {"SCL": ["PA8"], "SDA": ["PB4"]}
    assert f411["pins"]["PC13"]["max_ma"] == 3

    ch32 = reg.resolve("CH32V307VCT6")
    assert ch32 is not None
    assert ch32["pins"]["PC13"]["max_ma"] == 3
    assert "VCT6" in ch32.get("package_notes", "") and "RCT6" in ch32.get("package_notes", "")

    nrf = reg.resolve("nRF52840")
    assert nrf is not None
    assert "低频" in nrf["pins"]["P0.02"].get("notes", "")
    for pin in ("P0.17", "P0.20", "P0.22"):
        assert "adafruit_feather_nrf52840" in nrf["pins"][pin].get("board_reserved", [])
        assert "QSPI" in nrf["pins"][pin].get("notes", "")
    assert "QIAA" in nrf.get("package_notes", "") and "CKAA" in nrf.get("package_notes", "")

    s31 = reg.resolve("ESP32-S31")
    assert s31 is not None
    assert s31.get("parse_only") is True
    assert s31["pins"]["GPIO0"]["pin_num"] == "5"
    assert s31["pins"]["CHIP_PU"]["pin_num"] == "4"
    assert s31["pins"]["USB_DP"]["pin_num"] == "44"
    assert s31["pins"]["USB_DM"]["pin_num"] == "45"
    assert s31["pins"]["GND"]["pin_num"] == "81"
    for pin in ("GPIO36", "GPIO37", "GPIO60", "GPIO61"):
        assert s31["pins"][pin]["strapping"] is True
    assert "ADC" not in s31["pins"]["GPIO0"]["functions"]
    for gpio in range(42, 58):
        spec = reg.resolve_pin("ESP32-S31", f"GPIO{gpio}")
        assert spec is not None
        funcs = spec["functions"]
        assert "ADC1" in funcs and "ADC2" in funcs
    assert any(p.get("functions") == ["SPI_FLASH"] for p in s31["pins"].values())


# --------------------------------- F1-F4 -----------------------------------
def test_f1_nrf_feather_board_pin_mapping_and_qspi_avoidance(tmp_path: Path) -> None:
    assert _pin_macro_value("P0.02", "nrf52") == "D18"
    assert _pin_macro_value("P0.04", "nrf52") == "D14"
    assert _pin_macro_value("P1.00", "nrf52") == "D0"

    nrf_ir = _simple_ir(
        "nrf_feather_map",
        "nRF52840",
        {"P0.02": "I2C_SDA", "P0.04": "I2C_SCL", "3V3": "3V3", "GND": "GND"},
        [
            PeripheralBinding(
                designator="U2",
                device_name="SENSOR",
                bus_type="I2C",
                signal_to_mcu_pin={"SDA": "P0.02", "SCL": "P0.04"},
                signal_to_net={"SDA": "I2C_SDA", "SCL": "I2C_SCL"},
                i2c_address="0x44",
            )
        ],
    )
    generate_firmware_project(nrf_ir, tmp_path / "fw_nrf", run_compile=False)
    pins_h = (tmp_path / "fw_nrf" / "include" / "board_pins.h").read_text(encoding="utf-8")
    assert "#define PIN_U2_I2C_SDA D18" in pins_h
    assert "#define PIN_U2_I2C_SCL D14" in pins_h
    assert "#define PIN_U2_I2C_SDA 2" not in pins_h
    assert "#define PIN_U2_I2C_SCL 4" not in pins_h
    rep = audit_firmware_against_schematic(nrf_ir, pins_h, filename="board_pins.h")
    assert rep.passed is True
    assert rep.drift_count == 0
    d_audit = audit_firmware_against_schematic(
        nrf_ir,
        "#define PIN_U2_I2C_SDA D18\n#define PIN_U2_I2C_SCL D14\n",
        filename="board_pins.h",
    )
    assert d_audit.passed is True

    # Full gateway migration must avoid Feather QSPI pins P0.17/P0.20/P0.22 and not use P0.02 for high-speed role pins.
    gw = parse_eprj3_project(EXAMPLES / "ch32v307_industrial_gateway")
    mig, _ = plan_cross_mcu_migration(gw, "nRF52840")
    all_assigned = {pin for pb in mig.peripherals for pin in pb.signal_to_mcu_pin.values()}
    assert not (all_assigned & {"P0.17", "P0.20", "P0.22"})
    for pb in mig.peripherals:
        if pb.bus_type in ("I2C", "SPI", "UART"):
            for sig, pin in pb.signal_to_mcu_pin.items():
                if sig.upper() in ("SCL", "SCLK", "MOSI", "MISO", "TX", "RX", "SDA"):
                    assert pin != "P0.02", f"low-frequency P0.02 used for high-speed role {pb.bus_type}.{sig}"


def test_f2_rp2040_mbed_i2c_and_multi_bus_outputs(tmp_path: Path) -> None:
    rp = parse_eprj3_project(EXAMPLES / "rp2040_robot_controller")
    generate_firmware_project(rp, tmp_path / "fw_rp", run_compile=False)
    bsp = (tmp_path / "fw_rp" / "src" / "bsp_init.cpp").read_text(encoding="utf-8")
    bsp_h = (tmp_path / "fw_rp" / "src" / "bsp_init.h").read_text(encoding="utf-8")
    smoke = (tmp_path / "fw_rp" / "src" / "smoke_test.cpp").read_text(encoding="utf-8")
    assert "MbedI2C" in bsp
    assert "MbedI2C pinbridge_i2c0(PIN_U2_I2C_SDA, PIN_U2_I2C_SCL);" in bsp
    assert "setSDA" not in bsp and "setSCL" not in bsp
    assert "extern MbedI2C pinbridge_i2c0;" in bsp_h
    assert "pinbridge_i2c0.beginTransmission" in smoke

    # Two independent I2C buses -> separate macros, separate objects and separate scans/expected addresses.
    multi = _simple_ir(
        "rp_two_i2c",
        "RP2040",
        {"GP4": "I2C0_SDA", "GP5": "I2C0_SCL", "GP6": "I2C1_SDA", "GP7": "I2C1_SCL", "3V3": "3V3", "GND": "GND"},
        [
            PeripheralBinding(
                designator="U2",
                device_name="OLED",
                bus_type="I2C",
                signal_to_mcu_pin={"SDA": "GP4", "SCL": "GP5"},
                signal_to_net={"SDA": "I2C0_SDA", "SCL": "I2C0_SCL"},
                i2c_address="0x3C",
            ),
            PeripheralBinding(
                designator="U3",
                device_name="IMU",
                bus_type="I2C",
                signal_to_mcu_pin={"SDA": "GP6", "SCL": "GP7"},
                signal_to_net={"SDA": "I2C1_SDA", "SCL": "I2C1_SCL"},
                i2c_address="0x68",
            ),
        ],
    )
    generate_firmware_project(multi, tmp_path / "fw_rp_multi", run_compile=False)
    pins_h = (tmp_path / "fw_rp_multi" / "include" / "board_pins.h").read_text(encoding="utf-8")
    bsp2 = (tmp_path / "fw_rp_multi" / "src" / "bsp_init.cpp").read_text(encoding="utf-8")
    smoke2 = (tmp_path / "fw_rp_multi" / "src" / "smoke_test.cpp").read_text(encoding="utf-8")
    for macro in ("PIN_I2C0_SDA", "PIN_I2C0_SCL", "PIN_I2C1_SDA", "PIN_I2C1_SCL"):
        assert f"#define {macro}" in pins_h
    assert "MbedI2C pinbridge_i2c0(PIN_U2_I2C_SDA, PIN_U2_I2C_SCL);" in bsp2
    assert "MbedI2C pinbridge_i2c1(PIN_U3_I2C_SDA, PIN_U3_I2C_SCL);" in bsp2
    assert "setSDA" not in bsp2 and "setSCL" not in bsp2
    assert smoke2.count("Scanning I2C bus") == 2
    assert "pinbridge_i2c0.beginTransmission" in smoke2
    assert "pinbridge_i2c1.beginTransmission" in smoke2
    assert "expected: U2@0x3C" in smoke2
    assert "expected: U3@0x68" in smoke2

    # Same multi-bus topology on ESP32-S3 uses Wire + Wire1 with separate scans.
    multi_esp = _simple_ir(
        "esp_two_i2c",
        "ESP32-S3",
        {"GPIO8": "I2C0_SDA", "GPIO9": "I2C0_SCL", "GPIO17": "I2C1_SDA", "GPIO18": "I2C1_SCL", "3V3": "3V3", "GND": "GND"},
        [
            PeripheralBinding(
                designator="U2",
                device_name="OLED",
                bus_type="I2C",
                signal_to_mcu_pin={"SDA": "GPIO8", "SCL": "GPIO9"},
                signal_to_net={"SDA": "I2C0_SDA", "SCL": "I2C0_SCL"},
                i2c_address="0x3C",
            ),
            PeripheralBinding(
                designator="U3",
                device_name="IMU",
                bus_type="I2C",
                signal_to_mcu_pin={"SDA": "GPIO17", "SCL": "GPIO18"},
                signal_to_net={"SDA": "I2C1_SDA", "SCL": "I2C1_SCL"},
                i2c_address="0x68",
            ),
        ],
    )
    generate_firmware_project(multi_esp, tmp_path / "fw_esp_multi", run_compile=False)
    bsp_esp = (tmp_path / "fw_esp_multi" / "src" / "bsp_init.cpp").read_text(encoding="utf-8")
    smoke_esp = (tmp_path / "fw_esp_multi" / "src" / "smoke_test.cpp").read_text(encoding="utf-8")
    assert "Wire.begin(PIN_U2_I2C_SDA, PIN_U2_I2C_SCL)" in bsp_esp
    assert "Wire1.begin(PIN_U3_I2C_SDA, PIN_U3_I2C_SCL)" in bsp_esp
    assert "Wire.beginTransmission" in smoke_esp and "Wire1.beginTransmission" in smoke_esp
    assert smoke_esp.count("Scanning I2C bus") == 2


def test_f3_flash_plan_parse_only_c3_boot_hint_image_policy_and_nrf_port() -> None:
    s31_ir = parse_eprj3_project(EXAMPLES / "esp32s3_ai_badge")
    s31_ir.mcu_chip = "ESP32-S31"
    plan_s31 = build_flash_plan(s31_ir)
    assert plan_s31["parse_only"] is True
    assert plan_s31["blocked"] is True
    assert "pio run" not in plan_s31["pio_upload_cmd"]
    assert "esptool" not in plan_s31["native_flash_cmd"]
    assert plan_s31["native_flash_cmd"] == "—"

    c3_ir = parse_eprj3_project(EXAMPLES / "esp32c3_iot_battery_node")
    plan_c3 = build_flash_plan(c3_ir)
    assert "GPIO9" in plan_c3["boot_entry_tip"] and "GPIO8" in plan_c3["boot_entry_tip"]
    assert "GPIO0" not in plan_c3["boot_entry_tip"]
    assert "0x0" not in plan_c3["native_flash_cmd"]
    policy = plan_c3["image_flash_policy"]
    assert "app_image" in policy and "merged_image" in policy
    assert policy["merged_image"]["offset"] == "0x0"
    assert "not hardcoded" in policy["app_image"]["offset_source"]

    s3_ir = parse_eprj3_project(EXAMPLES / "esp32s3_ai_badge")
    plan_s3 = build_flash_plan(s3_ir)
    assert "0x0" not in plan_s3["native_flash_cmd"]
    assert plan_s3["image_flash_policy"]["app_image"]["filename"] == "firmware.bin"

    nrf_ir = parse_eprj3_project(EXAMPLES / "stm32f103_sensor_node")
    nrf_mig, _ = plan_cross_mcu_migration(nrf_ir, "nRF52840")
    plan_nrf = build_flash_plan(nrf_mig, port="COM7")
    assert "COM7" in plan_nrf["native_flash_cmd"]
    assert "COMx" not in plan_nrf["native_flash_cmd"]
    assert "COMx" not in plan_nrf["boot_entry_tip"]


def test_f4_verify_log_fail_lines_ack_strictness_and_synthetic_demo_label() -> None:
    # Any non-I2C [FAIL] line must fail verification even with no expected I2C devices.
    no_i2c_ir = _simple_ir("no_i2c_fail_log", "ESP32-S3", {"3V3": "3V3", "GND": "GND"})
    res_fail = parse_bringup_serial_log(no_i2c_ir, "[FAIL] boot failed\n")
    assert res_fail["passed"] is False
    assert any(d["code"] == "BRINGUP-FAIL-LINE" for d in res_fail["diagnostics"])

    # [PASS] I2C scan 0x44 without explicit ACK confirmation must NOT pass.
    sensor_ir = _simple_ir(
        "i2c_0x44",
        "ESP32-S3",
        {"3V3": "3V3", "GND": "GND", "GPIO8": "I2C_SDA", "GPIO9": "I2C_SCL"},
        [
            PeripheralBinding(
                designator="U2",
                device_name="SENSOR",
                bus_type="I2C",
                signal_to_mcu_pin={"SDA": "GPIO8", "SCL": "GPIO9"},
                signal_to_net={"SDA": "I2C_SDA", "SCL": "I2C_SCL"},
                i2c_address="0x44",
            )
        ],
    )
    res_no_ack = parse_bringup_serial_log(sensor_ir, "[PASS] I2C scan 0x44\n")
    assert res_no_ack["passed"] is False
    assert all(p["status"] != "PASS" for p in res_no_ack["peripheral_checks"])
    res_ack = parse_bringup_serial_log(sensor_ir, "[PASS] I2C Scan 0x44 ACK -> SENSOR Online\n")
    assert res_ack["passed"] is True

    # Synthetic demo logs must be clearly labelled and still parse as demo PASS.
    badge = parse_eprj3_project(EXAMPLES / "esp32s3_ai_badge")
    demo_log = make_demo_bringup_log(badge)
    assert "SYNTHETIC DEMO LOG" in demo_log
    assert "synthetic placeholder" in demo_log
    assert parse_bringup_serial_log(badge, demo_log)["passed"] is True


# --------------------------------- D1 / D2 ----------------------------------
def test_d2_public_wording_toned_down_and_tracked_eext_rebuilt() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    index_html = (ROOT / "docs" / "index.html").read_text(encoding="utf-8")
    ext_js = (ROOT / "extensions" / "lceda-pro-extension" / "dist" / "index.js").read_text(encoding="utf-8")
    assert "零幻觉不炸板" not in index_html
    assert "0 幻觉" not in readme
    assert "三板卡 PlatformIO CI 实编全绿" not in index_html
    assert "严格 I2C ACK" not in ext_js
    assert "显式 ACK 校验" in ext_js

    eext = ROOT / "extensions" / "pinbridge-lceda-extension-v0.5.0.eext"
    with zipfile.ZipFile(eext) as zf:
        packaged_js = zf.read("dist/index.js").decode("utf-8")
    assert "显式 ACK 校验" in packaged_js
    assert "严格 I2C ACK" not in packaged_js
