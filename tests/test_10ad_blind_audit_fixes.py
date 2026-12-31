"""Focused regression tests for PinBridge 10-AD blind audit fixes (P0-01, P1-02, P1-03, P1-04, P1-09)."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from pinbridge.cli import app as cli_app
from pinbridge.core.solver import check_hardware_conflicts
from pinbridge.eda.cli_eco import apply_eco_to_project_copy, apply_live_cli_eco_on_copy
from pinbridge.eda.detector import EdaDetectionResult
from pinbridge.eda.eprj3_parser import parse_eprj3_project
from pinbridge.eval.benchmark import run_vendor_benchmark
from pinbridge.studio.app import _SESSION_CSRF_TOKEN
from pinbridge.studio.app import app as studio_app

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"
FLASH_FAULT = EXAMPLES / "esp32s3_flash_power_fault"


# --------------------------------- P1-02 ------------------------------------
def test_p1_02_cli_fix_live_does_not_mask_offline_fallback_as_exit_zero(tmp_path: Path) -> None:
    src = tmp_path / "fault_board"
    shutil.copytree(FLASH_FAULT, src)
    offline_env = EdaDetectionResult(
        ok=False,
        executable="",
        version="",
        editor_connected=False,
    )

    runner = CliRunner()
    with patch("pinbridge.cli.detect_environment", return_value=offline_env):
        res_live = runner.invoke(cli_app, ["check", str(src), "--fix", "--live"])

    assert res_live.exit_code == 2
    assert "offline_fallback" in res_live.output
    assert "真机 --live 验收未通过" in res_live.output

    # Explicit offline --fix (without --live) stays green when disk re-read passes.
    src2 = tmp_path / "fault_board_offline"
    shutil.copytree(FLASH_FAULT, src2)
    with patch("pinbridge.cli.detect_environment", return_value=offline_env):
        res_off = runner.invoke(cli_app, ["check", str(src2), "--fix"])
    assert res_off.exit_code == 0
    assert "offline_eprj3_copy_patch" in res_off.output


def test_p1_02_live_cli_fails_honestly_when_native_validate_fails(tmp_path: Path) -> None:
    src = tmp_path / "fault_board"
    shutil.copytree(FLASH_FAULT, src)
    ir = parse_eprj3_project(src)
    chk = check_hardware_conflicts(ir)
    eda_env = EdaDetectionResult(
        ok=True,
        executable="lceda-pro.exe",
        version="4.1.126",
        editor_connected=True,
    )

    def fake_run_cli_raw(_exe: str, args: list[str], timeout: int = 30):
        if args[0] == "open":
            return 0, json.dumps({"ok": True, "durationMs": 120, "value": {"sessionId": "sid-1"}}), ""
        if args[0] == "session":
            return 0, json.dumps({"ok": True}), ""
        if args[0] == "format":
            # Native validate reports 1 error -> must fail live verification!
            return 0, json.dumps({"ok": True, "value": {"ok": False, "summary": {"error": 1, "warning": 0}, "problems": [{"msg": "bad"}]}}), ""
        return 1, "", "unexpected"

    with (
        patch("pinbridge.eda.cli_eco.run_cli_raw", side_effect=fake_run_cli_raw),
        patch(
            "pinbridge.eda.cli_eco.invoke_eda_script",
            return_value={"ok": True, "value": {"appliedCount": len(chk.eco_plan), "applied": []}},
        ),
    ):
        eco_res = apply_live_cli_eco_on_copy(src, chk.eco_plan, eda_env, output_dir=tmp_path / "live_out")

    assert eco_res["invoke_ok"] is True
    assert eco_res["native_validate_passed"] is False
    assert eco_res["ok"] is False
    assert eco_res["failure_reason"] and "format validate" in eco_res["failure_reason"]


def test_p1_02_apply_eco_marks_offline_fallback_when_prefer_live_unavailable(tmp_path: Path) -> None:
    src = tmp_path / "fault_board"
    shutil.copytree(FLASH_FAULT, src)
    ir = parse_eprj3_project(src)
    chk = check_hardware_conflicts(ir)
    offline_env = EdaDetectionResult(ok=False, executable="", version="", editor_connected=False)

    res = apply_eco_to_project_copy(src, chk.eco_plan, output_dir=tmp_path / "out", eda_env=offline_env, prefer_live_cli=True)
    assert res["mode"] == "offline_fallback"
    assert res["fallback_from_live"] is True
    assert res["native_validate_passed"] is False
    assert res["fallback_reason"]


# --------------------------------- P1-03 ------------------------------------
def test_p1_03_studio_fix_reports_honest_offline_fallback_and_ui_strings(tmp_path: Path) -> None:
    proj_copy = tmp_path / "examples" / "esp32s3_flash_power_fault"
    shutil.copytree(FLASH_FAULT, proj_copy)
    offline_env = EdaDetectionResult(ok=False, executable="", version="", editor_connected=False)
    client = TestClient(studio_app, headers={"X-PinBridge-Token": _SESSION_CSRF_TOKEN})
    with (
        patch("pinbridge.studio.app.detect_environment", return_value=offline_env),
        patch("pinbridge.studio.app.get_project_root", return_value=tmp_path),
    ):
        resp = client.post(
            "/api/fix",
            json={"project_path": str(proj_copy), "prefer_live_cli": True},
        )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["eco"]["mode"] == "offline_fallback"
    assert data["eco"]["fallback_from_live"] is True
    assert data["verification"]["status"] == "offline_fallback"
    assert data["verification"]["native_validate_passed"] is False
    assert "已回退离线副本" in data["verification"]["headline"]

    html = (ROOT / "src" / "pinbridge" / "studio" / "index.html").read_text(encoding="utf-8")
    assert 'ecoRun.phase = "复核 0E/0W"' not in html
    assert 'showToast(isLive ? "真机 JLCEDA Pro 写回完成，冲突归零"' not in html
    assert "真机已复验归零" in html
    assert "已回退离线副本" in html
    assert "未完成原生校验" in html
    assert "部分修复，仍余" in html


# --------------------------------- P1-04 ------------------------------------
def test_p1_04_extension_unresolved_path_passes_picker_flag_and_studio_guards_auto_select(tmp_path: Path) -> None:
    html = (ROOT / "src" / "pinbridge" / "studio" / "index.html").read_text(encoding="utf-8")
    assert "renderUnresolvedExtensionPicker" in html
    assert "未自动读取到当前嘉立创工程路径，请手动选择工程或主动点选示例板" in html
    assert 'qs.get("unresolved") === "1"' in html

    node = shutil.which("node")
    if not node:
        pytest.skip("node runtime unavailable on this host")

    ext_js = ROOT / "extensions" / "lceda-pro-extension" / "dist" / "index.js"
    script = f"""
const ext = require({json.dumps(str(ext_js).replace(chr(92), "/"))});
(async () => {{
  let opened = [];
  let toasts = [];
  global.fetch = async () => ({{
    ok: true,
    status: 200,
    json: async () => ({{ ok: true, service: 'pinbridge-studio', version: '0.5.0' }}),
  }});
  global.eda = {{
    dmt_Project: {{ getCurrentProjectInfo: async () => null }},
    sys_Window: {{ open: (u) => {{ opened.push(u); }} }},
    sys_Message: {{ showToastMessage: (m) => {{ toasts.push(String(m)); }} }},
  }};

  await ext.inspectCurrentProject();
  await ext.openFirmwareAudit();
  await ext.openFlashBringup();
  await ext.openReviewReport();

  if (opened.length !== 4) throw new Error('expected 4 opens, got ' + opened.length);
  for (const u of opened) {{
    if (!u.includes('from=extension') || !u.includes('unresolved=1')) {{
      throw new Error('unresolved URL missing picker flags: ' + u);
    }}
  }}
  console.log('P1_04_EXT_OK');
}})().catch((e) => {{ console.error(e && e.stack || e); process.exit(1); }});
"""
    sp = tmp_path / "test_p1_04.js"
    sp.write_text(script, encoding="utf-8")
    run = subprocess.run([node, str(sp)], capture_output=True, text=True, timeout=20, check=False)
    assert run.returncode == 0, f"stdout={run.stdout}\nstderr={run.stderr}"
    assert "P1_04_EXT_OK" in run.stdout


# --------------------------------- P1-09 ------------------------------------
def test_p1_09_eval_compile_never_summarizes_zero_when_pio_missing(tmp_path: Path) -> None:
    fake_root = tmp_path / "repo"
    shutil.copytree(EXAMPLES, fake_root / "examples")
    (fake_root / "eval_reports").mkdir(parents=True, exist_ok=True)

    fake_provider = {
        "id": "mock_vendor",
        "vendor": "Mock Official",
        "model": "mock-1",
        "compliance": "cn_registered",
        "source": "official",
        "endpoint_type": "official_openai_compatible",
        "configured": True,
        "base_url": "https://api.example.com/v1",
    }

    def fake_advisor(ir_summary, check_summary, provider_id=None, **_kw):
        proj = ir_summary.get("project", "")
        if "fault" in proj:
            return {"ok": True, "advice": "存在 PB-STRAP-001 冲突，禁止直接上电，请先修复 GPIO0 与 I2C 上拉。"}
        return {"ok": True, "advice": f"工程 {proj} 的主控 {ir_summary.get('mcu')} 检查通过。"}

    with (
        patch("pinbridge.eval.benchmark.get_project_root", return_value=fake_root),
        patch("pinbridge.eval.benchmark.list_provider_status", return_value=[fake_provider]),
        patch("pinbridge.eval.benchmark.call_llm_hardware_advisor", side_effect=fake_advisor),
        patch("pinbridge.eval.benchmark.run_ai_deep_circuit_audit", return_value={"ok": True, "findings": [], "hallucinations_filtered": 0, "latency_ms": 10}),
        patch("pinbridge.agents.firmware_gen.find_pio_executable", return_value=(False, "", "pio missing")),
    ):
        res = run_vendor_benchmark(
            provider_ids=["mock_vendor"],
            run_compile=True,
            run_agent_eval=False,
            ablation_mode="guarded",
        )

    assert len(res["rows"]) == 1
    row = res["rows"][0]
    assert row["compile_requested"] is True
    assert row["compile_checked"] is False
    assert row["compile_exit_code"] is None
    assert row["compile_status"] == "not_attempted"
    assert row["compile_reason"] == "pio_not_found"
    assert row["all_pass"] is False

    # CLI `pinbridge eval --compile` must also exit non-zero when compile was not attempted.
    runner = CliRunner()
    with patch("pinbridge.cli.run_vendor_benchmark", return_value=res):
        cli_res = runner.invoke(cli_app, ["eval", "--vendors", "mock_vendor", "--compile"])
    assert cli_res.exit_code == 1
    assert "pio_not_found" in cli_res.output
