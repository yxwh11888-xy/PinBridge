"""Focused regression tests for the DeepSeek review of b5c5b43 (P2-1..P2-4 + P3-1)."""
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from pinbridge.agents.codesign_agent import (
    plan_and_apply_nl_eco,
    validate_proposed_eco_actions,
)
from pinbridge.core.chips import ChipRegistry
from pinbridge.core.diff_engine import plan_cross_mcu_migration
from pinbridge.core.firmware_audit import audit_firmware_against_schematic
from pinbridge.core.models import (
    ComponentInfo,
    PeripheralBinding,
    PinConnection,
    SemanticNetlistIR,
)
from pinbridge.core.solver import check_hardware_conflicts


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


# --------------------------------- P2-1 ------------------------------------
def test_p2_1_migration_canonicalizes_target_alias_source_pins_no_duplicate_pad() -> None:
    reg = ChipRegistry()
    src = _simple_ir(
        "s3_to_s31_alias_pad_collision",
        "ESP32-S3",
        {"GPIO4": "LED1_NET", "GPIO38": "LED2_NET"},
        [
            PeripheralBinding(
                designator="LED1",
                device_name="LED",
                bus_type="PWM",
                signal_to_mcu_pin={"A": "GPIO4"},
                signal_to_net={"A": "LED1_NET"},
            ),
            PeripheralBinding(
                designator="LED2",
                device_name="LED",
                bus_type="PWM",
                signal_to_mcu_pin={"A": "GPIO38"},
                signal_to_net={"A": "LED2_NET"},
            ),
        ],
    )
    mig, _ = plan_cross_mcu_migration(src, "ESP32-S31")
    mcu = next(c for c in mig.components if c.designator == mig.mcu_designator)
    chip = reg.resolve("ESP32-S31")
    assert chip is not None

    # Source GPIO4 is an alias of target GPIO0; it must be stored under the canonical target key.
    assert "GPIO4" not in mcu.pins
    assert mcu.pins["GPIO0"] == "LED1_NET"
    assert mcu.pins["GPIO1"] == "LED2_NET"
    for pb in mig.peripherals:
        for pin in pb.signal_to_mcu_pin.values():
            assert pin in chip["pins"], f"migrated peripheral pin {pin!r} is not a canonical target pin"

    # No two MCU keys may share a physical package pad.
    pin_nums = [reg.resolve_pin("ESP32-S31", pin)["pin_num"] for pin in mcu.pins]
    assert len(pin_nums) == len(set(pin_nums))
    u1_pin_nums = [pc.pin_num for conns in mig.nets.values() for pc in conns if pc.designator == "U1"]
    assert len(u1_pin_nums) == len(set(u1_pin_nums))


@pytest.mark.parametrize(
    "source_pins",
    [
        {"GPIO3": "IO_NET", "CHIP_PU": "RST_NET"},
        {"CHIP_PU": "RST_NET", "GPIO3": "IO_NET"},
    ],
)
def test_p2_1_migration_prioritizes_reset_pin_and_never_fakes_pin_num_for_unmapped(
    source_pins: dict[str, str],
) -> None:
    src = _simple_ir("s3_reset_alias_collision", "ESP32-S3", source_pins)
    mig, _ = plan_cross_mcu_migration(src, "ESP32-S31")
    mcu = next(c for c in mig.components if c.designator == mig.mcu_designator)

    # The real reset net must always own target CHIP_PU pin 4, regardless of source pin order.
    assert mcu.pins["CHIP_PU"] == "RST_NET"
    assert mcu.pins["UNMAPPED:GPIO3"] == "IO_NET"
    meta = mig.migration_metadata
    assert meta["preserved_dedicated_pins"]["CHIP_PU"] == "CHIP_PU"
    assert "GPIO3" in meta["unmapped_dedicated_pins"]
    assert "CHIP_PU" not in meta["unmapped_dedicated_pins"]

    rst_conns = [pc for pc in mig.nets["RST_NET"] if pc.designator == "U1"]
    assert rst_conns and rst_conns[0].pin_name == "CHIP_PU" and rst_conns[0].pin_num == "4"
    unmapped_conns = [pc for pc in mig.nets["IO_NET"] if pc.designator == "U1"]
    assert unmapped_conns and unmapped_conns[0].pin_name == "UNMAPPED:GPIO3"
    assert unmapped_conns[0].pin_num == ""


# --------------------------------- P2-2 ------------------------------------
def test_p2_2_firmware_audit_canonicalizes_alias_keyed_truth_and_wired_pins() -> None:
    ir = _simple_ir(
        "s31_alias_fw_audit",
        "ESP32-S31",
        {"GPIO4": "LED_NET", "3V3": "3V3", "GND": "GND"},
        [
            PeripheralBinding(
                designator="U2",
                device_name="LED",
                bus_type="GPIO",
                signal_to_mcu_pin={"A": "GPIO4"},
                signal_to_net={"A": "LED_NET"},
            )
        ],
    )
    for code in (
        "#define PIN_LED_NET 4\n",
        "#define PIN_LED_NET GPIO4\n",
        "#define PIN_LED_NET GPIO0\n",
    ):
        rep = audit_firmware_against_schematic(ir, code, filename="board_pins.h")
        assert not any(i.code == "FW-DRIFT-001" for i in rep.issues), (code, rep.issues)
        assert rep.drift_count == 0
        assert rep.passed is True
        assert rep.matched_count == 1

    # No peripheral truth: alias-keyed wired pin must still count as wired (no false FW-UNWIRED-003).
    unwired_ir = _simple_ir(
        "s31_alias_wired_audit",
        "ESP32-S31",
        {"GPIO4": "SPARE_NET", "3V3": "3V3", "GND": "GND"},
    )
    rep_unwired = audit_firmware_against_schematic(unwired_ir, "#define PIN_SPARE 4\n", filename="board_pins.h")
    assert not any(i.code == "FW-UNWIRED-003" for i in rep_unwired.issues), rep_unwired.issues
    assert rep_unwired.warning_count == 0
    assert rep_unwired.passed is True


# --------------------------------- P2-3 ------------------------------------
def test_p2_3_solver_alias_keyed_reset_and_usb_swap_checks() -> None:
    ir_reset = _simple_ir("s31_alias_reset", "ESP32-S31", {"GPIO3": "GND", "3V3": "3V3", "GND": "GND"})
    chk_reset = check_hardware_conflicts(ir_reset)
    assert chk_reset.flash_health["reset_circuit_status"] == "shorted_gnd"
    assert any(c.code == "PB-RST-010" and c.severity == "CRITICAL" for c in chk_reset.conflicts)

    for dp_key, dm_key in (("GPIO44", "GPIO45"), ("USB_DP", "USB_DM")):
        mcu = ComponentInfo(
            id="1",
            designator="U1",
            device_name="ESP32-S31",
            role="mcu",
            pins={dp_key: "USB_DM_NET", dm_key: "USB_DP_NET", "3V3": "3V3", "GND": "GND"},
        )
        conn = ComponentInfo(
            id="2",
            designator="USB1",
            device_name="USB-C",
            role="connector",
            pins={"D+": "USB_DP_NET", "D-": "USB_DM_NET", "VBUS": "5V", "GND": "GND"},
        )
        ir_usb = SemanticNetlistIR(
            project_name=f"s31_usb_swap_{dp_key}",
            project_path="mem",
            mcu_designator="U1",
            mcu_chip="ESP32-S31",
            components=[mcu, conn],
        )
        chk_usb = check_hardware_conflicts(ir_usb)
        assert any(c.code == "PB-USB-DPDM-019" and c.severity == "CRITICAL" for c in chk_usb.conflicts), (
            dp_key,
            chk_usb.conflicts,
        )


# --------------------------------- P2-4 ------------------------------------
def test_p2_4_esp8266_adc0_uses_esp12f_module_pin_2_and_has_no_duplicate_pad() -> None:
    reg = ChipRegistry()
    esp8266 = reg.resolve("ESP8266")
    assert esp8266 is not None
    pins = esp8266["pins"]
    assert pins["GPIO12"]["pin_num"] == "6"
    assert pins["ADC0"]["pin_num"] == "2"
    assert "ESP-12F" in pins["ADC0"].get("notes", "")
    assert "裸片" not in pins["ADC0"].get("notes", "")
    assert "裸片" not in esp8266.get("notes", "")
    pin_nums = [spec["pin_num"] for spec in pins.values()]
    assert len(pin_nums) == len(set(pin_nums)) == 22


# --------------------------------- P3-1 ------------------------------------
def test_p3_1_eco_duplicate_pad_guard_is_symmetric_for_alias_keyed_ir(tmp_path: Path) -> None:
    reg = ChipRegistry()
    ir_alias = _simple_ir("s31_eco_alias_occupied", "ESP32-S31", {"GPIO4": "LED_NET", "3V3": "3V3", "GND": "GND"})
    ir_canon = _simple_ir("s31_eco_canon_occupied", "ESP32-S31", {"GPIO0": "LED_NET", "3V3": "3V3", "GND": "GND"})
    ir_alias.nets = {
        "LED_NET": [
            PinConnection(
                designator="U1",
                device_name="ESP32-S31",
                pin_num="5",
                pin_name="GPIO4",
                net_name="LED_NET",
            )
        ]
    }
    ir_canon.nets = {
        "LED_NET": [
            PinConnection(
                designator="U1",
                device_name="ESP32-S31",
                pin_num="5",
                pin_name="GPIO0",
                net_name="LED_NET",
            )
        ]
    }

    # Occupied alias GPIO4 (= pad 5) must block canonical target GPIO0.
    acc_alias, rej_alias = validate_proposed_eco_actions(
        ir_alias,
        [{"action_type": "remap_mcu_pin", "target_designator": "U1", "net_name": "LED_NET", "from_pin": "GPIO4", "to_pin": "GPIO0"}],
        registry=reg,
    )
    assert acc_alias == []
    assert any("占用" in r for r in rej_alias), rej_alias

    # Reverse direction: occupied canonical GPIO0 must block alias target GPIO4.
    acc_canon, rej_canon = validate_proposed_eco_actions(
        ir_canon,
        [{"action_type": "remap_mcu_pin", "target_designator": "U1", "net_name": "LED_NET", "from_pin": "GPIO0", "to_pin": "GPIO4"}],
        registry=reg,
    )
    assert acc_canon == []
    assert any("占用" in r for r in rej_canon), rej_canon

    # A genuinely free canonical pin remains accepted.
    acc_free, _ = validate_proposed_eco_actions(
        ir_alias,
        [{"action_type": "remap_mcu_pin", "target_designator": "U1", "net_name": "LED_NET", "from_pin": "GPIO4", "to_pin": "GPIO1"}],
        registry=reg,
    )
    assert len(acc_free) == 1 and acc_free[0].to_pin == "GPIO1"

    # plan_and_apply_nl_eco free-pin list must also exclude canonical pad of an alias-keyed occupied pin.
    captured: dict[str, str] = {}

    def _fake_chat(messages: list[dict[str, str]], **kwargs: object) -> dict[str, object]:
        captured["content"] = messages[-1]["content"]
        return {
            "ok": True,
            "vendor": "mock",
            "model": "mock",
            "content": json.dumps({"summary": "noop", "actions": []}),
        }

    with (
        patch("pinbridge.agents.codesign_agent.parse_eprj3_project", return_value=ir_alias),
        patch("pinbridge.agents.codesign_agent.call_llm_raw_chat", side_effect=_fake_chat),
    ):
        res = plan_and_apply_nl_eco(tmp_path, "noop", apply_changes=False)
    assert res["validated_actions"] == []
    ctx = json.loads(captured["content"].split("当前原理图真值上下文：\n", 1)[1])
    assert "GPIO0" not in ctx["free_safe_mcu_pins"]
    assert "GPIO1" in ctx["free_safe_mcu_pins"]
