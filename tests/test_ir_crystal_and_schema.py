"""G1: Crystal/oscillator topology extraction + SemanticNetlistIR JSON Schema validation on all 9 examples."""
from __future__ import annotations

import json
import zipfile
from pathlib import Path
from typing import Any

import pytest

from pinbridge.core.models import SemanticNetlistIR
from pinbridge.eda.eprj3_parser import _parse_frequency_hz, parse_eprj3_project

ROOT = Path(__file__).resolve().parents[1]
SCHEMA_PATH = ROOT / "schemas" / "semantic_netlist_ir.schema.json"
PKG_SCHEMA_PATH = ROOT / "src" / "pinbridge" / "_data" / "schemas" / "semantic_netlist_ir.schema.json"


def _load_schema() -> dict[str, Any]:
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


def _resolve_ref(schema_root: dict[str, Any], ref: str) -> dict[str, Any]:
    assert ref.startswith("#/"), f"unsupported external $ref: {ref}"
    node: Any = schema_root
    for part in ref[2:].split("/"):
        node = node[part]
    return node


def _check_type(inst: Any, expected: str) -> bool:
    if expected == "object":
        return isinstance(inst, dict)
    if expected == "array":
        return isinstance(inst, list)
    if expected == "string":
        return isinstance(inst, str)
    if expected == "boolean":
        return isinstance(inst, bool)
    if expected == "integer":
        return isinstance(inst, int) and not isinstance(inst, bool)
    if expected == "number":
        return isinstance(inst, (int, float)) and not isinstance(inst, bool)
    if expected == "null":
        return inst is None
    return False


def _validate_subset(inst: Any, schema: dict[str, Any], root: dict[str, Any], path: str = "$") -> list[str]:
    """Zero-dependency JSON Schema subset validator (fallback when jsonschema is not installed)."""
    errors: list[str] = []
    if "$ref" in schema:
        return _validate_subset(inst, _resolve_ref(root, schema["$ref"]), root, path)

    for sub in schema.get("anyOf", []):
        if not _validate_subset(inst, sub, root, path):
            return errors
    if "anyOf" in schema:
        errors.append(f"{path}: no anyOf branch matched")
        return errors

    if "type" in schema:
        t = schema["type"]
        types = t if isinstance(t, list) else [t]
        if not any(_check_type(inst, item) for item in types):
            return [f"{path}: expected type {types}, got {type(inst).__name__}"]

    if "enum" in schema and inst not in schema["enum"]:
        errors.append(f"{path}: {inst!r} not in enum {schema['enum']}")
    if isinstance(inst, (int, float)) and not isinstance(inst, bool):
        if "minimum" in schema and inst < schema["minimum"]:
            errors.append(f"{path}: {inst} < minimum {schema['minimum']}")
        if "exclusiveMinimum" in schema and inst <= schema["exclusiveMinimum"]:
            errors.append(f"{path}: {inst} <= exclusiveMinimum {schema['exclusiveMinimum']}")
    if isinstance(inst, str) and "minLength" in schema and len(inst) < schema["minLength"]:
        errors.append(f"{path}: string shorter than minLength {schema['minLength']}")

    if isinstance(inst, dict):
        for req in schema.get("required", []):
            if req not in inst:
                errors.append(f"{path}: missing required key {req!r}")
        props = schema.get("properties", {})
        addl = schema.get("additionalProperties", True)
        for k, v in inst.items():
            if k in props:
                errors.extend(_validate_subset(v, props[k], root, f"{path}.{k}"))
            elif addl is False:
                errors.append(f"{path}: additional property {k!r} not allowed")
            elif isinstance(addl, dict):
                errors.extend(_validate_subset(v, addl, root, f"{path}.{k}"))
    elif isinstance(inst, list):
        if "minItems" in schema and len(inst) < schema["minItems"]:
            errors.append(f"{path}: fewer than minItems {schema['minItems']}")
        if "maxItems" in schema and len(inst) > schema["maxItems"]:
            errors.append(f"{path}: more than maxItems {schema['maxItems']}")
        items = schema.get("items")
        if isinstance(items, dict):
            for i, item in enumerate(inst):
                errors.extend(_validate_subset(item, items, root, f"{path}[{i}]"))
    return errors


def _validate_ir(instance: dict[str, Any], schema: dict[str, Any]) -> list[str]:
    errs = _validate_subset(instance, schema, schema)
    try:
        from jsonschema import Draft202012Validator
    except ImportError:
        return errs
    validator = Draft202012Validator(schema)
    js_errs = [f"{list(e.path)}: {e.message}" for e in validator.iter_errors(instance)]
    # Both validators must agree on validity; return combined diagnostics if either fails.
    return errs + js_errs


def test_schema_file_synced_and_matches_pydantic_fields() -> None:
    assert SCHEMA_PATH.is_file(), "schemas/semantic_netlist_ir.schema.json must exist"
    assert PKG_SCHEMA_PATH.is_file(), "bundled _data/schemas mirror must exist"
    assert SCHEMA_PATH.read_bytes() == PKG_SCHEMA_PATH.read_bytes(), "packaged schema copy drifted from schemas/"
    schema = _load_schema()
    assert schema["$schema"].endswith("2020-12/schema")
    model_fields = set(SemanticNetlistIR.model_fields)
    assert set(schema["properties"]) == model_fields, (
        f"JSON Schema properties and SemanticNetlistIR fields diverged: "
        f"only_schema={set(schema['properties']) - model_fields}, only_model={model_fields - set(schema['properties'])}"
    )
    assert "crystals" in schema["required"]


def test_schema_rejects_invalid_ir() -> None:
    """Anti-rubber-stamp check: schema + validator must reject missing crystals, bad role, and extra props."""
    schema = _load_schema()
    bad1 = {
        "project_name": "x",
        "project_path": ".",
        "format_version": "eprj3",
        "mcu_designator": None,
        "mcu_chip": None,
        "power_rails": [],
        "components": [],
        "nets": {},
        "peripherals": [],
        "pcb_board_size_mm": None,
        "test_points": [],
        "parse_warnings": [],
        "migration_metadata": {},
    }  # missing "crystals"
    assert _validate_ir(bad1, schema), "validator must reject IR missing required crystals field"

    bad1["crystals"] = []
    assert _validate_ir(bad1, schema) == []

    bad2 = json.loads(json.dumps(bad1))
    bad2["components"] = [
        {
            "id": "x",
            "designator": "X1",
            "device_name": "8MHz",
            "value": "8MHz",
            "role": "quantum_chip",
            "pins": {},
            "pcb_x_mm": None,
            "pcb_y_mm": None,
            "pcb_layer": None,
        }
    ]
    assert _validate_ir(bad2, schema), "validator must reject unknown component role enum value"

    bad3 = json.loads(json.dumps(bad1))
    bad3["unexpected_field"] = 1
    assert _validate_ir(bad3, schema), "validator must reject unexpected top-level additionalProperties"


@pytest.mark.parametrize(
    "raw,expected_hz",
    [
        ("8MHz", 8_000_000.0),
        ("32.768kHz", 32768.0),
        ("32.768K", 32768.0),
        ("12M", 12_000_000.0),
        ("32.768", 32768.0),
        ("X322512MSB4SI", None),  # do not guess frequency from opaque vendor MPN digits
        ("50ppm", None),
    ],
)
def test_parse_frequency_hz(raw: str, expected_hz: float | None) -> None:
    hz, _label = _parse_frequency_hz(raw)
    if expected_hz is None:
        assert hz is None
    else:
        assert hz == pytest.approx(expected_hz)


def test_all_builtin_eprj3_projects_validate_against_json_schema() -> None:
    schema = _load_schema()
    eprj3_files = sorted(ROOT.glob("examples/*/*.eprj3"))
    assert len(eprj3_files) == 13, f"expected 13 built-in .eprj3 index files, found {len(eprj3_files)}"
    crystal_boards = 0
    for eprj3 in eprj3_files:
        ir = parse_eprj3_project(eprj3)
        dumped = ir.model_dump(mode="json")
        errors = _validate_ir(dumped, schema)
        assert errors == [], f"{eprj3.parent.name} failed IR JSON Schema validation: {errors[:5]}"
        assert isinstance(dumped["crystals"], list)
        if dumped["crystals"]:
            crystal_boards += 1
        assert dumped["project_name"]
    assert crystal_boards >= 4, f"expected >=4 built-in .eprj3 boards with real crystals, found {crystal_boards}"


def _sym_block(suuid: str, title: str, pins: list[tuple[str, str, int, int]]) -> list[str]:
    lines = [
        f'{{"type":"DOCHEAD","ticket":1}}||{{"docType":"SYMBOL","uuid":"{suuid}"}}|',
        f'{{"type":"META","ticket":2,"id":"META"}}||{{"title":"{title}","docType":2,"tags":[]}}|',
    ]
    t = 3
    for idx, (pnum, pname, x, y) in enumerate(pins, 1):
        pid = f"{suuid}_p{idx}"
        lines.append(f'{{"type":"PIN","ticket":{t},"id":"{pid}"}}||{{"x":{x},"y":{y},"length":10,"rotation":0,"partId":"p1"}}|')
        t += 1
        lines.append(f'{{"type":"ATTR","ticket":{t},"id":"{pid}_n"}}||{{"parentId":"{pid}","key":"Pin Name","value":"{pname}"}}|')
        t += 1
        lines.append(f'{{"type":"ATTR","ticket":{t},"id":"{pid}_no"}}||{{"parentId":"{pid}","key":"Pin Number","value":"{pnum}"}}|')
        t += 1
    return lines


def _net_stub(ticket_start: int, wid: str, x: float, y: float, net_name: str) -> list[str]:
    t = ticket_start
    return [
        f'{{"type":"WIRE","ticket":{t},"id":"{wid}"}}||{{"zIndex":1}}|',
        f'{{"type":"LINE","ticket":{t + 1},"id":"{wid}_l"}}||{{"startX":{x},"startY":{y},"endX":{x + 15},"endY":{y},"lineGroup":"{wid}"}}|',
        f'{{"type":"ATTR","ticket":{t + 2},"id":"{wid}_n"}}||{{"parentId":"{wid}","key":"NET","value":"{net_name}"}}|',
    ]


def _comp_lines(ticket_start: int, cid: str, sym: str, desig: str, dev: str, val: str, x: int, y: int, pin_nets: list[tuple[int, int, str]]) -> list[str]:
    lines = [
        f'{{"type":"COMPONENT","ticket":{ticket_start},"id":"{cid}"}}||{{"x":{x},"y":{y},"rotation":0,"isMirror":false,"partId":"p1","attrs":{{"DeviceName":"{dev}"}}}}|',
        f'{{"type":"ATTR","ticket":{ticket_start + 1},"id":"{cid}_s"}}||{{"parentId":"{cid}","key":"Symbol","value":"{sym}"}}|',
        f'{{"type":"ATTR","ticket":{ticket_start + 2},"id":"{cid}_d"}}||{{"parentId":"{cid}","key":"Designator","value":"{desig}"}}|',
        f'{{"type":"ATTR","ticket":{ticket_start + 3},"id":"{cid}_v"}}||{{"parentId":"{cid}","key":"Value","value":"{val}"}}|',
    ]
    t = ticket_start + 10
    for dx, dy, net in pin_nets:
        lines.extend(_net_stub(t, f"{cid}_{t}", x + dx, y + dy, net))
        t += 10
    return lines


def _build_clock_board_sheet() -> list[str]:
    lines: list[str] = [
        *_sym_block(
            "sym_mcu",
            "STM32F103C8T6",
            [
                ("8", "PD0", 0, 0),
                ("9", "PD1", 0, 20),
                ("3", "PC14", 0, 40),
                ("4", "PC15", 0, 60),
                ("29", "PA8", 0, 80),
                ("24", "VDD", 0, 100),
            ],
        ),
        *_sym_block("sym_xtal2", "CRYSTAL 2P", [("1", "1", 0, 0), ("2", "2", 0, 20)]),
        *_sym_block("sym_osc4", "OSCILLATOR 4P", [("1", "OUT", 0, 0), ("2", "GND", 0, 20), ("3", "VCC", 0, 40), ("4", "OE", 40, 20)]),
        *_sym_block("sym_cap", "CAP", [("1", "1", 0, 0), ("2", "2", 0, 20)]),
        *_sym_block("sym_res", "RES", [("1", "1", 0, 0), ("2", "2", 20, 0)]),
        '{"type":"DOCHEAD","ticket":1}||{"docType":"SCH_PAGE","uuid":"page1"}|',
    ]
    # MCU U1 at (1000, 1000)
    lines.extend(
        _comp_lines(
            100, "u1", "sym_mcu", "U1", "STM32F103C8T6", "STM32F103C8T6", 1000, 1000,
            [(0, 0, "OSC_IN"), (0, 20, "HSE_OUT_MCU"), (0, 40, "LSE_IN"), (0, 60, "LSE_OUT"), (0, 80, "EXT_MCLK"), (0, 100, "3V3")],
        )
    )
    # Y1 8MHz passive HSE crystal: pin 1 direct on OSC_IN, pin 2 via 33R series R10 to PD1; load caps C1/C2 to GND
    lines.extend(_comp_lines(300, "y1", "sym_xtal2", "Y1", "HC-49S 8MHz", "8MHz", 500, 500, [(0, 0, "OSC_IN"), (0, 20, "XTAL_SERIES")]))
    lines.extend(_comp_lines(450, "r10", "sym_res", "R10", "33R", "33R", 600, 520, [(0, 0, "XTAL_SERIES"), (20, 0, "HSE_OUT_MCU")]))
    lines.extend(_comp_lines(600, "c1", "sym_cap", "C1", "18pF C0G", "18pF", 400, 500, [(0, 0, "OSC_IN"), (0, 20, "GND")]))
    lines.extend(_comp_lines(750, "c2", "sym_cap", "C2", "18pF C0G", "18pF", 400, 560, [(0, 0, "XTAL_SERIES"), (0, 20, "GND")]))
    # Y2 32.768kHz LSE crystal on PC14/PC15 with C3/C4 12pF to GND
    lines.extend(_comp_lines(900, "y2", "sym_xtal2", "Y2", "32.768kHz 晶振", "32.768kHz", 500, 700, [(0, 0, "LSE_IN"), (0, 20, "LSE_OUT")]))
    lines.extend(_comp_lines(1050, "c3", "sym_cap", "C3", "12pF", "12pF", 400, 700, [(0, 0, "LSE_IN"), (0, 20, "GND")]))
    lines.extend(_comp_lines(1200, "c4", "sym_cap", "C4", "12pF", "12pF", 400, 760, [(0, 0, "LSE_OUT"), (0, 20, "GND")]))
    # OSC1 25MHz active oscillator module OUT -> EXT_MCLK (PA8), VCC -> 3V3, GND -> GND, OE -> 3V3
    lines.extend(
        _comp_lines(
            1350, "osc1", "sym_osc4", "OSC1", "OSCILLATOR 25MHz 有源晶振", "25MHz", 500, 900,
            [(0, 0, "EXT_MCLK"), (0, 20, "GND"), (0, 40, "3V3"), (40, 20, "3V3")],
        )
    )
    return lines


def test_crystal_and_oscillator_topology_extraction_eprj3_and_epro2(tmp_path: Path) -> None:
    schema = _load_schema()
    lines = _build_clock_board_sheet()

    proj_dir = tmp_path / "clock_board"
    (proj_dir / "sch" / "Schematic1").mkdir(parents=True)
    (proj_dir / "clock_board.eprj3").write_text(json.dumps({"name": "clock_board", "format": "folder"}), encoding="utf-8")
    (proj_dir / "sch" / "Schematic1" / "P1.esch2").write_text("\n".join(lines) + "\n", encoding="utf-8")

    ir = parse_eprj3_project(proj_dir)
    errors = _validate_ir(ir.model_dump(mode="json"), schema)
    assert errors == [], f"clock board IR failed schema validation: {errors}"

    by_desig = {x.designator: x for x in ir.crystals}
    assert set(by_desig) == {"Y1", "Y2", "OSC1"}
    # Component roles also tagged crystal
    comp_roles = {c.designator: c.role for c in ir.components}
    assert comp_roles["Y1"] == comp_roles["Y2"] == comp_roles["OSC1"] == "crystal"

    y1 = by_desig["Y1"]
    assert y1.kind == "crystal"
    assert y1.frequency_hz == pytest.approx(8_000_000.0)
    assert y1.oscillator_domain == "hse"
    assert y1.mcu_pin_map.get("1") == "PD0"
    assert y1.mcu_pin_map.get("2") == "PD1"  # traced through 1-hop series resistor R10
    assert "R10" in y1.series_resistors
    assert set(y1.load_capacitors) == {"C1", "C2"}
    assert set(y1.load_capacitance_values) == {"18pF"}

    y2 = by_desig["Y2"]
    assert y2.kind == "crystal"
    assert y2.frequency_hz == pytest.approx(32768.0)
    assert y2.oscillator_domain == "lse"
    assert y2.mcu_pin_map.get("1") == "PC14"
    assert y2.mcu_pin_map.get("2") == "PC15"
    assert set(y2.load_capacitors) == {"C3", "C4"}

    osc1 = by_desig["OSC1"]
    assert osc1.kind == "oscillator"
    assert osc1.frequency_hz == pytest.approx(25_000_000.0)
    assert osc1.oscillator_domain == "clock_in"
    assert osc1.mcu_pin_map.get("OUT") == "PA8"
    # Power pins recorded in pin_nets but never misreported as MCU signal pins
    assert "VCC" in osc1.pin_nets and "VCC" not in osc1.mcu_pin_map

    # Also pack into a V3 .epro2 (.epru inside zip) archive to verify identical crystal extraction + schema validity
    epro2_path = tmp_path / "clock_board.epro2"
    with zipfile.ZipFile(epro2_path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("project2.json", json.dumps({"title": "clock_board_epro2"}))
        zf.writestr("board.epru", "\n".join(lines) + "\n")
    ir_epro2 = parse_eprj3_project(epro2_path)
    assert _validate_ir(ir_epro2.model_dump(mode="json"), schema) == []
    epro2_crystals = {x.designator: x for x in ir_epro2.crystals}
    assert set(epro2_crystals) == {"Y1", "Y2", "OSC1"}
    assert epro2_crystals["Y1"].mcu_pin_map == y1.mcu_pin_map
    assert epro2_crystals["Y1"].series_resistors == ["R10"]


def test_pure_python_fallback_matches_jsonschema_library_on_all_examples() -> None:
    """Ensure fallback validator is not weaker than jsonschema for our schema constructs."""
    jsonschema = pytest.importorskip("jsonschema")
    schema = _load_schema()
    validator = jsonschema.Draft202012Validator(schema)
    for eprj3 in sorted(ROOT.glob("examples/*/*.eprj3")):
        dumped = parse_eprj3_project(eprj3).model_dump(mode="json")
        lib_ok = not list(validator.iter_errors(dumped))
        sub_errs = _validate_subset(dumped, schema, schema)
        assert lib_ok and not sub_errs, f"{eprj3.name}: lib_ok={lib_ok}, sub_errs={sub_errs[:3]}"
