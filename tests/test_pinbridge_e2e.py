from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from pinbridge.agents.firmware_gen import generate_firmware_project
from pinbridge.core.chips import ChipRegistry
from pinbridge.core.diff_engine import diff_projects, plan_cross_mcu_migration
from pinbridge.core.solver import check_hardware_conflicts
from pinbridge.eda.cli_eco import apply_eco_to_project_copy
from pinbridge.eda.eprj3_parser import parse_eprj3_project
from pinbridge.studio.app import _SESSION_CSRF_TOKEN as _PB_TEST_CSRF
from pinbridge.studio.app import app

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"


def test_chip_registry_loads_all_schemas() -> None:
    reg = ChipRegistry()
    chips = {c["chip_id"] for c in reg.list_chips()}
    assert {"ESP32-S3", "ESP32-C3", "ESP32", "STM32F103C8T6", "RP2040", "CH32V307VCT6"}.issubset(chips)
    assert reg.resolve("ESP32-S3-WROOM-1-N16R8")["chip_id"] == "ESP32-S3"
    assert reg.resolve("WCH-CH32V307")["chip_id"] == "CH32V307VCT6"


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
    assert "PB-STRAP-WARN" in codes  # GPIO46 is bidirectional strapping pin (post-boot PWM warning, not DIR-003)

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
    client = TestClient(app, headers={"X-PinBridge-Token": _PB_TEST_CSRF})
    r = client.get("/")
    assert r.status_code == 200
    assert "PinBridge Studio" in r.text
    r2 = client.get("/api/overview")
    assert r2.status_code == 200
    assert len(r2.json()["examples"]) == 13
    r3 = client.post("/api/analyze", json={"project_path": "esp32s3_fault_strapping_i2c"})
    assert r3.status_code == 200
    assert r3.json()["check"]["passed"] is False


def test_tombstone_replay_and_standalone_net_label_parsing() -> None:
    """Verify eprj3_parser accurately replays live JLCEDA Pro v4.1.126 tombstones and net labels."""
    from pinbridge.eda.eprj3_parser import parse_record_stream

    sample = (
        '{"type":"DOCHEAD","ticket":1}||{"docType":"SCH_PAGE","uuid":"p1"}|\n'
        '{"type":"WIRE","ticket":2,"id":"w1"}||{"zIndex":10}|\n'
        '{"type":"WIRE","ticket":3,"id":"w1"}|||\n'
        '{"type":"ATTR","ticket":4,"id":"a1"}||{"key":"NET","value":"I2C0_SDA","x":100,"y":200}|'
    )
    docs = parse_record_stream(sample)
    assert len(docs) == 1
    recs = docs[0]["records"]
    assert recs[0]["deleted"] is False
    assert recs[1]["deleted"] is True
    assert recs[2]["body"]["value"] == "I2C0_SDA"


def test_mcp_server_jsonrpc_protocol_and_tools(tmp_path: Path) -> None:
    """Verify PinBridge MCP server handles JSON-RPC 2.0 handshake, tool discovery, and execution."""
    import json

    from pinbridge.mcp_server import handle_jsonrpc_message

    r_init = handle_jsonrpc_message({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert r_init is not None
    assert r_init["result"]["serverInfo"]["name"] == "pinbridge-mcp"
    assert r_init["result"]["protocolVersion"] == "2024-11-05"

    # Notification returns None
    assert handle_jsonrpc_message({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None

    r_list = handle_jsonrpc_message({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert r_list is not None
    tool_names = {t["name"] for t in r_list["result"]["tools"]}
    assert len(tool_names) == 14
    assert {
        "pinbridge_doctor",
        "pinbridge_list_projects",
        "pinbridge_inspect_eprj3",
        "pinbridge_apply_eco",
        "pinbridge_audit_firmware",
    }.issubset(tool_names)

    r_chk = handle_jsonrpc_message(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "pinbridge_check_conflicts", "arguments": {"project_path": "esp32s3_fault_strapping_i2c"}},
        }
    )
    assert r_chk is not None and r_chk["result"]["isError"] is False
    payload = json.loads(r_chk["result"]["content"][0]["text"])
    assert payload["check"]["passed"] is False
    assert payload["check"]["critical_count"] >= 3

    r_eco = handle_jsonrpc_message(
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {
                "name": "pinbridge_apply_eco",
                "arguments": {
                    "project_path": "esp32s3_fault_strapping_i2c",
                    "output_dir": str(tmp_path / "mcp_eco_out"),
                    "prefer_live_cli": False,
                },
            },
        }
    )
    assert r_eco is not None and r_eco["result"]["isError"] is False
    eco_payload = json.loads(r_eco["result"]["content"][0]["text"])
    assert eco_payload["recheck"]["passed"] is True


def test_studio_local_import_browse_zip_and_mcp_api(tmp_path: Path) -> None:
    """Verify local directory browser, ZIP upload (.eprj3), and /api/mcp/info endpoints."""
    import base64
    import io
    import zipfile

    client = TestClient(app, headers={"X-PinBridge-Token": _PB_TEST_CSRF})

    with patch("pinbridge.studio.app.get_project_root", return_value=tmp_path):
        # 1. MCP info endpoint
        r_mcp = client.get("/api/mcp/info")
        assert r_mcp.status_code == 200
        assert len(r_mcp.json()["tools"]) == 14
        assert "pinbridge" in r_mcp.json()["config_snippet"]["mcpServers"]

        # 2. Local directory browser on examples/
        r_browse = client.get("/api/projects/browse", params={"path": str(EXAMPLES)})
        assert r_browse.status_code == 200
        bdata = r_browse.json()
        eprj_dirs = [s for s in bdata["subdirs"] if s["is_eprj3"]]
        assert len(eprj_dirs) == 13

        # 3. ZIP upload of a real .eprj3 project folder
        buf = io.BytesIO()
        src_dir = EXAMPLES / "stm32f103_sensor_node"
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for f in src_dir.rglob("*"):
                if f.is_file():
                    zf.write(f, arcname=f"stm32f103_sensor_node/{f.relative_to(src_dir).as_posix()}")
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        r_up = client.post("/api/projects/upload-zip", json={"filename": "my_stm32_board.zip", "content_base64": b64})
        assert r_up.status_code == 200
        up = r_up.json()
        assert up["ok"] is True
        assert up["mcu_chip"] == "STM32F103C8T6"
        assert Path(up["project_path"]).is_dir()

        # 4. Downloadable buildable firmware + handoff ZIP export
        r_dl = client.post("/api/build/download-zip", json={"project_path": str(EXAMPLES / "esp32s3_ai_badge")})
        assert r_dl.status_code == 200
        assert r_dl.headers["content-type"] == "application/zip"
        with zipfile.ZipFile(io.BytesIO(r_dl.content)) as zf:
            names = set(zf.namelist())
            assert "esp32s3_ai_badge_firmware/platformio.ini" in names
            assert "esp32s3_ai_badge_firmware/include/board_pins.h" in names
            assert "esp32s3_ai_badge_firmware/docs/PINOUT_HANDOFF.md" in names
            assert "esp32s3_ai_badge_firmware/docs/SMOKE_CHECKLIST.md" in names


def test_cross_mcu_migration_to_domestic_ch32v307_and_rp2040(tmp_path: Path) -> None:
    """Verify domestic RISC-V (CH32V307VCT6) and RP2040 cross-MCU migration & handoff generation."""
    src_ir = parse_eprj3_project(EXAMPLES / "stm32f103_sensor_node")
    for target in ("CH32V307VCT6", "RP2040"):
        mig_ir, _ = plan_cross_mcu_migration(src_ir, target)
        assert mig_ir.mcu_chip == target
        chk = check_hardware_conflicts(mig_ir)
        assert chk.passed is True
        fw = generate_firmware_project(mig_ir, tmp_path / f"fw_{target}", run_compile=False)
        assert "docs/PINOUT_HANDOFF.md" in fw.generated_files


def test_expanded_6_mcu_hardware_corpus(tmp_path: Path) -> None:
    """Verify all 4 newly added real v4.1.126 .eprj3 boards across ESP32, CH32V307, RP2040, ESP32-C3."""
    # 1. Classic ESP32 Smart Relay: 5 real-world fatal traps caught simultaneously
    ir_relay = parse_eprj3_project(EXAMPLES / "esp32_classic_smart_relay")
    assert ir_relay.mcu_chip == "ESP32"
    chk_relay = check_hardware_conflicts(ir_relay)
    assert chk_relay.passed is False
    codes = {c.code for c in chk_relay.conflicts}
    assert {"PB-RSV-001", "PB-DIR-003", "PB-STRAP-002", "PB-VOLT-005", "PB-I2C-ADDR-006"}.issubset(codes)

    # 2. Domestic WCH CH32V307 RISC-V Industrial Gateway: shared SPI + I2C + RS485 -> 0 conflicts
    ir_ch32 = parse_eprj3_project(EXAMPLES / "ch32v307_industrial_gateway")
    assert ir_ch32.mcu_chip == "CH32V307VCT6"
    chk_ch32 = check_hardware_conflicts(ir_ch32)
    assert chk_ch32.passed is True
    fw_ch32 = generate_firmware_project(ir_ch32, tmp_path / "fw_ch32", run_compile=False)
    assert "include/board_pins.h" in fw_ch32.generated_files
    assert "docs/PINOUT_HANDOFF.md" in fw_ch32.generated_files

    # 3. RP2040 Robot Controller: multi-device I2C (MPU6050 0x68 + SSD1306 0x3C) + dual PWM -> 0 conflicts
    ir_rp = parse_eprj3_project(EXAMPLES / "rp2040_robot_controller")
    assert ir_rp.mcu_chip == "RP2040"
    chk_rp = check_hardware_conflicts(ir_rp)
    assert chk_rp.passed is True
    fw_rp = generate_firmware_project(ir_rp, tmp_path / "fw_rp", run_compile=False)
    assert fw_rp.board == "pico"

    # 4. ESP32-C3 Battery IoT Sensor Node: BME280 + ADC + UART -> 0 conflicts
    ir_c3 = parse_eprj3_project(EXAMPLES / "esp32c3_iot_battery_node")
    assert ir_c3.mcu_chip == "ESP32-C3"
    chk_c3 = check_hardware_conflicts(ir_c3)
    assert chk_c3.passed is True
    fw_c3 = generate_firmware_project(ir_c3, tmp_path / "fw_c3", run_compile=False)
    assert fw_c3.board == "esp32-c3-devkitm-1"


def test_all_example_boards_have_normalized_positive_pcb_coordinates() -> None:
    """Guard against JLCEDA Pro Y-up BOARD_OUTLINE rect sign flip compressing PCB components to bottom edge."""
    for proj_dir in sorted(EXAMPLES.iterdir()):
        if not proj_dir.is_dir():
            continue
        ir = parse_eprj3_project(proj_dir)
        assert ir.pcb_board_size_mm is not None, f"{proj_dir.name} missing pcb_board_size_mm"
        bw, bh = ir.pcb_board_size_mm
        placed = [c for c in ir.components if c.pcb_x_mm is not None and c.pcb_y_mm is not None]
        assert len(placed) >= 5, f"{proj_dir.name} expected >=5 placed PCB components"
        xs = [c.pcb_x_mm for c in placed]
        ys = [c.pcb_y_mm for c in placed]
        assert min(xs) > 0 and max(xs) < bw, f"{proj_dir.name} X out of [0, {bw}]: [{min(xs)}, {max(xs)}]"
        assert min(ys) > 0 and max(ys) < bh, f"{proj_dir.name} Y out of [0, {bh}]: [{min(ys)}, {max(ys)}]"
        assert (max(ys) - min(ys)) > bh * 0.35, f"{proj_dir.name} Y span collapsed: [{min(ys)}, {max(ys)}]"


def test_phase2_moat_reverse_audit_power_health_and_review_report() -> None:
    """Verify Phase-2 moat upgrades: reverse firmware audit, power/decoupling health, favicon, and printable report."""
    from pinbridge.core.firmware_audit import audit_firmware_against_schematic
    from pinbridge.core.models import ComponentInfo, SemanticNetlistIR

    # 1. Reverse Firmware-to-Schematic Audit (drift + reserved danger + clean match)
    ir = parse_eprj3_project(EXAMPLES / "esp32s3_ai_badge")
    stale_code = """
    #define PIN_U2_I2C_SDA 17   // Drifted! Schematic uses GPIO8
    #define PIN_U2_I2C_SCL 9    // Correct
    #define PIN_PSRAM_HACK GPIO35 // Reserved Octal PSRAM pin!
    """
    rep = audit_firmware_against_schematic(ir, stale_code, filename="old_board_pins.h")
    assert rep.passed is False
    assert rep.matched_count >= 1
    assert rep.drift_count == 1
    assert rep.danger_count == 1
    codes = {i.code for i in rep.issues}
    assert {"FW-DRIFT-001", "FW-DANGER-002"}.issubset(codes)

    # 2. Power Rail Short-Circuit & Decoupling Detection
    short_ir = SemanticNetlistIR(
        project_name="shorted_board",
        project_path="mem",
        mcu_designator="U1",
        mcu_chip="ESP32-S3",
        components=[
            ComponentInfo(id="c1", designator="U1", device_name="ESP32-S3", role="mcu", pins={"3V3": "GND", "GND": "GND"}),
        ],
    )
    chk_short = check_hardware_conflicts(short_ir)
    assert chk_short.passed is False
    assert any(c.code == "PB-PWR-SHORT-007" for c in chk_short.conflicts)

    # 3. Studio APIs: /favicon.svg, /api/audit-firmware, /api/report/html
    client = TestClient(app, headers={"X-PinBridge-Token": _PB_TEST_CSRF})
    r_fav = client.get("/favicon.svg")
    assert r_fav.status_code == 200
    assert "<svg" in r_fav.text

    r_aud = client.post(
        "/api/audit-firmware",
        json={"project_path": "esp32s3_ai_badge", "code_text": stale_code, "filename": "old_board_pins.h"},
    )
    assert r_aud.status_code == 200
    assert r_aud.json()["passed"] is False
    assert r_aud.json()["drift_count"] == 1

    r_rep = client.post("/api/report/html", json={"project_path": "esp32s3_ai_badge"})
    assert r_rep.status_code == 200
    assert "PinBridge 软硬协同签核报告" in r_rep.text
    assert "允许打样" in r_rep.text

    # 4. Real-world hardening: 14 MCUs, family-prefix package resolution, and STM32CubeMX paired Pin/Port audit
    reg = ChipRegistry()
    assert len(reg.list_chips()) >= 14
    assert reg.resolve("STM32F103RCT6")["chip_id"] == "STM32F103C8T6"
    assert reg.resolve("STM32F407ZGT6")["chip_id"] == "STM32F407VET6"
    assert reg.resolve("ESP-12F")["chip_id"] == "ESP8266"
    assert reg.resolve("STM32F411RET6")["chip_id"] == "STM32F411CEU6"

    stm_ir = parse_eprj3_project(EXAMPLES / "stm32f103_sensor_node")
    cubemx_h = """
    #define SHT30_SCL_Pin GPIO_PIN_8
    #define SHT30_SCL_GPIO_Port GPIOB
    #define SHT30_SDA_Pin GPIO_PIN_7
    #define SHT30_SDA_GPIO_Port GPIOB
    """
    stm_aud = audit_firmware_against_schematic(stm_ir, cubemx_h, filename="main.h")
    assert stm_aud.passed is False
    assert stm_aud.drift_count == 1
    assert stm_aud.matched_count == 1



