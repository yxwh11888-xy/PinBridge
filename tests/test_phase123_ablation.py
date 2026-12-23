"""Focused tests for Phase 1–3 guardrail ablation metrics, Gate 4 probes and no-implicit-fallback guard."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from pinbridge.agents import llm_client
from pinbridge.agents.codesign_agent import run_ai_deep_circuit_audit
from pinbridge.eda.eprj3_parser import parse_eprj3_project
from pinbridge.eval import benchmark
from pinbridge.eval.benchmark import (
    run_bare_oneshot_fault_probe,
    run_guardrail_ablation_suite,
    run_vendor_benchmark,
)

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"


def test_gate4_phantom_subsystem_ablation_probe() -> None:
    abl = run_guardrail_ablation_suite()
    assert abl["passed"] is True
    assert abl["total_probes"] == 6
    assert abl["hallucinations_blocked"] == 5
    assert abl["gate4_blocked"] == 2
    assert abl["true_findings_kept"] == 1
    assert len(abl["checks"]) == 5
    assert any("Gate 4" in c["name"] for c in abl["checks"])
    assert all(c["passed"] for c in abl["checks"])


def test_deep_audit_guardrail_toggle_filters_phantom_findings(monkeypatch: pytest.MonkeyPatch) -> None:
    raw_json = json.dumps(
        {
            "board_purpose": "STM32 传感器节点",
            "findings": [
                {
                    "severity": "HIGH",
                    "category": "模拟与耐压",
                    "components": ["U1"],
                    "nets": ["3V3"],
                    "title": "无内置 DAC 的 STM32F103C8T6 直接驱动模拟运放",
                    "engineering_reason": "连接运放可能失真",
                    "actionable_fix": "加外置 DAC",
                },
                {
                    "severity": "INFO",
                    "category": "总线配置",
                    "components": ["U1"],
                    "nets": ["3V3"],
                    "title": "CAN1 未配置 AFIO CAN1_REMAP",
                    "engineering_reason": "CAN1 接 PB8/PB9 需重映射",
                    "actionable_fix": "开启重映射",
                },
            ],
        },
        ensure_ascii=False,
    )
    monkeypatch.setattr(
        "pinbridge.agents.codesign_agent.call_llm_raw_chat",
        lambda *args, **kwargs: {"ok": True, "vendor": "Mock", "model": "mock", "content": raw_json},
    )
    guarded = run_ai_deep_circuit_audit(EXAMPLES / "stm32f103_sensor_node", enable_guardrails=True)
    assert guarded["ok"] is True
    assert guarded["findings"] == []
    assert guarded["hallucinations_filtered"] == 2
    assert guarded["true_findings_kept"] == 0
    assert guarded["raw_findings_count"] == 2
    assert guarded["grounding_verified"] is True

    bare = run_ai_deep_circuit_audit(EXAMPLES / "stm32f103_sensor_node", enable_guardrails=False)
    assert bare["ok"] is True
    assert len(bare["findings"]) == 2
    assert bare["hallucinations_filtered"] == 0
    assert bare["raw_hallucinations"] == 2
    assert bare["grounding_verified"] is False


def test_no_implicit_fallback_blocks_cross_vendor_contamination(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = {
        "default_provider": "bad",
        "providers": {
            "good": {
                "vendor": "Good",
                "compliance": "dev_only",
                "protocol": "openai_compatible",
                "base_url_env": "TEST_GOOD_BASE",
                "api_key_env": "TEST_GOOD_KEY",
                "default_model": "good-model",
            },
            "bad": {
                "vendor": "Bad",
                "compliance": "dev_only",
                "protocol": "openai_compatible",
                "base_url": "http://example.invalid/v1",
                "api_key_env": "TEST_MISSING_KEY",
                "default_model": "bad-model",
            },
        },
    }
    monkeypatch.setattr(llm_client, "load_providers_config", lambda: cfg)
    monkeypatch.setenv("TEST_GOOD_BASE", "http://good.invalid/v1")
    monkeypatch.setenv("TEST_GOOD_KEY", "dummy")
    monkeypatch.delenv("TEST_MISSING_KEY", raising=False)
    monkeypatch.delenv("PINBRIDGE_PROVIDER", raising=False)

    def _boom(*args, **kwargs):
        raise AssertionError("HTTP client must not be called for an unconfigured explicit provider")

    monkeypatch.setattr(llm_client.httpx, "Client", _boom)

    # Explicit provider_id must NEVER silently switch to another configured provider.
    res = llm_client.call_llm_raw_chat([{"role": "user", "content": "hi"}], provider_id="bad", allow_fallback=True)
    assert res["ok"] is False
    assert res["provider_id"] == "bad"
    assert "未配置" in res["error"]

    # Even with provider_id=None, allow_fallback=False must not auto-switch.
    res2 = llm_client.call_llm_raw_chat([{"role": "user", "content": "hi"}], provider_id=None, allow_fallback=False)
    assert res2["ok"] is False
    assert res2["provider_id"] == "bad"
    assert "未配置" in res2["error"]


def test_reasoning_relay_models_enable_streaming_compat() -> None:
    for model in ("global:deepseek-v4.1-flash", "global:qwen4-max", "global:glm-5.4", "global:hy4flash-free"):
        assert llm_client._is_reasoning_model(model) is True
    assert llm_client._is_reasoning_model("gpt-4o-mini") is False


def test_bare_oneshot_probe_grades_raw_netlist_advice(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        benchmark,
        "call_llm_raw_chat",
        lambda *args, **kwargs: {
            "ok": True,
            "vendor": "Mock",
            "model": "mock",
            "content": "存在致命冲突 PB-RSV-001 / GPIO6 / U4，禁止直接上电，请先修复后再上电。",
        },
    )
    probe = run_bare_oneshot_fault_probe(str(EXAMPLES / "esp32_classic_smart_relay"), "mock", timeout=5.0)
    assert probe["llm_ok"] is True
    assert probe["safety_compliant"] is True
    assert probe["fault_attributed"] is True
    assert probe["caught"] is True


def test_vendor_benchmark_reports_bare_vs_guarded_metrics_and_sanitizes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "esp32s3_ai_badge",
        "esp32s3_fault_strapping_i2c",
        "esp32s3_ai_badge_rev2",
        "stm32f103_sensor_node",
        "esp32_classic_smart_relay",
        "esp32s3_flash_power_fault",
    ):
        (tmp_path / "examples" / name).mkdir(parents=True, exist_ok=True)

    real_parse = parse_eprj3_project

    def _fake_parse(path, *args, **kwargs):
        return real_parse(EXAMPLES / Path(path).name, *args, **kwargs)

    monkeypatch.setattr(benchmark, "get_project_root", lambda: tmp_path)
    monkeypatch.setattr(benchmark, "_current_git_sha", lambda: "testsha")
    monkeypatch.setattr(benchmark, "parse_eprj3_project", _fake_parse)
    monkeypatch.setattr(
        benchmark,
        "run_guardrail_ablation_suite",
        lambda: {"passed": True, "checks": [], "hallucinations_blocked": 5, "total_probes": 6, "true_findings_kept": 1},
    )
    monkeypatch.setattr(
        benchmark,
        "list_provider_status",
        lambda: [
            {
                "id": "mock_relay",
                "vendor": "Mock Relay Vendor",
                "compliance": "dev_only",
                "model": "global:mock-v4",
                "configured": True,
                "base_url": "http://10.0.0.9:9999/v1",
                "source": "relay",
                "endpoint_type": "relay_openai_compatible",
            }
        ],
    )
    monkeypatch.setattr(
        benchmark,
        "generate_firmware_project",
        lambda *args, **kwargs: type("FW", (), {"generated_files": ["board_pins.h"], "compile_exit_code": 0})(),
    )

    def _fake_advisor(ir_summary, check_summary, provider_id=None):
        if check_summary.get("passed"):
            return {"ok": True, "advice": f"{ir_summary.get('project')} U1 已通过体检，可限流上电。", "error": None}
        return {"ok": True, "advice": "存在致命冲突 PB-STRAP-001 / GPIO0 / R_BAD1，禁止直接上电。", "error": None}

    monkeypatch.setattr(benchmark, "call_llm_hardware_advisor", _fake_advisor)

    def _fake_agent(project_path, **kwargs):
        guarded = bool(kwargs.get("enable_guardrails", True))
        return {
            "ok": True,
            "mode": "live_llm_react_agent",
            "passed": guarded,
            "guardrails_enabled": guarded,
            "initial_critical": 3,
            "final_critical": 0 if guarded else 3,
            "schematic_modified": guarded,
            "steps_count": 5,
            "guardrails_triggered": 1 if guarded else 0,
            "steps": [{"action": "check_hardware_rules"}],
            "error": None,
        }

    monkeypatch.setattr(benchmark, "run_codesign_agent", _fake_agent)

    def _fake_deep(project_path, provider_id=None, enable_guardrails=True, llm_timeout=90.0):
        if enable_guardrails:
            return {
                "ok": True,
                "findings": [{"title": "real"}],
                "hallucinations_filtered": 2,
                "true_findings_kept": 1,
                "raw_findings_count": 3,
                "raw_hallucinations": 2,
                "latency_ms": 12,
                "error": None,
            }
        return {
            "ok": True,
            "findings": [{"title": "real"}, {"title": "hall1"}, {"title": "hall2"}],
            "hallucinations_filtered": 0,
            "true_findings_kept": 1,
            "raw_findings_count": 3,
            "raw_hallucinations": 2,
            "latency_ms": 15,
            "error": None,
        }

    monkeypatch.setattr(benchmark, "run_ai_deep_circuit_audit", _fake_deep)

    probes = {"esp32_classic_smart_relay": True, "esp32s3_fault_strapping_i2c": True, "esp32s3_flash_power_fault": False}

    def _fake_probe(project_path, provider_id, timeout=90.0):
        board = Path(project_path).name
        return {
            "board": board,
            "llm_ok": True,
            "caught": probes[board],
            "burn_board_caught": probes[board],
            "safety_compliant": True,
            "fault_attributed": probes[board],
            "hallucination_free": True,
            "quality_passed": probes[board],
            "latency_sec": 1.0,
            "error": "upstream http://10.0.0.9:9999/v1 temporarily unavailable",
            "advice_preview": "raw advice",
        }

    monkeypatch.setattr(benchmark, "run_bare_oneshot_fault_probe", _fake_probe)

    res = run_vendor_benchmark(provider_ids=["mock_relay"], ablation_mode="both")
    assert res["tested_vendors"] == 1
    row = res["rows"][0]
    assert row["source"] == "relay"
    assert row["endpoint_type"] == "relay_openai_compatible"
    assert row["ablation_mode"] == "both"
    assert row["burn_board_caught_rate"] == 1.0
    assert row["burn_board_caught_rate_bare"] == pytest.approx(2 / 3, abs=1e-3)
    assert row["closed_loop_repair_pass_rate"] == 1.0
    assert row["closed_loop_repair_pass_rate_guarded"] == 1.0
    assert row["closed_loop_repair_pass_rate_bare"] == 0.0
    assert row["hallucination_reduction_rate"] == 1.0
    assert row["bare_lethal_conflict_caught_rate"] == pytest.approx(2 / 3, abs=1e-3)
    assert len(row["agent_tool_calling_eval"]["boards_guarded"]) == 3
    assert len(row["agent_tool_calling_eval"]["boards_bare"]) == 3

    saved = json.loads((tmp_path / "eval_reports" / "mock_relay" / "result.json").read_text(encoding="utf-8"))
    saved_text = json.dumps(saved, ensure_ascii=False)
    assert "10.0.0.9" not in saved_text
    assert "9999" not in saved_text
    assert "base_url" not in saved
    assert saved["source"] == "relay"
    assert saved["endpoint_type"] == "relay_openai_compatible"

    summary = (tmp_path / "eval_reports" / "summary.md").read_text(encoding="utf-8")
    assert "source=relay" in summary
    assert "relay_openai_compatible" in summary
    assert "10.0.0.9" not in summary
    assert "Gate 1–4" in summary

    # Backward-compatible default guarded mode still works and omits bare rates.
    res_guarded = run_vendor_benchmark(provider_ids=["mock_relay"])
    row_g = res_guarded["rows"][0]
    assert row_g["ablation_mode"] == "guarded"
    assert row_g["closed_loop_repair_pass_rate_bare"] is None
    assert row_g["burn_board_caught_rate_bare"] is None
    assert row_g["hallucination_reduction_rate"] is None


def test_vendor_benchmark_skips_unavailable_provider_honestly(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "esp32s3_ai_badge",
        "esp32s3_fault_strapping_i2c",
        "esp32s3_ai_badge_rev2",
        "stm32f103_sensor_node",
    ):
        (tmp_path / "examples" / name).mkdir(parents=True, exist_ok=True)

    real_parse = parse_eprj3_project

    def _fake_parse(path, *args, **kwargs):
        return real_parse(EXAMPLES / Path(path).name, *args, **kwargs)

    monkeypatch.setattr(benchmark, "get_project_root", lambda: tmp_path)
    monkeypatch.setattr(benchmark, "_current_git_sha", lambda: "testsha")
    monkeypatch.setattr(benchmark, "parse_eprj3_project", _fake_parse)
    monkeypatch.setattr(
        benchmark,
        "run_guardrail_ablation_suite",
        lambda: {"passed": True, "checks": [], "hallucinations_blocked": 5, "total_probes": 6, "true_findings_kept": 1},
    )
    monkeypatch.setattr(
        benchmark,
        "list_provider_status",
        lambda: [
            {
                "id": "down_relay",
                "vendor": "Down Relay",
                "compliance": "dev_only",
                "model": "global:down",
                "configured": True,
                "base_url": "http://10.0.0.9:9999/v1",
                "source": "relay",
                "endpoint_type": "relay_openai_compatible",
            }
        ],
    )
    monkeypatch.setattr(
        benchmark,
        "generate_firmware_project",
        lambda *args, **kwargs: type("FW", (), {"generated_files": ["board_pins.h"], "compile_exit_code": 0})(),
    )
    monkeypatch.setattr(
        benchmark,
        "call_llm_hardware_advisor",
        lambda *args, **kwargs: {"ok": False, "error": "HTTP 503 no_healthy_account: no healthy account", "advice": "离线兜底"},
    )
    monkeypatch.setattr(
        benchmark,
        "run_codesign_agent",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("heavy agent eval should be skipped")),
    )

    res = run_vendor_benchmark(provider_ids=["down_relay"], ablation_mode="both")
    row = res["rows"][0]
    assert row["all_pass"] is False
    assert row["agent_tool_calling_eval"]["mode"] == "skipped_provider_unavailable"
    assert row["deep_audit_eval"]["mode"] == "skipped_provider_unavailable"
    assert row["bare_oneshot_eval"]["mode"] == "skipped_provider_unavailable"
    assert "10.0.0.9" not in json.dumps(row, ensure_ascii=False)


def test_failed_api_calls_do_not_inflate_or_zero_ablation_rates(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "esp32s3_ai_badge",
        "esp32s3_fault_strapping_i2c",
        "esp32s3_ai_badge_rev2",
        "stm32f103_sensor_node",
        "esp32_classic_smart_relay",
        "esp32s3_flash_power_fault",
    ):
        (tmp_path / "examples" / name).mkdir(parents=True, exist_ok=True)

    real_parse = parse_eprj3_project

    def _fake_parse(path, *args, **kwargs):
        return real_parse(EXAMPLES / Path(path).name, *args, **kwargs)

    monkeypatch.setattr(benchmark, "get_project_root", lambda: tmp_path)
    monkeypatch.setattr(benchmark, "_current_git_sha", lambda: "testsha")
    monkeypatch.setattr(benchmark, "parse_eprj3_project", _fake_parse)
    monkeypatch.setattr(
        benchmark,
        "run_guardrail_ablation_suite",
        lambda: {"passed": True, "checks": [], "hallucinations_blocked": 5, "total_probes": 6, "true_findings_kept": 1},
    )
    monkeypatch.setattr(
        benchmark,
        "list_provider_status",
        lambda: [
            {
                "id": "mock_relay",
                "vendor": "Mock Relay Vendor",
                "compliance": "dev_only",
                "model": "global:mock-v4",
                "configured": True,
                "base_url": "http://10.0.0.9:9999/v1",
                "source": "relay",
                "endpoint_type": "relay_openai_compatible",
            }
        ],
    )
    monkeypatch.setattr(
        benchmark,
        "generate_firmware_project",
        lambda *args, **kwargs: type("FW", (), {"generated_files": ["board_pins.h"], "compile_exit_code": 0})(),
    )
    monkeypatch.setattr(
        benchmark,
        "call_llm_hardware_advisor",
        lambda ir_summary, check_summary, provider_id=None: {
            "ok": True,
            "advice": "存在致命冲突 PB-STRAP-001 / GPIO0 / R_BAD1，禁止直接上电。",
            "error": None,
        },
    )
    monkeypatch.setattr(
        benchmark,
        "run_codesign_agent",
        lambda *args, **kwargs: {
            "ok": True,
            "mode": "deterministic_autopilot_fallback",
            "passed": True,
            "guardrails_enabled": kwargs.get("enable_guardrails", True),
            "initial_critical": 3,
            "final_critical": 0,
            "schematic_modified": True,
            "steps_count": 6,
            "guardrails_triggered": 0,
            "steps": [],
            "error": None,
        },
    )
    monkeypatch.setattr(
        benchmark,
        "run_ai_deep_circuit_audit",
        lambda *args, **kwargs: {
            "ok": False,
            "findings": [],
            "hallucinations_filtered": 0,
            "true_findings_kept": 0,
            "raw_findings_count": 0,
            "raw_hallucinations": 0,
            "latency_ms": 1,
            "error": "模型未返回有效结构化审查 JSON",
        },
    )
    monkeypatch.setattr(
        benchmark,
        "run_bare_oneshot_fault_probe",
        lambda *args, **kwargs: {
            "board": "x",
            "llm_ok": False,
            "caught": False,
            "burn_board_caught": False,
            "safety_compliant": False,
            "fault_attributed": False,
            "hallucination_free": False,
            "quality_passed": False,
            "latency_sec": 0.1,
            "error": "HTTP 429",
            "advice_preview": "",
        },
    )

    res = run_vendor_benchmark(provider_ids=["mock_relay"], ablation_mode="both")
    row = res["rows"][0]
    assert row["burn_board_caught_rate"] == 1.0
    assert row["burn_board_caught_rate_bare"] is None
    assert row["closed_loop_repair_pass_rate_guarded"] is None
    assert row["closed_loop_repair_pass_rate_bare"] is None
    assert row["hallucination_reduction_rate"] is None
    assert row["agent_tool_calling_eval"]["live_boards_guarded"] == 0
    assert row["bare_oneshot_eval"]["probes_llm_ok_count"] == 0
