from __future__ import annotations

import json
import re
from pathlib import Path

from fastapi.testclient import TestClient

from pinbridge.studio import app as studio_app
from pinbridge.studio.app import _SESSION_CSRF_TOKEN as _PB_TEST_CSRF

REPO_ROOT = Path(__file__).resolve().parents[1]
INDEX_HTML = REPO_ROOT / "src" / "pinbridge" / "studio" / "index.html"
EVAL_DIR = REPO_ROOT / "eval_reports"
_URL_RE = re.compile(r"https?://", re.IGNORECASE)
_IPV4_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")


def test_studio_overview_and_eval_status_surface_all_relay_reports_without_leaks() -> None:
    client = TestClient(studio_app.app, headers={"X-PinBridge-Token": _PB_TEST_CSRF})

    r_eval = client.get("/api/eval/status")
    assert r_eval.status_code == 200
    eval_status = r_eval.json()

    r_ov = client.get("/api/overview")
    assert r_ov.status_code == 200
    overview = r_ov.json()
    assert "eval_status" in overview

    # Every eval_reports/*/result.json must be surfaced exactly once across official/relay/legacy.
    disk_report_ids = {p.parent.name for p in EVAL_DIR.glob("*/result.json")}
    api_entries = (
        eval_status["official_entries"]
        + eval_status["relay_entries"]
        + eval_status["legacy_entries"]
    )
    api_report_ids = {e["report_id"] for e in api_entries}
    assert disk_report_ids == api_report_ids
    assert eval_status["counts"]["total_reports"] == len(disk_report_ids)

    # All custom_relay_* and tokenhub_* entries must be classified as source=relay with neutral labels.
    relay_by_id = {e["report_id"]: e for e in eval_status["relay_entries"]}
    assert "custom_relay_grok_4_7" in relay_by_id
    assert "custom_relay_claude" in relay_by_id
    assert "custom_relay_gpt" in relay_by_id
    assert "custom_relay_gpt_6_1_sol" in relay_by_id
    assert "custom_relay_gemini" in relay_by_id
    assert relay_by_id["custom_relay_grok_4_7"]["display_name"] == "Grok 4.7"
    assert relay_by_id["custom_relay_grok_4_7"]["source"] == "relay"
    assert relay_by_id["custom_relay_grok_4_7"]["all_pass"] is True
    assert relay_by_id["custom_relay_grok_4_7"]["relay_channel_label"] == "第三方中转通道 A"
    assert relay_by_id["custom_relay_claude"]["display_name"] == "Claude"
    assert relay_by_id["custom_relay_claude"]["source"] == "relay"
    assert relay_by_id["custom_relay_claude"]["all_pass"] is True
    assert relay_by_id["custom_relay_claude"]["relay_channel_label"] == "第三方中转通道 A"
    assert relay_by_id["custom_relay_gpt"]["display_name"] == "GPT"
    assert relay_by_id["custom_relay_gpt"]["source"] == "relay"
    assert relay_by_id["custom_relay_gpt"]["relay_channel_label"] == "第三方中转通道 A"
    assert relay_by_id["custom_relay_gpt_6_1_sol"]["display_name"] == "GPT 6.1 Sol"
    assert relay_by_id["custom_relay_gpt_6_1_sol"]["source"] == "relay"
    assert relay_by_id["custom_relay_gpt_6_1_sol"]["relay_channel_label"] == "第三方中转通道 A"
    assert relay_by_id["custom_relay_gpt_6_1_sol"]["all_pass"] is False
    assert relay_by_id["custom_relay_gpt_6_1_sol"]["failure_reason"] == "ReAct 未闭环 (2/3)；深审上游连接中断 (SSL EOF)"
    assert relay_by_id["custom_relay_gemini"]["display_name"] == "Gemini"
    assert relay_by_id["custom_relay_gemini"]["source"] == "relay"
    assert relay_by_id["custom_relay_gemini"]["relay_channel_label"] == "第三方中转通道 A"
    assert relay_by_id["custom_relay_gemini"]["all_pass"] is True
    assert relay_by_id["custom_relay_gemini"]["boards_passed"] == 8
    assert relay_by_id["custom_relay_gemini"]["boards_total"] == 8

    tokenhub_ids = {rid for rid in disk_report_ids if rid.startswith("tokenhub_")}
    assert tokenhub_ids
    assert tokenhub_ids.issubset(relay_by_id.keys())
    for rid in tokenhub_ids:
        assert relay_by_id[rid]["source"] == "relay"
        assert relay_by_id[rid]["relay_channel"] == "channel_b"
        assert relay_by_id[rid]["relay_channel_label"] == "第三方中转通道 B"

    # Rendered public labels & summaries must never expose raw internal channel slugs.
    for entry in api_entries:
        for field in (
            "display_name",
            "vendor",
            "relay_channel",
            "relay_channel_label",
            "badge_label",
            "board_summary",
            "failure_reason",
        ):
            val = str(entry.get(field) or "").lower()
            assert "tokenhub" not in val, f"raw tokenhub leaked in {entry['report_id']}.{field}: {val}"
            assert "custom_relay" not in val, f"raw custom_relay leaked in {entry['report_id']}.{field}: {val}"

    # Every FAIL relay card must expose an honest non-empty failure reason.
    for entry in eval_status["relay_entries"]:
        if not entry["all_pass"]:
            assert entry.get("failure_reason"), f"FAIL relay card missing failure_reason: {entry['report_id']}"

    # Zero URLs, zero IPv4 addresses, zero private relay hosts in eval_status.
    eval_blob = json.dumps(eval_status, ensure_ascii=False)
    assert not _URL_RE.search(eval_blob), "eval_status must not expose URLs"
    assert not _IPV4_RE.search(eval_blob), "eval_status must not expose IPv4 addresses"
    assert "api_key" not in eval_blob.lower(), "eval_status must not expose api_key"
    assert "base_url" not in eval_blob.lower(), "eval_status must not expose base_url"

    # Non-official providers must never expose base_url or IPv4 addresses.
    for prov in overview["providers"]:
        if prov.get("source") != "official":
            assert not prov.get("base_url"), f"non-official provider leaked base_url: {prov.get('id')}"
    ov_providers_blob = json.dumps(overview["providers"], ensure_ascii=False)
    assert not _IPV4_RE.search(ov_providers_blob), "providers must not expose IPv4 addresses"

    # Drawer HTML/JS must place Official Main Board above Relay, drop hero class, fold v0.1,
    # avoid raw internal channel slugs in rendered templates, and support ?drawer= deep linking.
    html = INDEX_HTML.read_text(encoding="utf-8")
    for token in (
        'id="evalStatusSection"',
        'id="evalSummaryBar"',
        'id="evalOfficialGrid"',
        'id="evalOfficialSubtitle"',
        'id="evalRelayGrid"',
        'id="evalLegacyDetails"',
        'id="evalLegacyList"',
        "已测 3 家独立官方 API · v0.4 严苛闭环",
        "早期连通记录（v0.1 · 6 项 · 仅早期连通，无闭环验证）",
        "renderEvalStatus",
        "refreshEvalStatus",
        'qs.get("drawer")',
        "pass-relay",
        "fail-relay",
        "pass-official",
        "source=",
    ):
        assert token in html, f"Missing Studio eval badge token: {token}"

    assert html.index('id="evalOfficialGrid"') < html.index('id="evalRelayGrid"'), (
        "Official Main Board must precede Relay section in HTML order"
    )
    assert html.index('id="evalRelayGrid"') < html.index('id="evalLegacyDetails"'), (
        "Relay section must precede collapsed v0.1 legacy details"
    )
    assert ".eval-card.hero" not in html, "Oversized relay hero CSS must be removed"
    assert '<details class="eval-legacy-details" id="evalLegacyDetails">' in html, (
        "v0.1 legacy section must be default-collapsed (no open attribute)"
    )
    eval_section_start = html.index('id="evalStatusSection"')
    eval_section_end = html.index('id="vendorGridSection"')
    eval_section_html = html[eval_section_start:eval_section_end].lower()
    assert "tokenhub" not in eval_section_html
    assert "custom_relay" not in eval_section_html

    render_fn_start = html.index("function renderEvalStatus(")
    render_fn_end = html.index("async function refreshEvalStatus(")
    render_fn_js = html[render_fn_start:render_fn_end].lower()
    assert "tokenhub" not in render_fn_js
    assert "custom_relay" not in render_fn_js


def test_post_api_eval_requires_confirm_overwrite(monkeypatch) -> None:
    called: list[bool] = []

    def _fake_bench(*args, **kwargs):
        called.append(True)
        return {"ok": True, "tested_vendors": 0, "passed_vendors": 0}

    monkeypatch.setattr(studio_app, "run_vendor_benchmark", _fake_bench)
    client = TestClient(studio_app.app, headers={"X-PinBridge-Token": _PB_TEST_CSRF})

    r_empty = client.post("/api/eval")
    assert r_empty.status_code == 400
    assert "pinbridge eval --vendors" in r_empty.json()["detail"]
    assert called == []

    r_false = client.post("/api/eval", json={"confirm_overwrite": False})
    assert r_false.status_code == 400
    assert "confirm_overwrite" in r_false.json()["detail"]
    assert called == []

    r_true = client.post("/api/eval", json={"confirm_overwrite": True})
    assert r_true.status_code == 200
    assert called == [True]

    html = INDEX_HTML.read_text(encoding="utf-8")
    assert 'id="evalOverwriteConfirmBox"' in html
    assert "toggleEvalOverwriteConfirm(" in html
    assert "confirm_overwrite: true" in html
    assert "pinbridge eval --vendors <id>" in html
