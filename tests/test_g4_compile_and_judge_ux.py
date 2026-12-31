"""G4 --compile on sync/migrate + Judge UX traps (providers.example.yaml, .eext liveness, launcher port & .bat mirror)."""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import socket
import subprocess
import zipfile
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from pinbridge.agents import firmware_gen, llm_client
from pinbridge.agents.llm_client import (
    _infer_provider_source,
    call_llm_hardware_advisor,
    call_llm_raw_chat,
)
from pinbridge.cli import app as cli_app
from pinbridge.eval.benchmark import _provider_failure_reason, write_summary_markdown

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"
runner = CliRunner()


def _load_launcher_module():
    spec = importlib.util.spec_from_file_location("pinbridge_launcher", ROOT / "scripts" / "pinbridge_launcher.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# === G4: --compile on sync and migrate ===
@pytest.fixture
def fake_pio_ok(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    calls: list[list[str]] = []
    monkeypatch.setattr(firmware_gen, "find_pio_executable", lambda: (True, "pio", "6.1.0"))

    def _fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        assert Path(kwargs.get("cwd", ".")).is_dir()
        return subprocess.CompletedProcess(cmd, returncode=0, stdout="SIMULATED [SUCCESS] Took 1.2 seconds", stderr="")

    monkeypatch.setattr(firmware_gen.subprocess, "run", _fake_run)
    return calls


def test_sync_compile_invokes_platformio_and_preserves_user_code(tmp_path: Path, fake_pio_ok: list[list[str]]) -> None:
    out_fw = tmp_path / "sync_fw"
    (out_fw / "src").mkdir(parents=True)
    user_code = "// user custom logic before & after markers\nvoid loop_custom() {}\n"
    (out_fw / "src" / "user_app.cpp").write_text(user_code, encoding="utf-8")

    res = runner.invoke(
        cli_app,
        [
            "sync",
            str(EXAMPLES / "esp32s3_ai_badge"),
            str(EXAMPLES / "esp32s3_ai_badge_rev2"),
            "--out",
            str(out_fw),
            "--compile",
        ],
    )
    assert res.exit_code == 0, res.output
    assert fake_pio_ok == [["pio", "run"]]
    payload = json.loads(res.output)
    assert payload["firmware"]["compile_attempted"] is True
    assert payload["firmware"]["compile_exit_code"] == 0
    assert (out_fw / "src" / "user_app.cpp").read_text(encoding="utf-8") == user_code


def test_migrate_compile_invokes_platformio_and_reports_scope_limits(tmp_path: Path, fake_pio_ok: list[list[str]]) -> None:
    out_fw = tmp_path / "mig_fw"
    res = runner.invoke(
        cli_app,
        [
            "migrate",
            str(EXAMPLES / "stm32f103_sensor_node"),
            "--target",
            "ESP32-C3",
            "--out",
            str(out_fw),
            "--compile",
        ],
    )
    assert res.exit_code == 0, res.output
    assert fake_pio_ok == [["pio", "run"]]
    payload = json.loads(res.output)
    assert payload["firmware"]["compile_attempted"] is True
    assert payload["firmware"]["compile_exit_code"] == 0
    assert "时钟树" in payload["scope_note"] and "DMA" in payload["scope_note"] and "NVIC" in payload["scope_note"]
    assert (out_fw / "platformio.ini").is_file()


def test_sync_compile_missing_platformio_is_not_misreported_as_compile_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(firmware_gen, "find_pio_executable", lambda: (False, "", ""))
    res = runner.invoke(
        cli_app,
        [
            "sync",
            str(EXAMPLES / "esp32s3_ai_badge"),
            str(EXAMPLES / "esp32s3_ai_badge_rev2"),
            "--out",
            str(tmp_path / "fw"),
            "--compile",
        ],
    )
    assert res.exit_code == 1
    assert "PlatformIO 未安装" in res.output and "不是编译失败" in res.output


def test_migrate_compile_failure_exit_code_and_log_tail(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(firmware_gen, "find_pio_executable", lambda: (True, "pio", "6.1.0"))
    monkeypatch.setattr(
        firmware_gen.subprocess,
        "run",
        lambda cmd, **kwargs: subprocess.CompletedProcess(cmd, returncode=1, stdout="src/bsp_init.cpp: error: fail", stderr="boom"),
    )
    res = runner.invoke(
        cli_app,
        [
            "migrate",
            str(EXAMPLES / "stm32f103_sensor_node"),
            "--target",
            "ESP32-C3",
            "--out",
            str(tmp_path / "fw"),
            "--compile",
        ],
    )
    assert res.exit_code == 1
    assert "PlatformIO 编译失败" in res.output
    assert "compile_exit_code" in res.output


def test_sync_and_migrate_default_no_compile_and_gate_blocks_before_compile(tmp_path: Path, fake_pio_ok: list[list[str]]) -> None:
    res_sync = runner.invoke(
        cli_app,
        [
            "sync",
            str(EXAMPLES / "esp32s3_ai_badge"),
            str(EXAMPLES / "esp32s3_ai_badge_rev2"),
            "--out",
            str(tmp_path / "fw_sync_plain"),
        ],
    )
    assert res_sync.exit_code == 0
    assert fake_pio_ok == []
    assert json.loads(res_sync.output)["firmware"]["compile_attempted"] is False

    # Fault target has critical electrical conflicts -> blocked BEFORE firmware generation/compile
    res_blocked = runner.invoke(
        cli_app,
        [
            "sync",
            str(EXAMPLES / "esp32s3_ai_badge"),
            str(EXAMPLES / "esp32s3_fault_strapping_i2c"),
            "--out",
            str(tmp_path / "fw_sync_blocked"),
            "--compile",
        ],
    )
    assert res_blocked.exit_code == 1
    assert fake_pio_ok == []
    assert not (tmp_path / "fw_sync_blocked" / "platformio.ini").exists()


# === Judge UX 1: providers.example.yaml auto-select official vendors cleanly ===
def _example_cfg() -> dict[str, Any]:
    return yaml.safe_load((ROOT / "config" / "providers.example.yaml").read_text(encoding="utf-8"))


def _clear_all_provider_envs(monkeypatch: pytest.MonkeyPatch, cfg: dict[str, Any]) -> None:
    keys = ["PINBRIDGE_PROVIDER", "PINBRIDGE_API_BASE", "PINBRIDGE_API_KEY", "PINBRIDGE_MODEL", "OLLAMA_API_BASE"]
    for pid, p in (cfg.get("providers") or {}).items():
        if p.get("api_key_env"):
            keys.append(p["api_key_env"])
        if p.get("base_url_env"):
            keys.append(p["base_url_env"])
        keys.append(f"PINBRIDGE_BASE_URL_{pid.upper()}")
        keys.append(f"PINBRIDGE_MODEL_{pid.upper()}")
    for k in keys:
        monkeypatch.delenv(k, raising=False)


class _FakeHttpxResponse:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload
        self.status_code = 200
        self.text = json.dumps(payload)

    def json(self) -> dict[str, Any]:
        return self._payload

    def raise_for_status(self) -> None:
        return None


def _install_fake_openai_client(monkeypatch: pytest.MonkeyPatch, captured_urls: list[str]) -> None:
    class _Client:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, headers=None, json=None):
            captured_urls.append(url)
            return _FakeHttpxResponse({"choices": [{"message": {"content": "1. 安全 2. 外设核对完成 3. 测量 3V3 测试点"}}]})

    monkeypatch.setattr(llm_client.httpx, "Client", _Client)


def test_providers_example_yaml_defaults_to_auto_not_custom_relay_and_is_synced() -> None:
    cfg = _example_cfg()
    assert cfg["default_provider"] == "auto"
    assert "custom_relay" in cfg["providers"]
    assert cfg["providers"]["custom_relay"]["compliance"] == "dev_only"
    pkg_copy = ROOT / "src" / "pinbridge" / "_data" / "config" / "providers.example.yaml"
    assert (ROOT / "config" / "providers.example.yaml").read_bytes() == pkg_copy.read_bytes()


def test_auto_provider_selects_siliconflow_or_deepseek_when_official_key_set(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _example_cfg()
    monkeypatch.setattr(llm_client, "load_providers_config", lambda: cfg)
    _clear_all_provider_envs(monkeypatch, cfg)
    urls: list[str] = []
    _install_fake_openai_client(monkeypatch, urls)

    # 1. Only SILICONFLOW_API_KEY set -> auto-selects siliconflow official
    monkeypatch.setenv("SILICONFLOW_API_KEY", "sk-test-sf-key")
    r1 = call_llm_hardware_advisor({"project": "p1", "peripherals": []}, {"passed": True, "conflicts": []})
    assert r1["ok"] is True and r1["provider_id"] == "siliconflow"
    assert urls[-1].startswith("https://api.siliconflow.cn/v1/")

    # 2. Only DEEPSEEK_API_KEY set -> auto-selects deepseek official (in advisor AND raw chat)
    monkeypatch.delenv("SILICONFLOW_API_KEY", raising=False)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test-ds-key")
    r2 = call_llm_hardware_advisor({"project": "p1", "peripherals": []}, {"passed": True, "conflicts": []})
    assert r2["ok"] is True and r2["provider_id"] == "deepseek"
    assert urls[-1].startswith("https://api.deepseek.com/v1/")

    r3 = call_llm_raw_chat([{"role": "user", "content": "ping"}])
    assert r3["ok"] is True and r3["provider_id"] == "deepseek"


def test_auto_provider_unconfigured_is_clean_and_explicit_relay_still_works(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _example_cfg()
    monkeypatch.setattr(llm_client, "load_providers_config", lambda: cfg)
    _clear_all_provider_envs(monkeypatch, cfg)

    def _no_http(*args, **kwargs):
        raise AssertionError("HTTP must not be attempted when no provider key is configured")

    monkeypatch.setattr(llm_client.httpx, "Client", _no_http)
    r_none = call_llm_hardware_advisor({"project": "p1"}, {"passed": True, "conflicts": []})
    assert r_none["ok"] is False
    assert "SILICONFLOW_API_KEY" in r_none["message"] and "DEEPSEEK_API_KEY" in r_none["message"]

    # Explicit custom_relay still works when user opts in and configures env vars, even if official key also exists
    urls: list[str] = []
    _install_fake_openai_client(monkeypatch, urls)
    monkeypatch.setenv("SILICONFLOW_API_KEY", "sk-test-sf-key")
    monkeypatch.setenv("PINBRIDGE_API_BASE", "https://relay.example.invalid/v1")
    monkeypatch.setenv("PINBRIDGE_API_KEY", "sk-relay")
    monkeypatch.setenv("PINBRIDGE_MODEL", "dev-model")
    r_rel = call_llm_hardware_advisor(
        {"project": "p1"},
        {"passed": True, "conflicts": []},
        provider_id="custom_relay",
    )
    assert r_rel["ok"] is True and r_rel["provider_id"] == "custom_relay"
    assert urls[-1].startswith("https://relay.example.invalid/v1")


def test_google_official_host_not_misclassified_as_relay() -> None:
    assert _infer_provider_source("https://generativelanguage.googleapis.com/v1beta/openai/", {}) == "official"
    assert _infer_provider_source("https://api.siliconflow.cn/v1", {}) == "official"


def test_studio_vendor_quick_presets_all_use_official_vendor_endpoints() -> None:
    """Every '官方厂商' quick-preset button in Studio must point at its official API domain, never a hardcoded relay IP."""
    import re
    from urllib.parse import urlparse

    html = (ROOT / "src" / "pinbridge" / "studio" / "index.html").read_text(encoding="utf-8")
    presets = [
        (pid, url)
        for pid, url in re.findall(r"applyFreePreset\('([^']+)'\s*,\s*'([^']+)'", html)
        if url.startswith("https://")
    ]
    assert len(presets) >= 10
    official_hosts = set(llm_client._OFFICIAL_PROVIDER_HOSTS)
    for pid, url in presets:
        host = (urlparse(url).hostname or "").lower()
        assert host in official_hosts, f"Quick preset {pid!r} points to non-official host: {host}"


# === Judge UX 2: .eext _checkStudioAlive + rebuilt .eext sync ===
def test_eext_studio_alive_probe_and_offline_prompt_via_node(tmp_path: Path) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node runtime unavailable on this host")
    ext_js = ROOT / "extensions" / "lceda-pro-extension" / "dist" / "index.js"

    chk = subprocess.run([node, "--check", str(ext_js)], capture_output=True, text=True, check=False)
    assert chk.returncode == 0, chk.stderr

    script = f"""
const ext = require({json.dumps(str(ext_js).replace(chr(92), "/"))});
(async () => {{
  let dialogs = [];
  let opened = [];
  let toasts = [];
  global.window = {{ open: (u) => {{ opened.push(u); return true; }} }};
  global.eda = {{
    sys_ClientUrl: {{ request: async () => {{ throw new Error('studio offline'); }} }},
    sys_Dialog: {{ showInformationMessage: (m, t) => {{ dialogs.push(String(m) + ' | ' + String(t)); }} }},
    sys_Window: {{ open: (u) => {{ opened.push(u); }} }},
    sys_Message: {{ showToastMessage: (m) => {{ toasts.push(String(m)); }} }},
  }};

  // 1. Both probes throw -> must be false, no browser opened to dead port, clear prompt mentioning 8765
  global.fetch = async () => {{ throw new Error('fetch failed'); }};
  if ((await ext._checkStudioAlive()) !== false) throw new Error('alive must be false on fetch throw');
  await ext.openStudioHome();
  if (opened.length !== 0) throw new Error('must not open browser when Studio is offline');
  if (dialogs.length !== 1 || !dialogs[0].includes('8765') || !dialogs[0].includes('一键启动')) {{
    throw new Error('expected clear launch prompt mentioning port 8765, got: ' + JSON.stringify(dialogs));
  }}
  await ext.inspectCurrentProject();
  if (opened.length !== 0 || dialogs.length !== 2) throw new Error('inspectCurrentProject must also block offline');

  // 2. HTTP non-ok status (404/503 from another service on port) -> false
  global.fetch = async () => ({{ ok: false, status: 404 }});
  if ((await ext._checkStudioAlive()) !== false) throw new Error('alive must be false on 404');

  // 2b. Unrelated service returning bare HTTP 200 without PinBridge identity -> false
  global.fetch = async () => ({{ ok: true, status: 200 }});
  if ((await ext._checkStudioAlive()) !== false) throw new Error('alive must be false on bare 200 without pinbridge-studio identity');

  // 3. Alive Studio via fetch (eda probe fails) -> true and opens URL
  global.fetch = async () => ({{
    ok: true,
    status: 200,
    json: async () => ({{ ok: true, service: 'pinbridge-studio', version: '0.5.0' }}),
  }});
  if ((await ext._checkStudioAlive()) !== true) throw new Error('alive must be true when fetch ok');
  await ext.openStudioHome();
  if (opened.length !== 1 || opened[0] !== 'http://127.0.0.1:8765/') throw new Error('expected Studio home URL opened when alive');

  // 4. Dialog fallback to toast when sys_Dialog unavailable
  dialogs = []; opened = [];
  delete global.eda.sys_Dialog;
  global.fetch = async () => {{ throw new Error('offline'); }};
  await ext.openFirmwareAudit();
  if (opened.length !== 0 || toasts.length === 0 || !toasts[toasts.length - 1].includes('8765')) {{
    throw new Error('expected fallback toast mentioning 8765');
  }}

  console.log('EXT_NODE_OK');
}})().catch((e) => {{ console.error(e && e.stack || e); process.exit(1); }});
"""
    script_path = tmp_path / "test_ext.js"
    script_path.write_text(script, encoding="utf-8")
    run = subprocess.run([node, str(script_path)], capture_output=True, text=True, timeout=20, check=False)
    assert run.returncode == 0, f"stdout={run.stdout}\nstderr={run.stderr}"
    assert "EXT_NODE_OK" in run.stdout

    # Rebuilt .eext must embed the exact fixed index.js
    eext_path = ROOT / "extensions" / "pinbridge-lceda-extension-v0.5.0.eext"
    assert eext_path.is_file()
    with zipfile.ZipFile(eext_path) as zf:
        assert zf.read("dist/index.js").replace(b"\r\n", b"\n") == ext_js.read_bytes().replace(b"\r\n", b"\n")


# === Judge UX 3: launcher port check, strict-port and friendly fallback ===
def test_launcher_detects_real_occupied_socket_strict_port(tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    launcher = _load_launcher_module()
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    try:
        assert launcher._is_port_free(port, "127.0.0.1") is False
        monkeypatch.setattr(launcher, "_is_alive", lambda *a, **kw: False)
        monkeypatch.setattr(launcher, "_find_listening_pid", lambda p: 12345)
        monkeypatch.setattr(launcher, "run_server", lambda h, p: (_ for _ in ()).throw(AssertionError("must not bind occupied port")))
        rc = launcher.main(["--port", str(port), "--strict-port", "--no-browser"])
        assert rc == 2
        out = capsys.readouterr().out
        assert "端口占用提醒" in out and str(port) in out and "12345" in out and "--port" in out and "netstat" in out
    finally:
        srv.close()


def test_launcher_auto_fallback_and_alive_short_circuit(capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    launcher = _load_launcher_module()
    monkeypatch.setattr(launcher, "_is_alive", lambda *a, **kw: False)
    monkeypatch.setattr(launcher, "_is_port_free", lambda p, h="127.0.0.1": p != 8765)
    monkeypatch.setattr(launcher, "_find_listening_pid", lambda p: 43210)
    bound: list[tuple[str, int]] = []
    monkeypatch.setattr(launcher, "run_server", lambda h, p: bound.append((h, p)))

    rc = launcher.main(["--no-browser"])
    assert rc == 0
    assert bound == [("127.0.0.1", 8766)]
    out = capsys.readouterr().out
    assert "端口占用提醒" in out and "自动回退" in out and "8766" in out and ".eext" in out

    # Explicit --port 9000 is honored
    monkeypatch.setattr(launcher, "_is_port_free", lambda p, h="127.0.0.1": True)
    assert launcher.main(["--port", "9000", "--no-browser"]) == 0
    assert bound[-1] == ("127.0.0.1", 9000)

    # Already alive Studio on 8765 -> open browser, do not spawn second uvicorn
    monkeypatch.setattr(launcher, "_is_alive", lambda *a, **kw: True)
    assert launcher.main([]) == 0
    assert len(bound) == 2  # unchanged count


def test_launcher_is_alive_rejects_non_studio_http_200(monkeypatch: pytest.MonkeyPatch) -> None:
    launcher = _load_launcher_module()

    class _Resp:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self, n=-1):
            return b"<html>some unrelated preview page</html>"

    monkeypatch.setattr(launcher.urllib.request, "urlopen", lambda *a, **kw: _Resp())
    assert launcher._is_alive(8765) is False


def test_bat_has_crlf_cn_pypi_mirror_fallback_and_working_pip_block(tmp_path: Path) -> None:
    bat_path = ROOT / "PinBridge-一键启动.bat"
    raw = bat_path.read_bytes()
    assert b"\r\n" in raw and b"\n" not in raw.replace(b"\r\n", b""), ".bat must use CRLF line endings"
    text = raw.decode("utf-8")
    assert "pypi.tuna.tsinghua.edu.cn/simple" in text
    assert "mirrors.aliyun.com/pypi/simple/" in text
    assert "-m pip install -e" in text
    assert "%*" in text and "pinbridge_launcher.py" in text and "--port 8766" in text

    if os.name != "nt" or not shutil.which("cmd"):
        return

    # Execute the exact pip fallback block extracted from .bat under real cmd.exe with a failing default PyPI stub.
    start_marker = '"%PY_EXE%" -m pip install --upgrade pip >nul 2>nul'
    end_marker = ":LAUNCH"
    s_idx = text.index(start_marker) + len(start_marker)
    e_idx = text.index(end_marker, s_idx)
    pip_block = text[s_idx:e_idx].replace('"%PY_EXE%"', 'call "%PY_EXE%"')

    stub_cmd = tmp_path / "fake_python.cmd"
    stub_cmd.write_text(
        '@echo off\necho %* >> "%~dp0calls.log"\necho %* | findstr /C:"tuna" >nul\nif not errorlevel 1 exit /b 0\n'
        'echo %* | findstr /C:"--upgrade" >nul\nif not errorlevel 1 exit /b 0\nexit /b 1\n',
        encoding="utf-8",
        newline="\r\n",
    )
    harness = tmp_path / "pip_harness.cmd"
    harness.write_text(
        f'@echo off\nchcp 65001 >nul\nsetlocal EnableDelayedExpansion\nset "PY_EXE={stub_cmd}"\n{pip_block.strip()}\nexit /b %errorlevel%\n',
        encoding="utf-8",
        newline="\r\n",
    )
    proc = subprocess.run(
        ["cmd.exe", "/c", str(harness)],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20,
        check=False,
    )
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    calls_log = (tmp_path / "calls.log").read_text(encoding="utf-8")
    assert "pip install -e" in calls_log and "tuna" in calls_log
    assert "aliyun" not in calls_log  # stopped at Tsinghua fallback once it succeeded
    assert "国内镜像" in proc.stdout


# === Benchmark honesty: 429 rate-limit skip detection, source=official strict separation & archive table ===
def test_provider_failure_reason_detects_429_rate_limit() -> None:
    cases = [{"llm_ok": False, "llm_error": "Client error '429 Too Many Requests'", "advice_preview": ""}] * 4
    reason = _provider_failure_reason(cases)
    assert reason is not None and "429" in reason


def test_summary_markdown_strictly_separates_official_relay_and_archive(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    reports = tmp_path / "eval_reports"
    reports.mkdir()
    monkeypatch.setattr("pinbridge.eval.benchmark._collect_extra_redact_hosts", lambda: set())

    def _write(pid: str, rec: dict[str, Any]) -> None:
        d = reports / pid
        d.mkdir(parents=True, exist_ok=True)
        (d / "result.json").write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")

    base = {
        "vendor": "V",
        "model": "M",
        "pinbridge_version": "0.4.0",
        "git_sha": "abc1234",
        "all_pass": True,
        "elapsed_sec": 10,
        "agent_tool_calling_eval": {"passed": True, "closed_loop_repair_pass_rate_guarded": 1.0, "guardrails_triggered": 1},
        "deep_audit_eval": {"ok": True, "findings_count": 2, "hallucinations_filtered": 1},
    }
    _write("siliconflow", {**base, "provider_id": "siliconflow", "vendor": "SiliconFlow 官方", "source": "official", "endpoint_type": "official_openai_compatible", "compliance": "cn_registered"})
    _write("relay_slot", {**base, "provider_id": "relay_slot", "source": "relay", "endpoint_type": "relay_openai_compatible", "compliance": "dev_only", "model": "global:kimi-k3.2-flash", "vendor": "Kimi (relay)"})
    _write("unlabeled", {**base, "provider_id": "unlabeled", "vendor": "Unlabeled", "model": "m-unknown-src", "compliance": "cn_registered"})
    _write("legacy", {**base, "provider_id": "legacy", "vendor": "Old", "model": "m-old", "pinbridge_version": "0.1.0", "compliance": "global"})

    arc = reports / "archive_relay"
    arc.mkdir()
    # Flat archived result file with result.json suffix pattern inside name must NOT be globbed into */result.json
    (arc / "dashscope_pre_p0_result.json").write_text(json.dumps({**base, "provider_id": "dashscope", "all_pass": False, "source": "relay"}), encoding="utf-8")
    (arc / "archive_summary.json").write_text(
        json.dumps([{"label": "旧 qwen relay", "model": "global:qwen4-max", "source": "relay", "git_sha": "edc2720", "status": "FAIL（503）", "detail": "已归档重跑"}]),
        encoding="utf-8",
    )

    out = write_summary_markdown(reports, git_sha="abc1234", ablation={"passed": True, "checks": [], "hallucinations_blocked": 5, "total_probes": 6, "true_findings_kept": 1})
    text = out.read_text(encoding="utf-8")
    sec1 = text.split("## 一、")[1].split("## 二、")[0]
    sec2 = text.split("## 二、")[1].split("## 三、")[0]

    assert "SiliconFlow 官方" in sec1
    assert "`M`" in sec1 and "`source=official`" in sec1
    assert "m-unknown-src" not in sec1 and "m-old" not in sec1 and "global:kimi-k3.2-flash" not in sec1

    assert "global:kimi-k3.2-flash" in sec2 and "`relay` / `relay_openai_compatible`" in sec2
    assert "历史 Relay 归档" in sec2 and "global:qwen4-max" in sec2 and "已归档重跑" in sec2
    assert "旧 qwen relay" not in sec1
