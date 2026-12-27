from __future__ import annotations

import threading
import time
from pathlib import Path

from fastapi.testclient import TestClient

from pinbridge.agents.codesign_agent import (
    plan_and_apply_nl_eco,
    run_ai_deep_circuit_audit,
    run_codesign_agent,
)
from pinbridge.agents.llm_client import (
    LLMCallCancelled,
    _cancellable_sleep,
    call_llm_hardware_advisor,
    call_llm_raw_chat,
)
from pinbridge.studio import app as studio_app
from pinbridge.studio.app import _SESSION_CSRF_TOKEN as _PB_TEST_CSRF

REPO_ROOT = Path(__file__).resolve().parents[1]
SAMPLE_BOARD = str(REPO_ROOT / "examples" / "esp32s3_ai_badge")
FAULT_BOARD = str(REPO_ROOT / "examples" / "esp32s3_flash_power_fault")


def test_cancellable_sleep_wakes_immediately() -> None:
    flag = threading.Event()
    t = threading.Timer(0.1, flag.set)
    t.start()
    t0 = time.monotonic()
    try:
        _cancellable_sleep(5.0, flag.is_set)
    except LLMCallCancelled:
        pass
    else:
        raise AssertionError("Expected LLMCallCancelled")
    finally:
        t.cancel()
    assert time.monotonic() - t0 < 1.5


def test_llm_helpers_honor_pre_cancel() -> None:
    adv = call_llm_hardware_advisor(
        ir_summary={"project": "demo"},
        check_summary={"passed": True, "conflicts": []},
        provider_id="siliconflow",
        should_cancel=lambda: True,
    )
    assert adv.get("cancelled") is True
    assert adv.get("ok") is False

    raw = call_llm_raw_chat(
        messages=[{"role": "user", "content": "hi"}],
        provider_id="siliconflow",
        should_cancel=lambda: True,
    )
    assert raw.get("cancelled") is True
    assert raw.get("ok") is False


def test_llm_helpers_honor_pre_cancel_without_api_key(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.delenv("SILICONFLOW_API_KEY", raising=False)
    monkeypatch.delenv("PINBRIDGE_PROVIDER", raising=False)
    monkeypatch.delenv("PINBRIDGE_API_KEY", raising=False)
    monkeypatch.setattr("pinbridge.agents.llm_client.get_project_root", lambda: tmp_path)

    adv = call_llm_hardware_advisor(
        ir_summary={"project": "demo"},
        check_summary={"passed": True, "conflicts": []},
        provider_id="siliconflow",
        should_cancel=lambda: True,
    )
    assert adv.get("cancelled") is True
    assert adv.get("mode") == "cancelled"
    assert adv.get("ok") is False

    raw = call_llm_raw_chat(
        messages=[{"role": "user", "content": "hi"}],
        provider_id="siliconflow",
        should_cancel=lambda: True,
    )
    assert raw.get("cancelled") is True
    assert raw.get("ok") is False


def test_agents_honor_pre_cancel_without_modifying_project() -> None:
    nl = plan_and_apply_nl_eco(SAMPLE_BOARD, "把 U2 的 SDA 改接", should_cancel=lambda: True)
    assert nl.get("cancelled") is True
    assert nl.get("ok") is False

    da = run_ai_deep_circuit_audit(SAMPLE_BOARD, should_cancel=lambda: True)
    assert da.get("cancelled") is True
    assert da.get("ok") is False

    ag = run_codesign_agent(SAMPLE_BOARD, user_goal="检查板子", should_cancel=lambda: True)
    assert ag.get("cancelled") is True
    assert ag.get("mode") == "cancelled"
    assert "[已中断]" in str(ag.get("user_reply") or "")


def test_job_endpoints_unknown_and_lifecycle() -> None:
    client = TestClient(studio_app.app, headers={"X-PinBridge-Token": _PB_TEST_CSRF})
    r404 = client.post("/api/jobs/cancel", json={"job_id": "nonexistent_job_xyz"})
    assert r404.status_code == 404
    g404 = client.get("/api/jobs/nonexistent_job_xyz")
    assert g404.status_code == 404

    job = studio_app._job_create("test-job-001", "chat")
    assert job is not None
    studio_app._job_phase(job, "AI 深度拓扑审查")
    st = client.get("/api/jobs/test-job-001")
    assert st.status_code == 200
    assert st.json()["phase"] == "AI 深度拓扑审查"

    cn = client.post("/api/jobs/cancel", json={"job_id": "test-job-001"})
    assert cn.status_code == 200
    assert cn.json()["cancel_requested"] is True
    assert studio_app._job_cancelled(job) is True
    studio_app._job_finish(job, "cancelled")
    assert client.get("/api/jobs/test-job-001").json()["status"] == "cancelled"


def test_studio_endpoints_cancel_cleanly_on_pre_cancelled_job(monkeypatch) -> None:
    client = TestClient(studio_app.app, headers={"X-PinBridge-Token": _PB_TEST_CSRF})
    jid_chat = "precancel-chat-01"
    jid_audit = "precancel-audit-01"
    jid_eco = "precancel-eco-01"
    for jid, kind in ((jid_chat, "chat"), (jid_audit, "deep_audit"), (jid_eco, "eco")):
        j = studio_app._job_create(jid, kind)
        assert j is not None
        j["cancel"].set()

    rc = client.post(
        "/api/agent/chat",
        json={"project_path": SAMPLE_BOARD, "message": "深度审查整板电路", "job_id": jid_chat},
    )
    assert rc.status_code == 200
    dc = rc.json()
    assert dc.get("cancelled") is True
    assert "[已中断]" in dc.get("user_reply", "")

    ra = client.post(
        "/api/agent/deep-audit",
        json={"project_path": SAMPLE_BOARD, "job_id": jid_audit},
    )
    assert ra.status_code == 200
    assert ra.json().get("cancelled") is True

    re_ = client.post(
        "/api/fix",
        json={"project_path": FAULT_BOARD, "prefer_live_cli": False, "job_id": jid_eco},
    )
    assert re_.status_code == 200
    de = re_.json()
    assert de.get("cancelled") is True
    assert de["eco"]["mode"] == "cancelled"


def test_studio_index_contains_ux_controls() -> None:
    html = (REPO_ROOT / "src" / "pinbridge" / "studio" / "index.html").read_text(encoding="utf-8")
    for token in (
        'id="btnSendChat"',
        'id="chatDecisionBar"',
        'id="chatStatusPill"',
        'id="btnRerunAi"',
        'id="aiRunBar"',
        'id="ecoRunBanner"',
        "AbortController",
        "/api/jobs/cancel",
        "打断并带上下文发送",
        "排队续跑",
        "[已中断]",
        "chatInterruptAndSend",
        "chatQueueMessage",
        "stopAgentChat",
        "stopAiAdvise",
    ):
        assert token in html, f"Missing Studio UX token: {token}"
