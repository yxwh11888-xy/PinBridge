"""Standard JUnit XML hardware CI gate exporter for `pinbridge check --junit <path>`."""
from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from xml.etree.ElementTree import Element, SubElement, tostring

from pinbridge.core.models import CheckReport, ConflictItem, SemanticNetlistIR

# Canonical 20+ deterministic hardware safety rules evaluated by PinBridge L1 solver.
DETERMINISTIC_RULES_CATALOG: tuple[tuple[str, str], ...] = (
    ("PB-STRAP-001", "Strapping / Boot pin pull-down or level conflict"),
    ("PB-I2C-002", "I2C bus pull-up resistor presence and value check"),
    ("PB-DIR-003", "Input-only / direction compatibility check"),
    ("PB-DUP-004", "Duplicate / conflicting peripheral pin assignment check"),
    ("PB-VOLT-005", "GPIO voltage tolerance / high-voltage pull-up check"),
    ("PB-I2C-ADDR-006", "I2C slave address collision check"),
    ("PB-PWR-SHORT-007", "Power rail to GND direct short check"),
    ("PB-PWR-DECAP-008", "Power rail decoupling capacitor check"),
    ("PB-USBC-CC-009", "USB Type-C CC1/CC2 5.1k pull-down compliance"),
    ("PB-RST-010", "MCU Reset / EN pin pull-up and short check"),
    ("PB-UART-SWAP-011", "USB-UART bridge TX/RX crossover check"),
    ("PB-FLASH-PORT-012", "Flash / debug port availability check"),
    ("PB-LDO-VIN-013", "LDO input voltage rating & dropout check"),
    ("PB-LED-CUR-014", "LED current-limiting resistor check"),
    ("PB-AUTODL-FEAS-015", "Auto-download circuit feasibility check"),
    ("PB-CAP-DERATE-016", "MLCC voltage rating derating check"),
    ("PB-LDO-CUR-017", "LDO load current headroom check"),
    ("PB-CH340-V3-018", "CH340 V3 pin 3.3V / 5V wiring check"),
    ("PB-USB-DPDM-019", "USB D+/D- differential pair wiring check"),
    ("PB-BOOT0-FLOAT-020", "STM32 BOOT0 floating / strapping check"),
    ("PB-RSV-001", "Reserved internal Flash/PSRAM pin collision check"),
    ("PB-AF-021", "MCU alternate-function / peripheral bus pin legality check"),
)


def _format_failure_body(item: ConflictItem) -> str:
    lines = [
        f"Rule ID: {item.code}",
        f"Severity: {item.severity}",
        f"Component: {item.designator}",
        f"MCU Pin: {item.mcu_pin or '-'}",
        f"Net: {item.net_name or '-'}",
        f"Detail: {item.detail}",
    ]
    if item.datasheet_ref:
        lines.append(f"Datasheet Ref: {item.datasheet_ref}")
    if item.suggested_eco is not None:
        eco = item.suggested_eco
        fix_parts = [f"{eco.action_type} on {eco.target_designator} (net={eco.net_name})"]
        if eco.from_pin or eco.to_pin:
            fix_parts.append(f"pin {eco.from_pin or '-'} -> {eco.to_pin or '-'}")
        if eco.resistor_value:
            fix_parts.append(f"value={eco.resistor_value}")
        lines.append(f"Fix Suggestion: {'; '.join(fix_parts)} — {eco.rationale}")
    return "\n".join(lines)


def build_check_report_junit_xml(
    report: CheckReport,
    ir: SemanticNetlistIR | None = None,
    elapsed_seconds: float = 0.0,
    strict: bool = False,
) -> str:
    """Serialize a PinBridge CheckReport into a standard JUnit XML string.

    Policy: Only CRITICAL conflicts emit `<failure>` elements by default so JUnit
    failure counts strictly match `pinbridge check` exit code (0 vs 1). Non-critical
    WARNING/INFO findings are preserved inside `<system-out>` and suite `<properties>`.
    Set `strict=True` to escalate warnings into `<failure>` elements as well.
    """
    by_code: dict[str, list[ConflictItem]] = {}
    for conflict in report.conflicts:
        by_code.setdefault(conflict.code, []).append(conflict)

    catalog_codes = {code for code, _ in DETERMINISTIC_RULES_CATALOG}
    extra_codes = sorted(code for code in by_code if code not in catalog_codes)

    testcases_spec: list[tuple[str, str, list[ConflictItem]]] = []
    for code, title in DETERMINISTIC_RULES_CATALOG:
        testcases_spec.append((code, title, by_code.get(code, [])))
    for code in extra_codes:
        items = by_code[code]
        testcases_spec.append((code, items[0].title, items))

    total_tests = 0
    total_failures = 0
    ts_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    testsuites = Element("testsuites")
    suite = SubElement(
        testsuites,
        "testsuite",
        {
            "name": f"PinBridge Hardware Gate ({report.project_name})",
            "tests": "0",
            "failures": "0",
            "errors": "0",
            "skipped": "0",
            "time": f"{elapsed_seconds:.3f}",
            "timestamp": ts_iso,
        },
    )

    props = SubElement(suite, "properties")
    SubElement(props, "property", {"name": "project_name", "value": report.project_name})
    SubElement(props, "property", {"name": "mcu_chip", "value": report.mcu_chip or "BOARD_MODE"})
    SubElement(props, "property", {"name": "passed", "value": str(report.passed).lower()})
    SubElement(props, "property", {"name": "critical_count", "value": str(report.critical_count)})
    SubElement(props, "property", {"name": "warning_count", "value": str(report.warning_count)})
    SubElement(props, "property", {"name": "strict_warnings", "value": str(strict).lower()})
    if ir is not None:
        SubElement(props, "property", {"name": "format_version", "value": ir.format_version})
        SubElement(props, "property", {"name": "component_count", "value": str(len(ir.components))})
        SubElement(props, "property", {"name": "crystal_count", "value": str(len(ir.crystals))})

    for code, title, items in testcases_spec:
        if not items:
            total_tests += 1
            SubElement(
                suite,
                "testcase",
                {
                    "classname": f"pinbridge.rules.{code}",
                    "name": f"{code}: {title}",
                    "time": "0.000",
                },
            )
        else:
            for idx, item in enumerate(items, 1):
                total_tests += 1
                suffix = f" #{idx}" if len(items) > 1 else ""
                tc_name = f"{item.code}{suffix}: {item.designator}/{item.mcu_pin or '-'} ({item.net_name or '-'})"
                tc = SubElement(
                    suite,
                    "testcase",
                    {
                        "classname": f"pinbridge.rules.{item.code}",
                        "name": tc_name,
                        "time": "0.000",
                    },
                )
                is_blocking = item.severity.upper() == "CRITICAL" or strict
                if is_blocking:
                    total_failures += 1
                    fail = SubElement(
                        tc,
                        "failure",
                        {
                            "type": item.severity,
                            "message": f"[{item.severity}] {item.code} ({item.designator}/{item.mcu_pin or '-'}): {item.title}",
                        },
                    )
                    fail.text = _format_failure_body(item)
                else:
                    sys_out = SubElement(tc, "system-out")
                    sys_out.text = (
                        f"[{item.severity}] {item.code} ({item.designator}/{item.mcu_pin or '-'}): {item.title}\n"
                        + _format_failure_body(item)
                    )

    suite.set("tests", str(total_tests))
    suite.set("failures", str(total_failures))
    testsuites.set("tests", str(total_tests))
    testsuites.set("failures", str(total_failures))
    testsuites.set("errors", "0")
    testsuites.set("time", f"{elapsed_seconds:.3f}")

    xml_body = tostring(testsuites, encoding="unicode")
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + xml_body + "\n"


def export_check_report_junit(
    report: CheckReport,
    output_path: str | Path,
    ir: SemanticNetlistIR | None = None,
    elapsed_seconds: float = 0.0,
    strict: bool = False,
) -> Path:
    """Write JUnit XML report to `output_path`, creating parent directories as needed."""
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    xml_str = build_check_report_junit_xml(report, ir=ir, elapsed_seconds=elapsed_seconds, strict=strict)
    out.write_text(xml_str, encoding="utf-8")
    return out
