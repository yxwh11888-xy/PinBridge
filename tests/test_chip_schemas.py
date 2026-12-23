"""Validate all 17 chip constraint JSON files against chips/_schema.json and keep bundled data in sync."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pinbridge.core.chips import normalize_family

ROOT = Path(__file__).resolve().parents[1]
CHIPS_DIR = ROOT / "chips"
DATA_CHIPS_DIR = ROOT / "src" / "pinbridge" / "_data" / "chips"


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _validate_chip_against_schema(chip: Any, schema: dict[str, Any], filename: str) -> None:
    assert isinstance(chip, dict), f"{filename}: chip JSON must be an object"
    for key in schema["required"]:
        assert key in chip, f"{filename}: missing required top-level field {key!r}"

    props = schema["properties"]
    assert isinstance(chip["chip_id"], str) and chip["chip_id"].strip(), f"{filename}: invalid chip_id"
    assert isinstance(chip["aliases"], list) and chip["aliases"], f"{filename}: aliases must be a non-empty list"
    assert all(isinstance(a, str) and a.strip() for a in chip["aliases"]), f"{filename}: aliases must be strings"
    assert chip["family"] in props["family"]["enum"], f"{filename}: family {chip['family']!r} not in schema enum"
    for numeric_key in ("vdd_nominal", "vdd_max"):
        assert isinstance(chip[numeric_key], (int, float)) and not isinstance(chip[numeric_key], bool), (
            f"{filename}: {numeric_key} must be a number"
        )
    if "datasheet_ref" in chip:
        assert isinstance(chip["datasheet_ref"], str), f"{filename}: datasheet_ref must be a string"
    if "notes" in chip:
        assert isinstance(chip["notes"], str), f"{filename}: notes must be a string"
    if "package_notes" in chip:
        assert isinstance(chip["package_notes"], str), f"{filename}: package_notes must be a string"
    if "parse_only" in chip:
        assert isinstance(chip["parse_only"], bool), f"{filename}: parse_only must be bool"

    pio = chip["platformio"]
    assert isinstance(pio, dict), f"{filename}: platformio must be an object"
    for key in props["platformio"]["required"]:
        assert key in pio, f"{filename}: platformio missing {key!r}"
        assert isinstance(pio[key], str) and pio[key].strip(), f"{filename}: platformio.{key} must be a non-empty string"

    pins = chip["pins"]
    assert isinstance(pins, dict) and pins, f"{filename}: pins must be a non-empty object"
    if "shared_peripheral_blocks" in chip:
        blocks = chip["shared_peripheral_blocks"]
        assert isinstance(blocks, dict), f"{filename}: shared_peripheral_blocks must be an object"
        assert all(isinstance(k, str) and isinstance(v, str) for k, v in blocks.items()), (
            f"{filename}: shared_peripheral_blocks keys/values must be strings"
        )
    if "board_pin_map" in chip:
        bpm = chip["board_pin_map"]
        assert isinstance(bpm, dict), f"{filename}: board_pin_map must be an object"
        for board, mapping in bpm.items():
            assert isinstance(board, str) and isinstance(mapping, dict), f"{filename}: invalid board_pin_map"
            for pin_name, macro in mapping.items():
                assert isinstance(pin_name, str) and pin_name in pins, (
                    f"{filename}: board_pin_map[{board}] references unknown pin {pin_name!r}"
                )
                assert isinstance(macro, str) and macro, f"{filename}: board_pin_map[{board}][{pin_name}] must be string"
    if "bus_remap_variants" in chip:
        variants = chip["bus_remap_variants"]
        assert isinstance(variants, dict), f"{filename}: bus_remap_variants must be an object"
        for bus_type, instances in variants.items():
            assert isinstance(bus_type, str) and isinstance(instances, dict), f"{filename}: invalid bus_remap_variants"
            for instance, variant_list in instances.items():
                assert isinstance(instance, str) and isinstance(variant_list, list) and variant_list, (
                    f"{filename}: bus_remap_variants[{bus_type}][{instance}] must be a non-empty list"
                )
                for variant in variant_list:
                    assert isinstance(variant, dict) and variant, f"{filename}: invalid remap variant"
                    for role, pin_name in variant.items():
                        assert isinstance(role, str) and isinstance(pin_name, str) and pin_name in pins, (
                            f"{filename}: bus_remap_variants[{bus_type}][{instance}] references unknown pin {pin_name!r}"
                        )
    if "bus_roles" in chip:
        bus_roles = chip["bus_roles"]
        assert isinstance(bus_roles, dict), f"{filename}: bus_roles must be an object"
        for bus_type, instances in bus_roles.items():
            assert isinstance(bus_type, str) and bus_type, f"{filename}: invalid bus_roles key"
            assert isinstance(instances, dict) and instances, f"{filename}: bus_roles[{bus_type}] must be non-empty"
            for instance, roles in instances.items():
                assert isinstance(instance, str) and instance, f"{filename}: invalid instance name"
                assert isinstance(roles, dict) and roles, f"{filename}: bus_roles[{bus_type}][{instance}] must be non-empty"
                for role, pin_list in roles.items():
                    assert isinstance(role, str) and role, f"{filename}: invalid role name"
                    assert isinstance(pin_list, list) and pin_list, (
                        f"{filename}: bus_roles[{bus_type}][{instance}][{role}] must be a non-empty list"
                    )
                    for pin_name in pin_list:
                        assert isinstance(pin_name, str) and pin_name in pins, (
                            f"{filename}: bus_roles[{bus_type}][{instance}][{role}] references unknown pin {pin_name!r}"
                        )
    pin_schema = props["pins"]["additionalProperties"]
    pin_props = pin_schema["properties"]
    for pin_name, spec in pins.items():
        assert isinstance(pin_name, str) and pin_name, f"{filename}: invalid pin name"
        assert isinstance(spec, dict), f"{filename}: pin {pin_name} spec must be an object"
        for key in pin_schema["required"]:
            assert key in spec, f"{filename}: pin {pin_name} missing {key!r}"
        assert isinstance(spec["functions"], list) and spec["functions"], (
            f"{filename}: pin {pin_name} functions must be a non-empty list"
        )
        assert all(isinstance(f, str) and f for f in spec["functions"]), (
            f"{filename}: pin {pin_name} functions must be strings"
        )
        assert spec["direction"] in pin_props["direction"]["enum"], (
            f"{filename}: pin {pin_name} invalid direction {spec['direction']!r}"
        )
        if "pin_num" in spec:
            assert isinstance(spec["pin_num"], str), f"{filename}: pin {pin_name} pin_num must be a string"
        if "strapping" in spec:
            assert isinstance(spec["strapping"], bool), f"{filename}: pin {pin_name} strapping must be bool"
        if "five_volt_tolerant" in spec:
            assert isinstance(spec["five_volt_tolerant"], bool), (
                f"{filename}: pin {pin_name} five_volt_tolerant must be bool"
            )
        if "max_ma" in spec:
            assert isinstance(spec["max_ma"], (int, float)) and not isinstance(spec["max_ma"], bool), (
                f"{filename}: pin {pin_name} max_ma must be a number"
            )
        if "board_reserved" in spec:
            assert isinstance(spec["board_reserved"], list) and all(isinstance(b, str) for b in spec["board_reserved"]), (
                f"{filename}: pin {pin_name} board_reserved must be a list of strings"
            )
        if "strapping_forbidden_pull" in spec:
            assert spec["strapping_forbidden_pull"] in pin_props["strapping_forbidden_pull"]["enum"], (
                f"{filename}: pin {pin_name} invalid strapping_forbidden_pull"
            )
        for text_key in ("strapping_rule", "reserved_reason", "notes"):
            if text_key in spec:
                assert isinstance(spec[text_key], str), f"{filename}: pin {pin_name} {text_key} must be a string"


def test_all_17_chip_jsons_validate_against_schema() -> None:
    schema = _load_json(CHIPS_DIR / "_schema.json")
    expected_families = {"esp32", "esp8266", "stm32", "stm32f4", "ch32v", "rp2040", "nrf52", "other"}
    assert set(schema["properties"]["family"]["enum"]) == expected_families

    chip_files = sorted(p for p in CHIPS_DIR.glob("*.json") if p.name != "_schema.json")
    assert len(chip_files) == 17, f"expected 17 chip JSON files, found {len(chip_files)}"

    seen_ids: set[str] = set()
    for fp in chip_files:
        chip = _load_json(fp)
        _validate_chip_against_schema(chip, schema, fp.name)
        assert chip["chip_id"] not in seen_ids, f"duplicate chip_id {chip['chip_id']}"
        seen_ids.add(chip["chip_id"])


def test_repo_chips_and_bundled_data_chips_stay_identical() -> None:
    repo_files = sorted(p.name for p in CHIPS_DIR.glob("*.json"))
    data_files = sorted(p.name for p in DATA_CHIPS_DIR.glob("*.json"))
    assert repo_files == data_files, "chips/ and src/pinbridge/_data/chips/ file lists differ"
    for name in repo_files:
        assert (CHIPS_DIR / name).read_bytes() == (DATA_CHIPS_DIR / name).read_bytes(), (
            f"chips/{name} and src/pinbridge/_data/chips/{name} differ; copy the canonical file to both locations"
        )


def test_family_normalization_maps_all_actual_families_to_supported_branches() -> None:
    assert normalize_family("stm32f4") == "stm32"
    assert normalize_family("stm32") == "stm32"
    assert normalize_family("gd32") == "stm32"
    assert normalize_family("esp8266") == "esp32"
    assert normalize_family("esp32") == "esp32"
    assert normalize_family("ch32v") == "ch32v"
    assert normalize_family("ch32") == "ch32v"
    assert normalize_family("rp2040") == "rp2040"
    assert normalize_family("nrf52") == "nrf52"
    assert normalize_family("other") == "other"
