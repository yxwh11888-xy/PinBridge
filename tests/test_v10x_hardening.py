"""Regression tests for v1.0.x neuro-symbolic hardening fixes (report §8 Items 1-4)."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from pinbridge.agents.codesign_agent import (
    _partition_deterministic_duplicates,
    run_ai_deep_circuit_audit,
    run_codesign_agent,
    synthesize_drivers_with_self_heal,
    validate_proposed_eco_actions,
)
from pinbridge.core.models import ComponentInfo, PinConnection, SemanticNetlistIR
from pinbridge.eda.eprj3_parser import parse_eprj3_project

ROOT = Path(__file__).resolve().parents[1]
BADGE = ROOT / "examples" / "esp32s3_ai_badge"
FLASH_FAULT = ROOT / "examples" / "esp32s3_flash_power_fault"
STM32_NODE = ROOT / "examples" / "stm32f103_sensor_node"


def _make_pullup_reset_ir() -> SemanticNetlistIR:
    return SemanticNetlistIR(
        project_name="hardening_test_board",
        project_path=".",
        mcu_chip="ESP32-S3",
        mcu_designator="U1",
        power_rails=["5V_VBUS", "3V3", "GND"],
        components=[
            ComponentInfo(
                id="u1",
                designator="U1",
                device_name="ESP32-S3-WROOM-1",
                role="mcu",
                pins={"GPIO8": "I2C0_SDA", "EN": "GND", "3V3": "3V3", "GND": "GND"},
            ),
            ComponentInfo(
                id="r1",
                designator="R1",
                device_name="4.7k_0603",
                role="resistor",
                value="4.7k",
                pins={"1": "I2C0_SDA", "2": "5V_VBUS"},
            ),
        ],
        nets={
            "I2C0_SDA": [
                PinConnection(designator="U1", device_name="ESP32-S3-WROOM-1", pin_num="1", pin_name="GPIO8", net_name="I2C0_SDA"),
                PinConnection(designator="R1", device_name="4.7k_0603", pin_num="1", pin_name="1", net_name="I2C0_SDA"),
            ],
            "5V_VBUS": [
                PinConnection(designator="R1", device_name="4.7k_0603", pin_num="2", pin_name="2", net_name="5V_VBUS"),
            ],
            "3V3": [],
            "GND": [
                PinConnection(designator="U1", device_name="ESP32-S3-WROOM-1", pin_num="3", pin_name="EN", net_name="GND"),
            ],
        },
        peripherals=[],
    )


@pytest.mark.parametrize("bad_rail", ["5V", "5V_VBUS", "12V", "24V", "GND", "", "UNKNOWN_RAIL", "3V3_FAKE"])
def test_item1_fix_hv_pullup_to_3v3_rejects_unsafe_or_missing_to_pin(bad_rail: str) -> None:
    ir = _make_pullup_reset_ir()
    raw = [
        {
            "action_type": "fix_hv_pullup_to_3v3",
            "target_designator": "R1",
            "net_name": "3V3",
            "from_pin": "2",
            "to_pin": bad_rail,
        }
    ]
    acc, rej = validate_proposed_eco_actions(ir, raw)
    assert acc == []
    assert len(rej) == 1
    assert "fix_hv_pullup_to_3v3" in rej[0]


def test_item1_fix_hv_pullup_to_3v3_checks_net_name_from_pin_and_accepts_3v3() -> None:
    ir = _make_pullup_reset_ir()
    bad_cases = [
        {"action_type": "fix_hv_pullup_to_3v3", "target_designator": "R1", "net_name": "12V", "from_pin": "2", "to_pin": "3V3"},
        {"action_type": "fix_hv_pullup_to_3v3", "target_designator": "R1", "net_name": "5V_VBUS", "from_pin": "2", "to_pin": "3V3"},
        {"action_type": "fix_hv_pullup_to_3v3", "target_designator": "R1", "net_name": "GND", "from_pin": "2", "to_pin": "3V3"},
        {"action_type": "fix_hv_pullup_to_3v3", "target_designator": "R1", "net_name": "3V3", "from_pin": "99", "to_pin": "3V3"},
    ]
    acc, rej = validate_proposed_eco_actions(ir, bad_cases)
    assert acc == []
    assert len(rej) == 4

    good_cases = [
        {"action_type": "fix_hv_pullup_to_3v3", "target_designator": "R1", "net_name": "3V3", "from_pin": "2", "to_pin": "3V3"},
        {"action_type": "fix_hv_pullup_to_3v3", "target_designator": "R1", "net_name": "I2C0_SDA", "from_pin": "2", "to_pin": "+3V3"},
        {"action_type": "fix_hv_pullup_to_3v3", "target_designator": "R1", "net_name": "3V3", "to_pin": "3.3V"},
    ]
    acc_ok, rej_ok = validate_proposed_eco_actions(ir, good_cases)
    assert rej_ok == []
    assert len(acc_ok) == 3
    assert acc_ok[0].to_pin == "3V3"
    assert acc_ok[0].from_pin == "2"


def test_item1_fix_reset_pullup_requires_existing_from_pin() -> None:
    ir = _make_pullup_reset_ir()
    bad = [
        {"action_type": "fix_reset_pullup", "target_designator": "U1", "net_name": "MCU_EN_RST", "resistor_value": "10k"},
        {"action_type": "fix_reset_pullup", "target_designator": "U1", "net_name": "MCU_EN_RST", "from_pin": "   ", "resistor_value": "10k"},
        {"action_type": "fix_reset_pullup", "target_designator": "U1", "net_name": "MCU_EN_RST", "from_pin": "NON_EXISTENT_RST", "resistor_value": "10k"},
    ]
    acc, rej = validate_proposed_eco_actions(ir, bad)
    assert acc == []
    assert len(rej) == 3

    good = [
        {"action_type": "fix_reset_pullup", "target_designator": "U1", "net_name": "MCU_EN_RST", "from_pin": "en", "resistor_value": "10k"},
    ]
    acc_ok, rej_ok = validate_proposed_eco_actions(ir, good)
    assert rej_ok == []
    assert len(acc_ok) == 1
    assert acc_ok[0].from_pin == "EN"


def test_item2_run_compile_cli_flag_cannot_be_overridden_by_model(tmp_path: Path) -> None:
    compile_flags_seen: list[bool] = []

    def fake_gen_fw(ir, out_dir, registry=None, run_compile=False):
        compile_flags_seen.append(bool(run_compile))
        return SimpleNamespace(
            output_dir=str(out_dir).replace("\\", "/"),
            generated_files=["include/board_pins.h"],
            compile_attempted=bool(run_compile),
            compile_exit_code=0 if run_compile else None,
        )

    seq = [
        {"ok": True, "vendor": "Mock", "model": "weak", "content": json.dumps({"thought": "体检", "action": "check_hardware_rules", "args": {}})},
        {"ok": True, "vendor": "Mock", "model": "weak", "content": json.dumps({"thought": "生成固件", "action": "generate_bsp_firmware", "args": {"run_compile": False}})},
        {"ok": True, "vendor": "Mock", "model": "weak", "content": json.dumps({"thought": "完成", "action": "finish", "args": {"summary": "固件已生成并完成交叉编译，exit=0。"}})},
    ]
    with (
        patch("pinbridge.agents.codesign_agent.get_project_root", return_value=tmp_path),
        patch("pinbridge.agents.codesign_agent.call_llm_raw_chat", side_effect=seq),
        patch("pinbridge.agents.codesign_agent.generate_firmware_project", side_effect=fake_gen_fw),
    ):
        res = run_codesign_agent(BADGE, run_compile=True, max_steps=5)
    assert res["ok"] is True
    assert compile_flags_seen == [True]
    assert res["artifacts"]["compile_attempted"] is True
    assert res["artifacts"]["compile_exit_code"] == 0


def test_item2_finish_honesty_guard_and_fallback_mode_disclosures(tmp_path: Path) -> None:
    def fake_gen_fw(ir, out_dir, registry=None, run_compile=False):
        return SimpleNamespace(
            output_dir=str(out_dir).replace("\\", "/"),
            generated_files=["include/board_pins.h"],
            compile_attempted=False,
            compile_exit_code=None,
        )

    def fake_synth(ir, fw_dir, user_requirement="", provider_id=None):
        return {
            "ok": True,
            "mode": "deterministic_fallback",
            "self_healed": False,
            "rounds": [{"round": 1, "ok": False}],
            "audit": {"passed": True},
            "user_app_path": str(Path(fw_dir) / "src" / "user_app.cpp").replace("\\", "/"),
            "user_app_code": "// fallback",
        }

    seq = [
        {"ok": True, "vendor": "Mock", "model": "weak", "content": json.dumps({"thought": "体检", "action": "check_hardware_rules", "args": {}})},
        {"ok": True, "vendor": "Mock", "model": "weak", "content": json.dumps({"thought": "修复", "action": "apply_hardware_eco", "args": {}})},
        {"ok": True, "vendor": "Mock", "model": "weak", "content": json.dumps({"thought": "固件", "action": "generate_bsp_firmware", "args": {"run_compile": False}})},
        {"ok": True, "vendor": "Mock", "model": "weak", "content": json.dumps({"thought": "驱动", "action": "synthesize_peripheral_drivers", "args": {}})},
        # Dishonest finish claiming compiled when compile_attempted=False -> MUST be blocked!
        {"ok": True, "vendor": "Mock", "model": "weak", "content": json.dumps({"thought": "完成", "action": "finish", "args": {"summary": "固件已生成并真实交叉编译，一切就绪。"}})},
        # Corrected honest finish (omits fallback mode names on purpose -> backend MUST still surface them!)
        {"ok": True, "vendor": "Mock", "model": "weak", "content": json.dumps({"thought": "修正", "action": "finish", "args": {"summary": "已完成修复与固件生成（未执行交叉编译）。"}})},
    ]
    with (
        patch("pinbridge.agents.codesign_agent.get_project_root", return_value=tmp_path),
        patch("pinbridge.agents.codesign_agent.call_llm_raw_chat", side_effect=seq),
        patch("pinbridge.agents.codesign_agent.generate_firmware_project", side_effect=fake_gen_fw),
        patch("pinbridge.agents.codesign_agent.synthesize_drivers_with_self_heal", side_effect=fake_synth),
    ):
        res = run_codesign_agent(FLASH_FAULT, run_compile=False, prefer_live_cli=False, max_steps=8)

    assert res["ok"] is True
    assert res["guardrails_triggered"] == 1
    finish_step = next(s for s in res["steps"] if s["action"] == "finish" and s["guardrail_triggered"])
    assert "compile_attempted=false" in finish_step["observation"]["reason"]

    # Backend explicitly surfaces both fallback modes across metadata, summary, and user_reply
    assert res["artifacts"]["eco_mode"] == "offline_eprj3_copy_patch"
    assert res["artifacts"]["driver_mode"] == "deterministic_fallback"
    assert res["artifacts"]["compile_attempted"] is False
    assert "offline_eprj3_copy_patch" in res["fallback_modes"]
    assert "deterministic_fallback" in res["fallback_modes"]
    assert "offline_eprj3_copy_patch" in res["final_summary"]
    assert "deterministic_fallback" in res["final_summary"]
    assert "offline_eprj3_copy_patch" in res["user_reply"]
    assert "deterministic_fallback" in res["user_reply"]
    assert "compile_attempted=false" in res["user_reply"]


def test_item2_finish_honesty_guard_blocks_compiled_claim_on_compile_failure(tmp_path: Path) -> None:
    def fake_gen_fw(ir, out_dir, registry=None, run_compile=False):
        return SimpleNamespace(
            output_dir=str(out_dir).replace("\\", "/"),
            generated_files=["include/board_pins.h"],
            compile_attempted=True,
            compile_exit_code=1,
        )

    seq = [
        {"ok": True, "vendor": "Mock", "model": "weak", "content": json.dumps({"thought": "体检", "action": "check_hardware_rules", "args": {}})},
        {"ok": True, "vendor": "Mock", "model": "weak", "content": json.dumps({"thought": "编译", "action": "generate_bsp_firmware", "args": {"run_compile": True}})},
        {"ok": True, "vendor": "Mock", "model": "weak", "content": json.dumps({"thought": "完成", "action": "finish", "args": {"summary": "Firmware generated and compiled successfully."}})},
        {"ok": True, "vendor": "Mock", "model": "weak", "content": json.dumps({"thought": "修正", "action": "finish", "args": {"summary": "Firmware generated; compile failed with exit code 1."}})},
    ]
    with (
        patch("pinbridge.agents.codesign_agent.get_project_root", return_value=tmp_path),
        patch("pinbridge.agents.codesign_agent.call_llm_raw_chat", side_effect=seq),
        patch("pinbridge.agents.codesign_agent.generate_firmware_project", side_effect=fake_gen_fw),
    ):
        res = run_codesign_agent(BADGE, run_compile=True, max_steps=6)

    assert res["ok"] is True
    assert res["guardrails_triggered"] == 1
    assert res["artifacts"]["compile_attempted"] is True
    assert res["artifacts"]["compile_exit_code"] == 1


def test_item3_driver_static_audit_catches_wire_pin_macro_as_i2c_addr(tmp_path: Path) -> None:
    ir = parse_eprj3_project(BADGE)
    calls = {"n": 0}

    def fake_llm(messages, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            return {
                "ok": True,
                "vendor": "Mock",
                "model": "mock-7b",
                "content": (
                    "```cpp\n"
                    "void pinbridge_user_setup() {\n"
                    "  Wire.begin(PIN_U2_I2C_SDA, PIN_U2_I2C_SCL);\n"
                    "}\n"
                    "void pinbridge_user_loop() {\n"
                    "  Wire.requestFrom(PIN_I2C0_SCL, 1);\n"
                    "  Wire.beginTransmission(PIN_U2_I2C_SDA);\n"
                    "  delay(500);\n"
                    "}\n"
                    "```"
                ),
            }
        return {
            "ok": True,
            "vendor": "Mock",
            "model": "mock-7b",
            "content": (
                "```cpp\n"
                "void pinbridge_user_setup() {\n"
                "  Wire.begin(PIN_U2_I2C_SDA, PIN_U2_I2C_SCL);\n"
                "}\n"
                "void pinbridge_user_loop() {\n"
                "  Wire.beginTransmission(0x3C);\n"
                "  Wire.endTransmission();\n"
                "  delay(500);\n"
                "}\n"
                "```"
            ),
        }

    with patch("pinbridge.agents.codesign_agent.call_llm_raw_chat", side_effect=fake_llm):
        res = synthesize_drivers_with_self_heal(ir, tmp_path / "fw_wire_addr", user_requirement="读取 OLED 状态")

    assert res["ok"] is True
    assert res["self_healed"] is True
    assert res["rounds"][0]["ok"] is False
    joined_violations = " | ".join(res["rounds"][0]["violations"])
    assert "Wire.requestFrom(PIN_I2C0_SCL" in joined_violations
    assert "Wire.beginTransmission(PIN_U2_I2C_SDA" in joined_violations
    assert "7-bit I2C" in joined_violations
    assert res["rounds"][1]["ok"] is True


def test_item4_deep_audit_deduplicates_deterministic_rule_repeats(monkeypatch: pytest.MonkeyPatch) -> None:
    already_flagged = [
        {"code": "PB-LED-CUR-014", "severity": "WARNING", "designator": "LED1", "title": "发光二极管 LED1 直连主控 GPIO（建议串联 330Ω–1kΩ 限流电阻）"},
        {"code": "PB-BOOT0-FLOAT-020", "severity": "WARNING", "designator": "U1", "title": "主控启动脚 BOOT0 完全悬空（上电可能随机误入 ISP 模式导致程序无法运行）"},
    ]
    mock_findings = [
        {"title": "PB-LED-CUR-014: LED1 过流风险", "components": ["LED1"], "engineering_reason": "未串电阻。"},
        {"title": "U1 的 BOOT0 启动脚悬空易误入 ISP 模式", "components": ["U1"], "engineering_reason": "BOOT0 引脚没有下拉电阻。"},
        {"title": "U1 电源脚缺少 100nF 去耦电容", "components": ["U1"], "engineering_reason": "VDD 就近需要去耦电容。"},
    ]
    novel, dups = _partition_deterministic_duplicates(mock_findings, already_flagged)
    assert len(dups) == 2
    assert {d["duplicate_of_code"] for d in dups} == {"PB-LED-CUR-014", "PB-BOOT0-FLOAT-020"}
    assert all(d["is_duplicate_of_deterministic"] is True and d["novel"] is False for d in dups)
    assert len(novel) == 1
    assert novel[0]["title"] == "U1 电源脚缺少 100nF 去耦电容"
    assert novel[0]["is_duplicate_of_deterministic"] is False
    assert novel[0]["novel"] is True

    # End-to-end run_ai_deep_circuit_audit integration test (guarded & unguarded)
    payload = {
        "board_purpose": "STM32F103 温湿度节点",
        "findings": [
            {
                "severity": "MEDIUM",
                "category": "电源与热设计",
                "components": ["LED1"],
                "nets": ["STATUS_LED_PWM"],
                "title": "LED1 串联限流电阻缺失存在过流风险",
                "engineering_reason": "发光二极管 LED1 直连主控 GPIO，建议串联 330Ω–1kΩ 限流电阻。",
                "actionable_fix": "在 LED1 支路串联 1kΩ 限流电阻。",
            },
            {
                "severity": "MEDIUM",
                "category": "电源与热设计",
                "components": ["U1"],
                "nets": ["3V3"],
                "title": "U1 供电脚缺少就近 100nF 去耦电容",
                "engineering_reason": "U1 的 3V3 电源网络未见局部高频去耦电容，易引起复位或 ADC 纹波。",
                "actionable_fix": "在 U1 VDD/VSS 间就近放置 100nF 0603 MLCC。",
            },
        ],
    }
    import pinbridge.agents.codesign_agent as ca

    monkeypatch.setattr(
        ca,
        "call_llm_raw_chat",
        lambda *args, **kwargs: {"ok": True, "vendor": "Mock", "model": "mock-deep", "content": json.dumps(payload, ensure_ascii=False)},
    )
    guarded = run_ai_deep_circuit_audit(STM32_NODE, enable_guardrails=True)
    assert guarded["ok"] is True
    assert guarded["novel_findings_count"] == 1
    assert guarded["duplicate_findings_count"] == 1
    assert guarded["true_findings_kept"] == 1
    assert len(guarded["findings"]) == 1
    assert guarded["findings"][0]["title"] == "U1 供电脚缺少就近 100nF 去耦电容"
    assert guarded["duplicate_findings"][0]["duplicate_of_code"] == "PB-LED-CUR-014"

    bare = run_ai_deep_circuit_audit(STM32_NODE, enable_guardrails=False)
    assert bare["ok"] is True
    assert bare["novel_findings_count"] == 1
    assert bare["duplicate_findings_count"] == 1
    assert len(bare["findings"]) == 2
    assert any(f["is_duplicate_of_deterministic"] for f in bare["findings"])
