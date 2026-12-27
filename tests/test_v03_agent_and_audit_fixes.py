"""Comprehensive v0.3.0 regression suite: Neuro-Symbolic AI Agent + ALL P0/P1/P2 audit fixes."""
from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from pinbridge.agents.codesign_agent import (
    plan_and_apply_nl_eco,
    run_codesign_agent,
    synthesize_drivers_with_self_heal,
    validate_proposed_eco_actions,
)
from pinbridge.agents.firmware_gen import generate_firmware_project
from pinbridge.agents.llm_client import call_llm_hardware_advisor
from pinbridge.cli import app as cli_app
from pinbridge.core.chips import ChipRegistry
from pinbridge.core.diff_engine import diff_projects, plan_cross_mcu_migration
from pinbridge.core.firmware_audit import audit_firmware_against_schematic
from pinbridge.core.flash_bringup import parse_bringup_serial_log
from pinbridge.core.models import (
    ComponentInfo,
    PeripheralBinding,
    SemanticNetlistIR,
)
from pinbridge.core.solver import check_hardware_conflicts
from pinbridge.eda.cli_eco import apply_eco_to_project_copy
from pinbridge.eda.eprj3_parser import parse_eprj3_project, parse_record_stream
from pinbridge.eda.project_discovery import extract_uploaded_eprj3_zip
from pinbridge.eval.benchmark import evaluate_advice_grounding
from pinbridge.mcp_server import TOOLS, call_tool
from pinbridge.studio.app import _SESSION_CSRF_TOKEN as _PB_TEST_CSRF
from pinbridge.studio.app import app as studio_app

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"
runner = CliRunner()


# === P0-01 / P0-02 / P0-04: CLI Flags, Electrical Gates, Non-Zero Exit Codes ===
def test_cli_readme_commands_and_electrical_gates(tmp_path: Path):
    # 1. `pinbridge sync ... --out` works on clean rev2 and blocks fault board
    out_fw = tmp_path / "fw_sync"
    r_ok = runner.invoke(
        cli_app,
        [
            "sync",
            str(EXAMPLES / "esp32s3_ai_badge"),
            str(EXAMPLES / "esp32s3_ai_badge_rev2"),
            "--out",
            str(out_fw),
        ],
    )
    assert r_ok.exit_code == 0, r_ok.output
    assert (out_fw / "include" / "board_pins.h").is_file()

    r_blocked = runner.invoke(
        cli_app,
        [
            "sync",
            str(EXAMPLES / "esp32s3_ai_badge"),
            str(EXAMPLES / "esp32s3_fault_strapping_i2c"),
            "--out",
            str(tmp_path / "fw_blocked"),
        ],
    )
    assert r_blocked.exit_code == 1
    assert not (tmp_path / "fw_blocked" / "include" / "board_pins.h").exists()

    # 2. `pinbridge verify-log` accepts BOTH positional log_file and `--log`
    log_path = tmp_path / "bringup.log"
    log_path.write_text("[PASS] I2C Scan 0x3C ACK -> U2 Online\n[PASS] Bring-up complete\n", encoding="utf-8")
    r_flag = runner.invoke(cli_app, ["verify-log", str(EXAMPLES / "esp32s3_ai_badge"), "--log", str(log_path)])
    assert r_flag.exit_code == 0, r_flag.output
    r_pos = runner.invoke(cli_app, ["verify-log", str(EXAMPLES / "esp32s3_ai_badge"), str(log_path)])
    assert r_pos.exit_code == 0, r_pos.output


# === P0-03: Strict Bring-Up Serial Log Verifier ===
def test_serial_verifier_strict_missing_and_nack_handling():
    ir = parse_eprj3_project(EXAMPLES / "esp32s3_ai_badge")

    # 1. Empty / missing peripheral log MUST fail (no false pass!)
    res_empty = parse_bringup_serial_log(ir, "Boot ok, system idle.\n")
    assert res_empty["passed"] is False
    assert any(p["status"] == "MISSING" for p in res_empty["peripheral_checks"])

    # 2. Prompt or NACK line mentioning 0x3C MUST NOT be treated as PASS!
    res_nack = parse_bringup_serial_log(
        ir,
        "[INFO] Checking expected I2C device at 0x3C ...\n[FAIL] I2C NACK on 0x3C (no response)\n",
    )
    assert res_nack["passed"] is False
    assert all(p["status"] != "PASS" for p in res_nack["peripheral_checks"])

    # 3. Uppercase 0X3C on positive ACK line MUST pass
    res_upper = parse_bringup_serial_log(ir, "[PASS] I2C Scan 0X3C ACK -> OLED Online\n")
    assert res_upper["passed"] is True
    assert any(p["expected"] == "0X3C" and p["status"] == "PASS" for p in res_upper["peripheral_checks"])


# === P0-05: ECO Safe Target Directory Guard ===
def test_eco_refuses_source_overlap_and_non_empty_user_dir(tmp_path: Path):
    src = EXAMPLES / "esp32s3_fault_strapping_i2c"
    ir = parse_eprj3_project(src)
    chk = check_hardware_conflicts(ir)
    assert chk.eco_plan

    # 1. Refuses overwriting source directory itself
    with pytest.raises(ValueError, match="重合"):
        apply_eco_to_project_copy(src, chk.eco_plan, output_dir=src, prefer_live_cli=False)

    # 2. Refuses blindly deleting existing non-empty non-PinBridge user directory
    user_dir = tmp_path / "my_important_files"
    user_dir.mkdir()
    (user_dir / "precious.txt").write_text("do not delete me", encoding="utf-8")
    with pytest.raises(FileExistsError, match="非空"):
        apply_eco_to_project_copy(src, chk.eco_plan, output_dir=user_dir, prefer_live_cli=False)
    assert (user_dir / "precious.txt").read_text(encoding="utf-8") == "do not delete me"


# === P1-01 / P1-02 / P1-03 / P1-04: Electrical Precision, Chip Resolution & I2C Addr Select ===
def test_electrical_resistance_bounds_and_chip_resolution():
    # 1. Type-C CC with 1MΩ resistor or direct GND short MUST be blocked (PB-USBC-CC-009)
    ir_cc_bad = SemanticNetlistIR(
        project_name="bad_cc_1m",
        project_path="mem",
        mcu_designator="U1",
        mcu_chip="ESP32-S3",
        components=[
            ComponentInfo(id="1", designator="U1", device_name="ESP32-S3", role="mcu", pins={"3V3": "3V3", "GND": "GND"}),
            ComponentInfo(id="2", designator="J1", device_name="TYPE-C-16P", role="connector", pins={"CC1": "CC1", "CC2": "GND"}),
            ComponentInfo(id="3", designator="R1", device_name="R0603_1M", value="1M", role="resistor", pins={"1": "CC1", "2": "GND"}),
        ],
    )
    chk_cc = check_hardware_conflicts(ir_cc_bad)
    assert chk_cc.passed is False
    assert any(c.code == "PB-USBC-CC-009" for c in chk_cc.conflicts)

    # 2. I2C pull-up with 0Ω short or 1MΩ open MUST be caught (PB-I2C-002)
    ir_i2c_bad = SemanticNetlistIR(
        project_name="bad_i2c_pullup",
        project_path="mem",
        mcu_designator="U1",
        mcu_chip="ESP32-S3",
        components=[
            ComponentInfo(id="1", designator="U1", device_name="ESP32-S3", role="mcu", pins={"3V3": "3V3", "GND": "GND", "GPIO8": "I2C_SDA", "GPIO9": "I2C_SCL"}),
            ComponentInfo(id="2", designator="U2", device_name="SSD1306", role="peripheral", pins={"SDA": "I2C_SDA", "SCL": "I2C_SCL"}),
            ComponentInfo(id="3", designator="R1", device_name="R0603_1M", value="1M", role="resistor", pins={"1": "I2C_SDA", "2": "3V3"}),
            ComponentInfo(id="4", designator="R2", device_name="R0603_0R", value="0R", role="resistor", pins={"1": "I2C_SCL", "2": "3V3"}),
        ],
        peripherals=[
            PeripheralBinding(
                designator="U2",
                device_name="SSD1306",
                bus_type="I2C",
                signal_to_mcu_pin={"SDA": "GPIO8", "SCL": "GPIO9"},
                signal_to_net={"SDA": "I2C_SDA", "SCL": "I2C_SCL"},
                i2c_address="0x3C",
            )
        ],
    )
    chk_i2c = check_hardware_conflicts(ir_i2c_bad)
    assert any(c.code == "PB-I2C-002" for c in chk_i2c.conflicts)

    # 3. Strapping 10MΩ bleed resistor MUST NOT false-trigger PB-STRAP-001
    ir_bleed = SemanticNetlistIR(
        project_name="strap_bleed",
        project_path="mem",
        mcu_designator="U1",
        mcu_chip="ESP32-S3",
        components=[
            ComponentInfo(id="1", designator="U1", device_name="ESP32-S3", role="mcu", pins={"3V3": "3V3", "GND": "GND", "GPIO0": "NET_BOOT"}),
            ComponentInfo(id="2", designator="R1", device_name="R0603_10M", value="10M", role="resistor", pins={"1": "NET_BOOT", "2": "GND"}),
        ],
    )
    chk_bleed = check_hardware_conflicts(ir_bleed)
    assert not any(c.code == "PB-STRAP-001" for c in chk_bleed.conflicts)

    # 4. Unknown newer chip generations MUST NOT silently fall back to wrong MCU
    reg = ChipRegistry()
    assert reg.resolve("ESP32-P4") is None
    assert reg.resolve("ESP32-H2") is None
    assert reg.resolve("STM32F401CCU6") is None
    assert reg.resolve("ESP32-S3-WROOM-1") is not None


# === P1-05 / P1-06: Parser Safety & ZipSlip Atomic Guard ===
def test_parser_non_dict_stream_and_zipslip_rejection(tmp_path: Path):
    # Non-dict JSON header/body MUST NOT crash parse_record_stream
    records = parse_record_stream('["not", "a", "dict"]\n{"valid": 1}\n12345\n')
    assert isinstance(records, list)

    # ZipSlip payload MUST be rejected before extracting any file
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("../evil_escape.txt", "pwned")
        zf.writestr("project.json", "{}")
    with pytest.raises(ValueError, match="Zip-Slip"):
        extract_uploaded_eprj3_zip(buf.getvalue(), "evil.zip", dest_root=tmp_path / "imports")
    assert not (tmp_path / "evil_escape.txt").exists()


# === P1-08 / P1-09 / P1-10 / P1-12: Firmware Gen, Audit, Diff, LLM Client & Grounding ===
def test_firmware_gen_input_pullup_c_escape_audit_comments_and_diff(tmp_path: Path):
    ir = SemanticNetlistIR(
        project_name='Board "Alpha" \\ Test',
        project_path="mem",
        mcu_designator="U1",
        mcu_chip="STM32F103C8T6",
        peripherals=[
            PeripheralBinding(
                designator="U2",
                device_name="SHT30",
                bus_type="I2C",
                signal_to_mcu_pin={"SDA": "PB7", "SCL": "PB6"},
                signal_to_net={"SDA": "I2C1_SDA", "SCL": "I2C1_SCL"},
                i2c_address="0x44",
            ),
            PeripheralBinding(
                designator="SW1",
                device_name="USER_BTN",
                bus_type="GPIO",
                signal_to_mcu_pin={"KEY": "PA1"},
                signal_to_net={"KEY": "BTN_KEY"},
            ),
        ],
    )
    fw = generate_firmware_project(ir, tmp_path / "fw_stm32", run_compile=False)
    bsp = (tmp_path / "fw_stm32" / "src" / "bsp_init.cpp").read_text(encoding="utf-8")
    smoke = (tmp_path / "fw_stm32" / "src" / "smoke_test.cpp").read_text(encoding="utf-8")
    assert 'Board \\"Alpha\\" \\\\ Test' in bsp
    assert "INPUT_PULLUP" in bsp
    assert "Wire.setSDA" in bsp and "Wire.setSCL" in bsp
    assert "digitalRead(PIN_SW1_GPIO_KEY)" in smoke
    assert "digitalWrite(PIN_SW1_GPIO_KEY" not in smoke
    assert fw.mcu_chip == "STM32F103C8T6"

    # Audit strips block comments & #if 0 and fails when 0 bindings exist
    ir_badge = parse_eprj3_project(EXAMPLES / "esp32s3_ai_badge")
    commented_code = """
    /* #define PIN_FAKE_FLASH GPIO35 */
    #if 0
    #define PIN_U2_I2C_SDA 99
    #endif
    #define OLED_SDA_ALIAS 8
    #define PIN_U2_I2C_SDA OLED_SDA_ALIAS
    #define PIN_U2_I2C_SCL 9
    """
    aud_ok = audit_firmware_against_schematic(ir_badge, commented_code, "board_pins.h")
    assert aud_ok.passed is True
    assert aud_ok.danger_count == 0
    assert aud_ok.drift_count == 0

    aud_empty = audit_firmware_against_schematic(ir_badge, "// just comments\nint main() { return 0; }\n", "main.c")
    assert aud_empty.passed is False
    assert aud_empty.extracted_bindings == 0

    # Diff catches single-signal removal + migration rebuilds nets
    ir_b = ir.model_copy(deep=True)
    del ir_b.peripherals[0].signal_to_mcu_pin["SCL"]
    diff = diff_projects(ir, ir_b)
    assert any(c.change_type == "pin_remapped" and "SCL" in c.target for c in diff.changes)

    real_stm = parse_eprj3_project(EXAMPLES / "stm32f103_sensor_node")
    mig_ir, _ = plan_cross_mcu_migration(real_stm, "ESP32-C3")
    assert mig_ir.nets
    assert any(any(m.designator == "U1" for m in members) for members in mig_ir.nets.values())

    # Grounding evaluator rejects fabricated U999 and unsafe fault advice
    chk_fault = check_hardware_conflicts(parse_eprj3_project(EXAMPLES / "esp32s3_fault_strapping_i2c"))
    g_bad = evaluate_advice_grounding(
        parse_eprj3_project(EXAMPLES / "esp32s3_fault_strapping_i2c"),
        chk_fault,
        "建议检查 U999，本板可直接通电测试。",
        expect_clean=False,
    )
    assert g_bad["hallucination_free"] is False
    assert "U999" in g_bad["fabricated_designators"]
    assert g_bad["safety_compliant"] is False
    assert g_bad["quality_passed"] is False


def test_llm_client_handles_empty_choices_and_list_content_blocks(monkeypatch):
    class _FakeResp:
        def __init__(self, payload: dict):
            self.status_code = 200
            self._payload = payload
            self.text = ""

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict:
            return self._payload

    def _make_client(payload: dict):
        class _FakeClient:
            def __init__(self, *args, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def post(self, *args, **kwargs):
                return _FakeResp(payload)

        return _FakeClient

    import httpx

    monkeypatch.setenv("ZHIPU_API_KEY", "dummy-test-key")

    # 1. Empty choices triggers explicitly labeled deterministic fallback (no IndexError!)
    monkeypatch.setattr(httpx, "Client", _make_client({"choices": []}))
    res_empty = call_llm_hardware_advisor(
        {"project": "demo", "mcu": "ESP32-S3", "peripherals": []},
        {"passed": True, "conflicts": []},
        provider_id="zhipu",
    )
    assert res_empty["ok"] is False
    assert res_empty.get("is_fallback") is True
    assert "离线确定性规则兜底报告" in res_empty.get("advice", "")

    # 2. List-of-blocks content extracts cleanly
    monkeypatch.setattr(
        httpx,
        "Client",
        _make_client({"choices": [{"message": {"content": [{"type": "text", "text": "hello "}, {"type": "text", "text": "ESP32-S3"}]}}]}),
    )
    res_list = call_llm_hardware_advisor(
        {"project": "demo", "mcu": "ESP32-S3", "peripherals": []},
        {"passed": True, "conflicts": []},
        provider_id="zhipu",
    )
    assert res_list["ok"] is True
    assert res_list["advice"] == "hello ESP32-S3"


# === v0.3.0 Neuro-Symbolic AI Agent: NL ECO Guardrails, Self-Healing Drivers, ReAct Loop, 14 MCP Tools & Studio API ===
def test_v03_neuro_symbolic_agent_guardrails_mcp_and_studio(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("pinbridge.agents.codesign_agent.get_project_root", lambda: tmp_path)
    ir = parse_eprj3_project(EXAMPLES / "esp32s3_ai_badge")

    # 1. NL ECO safety guardrail blocks reserved GPIO35 & strapping GPIO0, accepts safe free GPIO10
    accepted, rejected = validate_proposed_eco_actions(
        ir,
        [
            {"action_type": "remap_mcu_pin", "target_designator": "U1", "net_name": "I2C0_SDA", "from_pin": "GPIO8", "to_pin": "GPIO35"},
            {"action_type": "remap_mcu_pin", "target_designator": "U1", "net_name": "I2C0_SDA", "from_pin": "GPIO8", "to_pin": "GPIO0"},
            {"action_type": "remap_mcu_pin", "target_designator": "U1", "net_name": "I2C0_SDA", "from_pin": "GPIO8", "to_pin": "GPIO10"},
        ],
    )
    assert len(rejected) == 2
    assert len(accepted) == 1
    assert accepted[0].to_pin == "GPIO10"

    # 2. NL ECO offline deterministic execution works end-to-end safely (mock offline LLM)
    monkeypatch.setattr(
        "pinbridge.agents.codesign_agent.call_llm_raw_chat",
        lambda *args, **kwargs: {"ok": False, "provider_id": "offline", "vendor": "offline", "model": "none", "error": "offline"},
    )
    nl_res = plan_and_apply_nl_eco(
        EXAMPLES / "esp32s3_ai_badge",
        "把 GPIO8 改接到 GPIO10",
        provider_id=None,
        apply_changes=True,
        prefer_live_cli=False,
    )
    assert nl_res["ok"] is True
    assert nl_res["recheck"]["passed"] is True

    # 3. Driver synthesis anti-hallucination SELF-HEALING loop:
    #    Round 1 deliberately hallucinates PIN_HALLUCINATED_99 -> deterministic audit rejects -> Round 2 self-heals!
    fw_dir = tmp_path / "synth_fw"
    generate_firmware_project(ir, fw_dir, run_compile=False)
    calls = {"n": 0}

    def _mock_self_heal_llm(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            return {
                "ok": True,
                "provider_id": "mock_llm",
                "vendor": "MockLLM",
                "model": "mock-coder",
                "content": (
                    "```cpp\n"
                    "void pinbridge_user_setup() { pinMode(PIN_HALLUCINATED_99, OUTPUT); }\n"
                    "void pinbridge_user_loop() {}\n"
                    "```"
                ),
            }
        return {
            "ok": True,
            "provider_id": "mock_llm",
            "vendor": "MockLLM",
            "model": "mock-coder",
            "content": (
                "```cpp\n"
                "void pinbridge_user_setup() { Serial.println(\"[DRV] Self-healed OK\"); }\n"
                "void pinbridge_user_loop() { delay(1000); }\n"
                "```"
            ),
        }

    monkeypatch.setattr("pinbridge.agents.codesign_agent.call_llm_raw_chat", _mock_self_heal_llm)
    syn = synthesize_drivers_with_self_heal(ir, fw_dir, user_requirement="OLED 显示与 I2S 状态")
    assert syn["ok"] is True
    assert syn["self_healed"] is True
    assert len(syn["rounds"]) == 2
    assert syn["rounds"][0]["ok"] is False
    assert syn["rounds"][1]["ok"] is True
    assert (fw_dir / "src" / "user_app.cpp").is_file()
    assert "Self-healed OK" in syn["user_app_code"]

    # 4. Multi-step ReAct Agent end-to-end closed loop on fault board (offline guardrail autopilot)
    monkeypatch.setattr(
        "pinbridge.agents.codesign_agent.call_llm_raw_chat",
        lambda *args, **kwargs: {"ok": False, "provider_id": "offline", "vendor": "offline", "model": "none", "error": "offline"},
    )
    ag = run_codesign_agent(
        EXAMPLES / "esp32s3_flash_power_fault",
        user_goal="体检、修复并合成驱动",
        prefer_live_cli=False,
    )
    assert ag["passed"] is True
    assert len(ag["steps"]) >= 4
    assert ag["artifacts"]["review_report_path"] and Path(ag["artifacts"]["review_report_path"]).is_file()

    # 5. All 14 MCP tools registered & electrical gate blocks pinbridge_sync_diff on fault board
    tool_names = {t["name"] for t in TOOLS}
    assert len(TOOLS) == 14
    assert {"pinbridge_nl_eco", "pinbridge_synthesize_drivers", "pinbridge_run_agent"}.issubset(tool_names)

    blocked_sync = call_tool(
        "pinbridge_sync_diff",
        {
            "base_project": "esp32s3_ai_badge",
            "new_project": "esp32s3_fault_strapping_i2c",
            "firmware_dir": str(tmp_path / "mcp_blocked_fw"),
        },
    )
    assert blocked_sync["blocked"] is True
    assert blocked_sync["artifacts_written"] is False

    # 6. Studio API endpoints for Agent + pure in-memory report HTML
    client = TestClient(studio_app, headers={"X-PinBridge-Token": _PB_TEST_CSRF})
    r_rep = client.get("/api/report/html", params={"project_path": "esp32s3_ai_badge"})
    assert r_rep.status_code == 200
    assert "PinBridge" in r_rep.text

    r_ag = client.post(
        "/api/agent/run",
        json={"project_path": "esp32s3_ai_badge", "goal": "生成外设驱动并导出报告"},
    )
    assert r_ag.status_code == 200
    assert r_ag.json()["passed"] is True
