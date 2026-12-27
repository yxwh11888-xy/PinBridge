from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any

from pinbridge.core.chips import ChipRegistry, normalize_family, resolve_pin_spec
from pinbridge.core.flash_bringup import generate_flash_bat_script
from pinbridge.core.models import FirmwareBuildResult, SemanticNetlistIR
from pinbridge.eda.detector import find_pio_executable

USER_BEGIN = "// === PINBRIDGE:USER_CODE_BEGIN (以下区域代码在硬件改版同步时永久保留) ==="
USER_END = "// === PINBRIDGE:USER_CODE_END ==="

# Adafruit Feather nRF52840 Express board pin map (Arduino D-macros, NOT raw port/pin numbers).
# P0.02/P0.04 must map to D18/D14 (not raw 2/4, which collide with P0.10/P1.10 on this board).
_NRF_FEATHER_PIN_MAP: dict[str, str] = {
    "P0.02": "D18",
    "P0.04": "D14",
    "P0.05": "D13",
    "P0.06": "D9",
    "P0.08": "D10",
    "P0.11": "D3",
    "P0.12": "D12",
    "P0.13": "D6",
    "P0.14": "D5",
    "P0.15": "D4",
    "P0.17": "D7",
    "P0.20": "D8",
    "P0.22": "D11",
    "P0.24": "D1",
    "P1.00": "D0",
    "P0.18": "D2",
}
_NRF_FEATHER_PIN_REVERSE: dict[str, str] = {v: k for k, v in _NRF_FEATHER_PIN_MAP.items()}


def _nrf_board_pin_map(chip_data: dict[str, Any] | None) -> dict[str, str]:
    board = str(((chip_data or {}).get("platformio") or {}).get("board") or "")
    raw = ((chip_data or {}).get("board_pin_map") or {}).get(board)
    if isinstance(raw, dict) and raw:
        return {str(k).upper(): str(v) for k, v in raw.items()}
    return dict(_NRF_FEATHER_PIN_MAP)


def _pin_macro_value(pin_name: str, family: str, chip_data: dict[str, Any] | None = None) -> str:
    up = pin_name.strip().upper()
    fam = normalize_family(family)
    if fam == "nrf52":
        m_nrf = re.search(r"P(\d+)[._](\d+)", up)
        if m_nrf:
            canon = f"P{int(m_nrf.group(1))}.{int(m_nrf.group(2)):02d}"
            mapping = _nrf_board_pin_map(chip_data)
            if canon in mapping:
                return mapping[canon]
            # Unknown nRF pin: keep a valid C++ token but make it obviously non-raw/board-specific.
            return f"PINBRIDGE_NRF_{canon.replace('.', '_')}"
    if fam in ("esp32", "rp2040"):
        m = re.search(r"(\d+)", up)
        return m.group(1) if m else re.sub(r"[^A-Z0-9_]", "_", up)
    # STM32 / CH32V Arduino uses PA0 / PB6 / PC13; strip slash aliases like "PC4/ADC14" -> "PC4"
    m_port = re.search(r"\b(P[A-G]\d+)\b", up)
    if m_port:
        return m_port.group(1)
    first_tok = re.split(r"[/\s()]+", up)[0]
    return re.sub(r"[^A-Z0-9_]", "_", first_tok) or up


def _safe_c_flag_str(text: str) -> str:
    """Keep C/PlatformIO build_flags safe from whitespace, quotes, or shell-breaking chars."""
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "_", text).strip("_")
    return cleaned or "pinbridge_board"


def _extract_preserved_user_block(existing_file: Path) -> str | None:
    if not existing_file.is_file():
        return None
    text = existing_file.read_text(encoding="utf-8", errors="replace")
    m = re.search(re.escape(USER_BEGIN) + r"(.*?)" + re.escape(USER_END), text, re.DOTALL)
    return m.group(1) if m else None


def _is_reparse_point(path: Path) -> bool:
    try:
        if path.is_symlink():
            return True
        is_junction = getattr(path, "is_junction", None)
        return bool(is_junction and is_junction())
    except OSError:
        return False


def _safe_target(root: Path, rel_path: str) -> Path:
    """Resolve a write destination under ``root`` with containment + reparse/junction checks."""
    root_resolved = root.resolve()
    rel = Path(rel_path)
    if rel.is_absolute() or any(part == ".." for part in rel.parts):
        raise ValueError(f"拒绝写入非法相对路径：{rel_path}")
    cur = root_resolved
    for part in rel.parts:
        cur = cur / part
        if cur.exists() and _is_reparse_point(cur):
            raise ValueError(f"拒绝写入经过符号链接/目录联接的路径：{cur}")
    parent_resolved = (root_resolved / rel).parent.resolve()
    candidate = parent_resolved / rel.name
    if (root_resolved / rel).exists():
        candidate = (root_resolved / rel).resolve()
    if candidate != root_resolved and not candidate.is_relative_to(root_resolved):
        raise ValueError(f"拒绝写入输出根目录之外的路径：{rel_path} -> {candidate}")
    if not parent_resolved.is_relative_to(root_resolved):
        raise ValueError(f"拒绝写入输出根目录之外的父目录：{parent_resolved}")
    return candidate


def _safe_mkdir(root: Path, rel_dir: str) -> Path:
    target = _safe_target(root, rel_dir)
    target.mkdir(parents=True, exist_ok=True)
    if not target.resolve().is_relative_to(root.resolve()):
        raise ValueError(f"目录解析后逃逸输出根目录：{target}")
    return target


def _safe_write_text(root: Path, rel_path: str, content: str) -> None:
    target = _safe_target(root, rel_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.parent.resolve().is_relative_to(root.resolve()):
        raise ValueError(f"父目录解析后逃逸输出根目录：{target.parent}")
    target.write_text(content, encoding="utf-8")


def _i2c_object_name(family: str, idx: int) -> str:
    if family == "rp2040":
        return f"pinbridge_i2c{idx}"
    return "Wire" if idx == 0 else f"Wire{idx}"


def generate_firmware_project(
    ir: SemanticNetlistIR,
    output_dir: str | Path,
    registry: ChipRegistry | None = None,
    run_compile: bool = False,
) -> FirmwareBuildResult:
    reg = registry or ChipRegistry()
    chip = reg.resolve(ir.mcu_chip)
    if not chip:
        raise ValueError(f"无法为未注册主控 `{ir.mcu_chip}` 生成固件")
    if chip.get("parse_only"):
        raise ValueError(
            f"芯片 {chip['chip_id']} 当前标记为 parse-only（仅解析/审板），已禁用固件生成、编译与上传脚本生成。"
        )

    out = Path(output_dir).resolve()
    _safe_mkdir(out, "include")
    _safe_mkdir(out, "src")
    _safe_mkdir(out, "docs")

    family = normalize_family(chip["family"])
    pio_cfg = chip["platformio"]
    generated_files: list[str] = []

    # 1. platformio.ini (sanitize comment to single-line safe plain ASCII)
    safe_proj_flag = _safe_c_flag_str(ir.project_name)
    safe_proj_comment = re.sub(r"[^A-Za-z0-9_.\- ]+", "_", str(ir.project_name or "")).strip()[:80] or "pinbridge_board"
    safe_chip_id = re.sub(r"[^A-Za-z0-9_.\-]+", "_", str(chip["chip_id"])).strip() or "MCU"
    pio_ini = f"""; Auto-generated by PinBridge for {safe_proj_comment} ({safe_chip_id})
[env:{pio_cfg['board']}]
platform = {pio_cfg['platform']}
board = {pio_cfg['board']}
framework = {pio_cfg['framework']}
monitor_speed = 115200
build_flags =
    -DPINBRIDGE_PROJECT_NAME=\\"{safe_proj_flag}\\"
    -DPINBRIDGE_MCU_CHIP=\\"{safe_chip_id}\\"
"""
    _safe_write_text(out, "platformio.ini", pio_ini)
    generated_files.append("platformio.ini")

    # Precompute distinct I2C buses (2+ independent buses must get separate macros/scans).
    i2c_buses: list[dict[str, Any]] = []
    i2c_bus_by_key: dict[tuple[str, str], int] = {}
    i2c_bus_for_periph: dict[str, int] = {}
    for pb in ir.peripherals:
        if pb.bus_type != "I2C":
            continue
        sda_sig = next((s for s in pb.signal_to_mcu_pin if "SDA" in s.upper()), None)
        scl_sig = next((s for s in pb.signal_to_mcu_pin if "SCL" in s.upper()), None)
        if not sda_sig or not scl_sig:
            continue
        sda_pin = pb.signal_to_mcu_pin[sda_sig]
        scl_pin = pb.signal_to_mcu_pin[scl_sig]
        key = (sda_pin, scl_pin)
        if key not in i2c_bus_by_key:
            bus_idx = len(i2c_buses)
            i2c_bus_by_key[key] = bus_idx
            i2c_buses.append(
                {
                    "index": bus_idx,
                    "sda_pin": sda_pin,
                    "scl_pin": scl_pin,
                    "sda_net": pb.signal_to_net.get(sda_sig, ""),
                    "scl_net": pb.signal_to_net.get(scl_sig, ""),
                    "sda_macro": None,
                    "scl_macro": None,
                    "expected": [],
                    "designators": [],
                }
            )
        bus = i2c_buses[i2c_bus_by_key[key]]
        bus["designators"].append(pb.designator)
        if pb.i2c_address:
            bus["expected"].append((pb.designator, pb.i2c_address))
        i2c_bus_for_periph[pb.designator] = i2c_buses.index(bus)

    # 2. include/board_pins.h
    pin_lines = [
        "#pragma once",
        f"// Auto-generated by PinBridge from {ir.project_name} (.eprj3)",
        f"// Target MCU: {chip['chip_id']} | Datasheet: {chip.get('datasheet_ref', '')}",
    ]
    if family == "nrf52":
        pin_lines.append(
            "// NOTE: nRF52840 pins mapped to Adafruit Feather board D macros via explicit board_pin_map; compile/upload unverified."
        )
    pin_lines.extend(["", "#include <Arduino.h>", ""])
    gpio_out_macros: list[tuple[str, str]] = []
    gpio_in_macros: list[tuple[str, str]] = []
    _input_hints = ("KEY", "BTN", "BUTTON", "SW", "IRQ", "INT", "DET", "DETECT", "SENSE", "ECHO", "FAULT", "STAT", "PG", "READY")

    def _c_escape(raw: str) -> str:
        return raw.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ").replace("\r", "")

    for pb in ir.peripherals:
        prefix = re.sub(r"[^A-Za-z0-9]+", "_", f"{pb.designator}_{pb.bus_type}").upper()
        pin_lines.append(f"// Peripheral: {pb.designator} ({pb.device_name}) [{pb.bus_type}]")
        for sig, mpin in sorted(pb.signal_to_mcu_pin.items()):
            sig_clean = re.sub(r"[^A-Za-z0-9]+", "_", sig).upper()
            macro = f"PIN_{prefix}_{sig_clean}"
            val = _pin_macro_value(mpin, family, chip)
            net_n = pb.signal_to_net.get(sig, "")
            pin_lines.append(f"#define {macro} {val}  // MCU:{mpin} NET:{net_n}")
            if pb.bus_type == "I2C":
                bus_idx = i2c_bus_for_periph.get(pb.designator)
                if bus_idx is not None:
                    bus = i2c_buses[bus_idx]
                    if "SDA" in sig_clean and not bus["sda_macro"]:
                        bus["sda_macro"] = macro
                    if "SCL" in sig_clean and not bus["scl_macro"]:
                        bus["scl_macro"] = macro
            elif pb.bus_type in ("PWM", "GPIO", "WS2812"):
                ctx_up = f"{pb.designator} {pb.device_name} {sig} {net_n}".upper()
                is_input_sig = any(tok in ctx_up for tok in _input_hints)
                pin_spec = resolve_pin_spec(chip, mpin) or {}
                if is_input_sig or pin_spec.get("direction") == "input_only":
                    gpio_in_macros.append((macro, f"{pb.designator}.{sig} ({mpin})"))
                else:
                    gpio_out_macros.append((macro, f"{pb.designator}.{sig} ({mpin})"))
        pin_lines.append("")

    if i2c_buses:
        pin_lines.append("// Distinct I2C buses (separate macros and scans for 2+ buses)")
        for bus in i2c_buses:
            idx = bus["index"]
            pin_lines.append(f"// I2C Bus {idx}: SDA={bus['sda_pin']} SCL={bus['scl_pin']} devices={','.join(bus['designators'])}")
            pin_lines.append(
                f"#define PIN_I2C{idx}_SDA {_pin_macro_value(bus['sda_pin'], family, chip)}  // MCU:{bus['sda_pin']} NET:{bus['sda_net']}"
            )
            pin_lines.append(
                f"#define PIN_I2C{idx}_SCL {_pin_macro_value(bus['scl_pin'], family, chip)}  // MCU:{bus['scl_pin']} NET:{bus['scl_net']}"
            )
        pin_lines.append("")

    _safe_write_text(out, "include/board_pins.h", "\n".join(pin_lines))
    generated_files.append("include/board_pins.h")

    # 3. src/bsp_init.h & src/bsp_init.cpp
    bsp_h_lines = ["#pragma once", "#include <Wire.h>"]
    if family == "rp2040":
        for bus in i2c_buses:
            bsp_h_lines.append(f"extern MbedI2C {_i2c_object_name(family, bus['index'])};")
    bsp_h_lines.extend(
        [
            "void pinbridge_bsp_init();",
            "void pinbridge_run_smoke_test();",
            "void pinbridge_user_setup();",
            "void pinbridge_user_loop();",
            "",
        ]
    )
    _safe_write_text(out, "src/bsp_init.h", "\n".join(bsp_h_lines))
    generated_files.append("src/bsp_init.h")

    i2c_decl_lines: list[str] = []
    i2c_init_lines: list[str] = []
    if i2c_buses:
        if family == "rp2040":
            i2c_decl_lines.append(
                "// RP2040 Arduino Mbed core: MbedI2C constructor pin selection (Mbed core API)"
            )
            for bus in i2c_buses:
                obj = _i2c_object_name(family, bus["index"])
                i2c_decl_lines.append(f"MbedI2C {obj}({bus['sda_macro']}, {bus['scl_macro']});")
        for bus in i2c_buses:
            idx = bus["index"]
            obj = _i2c_object_name(family, idx)
            sda_m = bus["sda_macro"]
            scl_m = bus["scl_macro"]
            if family == "rp2040":
                i2c_init_lines.append(
                    f'    {obj}.begin();\n    Serial.println("[BSP] I2C bus {idx} initialized (RP2040 MbedI2C explicit SDA/SCL)");'
                )
            elif family == "esp32":
                i2c_init_lines.append(
                    f'    {obj}.begin({sda_m}, {scl_m});\n    Serial.println("[BSP] I2C initialized (ESP32/ESP8266 explicit SDA/SCL)");'
                )
            elif family == "ch32v":
                i2c_init_lines.append(
                    f"    {obj}.setSDA({sda_m});\n"
                    f"    {obj}.setSCL({scl_m});\n"
                    f"    {obj}.begin();\n"
                    f'    Serial.println("[BSP] I2C initialized (CH32V explicit SDA/SCL remapped)");'
                )
            elif family == "nrf52":
                i2c_init_lines.append(
                    f"    {obj}.setPins({sda_m}, {scl_m});\n"
                    f"    {obj}.begin();\n"
                    f'    Serial.println("[BSP] I2C initialized (nRF52 explicit SDA/SCL; compile-unverified)");'
                )
            elif family == "stm32":
                i2c_init_lines.append(
                    f"    {obj}.setSDA({sda_m});\n"
                    f"    {obj}.setSCL({scl_m});\n"
                    f"    {obj}.begin();\n"
                    f'    Serial.println("[BSP] I2C initialized (explicit SDA/SCL remapped)");'
                )
            else:
                i2c_init_lines.append(
                    f"    // Board I2C pins: SDA={sda_m}, SCL={scl_m}\n"
                    f"    {obj}.begin();\n"
                    f'    Serial.println("[BSP] I2C initialized");'
                )
    else:
        i2c_init_lines.append('    Serial.println("[BSP] No I2C peripherals bound");')
    i2c_init_code = "\n".join(i2c_init_lines)

    gpio_init_parts = [
        f"    pinMode({m}, OUTPUT);\n    digitalWrite({m}, LOW);" for m, _ in gpio_out_macros
    ] + [
        f"    pinMode({m}, INPUT_PULLUP); // Input/Button/IRQ safe init (never drive HIGH)" for m, _ in gpio_in_macros
    ]
    gpio_init_lines = "\n".join(gpio_init_parts)
    safe_proj_c = _c_escape(ir.project_name)
    safe_chip_c = _c_escape(str(chip["chip_id"]))
    decl_block = ("\n" + "\n".join(i2c_decl_lines) + "\n") if i2c_decl_lines else ""

    bsp_cpp = f"""#include <Arduino.h>
#include <Wire.h>
#include "board_pins.h"
#include "bsp_init.h"
{decl_block}
void pinbridge_bsp_init() {{
    Serial.begin(115200);
    delay(200);
    Serial.println("\\n=== PinBridge BSP Init: {safe_proj_c} ({safe_chip_c}) ===");
{i2c_init_code}
{gpio_init_lines}
    Serial.println("[BSP] All safe GPIO outputs initialized LOW and inputs INPUT_PULLUP");
}}
"""
    _safe_write_text(out, "src/bsp_init.cpp", bsp_cpp)
    generated_files.append("src/bsp_init.cpp")

    # 4. src/smoke_test.cpp (上电冒烟自检固件)
    scan_blocks: list[str] = []
    if i2c_buses:
        for bus in i2c_buses:
            idx = bus["index"]
            obj = _i2c_object_name(family, idx)
            expected_str = _c_escape(", ".join(f"{d}@{a}" for d, a in bus["expected"]) or "any")
            scan_blocks.append(
                f"""    Serial.println("[SMOKE] Scanning I2C bus {idx} (expected: {expected_str})...");
    int found_{idx} = 0;
    for (uint8_t addr = 1; addr < 127; addr++) {{
        {obj}.beginTransmission(addr);
        if ({obj}.endTransmission() == 0) {{
            Serial.print("  [PASS] I2C bus {idx} device ACK at 0x");
            if (addr < 16) Serial.print("0");
            Serial.println(addr, HEX);
            found_{idx}++;
        }}
    }}
    if (found_{idx} == 0) {{
        Serial.println("  [WARN] No I2C device responded on bus {idx}. Check 3V3 rail & pull-ups!");
    }}"""
            )
    else:
        scan_blocks.append('    Serial.println("[SMOKE] Skip I2C scan (no I2C devices).");')
    i2c_scan_code = "\n".join(scan_blocks)

    gpio_toggle_lines = [
        f'    Serial.println("[SMOKE] Safe output pulse check -> {_c_escape(desc)}");\n'
        f"    digitalWrite({m}, HIGH); delay(50); digitalWrite({m}, LOW);"
        for m, desc in gpio_out_macros
    ] + [
        f'    Serial.print("[SMOKE] Input level check -> {_c_escape(desc)} = ");\n'
        f"    Serial.println(digitalRead({m}));"
        for m, desc in gpio_in_macros
    ]
    gpio_toggle_code = "\n".join(gpio_toggle_lines)

    smoke_cpp = f"""#include <Arduino.h>
#include <Wire.h>
#include "board_pins.h"
#include "bsp_init.h"

void pinbridge_run_smoke_test() {{
    Serial.println("=== PinBridge Power-On Smoke Self-Test ===");
{i2c_scan_code}
{gpio_toggle_code}
    Serial.println("=== Smoke Self-Test Finished ===");
}}

void setup() {{
    pinbridge_bsp_init();
    pinbridge_run_smoke_test();
    pinbridge_user_setup();
}}

void loop() {{
    pinbridge_user_loop();
}}
"""
    _safe_write_text(out, "src/smoke_test.cpp", smoke_cpp)
    generated_files.append("src/smoke_test.cpp")

    # 5. src/user_app.cpp (PRESERVES THE ENTIRE EXISTING FILE — NEVER WIPE MARKED OR UNMARKED USER CODE!)
    user_app_path = out / "src" / "user_app.cpp"
    if user_app_path.is_file():
        # Keep the entire existing user_app.cpp byte-for-byte, including user includes/globals/helpers
        # outside PinBridge markers and marker-like strings inside user code. Only generate when absent.
        pass
    else:
        default_body = """
void pinbridge_user_setup() {
    Serial.println("[USER_APP] Ready for your product logic!");
}

void pinbridge_user_loop() {
    delay(1000);
}
"""
        user_app_cpp = f"""#include <Arduino.h>
#include "board_pins.h"
#include "bsp_init.h"

{USER_BEGIN}{default_body}{USER_END}
"""
        _safe_write_text(out, "src/user_app.cpp", user_app_cpp)
    generated_files.append("src/user_app.cpp")

    # 6. docs/SMOKE_CHECKLIST.md (防炸板清单 + PCB测试点排障导引)
    checklist: list[dict[str, Any]] = [
        {
            "step": 1,
            "stage": "上电前（断电万用表蜂鸣档）",
            "check": "测量 3V3 与 GND 对地阻值，确认无短路（> 500Ω）",
            "location": next(
                (f"{tp['designator']} ({tp['x_mm']}mm, {tp['y_mm']}mm)" for tp in ir.test_points if "3V3" in tp["net"].upper()),
                "电源输出滤波电容两端",
            ),
        },
        {
            "step": 2,
            "stage": "首次限流上电（5V / 200mA 限流）",
            "check": f"核验 {ir.mcu_designator} ({chip['chip_id']}) 供电脚稳定 3.3V±5%，空载电流 < 80mA",
            "location": next(
                (f"{c.designator} ({c.pcb_x_mm}mm, {c.pcb_y_mm}mm)" for c in ir.components if c.designator == ir.mcu_designator and c.pcb_x_mm is not None),
                f"{ir.mcu_designator} 附近去耦电容",
            ),
        },
        {
            "step": 3,
            "stage": "串口烧录冒烟自检固件（115200bps）",
            "check": "观察串口打印 [PASS] I2C 扫描地址与 GPIO 安全翻转日志，无需手写一行测试代码",
            "location": "Type-C / USB 调试串口",
        },
    ]
    for tp in ir.test_points:
        checklist.append(
            {
                "step": len(checklist) + 1,
                "stage": "关键测试点定位（来自 PCB_Primitive* 只读坐标）",
                "check": f"核查网络 `{tp['net']}` 静态电压与波形",
                "location": f"{tp['designator']} — 坐标 ({tp['x_mm']}mm, {tp['y_mm']}mm) [{tp['layer']}层]",
            }
        )

    md_lines = [
        f"# {ir.project_name} 上电前防炸板检查表 & PCB 排障导引",
        "",
        f"- 主控芯片：`{chip['chip_id']}`（位号 `{ir.mcu_designator}`）",
        f"- 板卡尺寸：`{ir.pcb_board_size_mm[0]}mm × {ir.pcb_board_size_mm[1]}mm`" if ir.pcb_board_size_mm else "- 板卡尺寸：待 PCB 同步",
        "",
        "| 步骤 | 阶段 | 核验动作 | PCB 物理定位 |",
        "|---|---|---|---|",
    ]
    for item in checklist:
        md_lines.append(f"| {item['step']} | {item['stage']} | {item['check']} | {item['location']} |")

    _safe_write_text(out, "docs/SMOKE_CHECKLIST.md", "\n".join(md_lines) + "\n")
    generated_files.append("docs/SMOKE_CHECKLIST.md")

    # 7. docs/PINOUT_HANDOFF.md (软硬接口交接表 — 替代易出错的人工 Excel 引脚表)
    handoff_lines = [
        f"# {ir.project_name} 软硬接口交接规范（Hardware ↔ Firmware Handoff）",
        "",
        "> 本文件由 PinBridge 从 `.eprj3` 原理图与 PCB 源数据确定性自动生成，作为硬件与嵌入式团队的唯一单一事实源（Single Source of Truth）。",
        "",
        f"- **主控芯片**：`{chip['chip_id']}`（位号 `{ir.mcu_designator}`，参考手册：{chip.get('datasheet_ref', '-')}）",
        f"- **PlatformIO 目标**：`{pio_cfg['platform']}` / `{pio_cfg['board']}` / `{pio_cfg['framework']}`",
        f"- **供电网络**：`{', '.join(ir.power_rails) or '-'}`",
        "",
        "## 一、外设信号 ↔ 主控引脚 ↔ 固件宏定义映射表",
        "",
        "| 外设位号 | 器件型号 | 总线类型 | 外设信号 | 主控引脚 | 原理图网络 | 固件宏定义 (`board_pins.h`) | I2C 地址 |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for pb in ir.peripherals:
        prefix = re.sub(r"[^A-Za-z0-9]+", "_", f"{pb.designator}_{pb.bus_type}").upper()
        for sig, mpin in sorted(pb.signal_to_mcu_pin.items()):
            sig_clean = re.sub(r"[^A-Za-z0-9]+", "_", sig).upper()
            macro = f"PIN_{prefix}_{sig_clean}"
            net_n = pb.signal_to_net.get(sig, "")
            handoff_lines.append(
                f"| `{pb.designator}` | {pb.device_name} | `{pb.bus_type}` | `{sig}` | `{mpin}` | `{net_n}` | `{macro}` | `{pb.i2c_address or '-'}` |"
            )

    handoff_lines.extend(
        [
            "",
            "## 二、PCB 测试点物理定位（回板点亮 / 产测排障）",
            "",
            "| 测试点 | 网络名 | X 坐标 (mm) | Y 坐标 (mm) | 所在层 |",
            "|---|---|---|---|---|",
        ]
    )
    for tp in ir.test_points:
        handoff_lines.append(
            f"| `{tp['designator']}` | `{tp['net']}` | {tp['x_mm']} | {tp['y_mm']} | {tp['layer']} |"
        )
    if not ir.test_points:
        handoff_lines.append("| （暂未定义 TP 测试点） | — | — | — | — |")

    _safe_write_text(out, "docs/PINOUT_HANDOFF.md", "\n".join(handoff_lines) + "\n")
    generated_files.append("docs/PINOUT_HANDOFF.md")

    # 8. Double-clickable Windows flash_board.bat (compile + upload + 115200bps smoke monitor)
    _safe_write_text(out, "flash_board.bat", generate_flash_bat_script(ir, chip))
    generated_files.append("flash_board.bat")

    # Optional real PlatformIO compile
    compile_attempted = False
    compile_rc: int | None = None
    compile_tail = ""
    if run_compile:
        pio_ok, pio_exe, _ = find_pio_executable()
        if pio_ok:
            compile_attempted = True
            try:
                proc = subprocess.run(
                    [pio_exe, "run"],
                    cwd=str(out),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=600,
                    check=False,
                )
                compile_rc = proc.returncode
                combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
                compile_tail = "\n".join(combined.strip().splitlines()[-25:])
            except (OSError, subprocess.SubprocessError) as exc:
                compile_rc = -1
                compile_tail = f"PlatformIO 执行异常: {exc}"
        else:
            compile_tail = (
                "未找到 PlatformIO CLI (pio)：未安装可选工具链依赖（不是编译失败）。"
                "请运行 pip install -e \".[flash]\" 或 pip install platformio 后重试。"
            )

    return FirmwareBuildResult(
        output_dir=str(out).replace("\\", "/"),
        mcu_chip=chip["chip_id"],
        board=pio_cfg["board"],
        generated_files=generated_files,
        compile_attempted=compile_attempted,
        compile_exit_code=compile_rc,
        compile_stdout_tail=compile_tail,
        smoke_checklist=checklist,
    )
