"""Unit tests for reasoning-model JSON extraction, max_tokens headroom, SSE truncation guard, and ReAct finish headroom."""
from __future__ import annotations

import inspect
import json
from pathlib import Path

import httpx

from pinbridge.agents.codesign_agent import _extract_json_block, run_codesign_agent
from pinbridge.agents.llm_client import (
    _REASONING_MIN_MAX_TOKENS,
    _effective_max_tokens,
    _is_reasoning_model,
    call_llm_raw_chat,
)

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def test_extract_json_block_fenced_nested_and_prose_noise():
    fenced = (
        "分析完成，结果如下：\n"
        "```json\n"
        '{"board_purpose": "sensor", "findings": [{"title": "no DAC", "nets": ["PA4"]}]}\n'
        "```\n"
        "以上仅供参考。"
    )
    out = _extract_json_block(fenced)
    assert isinstance(out, dict)
    assert out["board_purpose"] == "sensor"
    assert len(out["findings"]) == 1

    prose_with_braces = (
        "Note: format is {ignored_hint} before output.\n"
        '{"thought": "done", "action": "finish", "args": {"summary": "OK"}}\n'
        "Trailing {not_json} brace."
    )
    out2 = _extract_json_block(prose_with_braces)
    assert out2 == {"thought": "done", "action": "finish", "args": {"summary": "OK"}}


def test_extract_json_block_strips_think_tags_and_rejects_truncated():
    with_think = (
        '<think>Maybe I should return {"draft": true} first.</think>\n'
        '{"board_purpose": "real", "findings": []}'
    )
    assert _extract_json_block(with_think) == {"board_purpose": "real", "findings": []}

    truncated = '{"board_purpose": "cut off", "findings": [{"title": "missing close"'
    assert _extract_json_block(truncated) is None
    assert _extract_json_block("") is None
    assert _extract_json_block("plain text without json") is None


def test_effective_max_tokens_headroom_for_reasoning_models():
    assert _effective_max_tokens("deepseek-v4.1-flash", 700) == _REASONING_MIN_MAX_TOKENS
    assert _effective_max_tokens("deepseek-v4-pro-0813", 1600) == _REASONING_MIN_MAX_TOKENS
    assert _effective_max_tokens("glm-5.4", 700) == _REASONING_MIN_MAX_TOKENS
    assert _effective_max_tokens("hy4-flash", 1600) == _REASONING_MIN_MAX_TOKENS
    assert _effective_max_tokens("kimi-k3.1-pro", 4096) == _REASONING_MIN_MAX_TOKENS
    for overseas_reasoning in (
        "grok-4.7",
        "grok-3-mini",
        "gemini-2.5-pro",
        "gemini-4-neon",
        "claude-3-7-sonnet",
        "claude-sonnet-4-20250514",
        "claude-opus-4-6",
        "claude-sonnet-5",
        "claude-opus-5-5",
        "gpt-5",
        "gpt-6.2-astra",
        "o3",
        "o4-mini",
    ):
        assert _is_reasoning_model(overseas_reasoning) is True
        assert _effective_max_tokens(overseas_reasoning, 700) >= _REASONING_MIN_MAX_TOKENS
    for non_reasoning in (
        "Qwen/Qwen2.5-7B-Instruct",
        "glm-4-flash",
        "gpt-4o",
        "gpt-4o-mini",
        "gpt-4.1-mini",
        "gemini-2.0-flash",
        "claude-3-5-haiku",
        "grok-3",
    ):
        assert _is_reasoning_model(non_reasoning) is False
        assert _effective_max_tokens(non_reasoning, 700) == 700
    assert _effective_max_tokens("glm-4-flash", 1600) == 1600


def test_overseas_reasoning_models_use_stream_and_headroom(monkeypatch):
    """Verify grok-4.7 and gemini-2.5-pro use streaming SSE and >=16384 max_tokens in call_llm_raw_chat."""
    captured_bodies: list[dict] = []

    class _FakeStreamResp:
        status_code = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def raise_for_status(self) -> None:
            return None

        def iter_lines(self):
            yield 'data: {"choices":[{"delta":{"content":"{\\"ok\\": true}"},"finish_reason":"stop"}]}'
            yield "data: [DONE]"

    class _StreamOnlyClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, *args, **kwargs):
            raise AssertionError("Reasoning model must take streaming path (use_stream=True), not blocking POST")

        def stream(self, method: str, url: str, headers: dict, json: dict):
            captured_bodies.append(dict(json))
            return _FakeStreamResp()

    monkeypatch.setattr("pinbridge.agents.llm_client.load_dotenv", lambda *a, **kw: False)
    monkeypatch.setattr(httpx, "Client", _StreamOnlyClient)
    monkeypatch.setenv("XAI_API_KEY", "dummy-key")
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-key")
    monkeypatch.setenv("PINBRIDGE_API_BASE", "https://relay.example.invalid/v1")
    monkeypatch.setenv("PINBRIDGE_API_KEY", "dummy-key")

    for pid, env_var, model_id in (
        ("grok", "PINBRIDGE_MODEL_GROK", "grok-4.7"),
        ("google", "PINBRIDGE_MODEL_GOOGLE", "gemini-2.5-pro"),
        ("custom_relay", "PINBRIDGE_MODEL", "gemini-4-neon"),
        ("custom_relay", "PINBRIDGE_MODEL", "claude-opus-5-5"),
        ("custom_relay", "PINBRIDGE_MODEL", "gpt-6.2-astra"),
    ):
        monkeypatch.setenv(env_var, model_id)
        captured_bodies.clear()
        res = call_llm_raw_chat(
            [{"role": "user", "content": "audit"}],
            provider_id=pid,
            max_tokens=700,
            allow_fallback=False,
        )
        assert res["ok"] is True
        assert res["content"] == '{"ok": true}'
        assert len(captured_bodies) == 1
        assert captured_bodies[0]["stream"] is True
        assert captured_bodies[0]["max_tokens"] >= _REASONING_MIN_MAX_TOKENS
        assert "temperature" not in captured_bodies[0]


def test_call_llm_raw_chat_stream_truncation_and_reasoning_separation(monkeypatch):
    captured_bodies: list[dict] = []

    class _FakeStreamResp:
        def __init__(self, lines: list[str]):
            self.status_code = 200
            self._lines = lines

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def raise_for_status(self) -> None:
            return None

        def iter_lines(self):
            yield from self._lines

    def _make_client(lines: list[str]):
        class _FakeClient:
            def __init__(self, *args, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def stream(self, method: str, url: str, headers: dict, json: dict):
                captured_bodies.append(dict(json))
                return _FakeStreamResp(lines)

        return _FakeClient

    monkeypatch.setenv("DEEPSEEK_API_KEY", "dummy-key")
    # 1. Truncated reasoning-only response MUST return ok=False & truncated=True (never leak thinking text as JSON!)
    monkeypatch.setattr(
        httpx,
        "Client",
        _make_client(
            [
                'data: {"choices":[{"delta":{"reasoning_content":"thinking forever..."},"finish_reason":null}]}',
                'data: {"choices":[{"delta":{},"finish_reason":"length"}]}',
                "data: [DONE]",
            ]
        ),
    )
    res_trunc = call_llm_raw_chat(
        [{"role": "user", "content": "audit"}],
        provider_id="deepseek",
        max_tokens=700,
        allow_fallback=False,
    )
    # deepseek default model might not be a reasoning token; verify explicitly with reasoning model override
    monkeypatch.setenv("PINBRIDGE_MODEL_DEEPSEEK", "deepseek-v4.1-flash")
    captured_bodies.clear()
    res_trunc = call_llm_raw_chat(
        [{"role": "user", "content": "audit"}],
        provider_id="deepseek",
        max_tokens=700,
        allow_fallback=False,
    )
    assert captured_bodies[0]["max_tokens"] >= _REASONING_MIN_MAX_TOKENS
    assert res_trunc["ok"] is False
    assert res_trunc.get("truncated") is True
    assert res_trunc.get("finish_reason") == "length"
    assert res_trunc["content"] == ""

    # 2. Normal response carrying both reasoning_content and content returns ONLY content cleanly
    captured_bodies.clear()
    monkeypatch.setattr(
        httpx,
        "Client",
        _make_client(
            [
                'data: {"choices":[{"delta":{"reasoning_content":"internal thoughts","content":"{\\"ok\\": true}"},"finish_reason":"stop"}]}',
                "data: [DONE]",
            ]
        ),
    )
    res_ok = call_llm_raw_chat(
        [{"role": "user", "content": "audit"}],
        provider_id="deepseek",
        max_tokens=1600,
        allow_fallback=False,
    )
    assert res_ok["ok"] is True
    assert res_ok["content"] == '{"ok": true}'
    assert json.loads(res_ok["content"]) == {"ok": True}


def test_react_agent_default_headroom_and_post_export_format_retry_recovery(tmp_path: Path, monkeypatch):
    assert inspect.signature(run_codesign_agent).parameters["max_steps"].default >= 10
    monkeypatch.setattr("pinbridge.agents.codesign_agent.get_project_root", lambda: tmp_path)

    scripted_actions = [
        {"thought": "先解析原理图", "action": "inspect_schematic", "args": {}},
        {"thought": "执行硬件体检", "action": "check_hardware_rules", "args": {}},
        {"thought": "ECO 修复", "action": "apply_hardware_eco", "args": {}},
        {"thought": "生成固件", "action": "generate_bsp_firmware", "args": {}},
        {"thought": "合成驱动", "action": "synthesize_peripheral_drivers", "args": {}},
        {"thought": "导出报告", "action": "export_review_report", "args": {}},
        None,  # Step 7 simulates a single format_retry right after export_review_report!
        {"thought": "完成任务", "action": "finish", "args": {"summary": "已完成体检、ECO、固件与报告导出。"}},
    ]
    calls = {"idx": 0}
    seen_prompts: list[str] = []

    def _mock_llm(messages, *args, **kwargs):
        sys_txt = str((messages[0].get("content") if messages else "") or "")
        if "pinbridge_user_setup" in sys_txt:
            return {
                "ok": True,
                "provider_id": "mock",
                "vendor": "Mock",
                "model": "mock-r",
                "content": (
                    "```cpp\n"
                    "void pinbridge_user_setup() { Serial.println(\"OK\"); }\n"
                    "void pinbridge_user_loop() { delay(1000); }\n"
                    "```"
                ),
            }
        idx = calls["idx"]
        calls["idx"] += 1
        if messages:
            seen_prompts.append(str(messages[-1].get("content") or ""))
        step = scripted_actions[min(idx, len(scripted_actions) - 1)]
        if step is None:
            return {"ok": True, "provider_id": "mock", "vendor": "Mock", "model": "mock-r", "content": "not json"}
        return {
            "ok": True,
            "provider_id": "mock",
            "vendor": "Mock",
            "model": "mock-r",
            "content": json.dumps(step, ensure_ascii=False),
        }

    monkeypatch.setattr("pinbridge.agents.codesign_agent.call_llm_raw_chat", _mock_llm)
    res = run_codesign_agent(EXAMPLES / "esp32s3_fault_strapping_i2c", prefer_live_cli=False)
    assert res["ok"] is True
    assert res["passed"] is True
    assert res["steps_count"] == 8
    assert res["guardrails_triggered"] == 1
    assert res["steps"][5]["action"] == "export_review_report"
    assert "next_action" in res["steps"][5]["observation"]
    assert res["steps"][6]["action"] == "format_retry"
    assert res["steps"][7]["action"] == "finish"
    assert any("finish JSON" in p for p in seen_prompts)


def test_relay_gemini_folds_system_prompt_into_first_user_message(monkeypatch):
    """Third-party OpenAI-compatible relays can silently drop role=system for Gemini models."""
    captured: list[tuple[str, list[dict]]] = []

    class _FakeStreamResp:
        status_code = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def raise_for_status(self) -> None:
            return None

        def iter_lines(self):
            yield 'data: {"choices":[{"delta":{"content":"{\\"ok\\": true}"},"finish_reason":"stop"}]}'
            yield "data: [DONE]"

    class _FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def stream(self, method: str, url: str, headers: dict, json: dict):
            captured.append((json["model"], json["messages"]))
            return _FakeStreamResp()

    monkeypatch.setattr("pinbridge.agents.llm_client.load_dotenv", lambda *a, **kw: False)
    monkeypatch.setattr(httpx, "Client", _FakeClient)
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-key")
    monkeypatch.setenv("PINBRIDGE_API_BASE", "https://relay.example.invalid/v1")
    monkeypatch.setenv("PINBRIDGE_API_KEY", "dummy-key")
    monkeypatch.delenv("PINBRIDGE_BASE_URL_GOOGLE", raising=False)

    msgs = [
        {"role": "system", "content": "SYS_TOOL_SCHEMA"},
        {"role": "user", "content": "USER_GOAL"},
    ]

    # 1. Relay + Gemini MUST fold system into first user message and emit zero role=system entries.
    monkeypatch.setenv("PINBRIDGE_MODEL", "gemini-4-neon")
    captured.clear()
    res = call_llm_raw_chat(msgs, provider_id="custom_relay", allow_fallback=False)
    assert res["ok"] is True
    assert len(captured) == 1
    sent_msgs = captured[0][1]
    assert all(m["role"] != "system" for m in sent_msgs)
    assert sent_msgs[0]["role"] == "user"
    assert "SYS_TOOL_SCHEMA" in sent_msgs[0]["content"]
    assert "USER_GOAL" in sent_msgs[0]["content"]
    # Caller's message list must not be mutated.
    assert msgs[0]["role"] == "system"

    # 2. Official Google endpoint and non-Gemini relay models MUST keep role=system untouched.
    for pid, env_var, model_id in (
        ("google", "PINBRIDGE_MODEL_GOOGLE", "gemini-2.5-pro"),
        ("custom_relay", "PINBRIDGE_MODEL", "gpt-6.2-astra"),
        ("custom_relay", "PINBRIDGE_MODEL", "claude-opus-5-5"),
        ("custom_relay", "PINBRIDGE_MODEL", "grok-4.7"),
    ):
        monkeypatch.setenv(env_var, model_id)
        captured.clear()
        res2 = call_llm_raw_chat(msgs, provider_id=pid, allow_fallback=False)
        assert res2["ok"] is True
        sent2 = captured[0][1]
        assert sent2[0]["role"] == "system"
        assert sent2[0]["content"] == "SYS_TOOL_SCHEMA"
