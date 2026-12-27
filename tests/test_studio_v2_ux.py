from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from pinbridge.core.models import SemanticNetlistIR
from pinbridge.studio import app as studio_app
from pinbridge.studio.app import _SESSION_CSRF_TOKEN as _PB_TEST_CSRF

REPO_ROOT = Path(__file__).resolve().parents[1]
INDEX_HTML = REPO_ROOT / "src" / "pinbridge" / "studio" / "index.html"
SAMPLE_BOARD = str(REPO_ROOT / "examples" / "esp32s3_ai_badge")
FAULT_BOARD = str(REPO_ROOT / "examples" / "esp32s3_flash_power_fault")


def test_studio_v2_html_contains_chat_isolation_and_threads() -> None:
    html = INDEX_HTML.read_text(encoding="utf-8")
    for token in (
        'id="chatBoundPill"',
        'id="chatThreadSelect"',
        'id="btnNewChatThread"',
        'id="btnManageChatThreads"',
        'id="chatThreadManager"',
        "+ 新建对话",
        "管理对话",
        "当前对话绑定：",
        "进行中 (",
        "已归档 (",
        "pinbridge_chat_threads_v1",
        "createNewChatThread",
        "switchChatThread",
        "toggleChatThreadManager",
        "saveRenameChatThread",
        "toggleArchiveChatThread",
        "confirmDeleteChatThread",
        "titleLocked",
        "_migrateChatThreadToProject",
        "_loadChatForProject",
    ):
        assert token in html, f"Missing chat isolation token: {token}"
    assert "window.prompt(" not in html
    assert "window.confirm(" not in html
    assert "prompt(" not in html
    assert "confirm(" not in html


def test_studio_v2_html_contains_ai_review_history_and_diff() -> None:
    html = INDEX_HTML.read_text(encoding="utf-8")
    for token in (
        'id="aiHistorySelect"',
        'id="aiDiffBadge"',
        'id="aiHistoryNote"',
        "pinbridge_ai_review_history_v1",
        "MAX_AI_REVIEWS_PER_PROJ = 10",
        "_computeAiReviewDiff",
        "_recordAiReviewRun",
        "onSelectAiHistory",
        "历史评审 (",
        "与上次差异：",
    ):
        assert token in html, f"Missing AI review history token: {token}"


def test_studio_v2_html_contains_loading_states_and_honesty_hints() -> None:
    html = INDEX_HTML.read_text(encoding="utf-8")
    for token in (
        'id="btnRefreshFlash"',
        'id="btnFlashUpload"',
        'id="btnDemoSerialOk"',
        'id="btnDemoSerialFault"',
        'id="btnVerifySerial"',
        'id="serialSourceBadge"',
        'id="btnRunAudit"',
        'id="btnSyncDemo"',
        'id="btnMigrateDemo"',
        'id="btnPioCompile"',
        'id="btnDownloadZip"',
        "_startBtnBusy",
        "模拟正常日志（非真机实测）",
        "模拟故障日志（非真机实测）",
        "Rev1→Rev2",
        "user_app_created",
    ):
        assert token in html, f"Missing Studio v2 loading/honesty token: {token}"


def test_api_flash_upload_blocks_non_mcu_and_fault_boards(monkeypatch, tmp_path: Path) -> None:
    client = TestClient(studio_app.app, headers={"X-PinBridge-Token": _PB_TEST_CSRF})

    # Fault board must be blocked cleanly by safety gate
    rf = client.post("/api/flash/upload", json={"project_path": FAULT_BOARD, "port": "", "dry_run": True})
    assert rf.status_code == 200
    assert rf.json()["ok"] is False
    assert rf.json()["blocked"] is True

    # Non-MCU expansion board must be blocked cleanly instead of throwing 500
    ext_dir = tmp_path / "ext_board"
    ext_dir.mkdir()
    monkeypatch.setattr(
        studio_app,
        "_parse_cached",
        lambda _p: SemanticNetlistIR(
            project_name="ext_board",
            project_path=str(ext_dir),
            mcu_chip="",
            mcu_designator="",
        ),
    )
    re_ = client.post("/api/flash/upload", json={"project_path": str(ext_dir), "port": "", "dry_run": True})
    assert re_.status_code == 200
    assert re_.json()["ok"] is False
    assert re_.json()["blocked"] is True
    assert "无主控" in re_.json()["message"]


def test_api_flash_demo_log_roundtrip_pass_and_fault() -> None:
    client = TestClient(studio_app.app, headers={"X-PinBridge-Token": _PB_TEST_CSRF})

    r_ok = client.get("/api/flash/demo-log", params={"project_path": SAMPLE_BOARD, "fault": "false"})
    assert r_ok.status_code == 200
    log_ok = r_ok.json()["serial_log"]
    assert "[SYNTHETIC DEMO LOG]" in log_ok
    v_ok = client.post("/api/flash/verify-log", json={"project_path": SAMPLE_BOARD, "serial_log": log_ok})
    assert v_ok.status_code == 200
    assert v_ok.json()["passed"] is True

    r_bad = client.get("/api/flash/demo-log", params={"project_path": SAMPLE_BOARD, "fault": "true"})
    assert r_bad.status_code == 200
    log_bad = r_bad.json()["serial_log"]
    assert "[SYNTHETIC DEMO LOG]" in log_bad
    v_bad = client.post("/api/flash/verify-log", json={"project_path": SAMPLE_BOARD, "serial_log": log_bad})
    assert v_bad.status_code == 200
    assert v_bad.json()["passed"] is False
    assert v_bad.json()["critical_count"] >= 1
