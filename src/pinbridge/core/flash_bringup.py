"""Real-world Hardware Bring-Up, Serial Port Discovery, One-Click Flashing & Smoke-Test Log Verification."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from pinbridge.core.chips import ChipRegistry, normalize_family
from pinbridge.core.models import CheckReport, SemanticNetlistIR
from pinbridge.eda.detector import find_pio_executable

# Known USB-UART / Native USB-JTAG / Debug Probe VID:PID signatures
KNOWN_USB_PROBES: dict[tuple[str, str], dict[str, str]] = {
    ("1A86", "7523"): {"chip": "WCH CH340 USB-UART", "family_hint": "esp32/stm32/avr"},
    ("1A86", "55D4"): {"chip": "WCH CH9102 / CH343 USB-UART", "family_hint": "esp32/ch32v"},
    ("1A86", "55D3"): {"chip": "WCH CH343P High-Speed UART", "family_hint": "esp32/ch32v"},
    ("1A86", "8010"): {"chip": "WCH-LinkE SWD/RISC-V Probe", "family_hint": "ch32v"},
    ("10C4", "EA60"): {"chip": "Silicon Labs CP2102/CP2104", "family_hint": "esp32"},
    ("303A", "1001"): {"chip": "Espressif ESP32-S3/C3 Native USB-JTAG", "family_hint": "esp32"},
    ("303A", "0002"): {"chip": "Espressif ESP32-S2 Native USB", "family_hint": "esp32"},
    ("0483", "3748"): {"chip": "STMicro ST-Link V2", "family_hint": "stm32"},
    ("0483", "374B"): {"chip": "STMicro ST-Link V2-1 (VCP+SWD)", "family_hint": "stm32"},
    ("0483", "374E"): {"chip": "STMicro ST-Link V3", "family_hint": "stm32"},
    ("2E8A", "000A"): {"chip": "Raspberry Pi Pico / RP2040 CDC", "family_hint": "rp2040"},
    ("2E8A", "0003"): {"chip": "Raspberry Pi RP2040 BOOTSEL", "family_hint": "rp2040"},
    ("0403", "6001"): {"chip": "FTDI FT232R USB-UART", "family_hint": "esp32/stm32"},
    ("0D28", "0204"): {"chip": "ARM CMSIS-DAP / DAPLink", "family_hint": "stm32/rp2040"},
}


def _match_vid_pid(pnp_id: str) -> tuple[str | None, str | None, dict[str, str] | None]:
    m = re.search(r"VID_([0-9A-Fa-f]{4}).*PID_([0-9A-Fa-f]{4})", pnp_id or "")
    if not m:
        return None, None, None
    vid, pid = m.group(1).upper(), m.group(2).upper()
    return vid, pid, KNOWN_USB_PROBES.get((vid, pid))


def list_serial_ports() -> list[dict[str, Any]]:
    """List local COM/TTY serial ports with automatic hardware chip/probe recognition (zero hard dependencies)."""
    ports: list[dict[str, Any]] = []
    seen: set[str] = set()

    # 1. Try pyserial if installed (cross-platform)
    try:
        from serial.tools import list_ports  # type: ignore

        for p in list_ports.comports():
            dev = str(p.device)
            if dev in seen:
                continue
            seen.add(dev)
            vid = f"{p.vid:04X}" if p.vid is not None else None
            pid = f"{p.pid:04X}" if p.pid is not None else None
            probe = KNOWN_USB_PROBES.get((vid, pid)) if (vid and pid) else None
            ports.append(
                {
                    "port": dev,
                    "description": p.description or dev,
                    "hwid": p.hwid or "",
                    "vid": vid,
                    "pid": pid,
                    "recognized_chip": probe["chip"] if probe else None,
                    "family_hint": probe["family_hint"] if probe else None,
                }
            )
        return sorted(ports, key=lambda x: x["port"])
    except (ImportError, OSError):
        ports = []

    # 2. Zero-dependency Windows fallback via Registry + WMI PnP query
    if os.name == "nt":
        try:
            ps_cmd = (
                "Get-CimInstance Win32_PnPEntity | "
                "Where-Object { $_.Name -match '\\(COM\\d+\\)' } | "
                "ForEach-Object { \"$($_.Name)|$($_.PNPDeviceID)\" }"
            )
            res = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps_cmd],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=4,
                check=False,
            )
            if res.returncode == 0 and res.stdout.strip():
                for line in res.stdout.splitlines():
                    if "|" not in line:
                        continue
                    name, pnp_id = line.split("|", 1)
                    m_com = re.search(r"\((COM\d+)\)", name)
                    if not m_com:
                        continue
                    dev = m_com.group(1)
                    if dev in seen:
                        continue
                    seen.add(dev)
                    vid, pid, probe = _match_vid_pid(pnp_id)
                    ports.append(
                        {
                            "port": dev,
                            "description": name.strip(),
                            "hwid": pnp_id.strip(),
                            "vid": vid,
                            "pid": pid,
                            "recognized_chip": probe["chip"] if probe else None,
                            "family_hint": probe["family_hint"] if probe else None,
                        }
                    )
        except (OSError, subprocess.SubprocessError):
            ports = []

        # Fast registry backup in case WMI is slow or restricted
        if not ports:
            try:
                import winreg

                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DEVICEMAP\SERIALCOMM") as key:
                    idx = 0
                    while True:
                        try:
                            val_name, com_name, _ = winreg.EnumValue(key, idx)
                            idx += 1
                            dev = str(com_name)
                            if dev not in seen:
                                seen.add(dev)
                                ports.append(
                                    {
                                        "port": dev,
                                        "description": f"{dev} ({val_name})",
                                        "hwid": val_name,
                                        "vid": None,
                                        "pid": None,
                                        "recognized_chip": None,
                                        "family_hint": None,
                                    }
                                )
                        except OSError:
                            break
            except OSError:
                ports = []
    else:
        for pat in ("ttyUSB*", "ttyACM*", "cu.usb*", "cu.wch*"):
            for p in Path("/dev").glob(pat):
                dev = str(p)
                if dev not in seen:
                    seen.add(dev)
                    ports.append(
                        {
                            "port": dev,
                            "description": p.name,
                            "hwid": "",
                            "vid": None,
                            "pid": None,
                            "recognized_chip": None,
                            "family_hint": None,
                        }
                    )

    return sorted(ports, key=lambda x: x["port"])


def detect_flash_tools() -> dict[str, Any]:
    """Detect installed firmware build & flashing toolchains on the local machine."""
    pio_ok, pio_exe, _ = find_pio_executable()
    pio = pio_exe if pio_ok else None
    esptool = shutil.which("esptool.py") or shutil.which("esptool")
    if not esptool:
        try:
            r = subprocess.run([sys.executable, "-m", "esptool", "version"], capture_output=True, timeout=3, check=False)
            if r.returncode == 0:
                esptool = f"{sys.executable} -m esptool"
        except (OSError, subprocess.SubprocessError):
            esptool = None
    return {
        "platformio": pio,
        "esptool": esptool,
        "wchisp": shutil.which("wchisp"),
        "openocd": shutil.which("openocd"),
        "stm32_cli": shutil.which("STM32_Programmer_CLI"),
        "picotool": shutil.which("picotool"),
        "avrdude": shutil.which("avrdude"),
    }


def build_flash_plan(
    ir: SemanticNetlistIR,
    check_report: CheckReport | None = None,
    port: str | None = None,
    firmware_dir: str | Path | None = None,
    registry: ChipRegistry | None = None,
) -> dict[str, Any]:
    """Build exact flashing commands, boot-entry instructions, and safety gate verdict."""
    reg = registry or ChipRegistry()
    chip = reg.resolve(ir.mcu_chip) if ir.mcu_chip else None
    is_non_mcu_board = not ir.mcu_chip and chip is None
    fam = "none" if is_non_mcu_board else normalize_family(chip.get("family") if chip else "esp32")
    chip_id = "NONE" if is_non_mcu_board else (chip.get("chip_id") if chip else (ir.mcu_chip or "UNKNOWN")).upper()
    pio_board = "N/A" if is_non_mcu_board else (chip.get("platformio", {}).get("board") if chip else "esp32-s3-devkitc-1")
    port_str = (port or "").strip() or ("COM3" if os.name == "nt" else "/dev/ttyUSB0")
    fw_path = str(Path(firmware_dir).resolve()) if firmware_dir else f"./firmware_out/{ir.project_name}"

    tools = detect_flash_tools()
    ports = list_serial_ports()
    is_parse_only = bool(chip and chip.get("parse_only"))
    image_flash_policy: dict[str, Any] | None = None

    if is_parse_only:
        pio_cmd = f"—（{chip_id} parse-only：禁止编译与生成上传脚本）"
        raw_cmd = "—"
        boot_tip = f"{chip_id} 当前仅支持解析/审板（parse-only），未校准编译与烧录参数，已拒绝生成可执行上传计划。"
    elif is_non_mcu_board:
        pio_cmd = "—（独立扩展板 / 接口子板无主控 MCU，无需烧录固件）"
        raw_cmd = "—"
        boot_tip = "当前图纸为独立扩展板/外部模块底板，已完成板级 Type-C CC、LDO 耐压、LED 限流与电容降额体检；上电前请先用万用表通断档确认 VBUS/3V3 与 GND 无短路。"
    elif fam == "esp32":
        esptool_chip = (
            "esp32s3"
            if "S3" in chip_id
            else ("esp32c3" if "C3" in chip_id else ("esp32c6" if "C6" in chip_id else ("esp8266" if "8266" in chip_id else "esp32")))
        )
        pio_cmd = f"pio run -d \"{fw_path}\" -t upload --upload-port {port_str}"
        raw_cmd = (
            f"esptool --chip {esptool_chip} --port {port_str} --baud 460800 write_flash @flash_args "
            "（单 app firmware.bin 偏移以构建 flash_args/分区表为准；仅 merged 镜像见 image_flash_policy）"
        )
        if "C3" in chip_id:
            boot_tip = "ESP32-C3 下载模式：按住 BOOT(GPIO9) → 短按 RESET(EN) → 松开 BOOT，并确保 GPIO8=1（GPIO9=0 且 GPIO8=1 才进入下载）。"
        else:
            boot_tip = "若无自动下载电路：按住 BOOT(GPIO0) → 短按 RESET(EN) → 松开 BOOT，即可进入下载模式。"
        image_flash_policy = {
            "note": "PlatformIO firmware.bin is an application image; use build metadata/partition offsets and never hardcode offset zero for single app images. Only firmware-merged.bin (merged image) may be flashed at offset zero.",
            "app_image": {
                "filename": "firmware.bin",
                "offset_source": ".pio/build/<env>/flash_args or partition table (not hardcoded)",
            },
            "merged_image": {"filename": "firmware-merged.bin", "offset": "0x0"},
        }
    elif fam == "stm32":
        pio_cmd = f"pio run -d \"{fw_path}\" -t upload"
        raw_cmd = "STM32_Programmer_CLI -c port=SWD -w firmware.bin 0x08000000 -v -rst"
        boot_tip = "使用 ST-Link / DAPLink 连接 SWDIO + SWCLK + GND（3.3V 共地）；串口 ISP 烧录需先拉高 BOOT0 再复位。"
    elif fam == "ch32v":
        pio_cmd = f"pio run -d \"{fw_path}\" -t upload"
        raw_cmd = "wchisp flash firmware.bin"
        boot_tip = "优先用 WCH-LinkE 连接 SWDIO/SWCLK 烧录；USB ISP 下载时请按住 BOOT 键重新上电。"
    elif fam == "rp2040":
        pio_cmd = f"pio run -d \"{fw_path}\" -t upload"
        raw_cmd = "picotool load -f firmware.uf2 && picotool reboot"
        boot_tip = "按住 BOOTSEL 键插入 USB，将生成的 firmware.uf2 直接拖入弹出的 RPI-RP2 U 盘即可完成烧录。"
    elif fam == "nrf52":
        pio_cmd = f"pio run -d \"{fw_path}\" -t upload --upload-port {port_str}"
        raw_cmd = f"adafruit-nrfutil dfu serial --package firmware.zip --port {port_str} --baudrate 115200  (或双击 RESET 进入 UF2 拖入 firmware.uf2)"
        boot_tip = "nRF52840 使用 Adafruit UF2 Bootloader：双击 RESET 进入 UF2 盘拖入 firmware.uf2；也可用 adafruit-nrfutil DFU 或 SWD 调试器烧录（未做硬件编译验证）。"
    else:
        pio_cmd = f"pio run -d \"{fw_path}\" -t upload --upload-port {port_str}"
        raw_cmd = f"pio run -t upload --upload-port {port_str}"
        boot_tip = "确认供电电压 3.3V/5V 与串口波特率 115200bps 匹配后执行烧录。"

    gate_blocked = bool(check_report and not check_report.passed) or is_parse_only
    return {
        "project_name": ir.project_name,
        "mcu_chip": ir.mcu_chip,
        "family": fam,
        "pio_board": pio_board,
        "target_port": port_str,
        "gate_blocked": gate_blocked,
        "blocked": gate_blocked,
        "parse_only": is_parse_only,
        "image_flash_policy": image_flash_policy,
        "flash_health": (check_report.flash_health if check_report else {}),
        "detected_ports": ports,
        "detected_tools": tools,
        "pio_upload_cmd": pio_cmd,
        "native_flash_cmd": raw_cmd,
        "monitor_cmd": "—" if is_parse_only else f"pio device monitor --port {port_str} --baud 115200",
        "boot_entry_tip": boot_tip,
    }


_SERIAL_PORT_RE = re.compile(r"^(?:COM[1-9]\d{0,3}|/dev/(?:tty|cu)[A-Za-z0-9._-]+)$", re.IGNORECASE)


def _validate_serial_port(port: str | None) -> str | None:
    if port is None:
        return None
    cleaned = port.strip()
    if not cleaned:
        return None
    if not _SERIAL_PORT_RE.fullmatch(cleaned):
        raise ValueError(f"非法的串口名称：{cleaned!r}（仅允许 COM1..COM9999 或 /dev/tty* / /dev/cu*）")
    return cleaned


def _safe_ascii_label(value: str, fallback: str = "board") -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.\- ]+", "", str(value or "")).strip()
    return cleaned[:64] or fallback


def generate_flash_bat_script(ir: SemanticNetlistIR, chip: dict[str, Any]) -> str:
    """Generate a double-clickable Windows flash_board.bat bundled inside exported firmware ZIPs."""
    board = _safe_ascii_label(str(chip.get("platformio", {}).get("board", "esp32-s3-devkitc-1")), "esp32-s3-devkitc-1")
    chip_id = _safe_ascii_label(str(chip.get("chip_id", ir.mcu_chip)), "MCU")
    return f"""@echo off
setlocal EnableExtensions EnableDelayedExpansion
chcp 65001 >nul
title PinBridge Flash Utility - {chip_id}
echo ============================================================
echo   PinBridge Compile, Flash and Smoke-Test Script
echo   Target MCU: {chip_id} ({board})
echo ============================================================
echo.
where pio >nul 2>&1
if errorlevel 1 (
  echo [HINT] PlatformIO CLI (pio) not found.
  echo Run: pip install platformio  or open this directory in VS Code PlatformIO.
  pause
  exit /b 1
)
set "PORT="
set /p "PORT=Enter serial port (e.g. COM3, blank for auto-detect): "
if not defined PORT (
  pio run -t upload
) else (
  echo(!PORT!| findstr /R /I "^COM[1-9][0-9]*$" >nul
  if errorlevel 1 (
    echo [ERROR] Invalid serial port format. Expected COM1..COM9999 or blank.
    pause
    exit /b 1
  )
  pio run -t upload --upload-port "!PORT!"
)
if errorlevel 1 (
  echo.
  echo [FLASH FAILED] Check USB data cable, Type-C CC 5.1k pull-down, and BOOT/EN levels.
  pause
  exit /b 1
)
echo.
echo [FLASH OK] Opening 115200bps serial monitor for smoke-test logs...
if not defined PORT (
  pio device monitor --baud 115200
) else (
  pio device monitor --port "!PORT!" --baud 115200
)
pause
"""


def run_flash_upload(
    firmware_dir: str | Path,
    port: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Execute PlatformIO build + upload against a real connected board (or return exact command in dry-run)."""
    fw_dir = Path(firmware_dir).resolve()
    safe_port = _validate_serial_port(port)
    pio_ok, pio_exe, _ = find_pio_executable()
    pio = pio_exe if pio_ok else None
    cmd = [pio or "pio", "run", "-d", str(fw_dir), "-t", "upload"]
    if safe_port:
        cmd.extend(["--upload-port", safe_port])

    if dry_run or not pio:
        return {
            "ok": bool(dry_run),
            "mode": "dry_run" if dry_run else "toolchain_missing",
            "command": " ".join(cmd),
            "message": (
                "干跑模式：已生成可直接执行的烧录命令（未触碰实体硬件）。"
                if dry_run
                else "本机未安装 PlatformIO CLI（pio），已生成精确烧录命令，安装 `pip install platformio` 后即可一键真机烧录。"
            ),
            "stdout_tail": "",
        }

    try:
        res = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
            check=False,
        )
        tail = ((res.stdout or "") + "\n" + (res.stderr or ""))[-2500:]
        return {
            "ok": res.returncode == 0,
            "mode": "live_pio_upload",
            "exit_code": res.returncode,
            "command": " ".join(cmd),
            "message": "真机编译与烧录成功！请打开串口核验首板冒烟日志。" if res.returncode == 0 else "烧录命令返回非零状态，请查看下方日志排查连接或驱动。",
            "stdout_tail": tail,
        }
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "mode": "timeout",
            "command": " ".join(cmd),
            "message": "烧录超时（120s）：常见原因包括串口被占用、未进入下载模式或 EN/BOOT 电平异常。",
            "stdout_tail": "",
        }


def parse_bringup_serial_log(ir: SemanticNetlistIR, raw_log: str) -> dict[str, Any]:
    """Verify real (or pasted) 115200bps bring-up serial logs against the board's schematic netlist!

    Detects:
    - Hardware power/boot faults (Brownout detector, Waiting for download, Flash read err, Guru Meditation)
    - Expected I2C slave addresses vs actual ACK/NACK results
    - GPIO smoke test passes
    """
    text = raw_log or ""
    low = text.lower()
    diagnostics: list[dict[str, str]] = []

    # 1. Classic hardware power-on & boot serial signatures
    if "brownout detector was triggered" in low or "brownout" in low:
        diagnostics.append(
            {
                "code": "BRINGUP-PWR-001",
                "severity": "CRITICAL",
                "title": "检测到芯片欠压复位（Brownout Detector Triggered）",
                "root_cause": "USB 线阻过大、LDO 电流不足（<500mA）或主控 3V3 轨缺少 10uF+0.1uF 去耦电容，Wi-Fi/蓝牙瞬态峰值电流拉垮电源！",
            }
        )
    if "waiting for download" in low or "download_boot" in low:
        diagnostics.append(
            {
                "code": "BRINGUP-BOOT-002",
                "severity": "CRITICAL",
                "title": "芯片停留在下载模式（Waiting for Download），未正常运行固件",
                "root_cause": "启动 Strapping 脚（如 ESP32 GPIO0 / GPIO9）上电瞬间被外部电路拉低，请检查按键粘连或外部下拉电阻！",
            }
        )
    if "flash read err" in low or "invalid header: 0xffffffff" in low:
        diagnostics.append(
            {
                "code": "BRINGUP-FLASH-003",
                "severity": "CRITICAL",
                "title": "片内/外部 SPI Flash 读取失败（Flash Read Error）",
                "root_cause": "常见于 VDD_SPI Strapping 脚电平错误（如 ESP32 GPIO12 / ESP32-S3 GPIO45 误接上拉导致 Flash 供电 1.8V/3.3V 错配）或 Flash 脚被外设占用。",
            }
        )
    if "guru meditation error" in low or "hardfault" in low or "abort() was called" in low:
        diagnostics.append(
            {
                "code": "BRINGUP-CRASH-004",
                "severity": "CRITICAL",
                "title": "固件运行时触发硬件异常 / HardFault 复位",
                "root_cause": "外设驱动初始化访问了未挂载器件、DMA 缓冲越界或引脚复用冲突，请先用「代码反审」核对引脚宏定义。",
            }
        )

    # 2. Cross-check expected I2C devices from schematic against serial log
    expected_i2c: list[tuple[str, str, str]] = []
    for pb in ir.peripherals:
        if pb.bus_type == "I2C" and pb.i2c_address:
            expected_i2c.append((pb.designator, pb.device_name, pb.i2c_address.upper()))

    # Parse lines explicitly — ONLY treat addresses with explicit positive I2C ACK/ONLINE/DETECTED semantics as confirmed!
    # Strictly reject NACK / [FAIL] / "found 0 devices" / "expected 0x3C" / unrelated [PASS] lines!
    pass_lines: list[str] = []
    fail_lines: list[str] = []
    acked_addrs: set[str] = set()
    _neg_tokens = (
        "[FAIL]",
        "NACK",
        "TIMEOUT",
        "NOT FOUND",
        "MISSING",
        "ERROR",
        "FAIL:",
        "FAILED",
        "NO DEVICE",
        "0 DEVICES",
        "FOUND 0",
        "0 FOUND",
        "NONE FOUND",
        "EXPECTED",
        "UNEXPECTED",
        "NO ACK",
        "OFFLINE",
    )
    # Match explicit zero/absent-device phrases only; bare "0 device" also matches "bus 0 device ACK".
    _neg_device_re = re.compile(
        r"\b(?:found\s+0\s+devices?|0\s+devices?(?:\s*\(s\))?\s+(?:found|detected|online|responding|responded|present)|no\s+(?:i2c\s+)?device\b)",
        re.IGNORECASE,
    )
    _i2c_ack_after_re = re.compile(
        r"\b0x([0-9a-fA-F]{2})\b[^\r\n]{0,48}?(?:\bACK\b|\bONLINE\b|\bDETECTED\b|\bRESPOND(?:ED|ING)?\b|\bACKNOWLEDGED\b)",
        re.IGNORECASE,
    )
    _i2c_ack_before_re = re.compile(
        r"(?:\bI2C\b[^\r\n]{0,24}?(?:\bACK\b|\bDETECTED\b|\bONLINE\b)|\b(?:ACK|ONLINE|DETECTED|ACKNOWLEDGED)\b)[^\r\n]{0,36}?\b0x([0-9a-fA-F]{2})\b",
        re.IGNORECASE,
    )
    for raw_ln in text.splitlines():
        up_ln = raw_ln.upper()
        if "[FAIL]" in up_ln:
            fail_lines.append(raw_ln)
            if not any(tok in up_ln for tok in ("I2C", "0X", "NACK", "SDA", "SCL")):
                diagnostics.append(
                    {
                        "code": "BRINGUP-FAIL-LINE",
                        "severity": "CRITICAL",
                        "title": f"串口冒烟日志出现非 I2C 失败项：{raw_ln.strip()[:120]}",
                        "root_cause": "固件自检或外设初始化明确报告失败（[FAIL]），必须修复后重新烧录验证，不得放行。",
                    }
                )
        if "[PASS]" in up_ln:
            pass_lines.append(raw_ln)
        if any(t in up_ln for t in _neg_tokens) or _neg_device_re.search(raw_ln):
            continue
        for pat in (_i2c_ack_after_re, _i2c_ack_before_re):
            for m in pat.findall(raw_ln):
                acked_addrs.add(f"0X{m.upper()}")

    peripheral_checks: list[dict[str, Any]] = []
    for desig, dname, addr in expected_i2c:
        addr_clean = addr.upper()
        explicit_fail = any(re.search(rf"\b{re.escape(addr_clean)}\b", ln, re.IGNORECASE) for ln in fail_lines)
        if explicit_fail:
            peripheral_checks.append(
                {
                    "designator": desig,
                    "device": dname,
                    "expected": addr_clean,
                    "status": "FAIL",
                    "note": f"I2C 从机 {addr_clean} 无应答（NACK）：请用万用表测上拉电阻、供电 3V3 及 SDA/SCL 是否虚焊或接反。",
                }
            )
            diagnostics.append(
                {
                    "code": "BRINGUP-I2C-NACK",
                    "severity": "CRITICAL",
                    "title": f"外设 {desig}({dname}) I2C 地址 {addr_clean} 扫描失败（NACK）",
                    "root_cause": "检查该器件供电是否到 3.3V、SDA/SCL 是否接反、4.7kΩ 上拉电阻是否焊牢以及 ADDR 地址脚电平。",
                }
            )
        elif addr_clean in acked_addrs:
            peripheral_checks.append(
                {
                    "designator": desig,
                    "device": dname,
                    "expected": addr_clean,
                    "status": "PASS",
                    "note": f"串口日志确认检出 I2C 器件 {addr_clean} 正常应答！",
                }
            )
        else:
            peripheral_checks.append(
                {
                    "designator": desig,
                    "device": dname,
                    "expected": addr_clean,
                    "status": "MISSING",
                    "note": f"日志中未检出地址 {addr_clean} 的明确 ACK/FOUND 应答（不得放行）。",
                }
            )

    boot_banner_ok = bool(re.search(r"pinbridge|smoke\s*test|bring-?up|boot|ready|\[pass\]", low))
    crit_cnt = sum(1 for d in diagnostics if d["severity"] == "CRITICAL")
    missing_cnt = sum(1 for p in peripheral_checks if p["status"] == "MISSING")
    # Strict verification gate: zero critical faults AND zero missing expected peripherals AND positive evidence!
    passed = (
        bool(text.strip())
        and crit_cnt == 0
        and missing_cnt == 0
        and len(fail_lines) == 0
        and (len(pass_lines) > 0 or (boot_banner_ok and len(expected_i2c) == 0))
    )

    if not text.strip():
        summary = "尚未收到串口日志：请插上开发板烧录自检固件后读取串口，或粘贴串口输出 / 点击演示日志。"
    elif passed:
        summary = f"首板通电与烧录串口验收通过！检出 {len(pass_lines)} 条 [PASS] 项，{len(peripheral_checks)} 个预期总线外设全部正常应答，0 项电源/启动异常。"
    elif crit_cnt == 0 and missing_cnt > 0:
        summary = f"串口验收未通过：仍有 {missing_cnt}/{len(expected_i2c)} 个原理图预期 I2C 外设未收到实测 ACK 应答，请核对接线、供电与地址脚！"
    else:
        summary = f"串口验收拦截到 {crit_cnt} 项硬件通电/启动/通信故障（{missing_cnt} 项预期外设未检出），请按下方根因排查！"

    return {
        "project_name": ir.project_name,
        "mcu_chip": ir.mcu_chip,
        "passed": passed,
        "critical_count": crit_cnt,
        "pass_lines_count": len(pass_lines),
        "fail_lines_count": len(fail_lines),
        "peripheral_checks": peripheral_checks,
        "diagnostics": diagnostics,
        "summary": summary,
    }


def _boot_banner_for_ir(ir: SemanticNetlistIR) -> str:
    """Return an MCU-family-appropriate boot banner (never a hardcoded ESP32 rst banner for STM32/CH32V/RP2040/nRF)."""
    chip = ChipRegistry().resolve(ir.mcu_chip) if ir.mcu_chip else None
    fam = normalize_family(chip.get("family") if chip else "")
    chip_id = str((chip.get("chip_id") if chip else ir.mcu_chip) or "BOARD")
    up = chip_id.upper()
    if fam == "esp32":
        if "8266" in up:
            return "ets Jan  8 2013,rst cause:2, boot mode:(3,6)"
        return "rst:0x1 (POWERON_RESET),boot:0x8 (SPI_FAST_FLASH_BOOT)"
    if fam == "stm32":
        return f"[BOOT] {chip_id} Reset_Handler -> SystemInit -> main()"
    if fam == "ch32v":
        return f"[BOOT] {chip_id} RISC-V Reset_Handler -> SystemInit -> main()"
    if fam == "rp2040":
        return "[BOOT] RP2040 bootrom -> runtime_init -> main()"
    if fam == "nrf52":
        return f"[BOOT] {chip_id} Reset_Handler -> SystemInit -> main()"
    return f"[BOOT] {chip_id} bring-up -> main()"


def make_demo_bringup_log(ir: SemanticNetlistIR, inject_fault: bool = False) -> str:
    """Create a realistic 115200bps smoke-test serial log tailored to the current board's real peripherals."""
    lines = [
        "[SYNTHETIC DEMO LOG] PinBridge simulated serial output — NOT real hardware measurement",
        _boot_banner_for_ir(ir),
        f"=== PinBridge Bring-Up Smoke Test :: {ir.project_name} ({ir.mcu_chip}) ===",
        "[PASS] MCU Clock & 3V3 Supply Rail Stable (3.29V synthetic placeholder)",
    ]
    if inject_fault:
        lines.append("Brownout detector was triggered")
        for pb in ir.peripherals:
            if pb.bus_type == "I2C" and pb.i2c_address:
                lines.append(f"[FAIL] I2C Scan {pb.i2c_address} ({pb.designator} {pb.device_name}) -> NACK / Timeout!")
        lines.append("[INFO] Bring-up smoke test finished with hardware faults.")
        return "\n".join(lines)

    for pb in ir.peripherals:
        if pb.bus_type == "I2C" and pb.i2c_address:
            lines.append(f"[PASS] I2C Scan {pb.i2c_address} ACK -> {pb.designator} ({pb.device_name}) Online")
        elif pb.bus_type in ("SPI", "I2S", "UART", "PWM", "WS2812"):
            pins_s = ", ".join(f"{k}={v}" for k, v in list(pb.signal_to_mcu_pin.items())[:3])
            lines.append(f"[PASS] {pb.bus_type} Bus {pb.designator} ({pb.device_name}) [{pins_s}] Verified")
    lines.append("[PASS] ALL PINBRIDGE BRING-UP CHECKS PASSED! Ready for application firmware.")
    return "\n".join(lines)
