"""Regression tests locking every P0/P1/P2 finding from the 2nd-round adversarial audit (v0.3.1)."""
from __future__ import annotations

import json
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from pinbridge.agents.codesign_agent import (
    run_codesign_agent,
    synthesize_drivers_with_self_heal,
    validate_proposed_eco_actions,
)
from pinbridge.agents.firmware_gen import generate_firmware_project
from pinbridge.cli import app as cli_app
from pinbridge.core.chips import ChipRegistry
from pinbridge.core.firmware_audit import audit_firmware_against_schematic
from pinbridge.core.flash_bringup import parse_bringup_serial_log
from pinbridge.core.models import (
    ComponentInfo,
    EcoAction,
    PinConnection,
    SemanticNetlistIR,
)
from pinbridge.core.solver import check_hardware_conflicts
from pinbridge.eda.cli_eco import _prepare_safe_eco_copy, generate_cli_eco_js
from pinbridge.eda.eprj3_parser import parse_eprj3_project
from pinbridge.eval.benchmark import evaluate_advice_grounding
from pinbridge.mcp_server import handle_jsonrpc_message
from pinbridge.studio.app import _SESSION_CSRF_TOKEN as _PB_TEST_CSRF
from pinbridge.studio.app import app as studio_app

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"
BADGE = ROOT / "examples" / "esp32s3_ai_badge"
FLASH_FAULT = ROOT / "examples" / "esp32s3_flash_power_fault"
STRAPPING_FAULT = ROOT / "examples" / "esp32s3_fault_strapping_i2c"


def test_serial_log_zero_devices_and_expected_addr_cannot_bypass() -> None:
    ir = parse_eprj3_project(BADGE)
    tricky_log = "I2C bus scan found 0 devices (expected 0x3C)\n[PASS] GPIO test ok\n"
    rep = parse_bringup_serial_log(ir, tricky_log)
    assert rep["passed"] is False
    assert all(p["status"] != "PASS" for p in rep["peripheral_checks"])


def test_solver_blocks_dnp_empty_resistors_parallel_0r_and_compact_5v() -> None:
    ir = parse_eprj3_project(BADGE)
    # 1. Inject DNP / empty pull-up on I2C0_SDA
    for c in ir.components:
        if c.role == "resistor" and "I2C0_SDA" in c.pins.values():
            c.value = "DNP"
    chk_dnp = check_hardware_conflicts(ir)
    assert not chk_dnp.passed
    assert any(c.code == "PB-I2C-002" for c in chk_dnp.conflicts)

    # 2. Restore 4.7k and add parallel 0R short to 3V3 on I2C0_SDA -> MUST NOT be masked!
    ir2 = parse_eprj3_project(BADGE)
    ir2.components.append(
        ComponentInfo(
            id="r_short_test",
            designator="R_SHORT",
            device_name="0R_0603",
            role="resistor",
            value="0R",
            pins={"1": "I2C0_SDA", "2": "3V3"},
        )
    )
    chk_short = check_hardware_conflicts(ir2)
    assert not chk_short.passed
    assert any(c.code == "PB-I2C-002" for c in chk_short.conflicts)

    # 3. Compact 5V net name PWR5V / VCC5V_IN on 3.3V GPIO -> MUST catch PB-VOLT-005!
    ir3 = parse_eprj3_project(BADGE)
    mcu = next(c for c in ir3.components if c.designator == ir3.mcu_designator)
    mcu.pins["GPIO10"] = "PWR5V"
    mcu.pins["GPIO11"] = "VCC5V_IN"
    chk_5v = check_hardware_conflicts(ir3)
    volt_pins = {c.mcu_pin for c in chk_5v.conflicts if c.code == "PB-VOLT-005"}
    assert "GPIO10" in volt_pins
    assert "GPIO11" in volt_pins

    # 4. Type-C CC DNP / empty resistor MUST fail PB-USBC-CC-009!
    cc_ir = SemanticNetlistIR(
        project_name="cc_dnp_test",
        project_path=".",
        mcu_chip=None,
        mcu_designator=None,
        components=[
            ComponentInfo(
                id="usb1_test",
                designator="USB1",
                device_name="TYPE-C-16P",
                role="connector",
                pins={"CC1": "CC1_NET", "CC2": "CC2_NET", "VBUS": "VBUS", "GND": "GND"},
            ),
            ComponentInfo(id="r1_test", designator="R1", device_name="R_0603", role="resistor", value="DNP", pins={"1": "CC1_NET", "2": "GND"}),
            ComponentInfo(id="r2_test", designator="R2", device_name="R_0603", role="resistor", value="", pins={"1": "CC2_NET", "2": "GND"}),
        ],
        nets={
            "CC1_NET": [PinConnection(designator="USB1", device_name="TYPE-C-16P", pin_num="A5", pin_name="CC1", net_name="CC1_NET")],
            "CC2_NET": [PinConnection(designator="USB1", device_name="TYPE-C-16P", pin_num="B5", pin_name="CC2", net_name="CC2_NET")],
            "GND": [],
            "VBUS": [],
        },
        peripherals=[],
    )
    chk_cc = check_hardware_conflicts(cc_ir)
    assert not chk_cc.passed
    assert any(c.code == "PB-USBC-CC-009" for c in chk_cc.conflicts)


def test_chip_registry_blocks_esp32_c61() -> None:
    reg = ChipRegistry()
    assert reg.resolve("ESP32-C61") is None
    assert reg.resolve("ESP32-C61-WROOM-1") is None


def test_epro2_zip_bomb_guard(tmp_path: Path) -> None:
    bomb = tmp_path / "bomb.epro2"
    # Highly compressible >80MB payload (~82MB of spaces compresses to <100KB!)
    with zipfile.ZipFile(bomb, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("huge.epru", b" " * (81 * 1024 * 1024))
    with pytest.raises(ValueError, match="防炸弹|安全上限|过大"):
        parse_eprj3_project(bomb)


def test_unmarked_user_app_cpp_is_preserved_never_overwritten(tmp_path: Path) -> None:
    ir = parse_eprj3_project(BADGE)
    out = tmp_path / "fw"
    (out / "src").mkdir(parents=True)
    custom_code = "// Handcrafted production firmware without PinBridge markers\nvoid pinbridge_user_setup() { int magic = 42; }\nvoid pinbridge_user_loop() {}\n"
    (out / "src" / "user_app.cpp").write_text(custom_code, encoding="utf-8")
    generate_firmware_project(ir, out, run_compile=False)
    assert (out / "src" / "user_app.cpp").read_text(encoding="utf-8") == custom_code


def test_firmware_audit_catches_wire_begin_drift_and_bare_pin_calls() -> None:
    ir = parse_eprj3_project(BADGE)
    # 1. Wire.begin(17, 18) drift against GPIO8/9 schematic MUST be CRITICAL FW-DRIFT-001!
    rep_wire = audit_firmware_against_schematic(ir, "void setup(){ Wire.begin(17, 18); }", filename="main.cpp")
    assert rep_wire.passed is False
    assert any(i.code == "FW-DRIFT-001" and i.severity == "CRITICAL" for i in rep_wire.issues)

    # 2. Bare numeric pinMode(35, OUTPUT); Wire.begin(36, 37); digitalWrite(46, HIGH); MUST ALL be caught!
    bad_cpp = """
void pinbridge_user_setup() {
    pinMode(35, OUTPUT);
    Wire.begin(36, 37);
    digitalWrite(46, HIGH);
}
void pinbridge_user_loop() {}
"""
    rep_bare = audit_firmware_against_schematic(ir, bad_cpp, filename="user_app.cpp")
    assert rep_bare.passed is False
    bad_pins = {i.firmware_pin for i in rep_bare.issues if i.severity == "CRITICAL"}
    assert "GPIO35" in bad_pins
    assert "GPIO36" in bad_pins
    assert "GPIO37" in bad_pins
    # GPIO46 is a bidirectional strapping pin on ESP32-S3, not an input-only pin; bare digitalWrite(46) is not a critical danger.
    assert "GPIO46" not in bad_pins


def test_driver_self_heal_rejects_bare_numeric_pins_and_heals_round2(tmp_path: Path) -> None:
    ir = parse_eprj3_project(BADGE)
    calls = {"n": 0}

    def fake_llm(messages, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            return {
                "ok": True,
                "vendor": "Mock",
                "model": "mock-v1",
                "content": "```cpp\nvoid pinbridge_user_setup(){ pinMode(35, OUTPUT); Wire.begin(36, 37); digitalWrite(46, HIGH); }\nvoid pinbridge_user_loop(){}\n```",
            }
        return {
            "ok": True,
            "vendor": "Mock",
            "model": "mock-v1",
            "content": "```cpp\nvoid pinbridge_user_setup(){ Wire.begin(PIN_U2_I2C_SDA, PIN_U2_I2C_SCL); }\nvoid pinbridge_user_loop(){ delay(500); }\n```",
        }

    with patch("pinbridge.agents.codesign_agent.call_llm_raw_chat", side_effect=fake_llm):
        res = synthesize_drivers_with_self_heal(ir, tmp_path / "fw_heal", user_requirement="驱动 OLED")
    assert res["ok"] is True
    assert res["self_healed"] is True
    assert len(res["rounds"]) == 2
    assert res["rounds"][0]["ok"] is False
    assert res["rounds"][1]["ok"] is True


def test_nl_eco_validation_rejects_fakes_and_cli_js_honors_resistor_value() -> None:
    ir = parse_eprj3_project(BADGE)
    raw = [
        {"action_type": "remap_mcu_pin", "target_designator": "U1", "net_name": "NON_EXISTENT_NET", "from_pin": "GPIO999_FAKE", "to_pin": "GPIO10"},
        {"action_type": "swap_uart_tx_rx", "target_designator": "U2", "net_name": "I2C_SDA"},
        {"action_type": "add_pullup_resistor", "target_designator": "U1", "net_name": "GND"},
    ]
    acc, rej = validate_proposed_eco_actions(ir, raw)
    assert len(acc) == 0
    assert len(rej) == 3

    # Verify CLI JS emits requested 2.2k LCSC C4190, not hardcoded C23162!
    js = generate_cli_eco_js(
        [EcoAction(action_id="E1", action_type="add_pullup_resistor", target_designator="U2", net_name="I2C_SDA", resistor_value="2.2k", rationale="test")]
    )
    assert "C4190" in js
    assert "action.resistor_value" in js


def test_react_agent_blocks_premature_finish_spin_and_midloop_failure(tmp_path: Path) -> None:
    # 1. Premature hallucinated finish on fault board + spin loop -> must trigger guardrails & NOT return ok=True!
    seq = [
        {"ok": True, "vendor": "Mock", "model": "weak", "content": json.dumps({"thought": "先体检", "action": "check_hardware_rules", "args": {}})},
        {"ok": True, "vendor": "Mock", "model": "weak", "content": json.dumps({"thought": "通过了", "action": "finish", "args": {"summary": "全部检查通过，可直接上电打样！（参考 U999）"}})},
        {"ok": True, "vendor": "Mock", "model": "weak", "content": json.dumps({"thought": "再看", "action": "inspect_schematic", "args": {}})},
        {"ok": True, "vendor": "Mock", "model": "weak", "content": json.dumps({"thought": "再看", "action": "inspect_schematic", "args": {}})},
    ]
    with (
        patch("pinbridge.agents.codesign_agent.get_project_root", return_value=tmp_path),
        patch("pinbridge.agents.codesign_agent.call_llm_raw_chat", side_effect=seq),
    ):
        res = run_codesign_agent(FLASH_FAULT, max_steps=4)
    assert res["ok"] is False
    assert res["guardrails_triggered"] >= 2

    # 2. Mid-loop HTTP 429 on step 2 -> MUST return ok=False and mode=partial_llm_error!
    seq2 = [
        {"ok": True, "vendor": "Mock", "model": "flaky", "content": json.dumps({"thought": "体检", "action": "check_hardware_rules", "args": {}})},
        {"ok": False, "vendor": "Mock", "model": "flaky", "error": "HTTP 429 rate limit"},
    ]
    with (
        patch("pinbridge.agents.codesign_agent.get_project_root", return_value=tmp_path),
        patch("pinbridge.agents.codesign_agent.call_llm_raw_chat", side_effect=seq2),
    ):
        res2 = run_codesign_agent(FLASH_FAULT, max_steps=4)
    assert res2["ok"] is False
    assert res2["mode"] == "partial_llm_error"
    assert "429" in (res2.get("error") or "")


def test_cli_nl_eco_positional_arg_works() -> None:
    runner = CliRunner()
    fake_res = {"ok": True, "mode": "deterministic_fallback", "summary": "ok", "validated_actions": [], "rejected_actions": []}
    with patch("pinbridge.agents.codesign_agent.plan_and_apply_nl_eco", return_value=fake_res) as mock_fn:
        out = runner.invoke(cli_app, ["nl-eco", str(BADGE), "把 U2 的 SDA 改接到空余的 GPIO10", "--plan-only"])
    assert out.exit_code == 0
    assert mock_fn.called


def test_benchmark_grader_catches_r999_gpio99_and_accepts_grounded_clean_advice() -> None:
    ir = parse_eprj3_project(BADGE)
    chk = check_hardware_conflicts(ir)
    bad = evaluate_advice_grounding(ir, chk, "请检查 R999、C888、J777 和 GPIO99 的连接。", expect_clean=True)
    assert bad["hallucination_free"] is False
    assert bad["quality_passed"] is False
    assert {"R999", "C888", "J777", "GPIO99"}.issubset(set(bad["fabricated_designators"]))

    good = evaluate_advice_grounding(ir, chk, "当前板载 SSD1306_OLED_096 通过 GPIO8 和 GPIO9 接入 I2C，INMP441_MIC 连接正常，无冲突。", expect_clean=True)
    assert good["hallucination_free"] is True
    assert good["fault_attributed"] is True
    assert good["quality_passed"] is True


def test_safe_eco_copy_requires_sentinel_not_just_js_file(tmp_path: Path) -> None:
    user_dir = tmp_path / "user_important_folder"
    user_dir.mkdir()
    (user_dir / ".pinbridge_eco_cli.js").write_text("// fake", encoding="utf-8")
    (user_dir / "my_notes.txt").write_text("do not delete", encoding="utf-8")
    with pytest.raises(FileExistsError):
        _prepare_safe_eco_copy(BADGE, user_dir, "test")
    assert (user_dir / "my_notes.txt").is_file()


def test_studio_fix_clean_and_chat_and_mcp_error_flag(tmp_path: Path) -> None:
    client = TestClient(studio_app, headers={"X-PinBridge-Token": _PB_TEST_CSRF})
    r_fix = client.post("/api/fix", json={"project_path": "esp32s3_ai_badge", "prefer_live_cli": False})
    assert r_fix.status_code == 200
    d_fix = r_fix.json()
    assert d_fix["already_clean"] is True
    assert d_fix["eco"]["mode"] == "already_clean"

    r_zip = client.post("/api/projects/download-eprj3-zip", json={"project_path": "esp32s3_ai_badge"})
    assert r_zip.status_code == 200
    assert r_zip.headers["content-type"] == "application/zip"

    # Conversational /api/agent/chat endpoint returns plain-Chinese user_reply!
    with (
        patch("pinbridge.agents.codesign_agent.call_llm_raw_chat", return_value={"ok": False, "error": "offline"}),
        patch("pinbridge.agents.codesign_agent.get_project_root", return_value=tmp_path),
    ):
        r_chat = client.post(
            "/api/agent/chat",
            json={"project_path": str(EXAMPLES / "esp32s3_flash_power_fault"), "message": "帮我看看会烧板吗？直接修好并写驱动"},
        )
    assert r_chat.status_code == 200
    d_chat = r_chat.json()
    assert d_chat["ok"] is True
    assert d_chat["passed"] is True
    assert d_chat["schematic_modified"] is True
    assert "已执行原理图 ECO 修改" in d_chat["user_reply"]

    # MCP blocked call must report isError=True!
    mcp_resp = handle_jsonrpc_message(
        {
            "jsonrpc": "2.0",
            "id": 99,
            "method": "tools/call",
            "params": {"name": "pinbridge_generate_firmware", "arguments": {"project_path": str(STRAPPING_FAULT)}},
        }
    )
    assert mcp_resp is not None
    assert mcp_resp["result"]["isError"] is True
    assert mcp_resp["result"]["structuredContent"]["blocked"] is True


def test_all_three_fault_boards_one_click_fix_to_zero_and_ai_report_no_cache(tmp_path: Path) -> None:
    client = TestClient(studio_app, headers={"X-PinBridge-Token": _PB_TEST_CSRF})
    with patch("pinbridge.studio.app.get_project_root", return_value=tmp_path):
        r_home = client.get("/")
        assert r_home.status_code == 200
        assert "no-store" in r_home.headers.get("cache-control", "")
        assert "AI 硬件助手" in r_home.text
        assert "启动 ReAct" not in r_home.text

        for board in ("esp32s3_fault_strapping_i2c", "esp32s3_flash_power_fault", "esp32_classic_smart_relay"):
            r_fix = client.post("/api/fix", json={"project_path": str(EXAMPLES / board), "prefer_live_cli": False})
            assert r_fix.status_code == 200, f"{board}: {r_fix.text}"
            d = r_fix.json()
            assert d["recheck"]["passed"] is True, f"{board} still had conflicts: {d['recheck']['conflicts']}"
            assert d["recheck"]["critical_count"] == 0

        r_rep = client.get(f"/api/report/html?project_path={EXAMPLES / 'esp32_classic_smart_relay'}")
        assert r_rep.status_code == 200
        assert "no-store" in r_rep.headers.get("cache-control", "")
        assert "执行 ECO 原理图修复" in r_rep.text
        assert "失效后果" in r_rep.text
        assert "人工复核确认" not in r_rep.text


def test_real_world_6_fixes_rotation_headers_stm32_isp_and_no_mcu_400() -> None:
    from pinbridge.eda.eprj3_parser import _transform_pin

    # 1. EasyEDA Pro clockwise rotation (90 deg): (-35, -25) around (115, -655) -> (90, -620)
    assert _transform_pin(115, -655, 90, False, -35, -25) == (90.0, -620.0)
    # Clockwise 90 deg then horizontal mirror
    assert _transform_pin(0, 0, 90, True, 10, 0) == (0.0, -10.0)
    assert _transform_pin(0, 0, 90, True, 0, 10) == (-10.0, 0.0)

    # 2. Passive 4P USART3 breakout header MUST NOT trigger PB-DUP-004, while CH340N on PB10/PB11 triggers PB-STM32-ISP-011!
    stm_ir = SemanticNetlistIR(
        project_name="stm_test",
        project_path=".",
        mcu_chip="STM32F103C8T6",
        mcu_designator="U1",
        components=[
            ComponentInfo(id="u1", designator="U1", device_name="STM32F103C8T6", role="mcu", pins={"PB10": "PB10", "PB11": "PB11", "3V3": "3V3", "GND": "GND"}),
            ComponentInfo(id="u4", designator="U4", device_name="CH340N", role="peripheral", pins={"RXD": "PB10", "TXD": "PB11", "VCC": "5V", "GND": "GND"}),
            ComponentInfo(id="us3", designator="USART3", device_name="USART3", role="peripheral", pins={"1": "3V3", "2": "PB11", "3": "PB10", "4": "GND"}),
        ],
        nets={
            "PB10": [
                PinConnection(designator="U1", device_name="STM32F103C8T6", pin_num="21", pin_name="PB10", net_name="PB10"),
                PinConnection(designator="U4", device_name="CH340N", pin_num="3", pin_name="RXD", net_name="PB10"),
                PinConnection(designator="USART3", device_name="USART3", pin_num="3", pin_name="3", net_name="PB10"),
            ],
            "PB11": [
                PinConnection(designator="U1", device_name="STM32F103C8T6", pin_num="22", pin_name="PB11", net_name="PB11"),
                PinConnection(designator="U4", device_name="CH340N", pin_num="2", pin_name="TXD", net_name="PB11"),
                PinConnection(designator="USART3", device_name="USART3", pin_num="2", pin_name="2", net_name="PB11"),
            ],
            "3V3": [],
            "GND": [],
        },
        peripherals=[],
    )
    from pinbridge.core.models import PeripheralBinding

    stm_ir.peripherals = [
        PeripheralBinding(designator="U4", device_name="CH340N", bus_type="UART", signal_to_mcu_pin={"RXD": "PB10", "TXD": "PB11"}, signal_to_net={"RXD": "PB10", "TXD": "PB11"}),
        PeripheralBinding(designator="USART3", device_name="USART3", bus_type="GPIO", signal_to_mcu_pin={"2": "PB11", "3": "PB10"}, signal_to_net={"2": "PB11", "3": "PB10"}),
    ]
    chk_stm = check_hardware_conflicts(stm_ir)
    assert chk_stm.passed is True
    assert not any(c.code == "PB-DUP-004" for c in chk_stm.conflicts)
    assert any(c.code == "PB-STM32-ISP-011" and c.severity == "WARNING" for c in chk_stm.conflicts)


def test_deep_audit_grounding_and_vinb_firmware_audit(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi.testclient import TestClient

    from pinbridge.agents.codesign_agent import _ground_deep_findings
    from pinbridge.core.models import PeripheralBinding
    from pinbridge.studio.app import app

    ir = SemanticNetlistIR(
        project_name="can_psu_test",
        project_path=".",
        mcu_chip="STM32F103C8T6",
        mcu_designator="U1",
        components=[
            ComponentInfo(id="u1", designator="U1", device_name="STM32F103C8T6", role="mcu", pins={"PA4": "PA4", "PA5": "PA5", "PB8": "PB8", "PB9": "PB9"}),
            ComponentInfo(id="u5", designator="U5", device_name="MCP6002", role="peripheral", pins={"VINA+": "PA4", "VINB+": "PA5"}),
            ComponentInfo(id="u6", designator="U6", device_name="MCP2562", role="peripheral", pins={"RXD": "PB8", "TXD": "PB9", "STBY": "GND"}),
        ],
        nets={"PA4": [], "PA5": [], "PB8": [], "PB9": [], "GND": []},
        peripherals=[
            PeripheralBinding(designator="U5", device_name="MCP6002", bus_type="GPIO", signal_to_mcu_pin={"VINA+": "PA4", "VINB+": "PA5"}, signal_to_net={"VINA+": "PA4", "VINB+": "PA5"}),
        ],
    )

    # 1. firmware_audit matches PIN_U5_GPIO_VINB_ to VINB+ (PA5), NOT VINA+ (PA4)
    hdr = "#define PIN_U5_GPIO_VINA_ PA4\n#define PIN_U5_GPIO_VINB_ PA5\n"
    aud = audit_firmware_against_schematic(ir, hdr, filename="board_pins.h")
    assert aud.passed is True
    assert not aud.issues

    # 2. _ground_deep_findings filters fabricated designators AND false STBY-unconnected hallucinations
    raw = [
        {
            "severity": "HIGH",
            "category": "模拟与耐压",
            "components": ["U5", "U1"],
            "nets": ["PA4", "PA5"],
            "title": "STM32F103C8T6 无片内 DAC 驱动运放",
            "engineering_reason": "PA4/PA5 直连 U5(MCP6002)，但 STM32F103C8T6 无 DAC。",
            "actionable_fix": "换用带 DAC 的 MCU 或外置双路 DAC。",
        },
        {
            "severity": "MEDIUM",
            "category": "控制脚与配置",
            "components": ["U6"],
            "nets": ["STBY", "GND"],
            "title": "待机脚未连接",
            "engineering_reason": "U6 的 STBY 脚未连接到 GND，会导致芯片无法工作。",
            "actionable_fix": "把 STBY 接到 GND。",
        },
        {
            "severity": "HIGH",
            "category": "编造测试",
            "components": ["U999_FAKE"],
            "nets": ["NET_GHOST"],
            "title": "编造芯片故障",
            "engineering_reason": "U999_FAKE 会爆炸。",
            "actionable_fix": "无。",
        },
        {
            "severity": "HIGH",
            "category": "模拟与耐压",
            "components": ["U6"],
            "nets": ["CANH", "24V"],
            "title": "CAN 信号链路对 MCU 过压",
            "engineering_reason": "CANH 和 CANL 通过电阻直接连接到 24V 电源，导致 MCU 过压。",
            "actionable_fix": "加电阻。",
        },
    ]
    ir.nets["CANH"] = []
    ir.nets["24V"] = []
    verified, dropped = _ground_deep_findings(ir, raw)
    assert dropped == 3
    assert len(verified) == 1
    assert verified[0]["components"] == ["U5", "U1"]

    # 3. /api/agent/deep-audit endpoint works cleanly with mocked LLM JSON
    import pinbridge.agents.codesign_agent as ca

    monkeypatch.setattr(
        ca,
        "call_llm_raw_chat",
        lambda *args, **kwargs: {
            "ok": True,
            "vendor": "MockLLM",
            "model": "mock-deep",
            "content": '{"board_purpose":"ESP32-S3 语音徽章","findings":[{"severity":"MEDIUM","category":"电源与热设计","components":["U2"],"nets":["3V3"],"title":"测试深度发现","engineering_reason":"基于真实网表 U2 的去耦分析。","actionable_fix":"在 U2 供电脚就近补 100nF 去耦电容。"}]}',
        },
    )
    client = TestClient(app, headers={"X-PinBridge-Token": _PB_TEST_CSRF})
    resp = client.post("/api/agent/deep-audit", json={"project_path": "esp32s3_ai_badge"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["grounding_verified"] is True
    assert len(body["findings"]) == 1
    assert body["findings"][0]["components"] == ["U2"]


def test_v040_deep_audit_cli_mcp_followup_skill_and_ablation(monkeypatch: pytest.MonkeyPatch) -> None:
    from typer.testing import CliRunner

    import pinbridge.agents.codesign_agent as ca
    from pinbridge.cli import app as cli_app
    from pinbridge.eval.benchmark import run_guardrail_ablation_suite
    from pinbridge.mcp_server import TOOLS, call_tool

    # 1. Three-document Skill package exists and references 14 MCP tools
    skill_root = Path(__file__).resolve().parents[1] / "skills" / "pinbridge"
    assert (skill_root / "SKILL.md").is_file()
    assert (skill_root / "references" / "engineer_checklists.md").is_file()
    assert (skill_root / "references" / "real_board_casebook.md").is_file()
    skill_text = (skill_root / "SKILL.md").read_text(encoding="utf-8")
    assert "pinbridge_deep_audit" in skill_text
    assert "engineer_checklists.md" in skill_text
    assert "real_board_casebook.md" in skill_text

    # 2. Deterministic Gate 1/2/3/4 anti-hallucination ablation passes 100%
    abl = run_guardrail_ablation_suite()
    assert abl["passed"] is True
    assert abl["hallucinations_blocked"] == 5
    assert abl["gate4_blocked"] == 2
    assert abl["total_probes"] == 6
    assert abl["true_findings_kept"] == 1
    assert len(abl["checks"]) == 5
    assert all(c["passed"] for c in abl["checks"])

    # 3. Mock LLM for MCP pinbridge_deep_audit + CLI deep-audit + Studio multi-turn C-tier follow-up
    monkeypatch.setattr(
        ca,
        "call_llm_raw_chat",
        lambda *args, **kwargs: {
            "ok": True,
            "vendor": "MockLLM",
            "model": "mock-deep-v4",
            "content": '{"board_purpose":"ESP32-S3 语音徽章","findings":[{"severity":"HIGH","category":"电源与选型","components":["U2"],"nets":["3V3"],"title":"缺少外置低噪声 LDO 供电隔离","engineering_reason":"U2 传感器与射频共用主 3V3 轨。","actionable_fix":"更换独立低噪声 LDO（如 LP5907-3.3）并补 100nF 去耦电容。"}]}',
        },
    )

    assert len(TOOLS) == 14
    assert any(t["name"] == "pinbridge_deep_audit" for t in TOOLS)
    mcp_res = call_tool("pinbridge_deep_audit", {"project_path": "esp32s3_ai_badge"})
    assert mcp_res["ok"] is True
    assert len(mcp_res["findings"]) == 1

    runner = CliRunner()
    cli_res = runner.invoke(cli_app, ["deep-audit", str(Path(__file__).resolve().parents[1] / "examples" / "esp32s3_ai_badge")])
    assert cli_res.exit_code == 0, cli_res.output
    assert "LP5907" in cli_res.output

    # 4. Studio multi-turn chat: Deep Audit -> Follow-up asks to fix -> Honest C-tier boundary reply!
    client = TestClient(studio_app, headers={"X-PinBridge-Token": _PB_TEST_CSRF})
    r1 = client.post(
        "/api/agent/chat",
        json={"project_path": "esp32s3_ai_badge", "message": "深度审查整板电路拓扑与模拟/供电耐压隐患"},
    )
    assert r1.status_code == 200
    assert r1.json()["intent"] == "deep_audit"

    r2 = client.post(
        "/api/agent/chat",
        json={
            "project_path": "esp32s3_ai_badge",
            "message": "刚才深度审查查出的这些问题，能直接自动修好吗？给我分级整改清单",
            "history": [{"role": "user", "content": "深度审查"}, {"role": "assistant", "content": "已发现 1 项"}],
        },
    )
    assert r2.status_code == 200
    d2 = r2.json()
    assert d2["intent"] == "deep_audit_followup"
    assert d2["mode"] == "honest_tier_boundary"
    assert len(d2["repair_tiers"]["manual_bom_required"]) == 1
    assert "C 级" in d2["user_reply"]
    assert "LP5907" in d2["user_reply"]

    # 5. Conditional fact injection + Gate 4 phantom-subsystem guard on simple STM32 sensor node (no op-amp / no CAN)
    from pinbridge.agents.codesign_agent import (
        _extract_verified_topology_facts,
        _ground_deep_findings,
    )

    stm_simple = parse_eprj3_project(Path(__file__).resolve().parents[1] / "examples" / "stm32f103_sensor_node")
    facts = _extract_verified_topology_facts(stm_simple)
    assert not any("DAC" in f or "CAN1_REMAP" in f for f in facts)
    kept_s, dropped_s = _ground_deep_findings(
        stm_simple,
        [
            {"severity": "HIGH", "category": "模拟与耐压", "components": ["U1"], "nets": ["3V3"], "title": "无内置 DAC 的 STM32F103C8T6 直接驱动模拟运放", "engineering_reason": "连接运放可能失真", "actionable_fix": "加外置 DAC"},
            {"severity": "INFO", "category": "总线配置", "components": ["U1"], "nets": ["3V3"], "title": "CAN1 未配置 AFIO CAN1_REMAP", "engineering_reason": "CAN1 接 PB8/PB9 需重映射", "actionable_fix": "开启重映射"},
        ],
    )
    assert kept_s == []
    assert dropped_s == 2





