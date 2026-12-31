"""10-AH Sprint Step 1 tests:
- G1 100% achieved: 4 new complex .eprj3 boards with standalone crystal oscillators & zero false positives
- Hardware CI JUnit XML export (`pinbridge check --junit <path>`) + `--version`
- Studio `/api/health` endpoint
- Upgraded `.eext` v0.5.0 multi-port discovery (`8765..8772`) + `showConnectionStatus`
"""
from __future__ import annotations

import json
import shutil
import subprocess
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from pinbridge import __version__
from pinbridge.agents.firmware_gen import generate_firmware_project
from pinbridge.cli import app as cli_app
from pinbridge.core.junit_report import build_check_report_junit_xml
from pinbridge.core.models import CheckReport, ConflictItem
from pinbridge.core.solver import check_hardware_conflicts
from pinbridge.eda.eprj3_parser import parse_eprj3_project
from pinbridge.studio.app import app as studio_app

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"
runner = CliRunner()


def test_cli_version_option() -> None:
    res = runner.invoke(cli_app, ["--version"])
    assert res.exit_code == 0
    assert f"pinbridge {__version__}" in res.stdout


def test_g1_four_new_complex_eprj3_boards_crystals_and_zero_false_positives(tmp_path: Path) -> None:
    # Board 1: STM32F103C8T6 industrial node (8MHz HSE + 32.768kHz LSE)
    ir_stm = parse_eprj3_project(EXAMPLES / "stm32f103_industrial_node")
    assert ir_stm.mcu_chip == "STM32F103C8T6"
    stm_xtals = {c.designator: c for c in ir_stm.crystals}
    assert set(stm_xtals) == {"Y1", "Y2"}
    assert stm_xtals["Y1"].frequency_hz == pytest.approx(8_000_000.0)
    assert stm_xtals["Y1"].oscillator_domain == "hse"
    assert set(stm_xtals["Y1"].load_capacitors) == {"C1", "C2"}
    assert stm_xtals["Y2"].frequency_hz == pytest.approx(32768.0)
    assert stm_xtals["Y2"].oscillator_domain == "lse"
    assert set(stm_xtals["Y2"].load_capacitors) == {"C3", "C4"}
    rep_stm = check_hardware_conflicts(ir_stm)
    assert rep_stm.passed and rep_stm.critical_count == 0 and rep_stm.warning_count == 0

    # Board 2: ESP32-S3 AI voice devkit (32.768kHz RTC crystal)
    ir_s3 = parse_eprj3_project(EXAMPLES / "esp32s3_ai_voice_devkit")
    assert ir_s3.mcu_chip == "ESP32-S3"
    assert len(ir_s3.crystals) == 1
    assert ir_s3.crystals[0].frequency_hz == pytest.approx(32768.0)
    assert set(ir_s3.crystals[0].load_capacitors) == {"C1", "C2"}
    rep_s3 = check_hardware_conflicts(ir_s3)
    assert rep_s3.passed and rep_s3.critical_count == 0 and rep_s3.warning_count == 0

    # Board 3: RP2040 USB bridge (12MHz crystal + 1-hop damping resistor R9)
    ir_rp = parse_eprj3_project(EXAMPLES / "rp2040_usb_bridge")
    assert ir_rp.mcu_chip == "RP2040"
    assert len(ir_rp.crystals) == 1
    assert ir_rp.crystals[0].frequency_hz == pytest.approx(12_000_000.0)
    assert "R9" in ir_rp.crystals[0].series_resistors
    assert ir_rp.crystals[0].mcu_pin_map.get("1") == "XIN"
    assert ir_rp.crystals[0].mcu_pin_map.get("2") == "XOUT"
    rep_rp = check_hardware_conflicts(ir_rp)
    assert rep_rp.passed and rep_rp.critical_count == 0 and rep_rp.warning_count == 0

    # Verify firmware generation succeeds on all 3 clean complex boards
    for name, ir in [
        ("stm32f103_industrial_node", ir_stm),
        ("esp32s3_ai_voice_devkit", ir_s3),
        ("rp2040_usb_bridge", ir_rp),
    ]:
        fw = generate_firmware_project(ir, tmp_path / name, run_compile=False)
        assert len(fw.generated_files) >= 8

    # Board 4: AI-drawn broken complex board (3 classic traps caught deterministically)
    ir_brk = parse_eprj3_project(EXAMPLES / "ai_drawn_broken_complex_board")
    assert ir_brk.mcu_chip == "ESP32-S3"
    assert len(ir_brk.crystals) == 1
    rep_brk = check_hardware_conflicts(ir_brk)
    assert not rep_brk.passed
    assert rep_brk.critical_count == 3
    codes = {c.code for c in rep_brk.conflicts}
    assert codes == {"PB-STRAP-001", "PB-USBC-CC-009", "PB-UART-SWAP-011"}


def test_junit_export_clean_and_faulty_boards(tmp_path: Path) -> None:
    clean_xml = tmp_path / "clean_junit.xml"
    res_clean = runner.invoke(
        cli_app,
        ["check", str(EXAMPLES / "stm32f103_industrial_node"), "--junit", str(clean_xml)],
    )
    assert res_clean.exit_code == 0, res_clean.stdout
    assert clean_xml.is_file()
    tree_clean = ET.parse(clean_xml)
    root_clean = tree_clean.getroot()
    assert root_clean.tag == "testsuites"
    assert int(root_clean.attrib["failures"]) == 0
    assert int(root_clean.attrib["tests"]) >= 20
    suites_clean = root_clean.findall("testsuite")
    assert len(suites_clean) == 1
    assert len(suites_clean[0].findall("testcase")) == int(root_clean.attrib["tests"])
    assert len(suites_clean[0].findall(".//failure")) == 0

    fault_xml = tmp_path / "fault_junit.xml"
    res_fault = runner.invoke(
        cli_app,
        ["check", str(EXAMPLES / "ai_drawn_broken_complex_board"), "--junit", str(fault_xml)],
    )
    assert res_fault.exit_code == 1
    assert fault_xml.is_file()
    tree_fault = ET.parse(fault_xml)
    root_fault = tree_fault.getroot()
    assert root_fault.tag == "testsuites"
    assert int(root_fault.attrib["failures"]) == 3
    failures = root_fault.findall(".//failure")
    assert len(failures) == 3
    combined = "\n".join((f.attrib.get("message", "") + "\n" + (f.text or "")) for f in failures)
    for expected_code in ("PB-STRAP-001", "PB-USBC-CC-009", "PB-UART-SWAP-011"):
        assert expected_code in combined
    assert "Severity: CRITICAL" in combined
    assert "Fix Suggestion:" in combined


def test_studio_api_health_endpoint() -> None:
    client = TestClient(studio_app)
    resp = client.get("/api/health")
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert data["service"] == "pinbridge-studio"
    assert data["version"] == __version__


def test_eext_v050_multiport_discovery_and_archive(tmp_path: Path) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")

    ext_js = ROOT / "extensions" / "lceda-pro-extension" / "dist" / "index.js"
    ext_manifest = json.loads((ROOT / "extensions" / "lceda-pro-extension" / "extension.json").read_text(encoding="utf-8"))
    assert ext_manifest["version"] == __version__

    script = f"""
const ext = require({json.dumps(str(ext_js))});
(async () => {{
  const opened = [];
  const dialogs = [];
  const toasts = [];
  const probedUrls = [];
  global.eda = {{
    sys_ClientUrl: {{
      request: async (url) => {{
        probedUrls.push(url);
        if (url === 'http://127.0.0.1:8765/api/health') {{
          // Unrelated service on 8765 returning HTTP 200 / generic version MUST be rejected
          return JSON.stringify({{ status: 200, ok: true, service: 'other-app', version: '9.9.9' }});
        }}
        if (url === 'http://127.0.0.1:8765/api/overview') {{
          return JSON.stringify({{ version: '9.9.9', hello: 'world' }});
        }}
        if (url === 'http://127.0.0.1:8767/api/health') {{
          return JSON.stringify({{ ok: true, service: 'pinbridge-studio', version: '{__version__}' }});
        }}
        throw new Error('ECONNREFUSED');
      }}
    }},
    dmt_Project: {{
      getCurrentProjectInfo: async () => ({{ path: 'E:/demo/stm32f103_industrial_node' }})
    }},
    sys_Window: {{ open: (u) => opened.push(u) }},
    sys_Dialog: {{ showInformationMessage: (m, t) => dialogs.push({{ m, t }}) }},
    sys_Message: {{ showToastMessage: (m) => toasts.push(m) }},
  }};
  global.fetch = async (url) => {{
    if (url.startsWith('http://127.0.0.1:8766/')) {{
      // Another unrelated service returning fetch res.ok=true with non-PinBridge JSON MUST be rejected
      return {{ ok: true, json: async () => ({{ status: 200, ok: true, service: 'unrelated-vite' }}) }};
    }}
    throw new Error('ECONNREFUSED');
  }};

  const found = await ext._discoverStudioBase();
  if (!found || found.port !== 8767 || found.base !== 'http://127.0.0.1:8767') {{
    throw new Error('expected auto-discovery on port 8767, got: ' + JSON.stringify(found));
  }}

  const st = await ext.showConnectionStatus();
  if (!st.connected || st.port !== 8767) {{
    throw new Error('expected connected status on 8767');
  }}
  if (dialogs.length === 0 || !dialogs[0].m.includes('8767')) {{
    throw new Error('expected status dialog mentioning 8767');
  }}

  await ext.inspectCurrentProject();
  if (opened.length !== 1 || !opened[0].startsWith('http://127.0.0.1:8767/?from=extension&project=')) {{
    throw new Error('expected Studio launch on discovered port 8767, got: ' + JSON.stringify(opened));
  }}

  console.log('MULTIPORT_OK');
}})().catch((e) => {{ console.error(e && e.stack || e); process.exit(1); }});
"""
    js_path = tmp_path / "test_multiport.js"
    js_path.write_text(script, encoding="utf-8")
    run = subprocess.run([node, str(js_path)], capture_output=True, text=True, timeout=20, check=False)
    assert run.returncode == 0, f"stdout={run.stdout}\nstderr={run.stderr}"
    assert "MULTIPORT_OK" in run.stdout

    eext_path = ROOT / "extensions" / f"pinbridge-lceda-extension-v{__version__}.eext"
    assert eext_path.is_file()
    with zipfile.ZipFile(eext_path) as zf:
        manifest_in_zip = json.loads(zf.read("extension.json").decode("utf-8"))
        assert manifest_in_zip["version"] == __version__
        assert zf.read("dist/index.js").replace(b"\r\n", b"\n") == ext_js.read_bytes().replace(b"\r\n", b"\n")


def test_junit_warning_vs_critical_policy() -> None:
    warn_item = ConflictItem(
        code="PB-PWR-DECAP-008",
        severity="WARNING",
        title="Missing local 100nF decoupling cap near U2",
        designator="U2",
        mcu_pin="VDD",
        net_name="3V3",
        detail="Add 100nF X7R decoupling capacitor close to U2 VDD pin.",
    )
    rep = CheckReport(
        project_name="warn_only_board",
        mcu_chip="ESP32-S3",
        passed=True,
        critical_count=0,
        warning_count=1,
        conflicts=[warn_item],
        eco_plan=[],
        summary="PASS with 1 warning",
    )
    xml_default = build_check_report_junit_xml(rep, elapsed_seconds=0.12)
    root_default = ET.fromstring(xml_default)
    assert int(root_default.attrib["failures"]) == 0
    assert len(root_default.findall(".//failure")) == 0
    sys_outs = root_default.findall(".//system-out")
    assert len(sys_outs) == 1
    assert "PB-PWR-DECAP-008" in (sys_outs[0].text or "")
    assert "[WARNING]" in (sys_outs[0].text or "")

    xml_strict = build_check_report_junit_xml(rep, elapsed_seconds=0.12, strict=True)
    root_strict = ET.fromstring(xml_strict)
    assert int(root_strict.attrib["failures"]) == 1
    assert len(root_strict.findall(".//failure")) == 1


def test_release_workflow_wires_workflow_dispatch_tag_name() -> None:
    wf = (ROOT / ".github" / "workflows" / "release-bundles.yml").read_text(encoding="utf-8")
    assert "github.event_name == 'workflow_dispatch' && inputs.tag_name != ''" in wf
    assert "tag_name: ${{ github.event_name == 'workflow_dispatch' && inputs.tag_name || github.ref_name }}" in wf
