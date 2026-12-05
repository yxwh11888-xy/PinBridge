from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from pinbridge.agents.firmware_gen import generate_firmware_project
from pinbridge.core.chips import ChipRegistry
from pinbridge.core.diff_engine import diff_projects, plan_cross_mcu_migration
from pinbridge.core.solver import check_hardware_conflicts
from pinbridge.eda.cli_eco import apply_eco_to_project_copy
from pinbridge.eda.eprj3_parser import parse_eprj3_project
from pinbridge.studio.app import app

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"


def test_chip_registry_loads_all_schemas() -> None:
    reg = ChipRegistry()
    chips = {c["chip_id"] for c in reg.list_chips()}
    assert {"ESP32-S3", "ESP32-C3", "STM32F103C8T6"}.issubset(chips)
    assert reg.resolve("ESP32-S3-WROOM-1-N16R8")["chip_id"] == "ESP32-S3"


def test_g1_and_g3_normal_case_esp32s3_ai_badge(tmp_path: Path) -> None:
    ir = parse_eprj3_project(EXAMPLES / "esp32s3_ai_badge")
    assert ir.mcu_chip == "ESP32-S3"
    assert ir.mcu_designator == "U1"
    periph_names = {p.designator for p in ir.peripherals}
    assert {"U2", "U3", "U4", "LED1"}.issubset(periph_names)
    assert len(ir.test_points) == 4
    assert ir.pcb_board_size_mm is not None

    chk = check_hardware_conflicts(ir)
    assert chk.passed is True
    assert chk.critical_count == 0

    fw = generate_firmware_project(ir, tmp_path / "fw_badge", run_compile=False)
    assert "include/board_pins.h" in fw.generated_files
    assert "src/smoke_test.cpp" in fw.generated_files
    assert "docs/SMOKE_CHECKLIST.md" in fw.generated_files
    pins_h = (tmp_path / "fw_badge" / "include" / "board_pins.h").read_text(encoding="utf-8")
    assert "#define PIN_U2_I2C_SDA 8" in pins_h
    assert "#define PIN_U2_I2C_SCL 9" in pins_h


def test_g2_fault_interception_and_eco_roundtrip(tmp_path: Path) -> None:
    fault_proj = EXAMPLES / "esp32s3_fault_strapping_i2c"
    ir = parse_eprj3_project(fault_proj)
    chk = check_hardware_conflicts(ir)
    assert chk.passed is False
    codes = {c.code for c in chk.conflicts}
    assert "PB-STRAP-001" in codes  # GPIO0 pulled down
    assert "PB-I2C-002" in codes    # I2C missing pull-up
    assert "PB-DIR-003" in codes    # GPIO46 input_only driven by WS2812

    eco_res = apply_eco_to_project_copy(fault_proj, chk.eco_plan, output_dir=tmp_path / "fixed_proj")
    assert Path(eco_res["cli_script_path"]).is_file()
    fixed_ir = parse_eprj3_project(eco_res["output_project_dir"])
    recheck = check_hardware_conflicts(fixed_ir)
    assert recheck.passed is True, f"Expected 0 critical errors after ECO, got: {recheck.conflicts}"


def test_g4_incremental_sync_preserves_user_code(tmp_path: Path) -> None:
    ir1 = parse_eprj3_project(EXAMPLES / "esp32s3_ai_badge")
    ir2 = parse_eprj3_project(EXAMPLES / "esp32s3_ai_badge_rev2")
    diff_rep = diff_projects(ir1, ir2)
    ctypes = {c.change_type for c in diff_rep.changes}
    assert "pin_remapped" in ctypes
    assert "peripheral_added" in ctypes

    fw_dir = tmp_path / "fw_sync"
    generate_firmware_project(ir1, fw_dir, run_compile=False)
    ufile = fw_dir / "src" / "user_app.cpp"
    ufile.write_text(
        ufile.read_text(encoding="utf-8").replace("Ready for your product logic!", "MY_CUSTOM_BIZ_LOGIC_KEEP_ME"),
        encoding="utf-8",
    )
    generate_firmware_project(ir2, fw_dir, run_compile=False)
    assert "MY_CUSTOM_BIZ_LOGIC_KEEP_ME" in ufile.read_text(encoding="utf-8")
    pins_h = (fw_dir / "include" / "board_pins.h").read_text(encoding="utf-8")
    assert "#define PIN_U2_I2C_SDA 17" in pins_h
    assert "#define PIN_U2_I2C_SCL 18" in pins_h
    assert "PIN_U5_SPI_CS" in pins_h


def test_g4_cross_mcu_migration_stm32_to_esp32c3(tmp_path: Path) -> None:
    src_ir = parse_eprj3_project(EXAMPLES / "stm32f103_sensor_node")
    assert src_ir.mcu_chip == "STM32F103C8T6"
    mig_ir, diff_rep = plan_cross_mcu_migration(src_ir, "ESP32-C3")
    assert mig_ir.mcu_chip == "ESP32-C3"
    assert any(c.change_type == "mcu_changed" for c in diff_rep.changes)
    chk = check_hardware_conflicts(mig_ir)
    assert chk.passed is True
    fw = generate_firmware_project(mig_ir, tmp_path / "fw_mig", run_compile=False)
    assert fw.board == "esp32-c3-devkitm-1"


def test_studio_api_endpoints() -> None:
    client = TestClient(app)
    r = client.get("/")
    assert r.status_code == 200
    assert "PinBridge Studio" in r.text
    r2 = client.get("/api/overview")
    assert r2.status_code == 200
    assert len(r2.json()["examples"]) == 4
    r3 = client.post("/api/analyze", json={"project_path": "esp32s3_fault_strapping_i2c"})
    assert r3.status_code == 200
    assert r3.json()["check"]["passed"] is False


def test_tombstone_replay_and_standalone_net_label_parsing() -> None:
    """Verify eprj3_parser accurately replays live JLCEDA Pro v4.1.126 tombstones and net labels."""
    from pinbridge.eda.eprj3_parser import parse_record_stream

    sample = "\n".join(
        [
            '{"type":"DOCHEAD","ticket":1}||{"docType":"SCH_PAGE","uuid":"p1"}|',
            '{"type":"WIRE","ticket":2,"id":"w1"}||{"zIndex":10}|',
            '{"type":"WIRE","ticket":3,"id":"w1"}|||',
            '{"type":"ATTR","ticket":4,"id":"a1"}||{"key":"NET","value":"I2C0_SDA","x":100,"y":200}|',
        ]
    )
    docs = parse_record_stream(sample)
    assert len(docs) == 1
    recs = docs[0]["records"]
    assert recs[0]["deleted"] is False
    assert recs[1]["deleted"] is True
    assert recs[2]["body"]["value"] == "I2C0_SDA"
