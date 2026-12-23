from __future__ import annotations

import re
from typing import Any

from pinbridge.agents.firmware_gen import _NRF_FEATHER_PIN_MAP, _NRF_FEATHER_PIN_REVERSE
from pinbridge.core.chips import (
    ChipRegistry,
    normalize_family,
    resolve_pin_name,
    resolve_pin_name_in_pins,
    resolve_pin_spec,
)
from pinbridge.core.models import (
    FirmwareAuditIssue,
    FirmwareAuditReport,
    SemanticNetlistIR,
)

# Regex patterns to extract pin bindings from C / C++ / Arduino / ESP-IDF / STM32 / sdkconfig
_DEFINE_RE = re.compile(
    r"^\s*#define\s+([A-Za-z_][A-Za-z0-9_]*)\s+\(?((?:GPIO_NUM_|GPIO|GP|IO|P[A-G]|D)?\d+|P[A-G]\d+|P\d+[._]\d+)\)?\b"
)
_CUBEMX_PIN_RE = re.compile(r"^\s*#define\s+([A-Za-z_][A-Za-z0-9_]*)_Pin\s+GPIO_PIN_(\d+)\b")
_CUBEMX_PORT_RE = re.compile(r"^\s*#define\s+([A-Za-z_][A-Za-z0-9_]*)_GPIO_Port\s+GPIO([A-G])\b")
_CONST_RE = re.compile(
    r"^\s*(?:static\s+)?(?:constexpr|const)\s+(?:int|uint8_t|int8_t|uint16_t|gpio_num_t)\s+([A-Za-z_][A-Za-z0-9_]*)\s*=\s*((?:GPIO_NUM_|GPIO|GP|IO)?\d+|P[A-G]\d+|P\d+[._]\d+)\b"
)
_SDKCFG_RE = re.compile(r"^\s*(CONFIG_[A-Za-z0-9_]*(?:PIN|GPIO|SDA|SCL|MOSI|MISO|SCK|CS|TX|RX)[A-Za-z0-9_]*)=(\d+)\b")
_WIRE_BEGIN_RE = re.compile(r"Wire\d*\.begin\s*\(\s*([A-Za-z0-9_]+)\s*,\s*([A-Za-z0-9_]+)\s*\)")
_WIRE_SET_RE = re.compile(r"Wire\d*\.set(SDA|SCL)\s*\(\s*([A-Za-z0-9_]+)\s*\)")
_GPIO_CALL_RE = re.compile(
    r"\b(pinMode|digitalWrite|digitalRead|analogRead|analogWrite|ledcAttachPin|ledcAttach|gpio_set_direction|gpio_set_level)\s*\(\s*(?:\(\s*gpio_num_t\s*\)\s*)?([A-Za-z0-9_]+)(?:\s*,\s*([^,\)]+))?"
)
_ATTACH_IRQ_RE = re.compile(r"\battachInterrupt\s*\(\s*digitalPinToInterrupt\s*\(\s*([A-Za-z0-9_]+)\s*\)")

# Keywords indicating a macro likely represents a pin definition (not baud rate, address, buffer size, etc.)
_PIN_NAME_HINTS = (
    "PIN",
    "GPIO",
    "SDA",
    "SCL",
    "MOSI",
    "MISO",
    "SCLK",
    "SCK",
    "CS",
    "TX",
    "RX",
    "BCLK",
    "LRCK",
    "WS",
    "DIN",
    "DOUT",
    "LED",
    "PWM",
    "ADC",
    "INT",
    "RST",
    "DC",
    "EN",
    "KEY",
    "BTN",
    "MOTOR",
)
_IGNORE_NAME_HINTS = (
    "ADDR",
    "ADDRESS",
    "BAUD",
    "FREQ",
    "HZ",
    "MS",
    "SIZE",
    "LEN",
    "COUNT",
    "NUM_LEDS",
    "WIDTH",
    "HEIGHT",
    "TIMEOUT",
    "VERSION",
    "CHANNEL",
    "SPEED",
)


def _normalize_fw_pin(raw: str, chip_family: str, chip_pins: dict[str, Any]) -> str | None:
    tok = raw.strip().upper()
    if chip_pins:
        direct = resolve_pin_name_in_pins(chip_pins, tok)
        if direct:
            return direct
    # nRF52 dotted pins (P0.02 / P0_02) and numeric port*32+pin literals emitted by firmware_gen
    m_nrf = re.match(r"^P(\d+)[._](\d+)$", tok)
    if m_nrf:
        cand = f"P{int(m_nrf.group(1))}.{int(m_nrf.group(2)):02d}"
        if not chip_pins:
            return cand
        return resolve_pin_name_in_pins(chip_pins, cand)
    if chip_family == "nrf52" and re.match(r"^D\d+$", tok):
        canon = _NRF_FEATHER_PIN_REVERSE.get(tok)
        if not canon:
            return None
        return canon if not chip_pins else resolve_pin_name_in_pins(chip_pins, canon)
    if tok.startswith("GPIO_NUM_"):
        tok = "GPIO" + tok[len("GPIO_NUM_") :]
    elif tok.startswith("IO") and tok[2:].isdigit():
        tok = "GPIO" + tok[2:]
    elif re.match(r"^P[A-G]\d+$", tok):
        return tok
    elif tok.startswith("GP") and tok[2:].isdigit():
        num = tok[2:]
        resolved = resolve_pin_name_in_pins(chip_pins, f"GP{num}") or resolve_pin_name_in_pins(chip_pins, f"GPIO{num}")
        if resolved:
            return resolved
        return tok
    elif tok.isdigit():
        if chip_family == "nrf52":
            num = int(tok)
            cand = f"P{num // 32}.{num % 32:02d}"
            return resolve_pin_name_in_pins(chip_pins, cand)
        if chip_family in ("rp2040",):
            resolved = resolve_pin_name_in_pins(chip_pins, f"GP{tok}")
            if resolved:
                return resolved
        resolved = resolve_pin_name_in_pins(chip_pins, f"GPIO{tok}") or resolve_pin_name_in_pins(chip_pins, f"GP{tok}")
        if resolved:
            return resolved
        # Fallback: numeric-only macro on STM32/CH32 only matches if exact pin exists
        return f"GPIO{tok}" if chip_family.startswith("esp") else None
    return resolve_pin_name_in_pins(chip_pins, tok)


def _build_schematic_truth(
    ir: SemanticNetlistIR,
    chip_data: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Build searchable peripheral-signal truth rows from the authoritative schematic IR."""
    truth: list[dict[str, Any]] = []
    for pb in ir.peripherals:
        for sig, mpin in pb.signal_to_mcu_pin.items():
            net = pb.signal_to_net.get(sig, "")
            canonical_pin = resolve_pin_name(chip_data, mpin) or mpin
            # Build canonical token set for fuzzy matching against user C macros
            tokens: set[str] = set()
            for src in (pb.designator, pb.device_name, pb.bus_type, sig, net):
                for part in re.split(r"[^A-Za-z0-9]+", src.upper()):
                    if len(part) >= 2:
                        tokens.add(part)
            truth.append(
                {
                    "designator": pb.designator,
                    "device_name": pb.device_name,
                    "bus_type": pb.bus_type,
                    "signal": sig.upper(),
                    "net": net.upper(),
                    "mcu_pin": canonical_pin,
                    "tokens": tokens,
                }
            )
    return truth


def _match_symbol_to_truth(symbol: str, truth: list[dict[str, Any]]) -> dict[str, Any] | None:
    sym_up = symbol.upper()
    sym_parts = {p for p in re.split(r"[^A-Za-z0-9]+", sym_up) if len(p) >= 2}
    if not sym_parts:
        return None

    best_row: dict[str, Any] | None = None
    best_score = 0
    for row in truth:
        score = 0
        desig = row["designator"].upper()
        sig = row["signal"]
        bus = row["bus_type"].upper()
        net = row["net"]

        # Exact designator + signal hit (e.g. PIN_U2_I2C_SDA, PIN_U5_GPIO_VINB_ for VINA+/VINB+)
        sig_norm = re.sub(r"[^A-Za-z0-9]+", "_", sig).strip("_")
        if desig in sym_parts:
            score += 4
        if (
            sig in sym_parts
            or (sig_norm and sig_norm in sym_parts)
            or (len(sig_norm) >= 2 and sym_up.endswith((f"_{sig_norm}", f"_{sig_norm}_")))
        ):
            score += 5
        elif any(alias in sym_parts for alias in _signal_aliases(sig)):
            score += 4

        if bus in sym_parts:
            score += 3
        if net and net in sym_up:
            score += 6

        # Device keyword overlap (e.g. OLED, SSD1306, SHT30, WS2812, MIC, AMP, FLASH, LCD)
        dev_parts = {p for p in re.split(r"[^A-Za-z0-9]+", row["device_name"].upper()) if len(p) >= 3}
        score += 3 * len(sym_parts & dev_parts)

        # Require at least a signal/bus/device match so generic LED/BTN doesn't mismatch unrelated pins
        if score >= 6 and score > best_score:
            best_score = score
            best_row = row
    return best_row


def _signal_aliases(sig: str) -> set[str]:
    s = sig.upper()
    if s in ("SDA", "SDX"):
        return {"SDA", "SDX"}
    if s in ("SCL", "SCX"):
        return {"SCL", "SCX"}
    if s in ("SCK", "SCLK", "CLK"):
        return {"SCK", "SCLK", "CLK"}
    if s in ("DIN", "DATA", "MOSI", "DI"):
        return {"DIN", "DATA", "MOSI", "DI"}
    if s in ("BCLK", "BCK"):
        return {"BCLK", "BCK"}
    if s in ("LRCK", "LRC", "WS"):
        return {"LRCK", "LRC", "WS"}
    if s in ("CS", "NSS", "SS", "CSB"):
        return {"CS", "NSS", "SS", "CSB"}
    return {s}


def audit_firmware_against_schematic(
    ir: SemanticNetlistIR,
    code_text: str,
    filename: str = "board_pins.h",
    registry: ChipRegistry | None = None,
) -> FirmwareAuditReport:
    """Reverse-audit existing C/C++/Arduino/ESP-IDF/STM32 firmware code against the live schematic IR.

    Catches silent pin drift after PCB revisions, hardcoded dangerous/reserved/strapping pins,
    and stale references to unwired MCU pins before flashing.
    """
    reg = registry or ChipRegistry()
    chip_data = reg.resolve(ir.mcu_chip) if ir.mcu_chip else None
    chip_family = normalize_family((chip_data or {}).get("family"))
    chip_pins: dict[str, Any] = (chip_data or {}).get("pins", {})
    truth = _build_schematic_truth(ir, chip_data)

    mcu_comp = next((c for c in ir.components if c.designator == ir.mcu_designator), None)
    wired_mcu_pins: set[str] = set()
    if mcu_comp:
        for pname, net in mcu_comp.pins.items():
            if not net.startswith("NC") and (len(ir.nets.get(net, [])) > 1 or not net.startswith("NET_")):
                wired_mcu_pins.add(resolve_pin_name(chip_data, pname) or pname)

    # 0. Preprocess C/C++ source: strip /* ... */ block comments (preserving line numbers) and #if 0 ... #endif blocks!
    def _strip_block_comments_keep_lines(src: str) -> str:
        return re.sub(r"/\*.*?\*/", lambda m: "\n" * m.group(0).count("\n"), src, flags=re.DOTALL)

    cleaned_src = _strip_block_comments_keep_lines(code_text)

    # 1. Extract candidate (line_no, symbol_name, raw_pin_value) bindings + resolve simple macro aliases
    extracted: list[tuple[int, str, str]] = []
    cubemx_pins: dict[str, tuple[int, str]] = {}
    cubemx_ports: dict[str, str] = {}
    raw_macros: dict[str, str] = {}
    if0_depth = 0
    for idx, line in enumerate(cleaned_src.splitlines(), start=1):
        # Strip inline // comments
        clean = line.split("//", 1)[0]
        stripped = clean.strip()
        if not stripped:
            continue
        if re.match(r"^#\s*if\s+0\b", stripped):
            if0_depth += 1
            continue
        if if0_depth > 0:
            if re.match(r"^#\s*if", stripped):
                if0_depth += 1
            elif re.match(r"^#\s*endif\b", stripped):
                if0_depth -= 1
            continue

        cp = _CUBEMX_PIN_RE.match(clean)
        if cp:
            cubemx_pins[cp.group(1)] = (idx, cp.group(2))
            continue
        cport = _CUBEMX_PORT_RE.match(clean)
        if cport:
            cubemx_ports[cport.group(1)] = cport.group(2)
            continue

        m = _DEFINE_RE.match(clean) or _CONST_RE.match(clean) or _SDKCFG_RE.match(clean)
        if m:
            sym, raw_val = m.group(1), m.group(2)
            raw_macros[sym] = raw_val
            sym_up = sym.upper()
            if any(ig in sym_up for ig in _IGNORE_NAME_HINTS):
                continue
            if any(h in sym_up for h in _PIN_NAME_HINTS) or re.match(r"^(?:GPIO|GP|P[A-G])\d+$", raw_val.upper()):
                extracted.append((idx, sym, raw_val))
            continue

        wb = _WIRE_BEGIN_RE.search(clean)
        if wb:
            sda_arg = raw_macros.get(wb.group(1), wb.group(1))
            scl_arg = raw_macros.get(wb.group(2), wb.group(2))
            extracted.append((idx, "Wire.begin(I2C_SDA)", sda_arg))
            extracted.append((idx, "Wire.begin(I2C_SCL)", scl_arg))

        for ws in _WIRE_SET_RE.finditer(clean):
            sig_kind = ws.group(1).upper()
            arg_val = raw_macros.get(ws.group(2), ws.group(2))
            extracted.append((idx, f"Wire.set{sig_kind}(I2C_{sig_kind})", arg_val))

        for gc in _GPIO_CALL_RE.finditer(clean):
            fn_name = gc.group(1)
            raw_arg = gc.group(2)
            arg2 = (gc.group(3) or "").strip().upper()
            resolved_arg = raw_macros.get(raw_arg, raw_arg)
            # Only audit numeric/GPIO/PA-PG pin arguments (skip arbitrary variable names like `i`)
            if re.match(r"^(?:GPIO_NUM_|GPIO|GP|IO|P[A-G])?\d+$", resolved_arg.upper()):
                is_output_use = (
                    fn_name in ("digitalWrite", "analogWrite", "ledcAttachPin", "ledcAttach", "gpio_set_level")
                    or (fn_name == "pinMode" and "OUTPUT" in arg2)
                    or (fn_name == "gpio_set_direction" and "OUTPUT" in arg2)
                )
                tag = f"{fn_name}[OUTPUT]({raw_arg})" if is_output_use else f"{fn_name}({raw_arg})"
                extracted.append((idx, tag, resolved_arg))

        for irq_m in _ATTACH_IRQ_RE.finditer(clean):
            raw_arg = irq_m.group(1)
            resolved_arg = raw_macros.get(raw_arg, raw_arg)
            if re.match(r"^(?:GPIO_NUM_|GPIO|GP|IO|P[A-G])?\d+$", resolved_arg.upper()):
                extracted.append((idx, f"attachInterrupt({raw_arg})", resolved_arg))

    # Resolve 1-level alias indirection (e.g. #define MY_PIN 17; #define OLED_SDA MY_PIN)
    resolved_extracted: list[tuple[int, str, str]] = []
    for line_no, sym, rval in extracted:
        resolved_extracted.append((line_no, sym, raw_macros.get(rval, rval)))
    extracted = resolved_extracted

    # Pair STM32CubeMX *_Pin + *_GPIO_Port macros into canonical P<Port><Num> (e.g. PB6)
    for prefix, (line_no, pin_num) in cubemx_pins.items():
        port_letter = cubemx_ports.get(prefix)
        if port_letter:
            extracted.append((line_no, f"{prefix}_Pin", f"P{port_letter}{pin_num}"))

    issues: list[FirmwareAuditIssue] = []
    matched_items: list[dict[str, Any]] = []

    for line_no, sym, raw_val in extracted:
        fw_pin = _normalize_fw_pin(raw_val, chip_family, chip_pins)
        if not fw_pin:
            continue

        # Check A: Does firmware hardcode a dangerous/reserved/input-only-as-output/non-existent MCU pin?
        spec = resolve_pin_spec(chip_data, fw_pin)
        if chip_pins and spec is None and ("(" in sym or sym.upper().startswith(("PIN_", "GPIO_"))):
            issues.append(
                FirmwareAuditIssue(
                    code="FW-DANGER-002",
                    severity="CRITICAL",
                    line=line_no,
                    symbol=sym,
                    firmware_pin=fw_pin,
                    schematic_pin=None,
                    title=f"固件第 {line_no} 行引用了芯片不存在的幻觉引脚 {fw_pin}",
                    detail=f"符号/调用 `{sym}` 指向 `{fw_pin}`，但目标主控 {ir.mcu_chip} 数据手册中不存在该引脚，烧录运行必异常！",
                    suggested_fix="请改用 `board_pins.h` 中真实定义的 `PIN_*` 引脚宏。",
                )
            )
            continue
        if spec and spec.get("direction") == "reserved":
            issues.append(
                FirmwareAuditIssue(
                    code="FW-DANGER-002",
                    severity="CRITICAL",
                    line=line_no,
                    symbol=sym,
                    firmware_pin=fw_pin,
                    schematic_pin=None,
                    title=f"固件第 {line_no} 行硬编码了芯片保留脚 {fw_pin}",
                    detail=f"符号 `{sym}` 指向 `{fw_pin}`，但 {ir.mcu_chip} 数据手册将该脚定义为内部保留脚：{spec.get('reserved_reason', '严禁复用')}。烧录运行将直接触发崩溃或无法启动！",
                    suggested_fix="请对照最新原理图将该宏修改为安全可用 GPIO。",
                )
            )
            continue
        if spec and spec.get("direction") == "input_only" and "[OUTPUT]" in sym:
            issues.append(
                FirmwareAuditIssue(
                    code="FW-DANGER-002",
                    severity="CRITICAL",
                    line=line_no,
                    symbol=sym,
                    firmware_pin=fw_pin,
                    schematic_pin=None,
                    title=f"固件第 {line_no} 行将仅输入/受限脚 {fw_pin} 作为输出驱动",
                    detail=f"调用 `{sym}` 试图对 `{fw_pin}` 执行输出写操作，但 {ir.mcu_chip} 数据手册将其标注为 input_only/受限脚，无法正常输出驱动！",
                    suggested_fix="请改用 `board_pins.h` 中具备输出能力的普通 GPIO 宏。",
                )
            )
            continue

        # Check B: Match against schematic peripheral truth table
        row = _match_symbol_to_truth(sym, truth)
        if row is not None:
            true_pin = row["mcu_pin"]
            if fw_pin == true_pin:
                matched_items.append(
                    {
                        "line": line_no,
                        "symbol": sym,
                        "pin": fw_pin,
                        "target": f"{row['designator']}({row['device_name']}).{row['signal']}",
                    }
                )
            else:
                m_true_nrf = re.match(r"^P(\d+)\.(\d+)$", true_pin)
                if chip_family == "nrf52" and m_true_nrf:
                    canon_pin = f"P{int(m_true_nrf.group(1))}.{int(m_true_nrf.group(2)):02d}"
                    pin_num_val = _NRF_FEATHER_PIN_MAP.get(canon_pin, str(int(m_true_nrf.group(1)) * 32 + int(m_true_nrf.group(2))))
                else:
                    pin_num_val = re.sub(r"^(?:GPIO|GP)", "", true_pin)
                suggested = f"#define {sym} {pin_num_val}" if sym.isidentifier() else f"改为 {true_pin}"
                issues.append(
                    FirmwareAuditIssue(
                        code="FW-DRIFT-001",
                        severity="CRITICAL",
                        line=line_no,
                        symbol=sym,
                        firmware_pin=fw_pin,
                        schematic_pin=true_pin,
                        title=f"软硬引脚漂移：`{sym}` 写为 {fw_pin}，但原理图实际接在 {true_pin}",
                        detail=(
                            f"第 {line_no} 行 `{sym}` 绑定了 `{fw_pin}`，但当前原理图中 "
                            f"{row['designator']}({row['device_name']}) 的 `{row['signal']}`（网络 `{row['net']}`）"
                            f" 实际连接到主控 `{true_pin}`。直接烧录将导致外设失联或总线打架！"
                        ),
                        suggested_fix=suggested,
                    )
                )
            continue

        # Check C: Unmatched pin — warn if firmware drives an unwired/floating MCU pin
        if wired_mcu_pins and fw_pin in chip_pins and fw_pin not in wired_mcu_pins:
            issues.append(
                FirmwareAuditIssue(
                    code="FW-UNWIRED-003",
                    severity="WARNING",
                    line=line_no,
                    symbol=sym,
                    firmware_pin=fw_pin,
                    schematic_pin=None,
                    title=f"固件引用了原理图未连接的悬空引脚 {fw_pin}",
                    detail=f"第 {line_no} 行 `{sym} = {fw_pin}` 在当前原理图中未检测到外设连接，可能是旧版本遗留宏或原理图漏连。",
                    suggested_fix="请确认原理图是否已移除该外设，或同步删除过时宏定义。",
                )
            )

    drift_cnt = sum(1 for i in issues if i.code == "FW-DRIFT-001")
    danger_cnt = sum(1 for i in issues if i.code == "FW-DANGER-002")
    warn_cnt = sum(1 for i in issues if i.severity == "WARNING")
    crit_cnt = sum(1 for i in issues if i.severity == "CRITICAL")
    # Never mark empty / zero-binding source code as passed!
    passed = bool(extracted) and crit_cnt == 0

    if not extracted:
        summary = "未验证（未提取到有效引脚绑定）：请粘贴 board_pins.h / main.c / sdkconfig 中的引脚宏或 Wire.begin 调用。"
    elif passed:
        summary = f"反向审计通过：共核验 {len(extracted)} 条引脚绑定，{len(matched_items)} 项与原理图 100% 吻合，0 项致命漂移（{warn_cnt} 条提示）。"
    else:
        summary = f"拦截到 {crit_cnt} 项软硬不一致（{drift_cnt} 项引脚漂移、{danger_cnt} 项保留脚误用），禁止直接烧录！"

    return FirmwareAuditReport(
        project_name=ir.project_name,
        mcu_chip=ir.mcu_chip,
        filename=filename,
        passed=passed,
        extracted_bindings=len(extracted),
        matched_count=len(matched_items),
        drift_count=drift_cnt,
        danger_count=danger_cnt,
        warning_count=warn_cnt,
        issues=issues,
        matched_items=matched_items,
        summary=summary,
    )
