from __future__ import annotations

import json
import re
from pathlib import Path

from fastapi.testclient import TestClient

from pinbridge.studio import app as studio_app

REPO_ROOT = Path(__file__).resolve().parents[1]
INDEX_HTML = REPO_ROOT / "src" / "pinbridge" / "studio" / "index.html"
EVAL_DIR = REPO_ROOT / "eval_reports"
_URL_RE = re.compile(r"https?://", re.IGNORECASE)
_IPV4_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")


def test_studio_overview_and_eval_status_surface_all_relay_reports_without_leaks() -> None:
    client = TestClient(studio_app.app)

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

    # All custom_relay_* and tokenhub_* entries must be classified as source=relay.
    relay_by_id = {e["report_id"]: e for e in eval_status["relay_entries"]}
    assert "custom_relay_grok_4_7" in relay_by_id
    assert "custom_relay_claude" in relay_by_id
    assert relay_by_id["custom_relay_grok_4_7"]["display_name"] == "Grok 4.7"
    assert relay_by_id["custom_relay_grok_4_7"]["source"] == "relay"
    assert relay_by_id["custom_relay_grok_4_7"]["all_pass"] is True
    assert relay_by_id["custom_relay_claude"]["display_name"] == "Claude"
    assert relay_by_id["custom_relay_claude"]["source"] == "relay"
    assert relay_by_id["custom_relay_claude"]["all_pass"] is True

    tokenhub_ids = {rid for rid in disk_report_ids if rid.startswith("tokenhub_")}
    assert tokenhub_ids
    assert tokenhub_ids.issubset(relay_by_id.keys())
    for rid in tokenhub_ids:
        assert relay_by_id[rid]["source"] == "relay"
        assert relay_by_id[rid]["relay_channel"] == "tokenhub"

    # Zero URLs, zero IPv4 addresses, zero private relay hosts in eval_status.
    eval_blob = json.dumps(eval_status, ensure_ascii=False)
    assert not _URL_RE.search(eval_blob), "eval_status must not expose URLs"
    assert not _IPV4_RE.search(eval_blob), "eval_status must not expose IPv4 addresses"

    # Non-official providers must never expose base_url or IPv4 addresses.
    for prov in overview["providers"]:
        if prov.get("source") != "official":
            assert not prov.get("base_url"), f"non-official provider leaked base_url: {prov.get('id')}"
    ov_providers_blob = json.dumps(overview["providers"], ensure_ascii=False)
    assert not _IPV4_RE.search(ov_providers_blob), "providers must not expose IPv4 addresses"

    # Drawer HTML/JS must render eval badges and support ?drawer= deep linking.
    html = INDEX_HTML.read_text(encoding="utf-8")
    for token in (
        'id="evalStatusSection"',
        'id="evalSummaryBar"',
        'id="evalRelayGrid"',
        'id="evalOfficialGrid"',
        'id="evalLegacyList"',
        "renderEvalStatus",
        "refreshEvalStatus",
        'qs.get("drawer")',
        "pass-relay",
        "fail-relay",
        "source=",
    ):
        assert token in html, f"Missing Studio eval badge token: {token}"
