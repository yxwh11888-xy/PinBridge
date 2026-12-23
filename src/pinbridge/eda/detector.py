from __future__ import annotations

import json
import os
import platform
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

_ENV_CACHE: dict[bool, tuple[float, EdaDetectionResult]] = {}
_PIO_CACHE: tuple[float, tuple[bool, str, str]] | None = None
_ENV_TTL_SECONDS = 30.0

MIN_CLI_VERSION = (4, 1, 70)
SOURCE_API_VERSION = (4, 1, 83)
PIN_GEOM_VERSION = (4, 1, 91)
PERSIST_BARRIER_VERSION = (4, 1, 106)
CONSISTENT_BARRIER_VERSION = (4, 1, 118)


def parse_version_tuple(ver_str: str | None) -> tuple[int, ...]:
    if not ver_str:
        return ()
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", ver_str)
    if not m:
        return ()
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


@dataclass
class EdaDetectionResult:
    ok: bool
    distribution: str = ""
    product: str = ""
    executable: str = ""
    version: str = ""
    cli_capable: bool = False
    supports_source_api: bool = False
    supports_pin_geometry: bool = False
    supports_persist_barrier: bool = False
    supports_consistent_barrier: bool = False
    editor_connected: bool = False
    run_mode: str = "UNKNOWN"
    sessions: list[dict[str, Any]] | None = None
    pio_ok: bool = False
    pio_executable: str = ""
    pio_version: str = ""
    warnings: list[str] | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def run_cli_raw(executable: str, args: list[str], timeout: int = 25) -> tuple[int, str, str]:
    """Run lceda-pro/easyeda-pro safely on Windows via file-backed stdout capture."""
    if platform.system() == "Windows":
        with tempfile.NamedTemporaryFile(mode="w+", suffix=".stdout", delete=False, encoding="utf-8") as fout, \
             tempfile.NamedTemporaryFile(mode="w+", suffix=".stderr", delete=False, encoding="utf-8") as ferr:
            out_path, err_path = fout.name, ferr.name
        try:
            with open(out_path, "wb") as f_out, open(err_path, "wb") as f_err:
                try:
                    proc = subprocess.run(
                        [executable, *args],
                        check=False,
                        stdout=f_out,
                        stderr=f_err,
                        timeout=timeout,
                    )
                    rc = proc.returncode
                except subprocess.TimeoutExpired:
                    return -1, "", f"CLI_TIMEOUT ({timeout}s)"
            stdout = Path(out_path).read_text(encoding="utf-8", errors="replace")
            stderr = Path(err_path).read_text(encoding="utf-8", errors="replace")
            return rc, stdout, stderr
        finally:
            for p in (out_path, err_path):
                try:
                    os.remove(p)
                except OSError:
                    pass
    else:
        try:
            proc = subprocess.run([executable, *args], check=False, capture_output=True, text=True, timeout=timeout)
            return proc.returncode, proc.stdout, proc.stderr
        except subprocess.TimeoutExpired:
            return -1, "", f"CLI_TIMEOUT ({timeout}s)"


def _scan_windows_registry_for_eda() -> list[tuple[str, str, str]]:
    """Find custom-path JLCEDA Pro / EasyEDA Pro installs via Windows Uninstall registry keys."""
    if platform.system() != "Windows":
        return []
    try:
        import winreg
    except ImportError:
        return []

    found: list[tuple[str, str, str]] = []
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for subkey in (
            r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall",
            r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall",
        ):
            try:
                k = winreg.OpenKey(hive, subkey)
            except OSError:
                continue
            idx = 0
            while True:
                try:
                    sk_name = winreg.EnumKey(k, idx)
                    idx += 1
                    sk = winreg.OpenKey(k, sk_name)
                    try:
                        dn, _ = winreg.QueryValueEx(sk, "DisplayName")
                    except OSError:
                        continue
                    if not any(w in dn.lower() for w in ("lceda", "easyeda", "嘉立创")):
                        continue
                    try:
                        loc, _ = winreg.QueryValueEx(sk, "InstallLocation")
                    except OSError:
                        continue
                    loc_dir = Path(loc.strip().strip('"'))
                    for exe_name, dist, prod in (
                        ("lceda-pro.exe", "lceda-pro", "嘉立创EDA专业版 (JLCEDA Pro)"),
                        ("easyeda-pro.exe", "easyeda-pro", "EasyEDA Pro"),
                    ):
                        cand = loc_dir / exe_name
                        if cand.is_file():
                            found.append((str(cand), dist, prod))
                except OSError:
                    break
    return found


def find_pio_executable(force_refresh: bool = False) -> tuple[bool, str, str]:
    global _PIO_CACHE
    now = time.monotonic()
    if not force_refresh and _PIO_CACHE is not None and (now - _PIO_CACHE[0]) < _ENV_TTL_SECONDS:
        return _PIO_CACHE[1]
    candidates = [
        shutil.which("pio"),
        str(Path.home() / ".local" / "bin" / ("pio.exe" if platform.system() == "Windows" else "pio")),
        str(Path.home() / ".platformio" / "penv" / "Scripts" / "pio.exe"),
    ]
    for c in candidates:
        if c and os.path.isfile(c):
            try:
                r = subprocess.run([c, "--version"], check=False, capture_output=True, text=True, timeout=8)
                if r.returncode == 0:
                    res = (True, c.replace("\\", "/"), (r.stdout or "").strip())
                    _PIO_CACHE = (now, res)
                    return res
            except (OSError, subprocess.SubprocessError):
                continue
    res_none = (False, "", "")
    _PIO_CACHE = (now, res_none)
    return res_none


def detect_environment(check_doctor: bool = True, force_refresh: bool = False) -> EdaDetectionResult:
    now = time.monotonic()
    if not force_refresh:
        cached = _ENV_CACHE.get(check_doctor)
        if cached is not None and (now - cached[0]) < _ENV_TTL_SECONDS:
            return cached[1]
    warnings: list[str] = []
    pio_ok, pio_exe, pio_ver = find_pio_executable(force_refresh=force_refresh)
    if not pio_ok:
        warnings.append("未检测到 PlatformIO (pio)，固件将生成源码但跳过本地交叉编译。")

    found_exe = ""
    dist = ""
    product = ""

    # 1. Explicit env override
    env_override = os.getenv("PINBRIDGE_EDA_CLI", "").strip()
    if env_override and os.path.isfile(env_override):
        found_exe = env_override
        dist = "lceda-pro" if "lceda" in Path(env_override).name.lower() else "easyeda-pro"
        product = "嘉立创EDA专业版 (JLCEDA Pro)" if dist == "lceda-pro" else "EasyEDA Pro"

    # 2. PATH check
    if not found_exe:
        for cmd, d_name, p_name in (
            ("lceda-pro", "lceda-pro", "嘉立创EDA专业版 (JLCEDA Pro)"),
            ("easyeda-pro", "easyeda-pro", "EasyEDA Pro"),
        ):
            p = shutil.which(cmd)
            if p:
                found_exe, dist, product = p, d_name, p_name
                break

    # 3. Windows Registry check (catches custom install directories automatically!)
    if not found_exe:
        reg_hits = _scan_windows_registry_for_eda()
        if reg_hits:
            found_exe, dist, product = reg_hits[0]

    # 4. Standard & workspace-local directories fallback
    if not found_exe and platform.system() == "Windows":
        ws_tools = Path(__file__).resolve().parents[4] / "tools"
        roots = [
            ws_tools,
            Path(r"C:\Program Files"),
            Path(r"C:\Program Files (x86)"),
            Path(os.path.expandvars(r"%LOCALAPPDATA%\Programs")),
            Path(os.path.expandvars(r"%LOCALAPPDATA%")),
            Path(r"D:\Program Files"),
            Path(r"E:\Program Files"),
        ]
        for root in roots:
            if not root.is_dir():
                continue
            for folder, exe_name, d_name, p_name in (
                ("lceda-pro", "lceda-pro.exe", "lceda-pro", "嘉立创EDA专业版 (JLCEDA Pro)"),
                ("JLCEDA-Pro", "lceda-pro.exe", "lceda-pro", "嘉立创EDA专业版 (JLCEDA Pro)"),
                ("easyeda-pro", "easyeda-pro.exe", "easyeda-pro", "EasyEDA Pro"),
            ):
                cand = root / folder / exe_name
                if cand.is_file():
                    found_exe, dist, product = str(cand), d_name, p_name
                    break
            if found_exe:
                break

    if not found_exe:
        warnings.append(
            "未检测到嘉立创EDA专业版桌面客户端 (v4.1.70+)。当前可正常使用离线 .eprj3 解析、冲突检测、固件生成与本地编译。"
        )
        res_missing = EdaDetectionResult(
            ok=False,
            pio_ok=pio_ok,
            pio_executable=pio_exe,
            pio_version=pio_ver,
            warnings=warnings,
        )
        _ENV_CACHE[check_doctor] = (time.monotonic(), res_missing)
        return res_missing

    found_exe_posix = found_exe.replace("\\", "/")
    rc, out, _ = run_cli_raw(found_exe, ["--help"], timeout=15)
    m = re.search(r"(\d+\.\d+\.\d+(?:\.[a-fA-F0-9]+)?)", out)
    ver_str = m.group(1) if m else ""
    vt = parse_version_tuple(ver_str)

    cli_capable = rc == 0 and bool(vt) and vt >= MIN_CLI_VERSION
    if not cli_capable:
        warnings.append(f"检测到版本 {ver_str or '未知'}，低于 CLI 最低要求 v4.1.70，请升级客户端。")

    connected = False
    run_mode = "UNKNOWN"
    sessions: list[dict[str, Any]] = []
    if check_doctor and cli_capable:
        d_rc, d_out, _ = run_cli_raw(found_exe, ["doctor"], timeout=15)
        if d_rc == 0 and d_out.strip():
            try:
                dj = json.loads(d_out)
                connected = bool(dj.get("ok") and (dj.get("value") or {}).get("connected"))
                if not connected:
                    warnings.append("嘉立创EDA专业版已安装，但编辑器窗口当前未启动；打开一次或由 PinBridge 自动唤起会话即可进入实时 CLI 模式。")
            except json.JSONDecodeError:
                warnings.append("doctor 输出解析异常，请确认客户端版本匹配。")
        m_rc, m_out, _ = run_cli_raw(found_exe, ["mode", "query"], timeout=10)
        if m_rc == 0 and m_out.strip():
            try:
                mj = json.loads(m_out)
                run_mode = (mj.get("value") or {}).get("mode", "UNKNOWN")
            except json.JSONDecodeError:
                pass
        if connected:
            s_rc, s_out, _ = run_cli_raw(found_exe, ["session", "list"], timeout=10)
            if s_rc == 0 and s_out.strip():
                try:
                    sj = json.loads(s_out)
                    val = sj.get("value")
                    if isinstance(val, list):
                        sessions = val
                    elif isinstance(val, dict) and isinstance(val.get("sessions"), list):
                        sessions = val["sessions"]
                except json.JSONDecodeError:
                    pass

    result = EdaDetectionResult(
        ok=True,
        distribution=dist,
        product=product,
        executable=found_exe_posix,
        version=ver_str,
        cli_capable=cli_capable,
        supports_source_api=vt >= SOURCE_API_VERSION,
        supports_pin_geometry=vt >= PIN_GEOM_VERSION,
        supports_persist_barrier=vt >= PERSIST_BARRIER_VERSION,
        supports_consistent_barrier=vt >= CONSISTENT_BARRIER_VERSION,
        editor_connected=connected,
        run_mode=run_mode,
        sessions=sessions,
        pio_ok=pio_ok,
        pio_executable=pio_exe,
        pio_version=pio_ver,
        warnings=warnings,
    )
    _ENV_CACHE[check_doctor] = (time.monotonic(), result)
    return result


def open_eda_session(executable: str, project_eprj3_path: str | None = None, headless: bool = False) -> dict[str, Any]:
    args = ["open"]
    if project_eprj3_path:
        args.extend(["--path", project_eprj3_path.replace("\\", "/")])
    if headless:
        args.extend(["--headless", "true"])
    rc, out, err = run_cli_raw(executable, args, timeout=35)
    try:
        return json.loads(out)
    except json.JSONDecodeError:
        return {"ok": False, "error": {"code": f"OPEN_RC_{rc}", "message": err.strip() or out.strip()}}


def close_eda_session(executable: str, session_id: str) -> dict[str, Any]:
    rc, out, err = run_cli_raw(executable, ["session", "close", "--session", session_id, "--destroy"], timeout=20)
    try:
        return json.loads(out)
    except json.JSONDecodeError:
        return {"ok": False, "error": {"code": f"CLOSE_RC_{rc}", "message": err.strip() or out.strip()}}


def validate_eda_file(executable: str, file_path: str) -> dict[str, Any]:
    rc, out, err = run_cli_raw(executable, ["format", "validate", "--file", file_path.replace("\\", "/")], timeout=20)
    try:
        return json.loads(out)
    except json.JSONDecodeError:
        return {"ok": False, "error": {"code": f"VALIDATE_RC_{rc}", "message": err.strip() or out.strip()}}


def invoke_eda_script(
    executable: str,
    session_id: str,
    js_code: str,
    args_obj: dict[str, Any] | None = None,
    timeout_ms: int = 60000,
) -> dict[str, Any]:
    """Always writes JS to a temp --code-file to bypass Windows 32KB cmdline limit."""
    with tempfile.NamedTemporaryFile(mode="w", suffix=".js", delete=False, encoding="utf-8") as f:
        f.write(js_code)
        code_file = f.name.replace("\\", "/")
    try:
        cli_args = [
            "invoke",
            "--session",
            session_id,
            "--code-file",
            code_file,
            "--timeout",
            str(timeout_ms),
        ]
        if args_obj is not None:
            cli_args.extend(["--args", json.dumps(args_obj, ensure_ascii=False)])
        rc, out, err = run_cli_raw(executable, cli_args, timeout=max(30, timeout_ms // 1000 + 15))
        if rc != 0 and not out.strip():
            return {"ok": False, "error": {"code": "CLI_EXIT_NONZERO", "message": err.strip() or f"exit {rc}"}}
        return json.loads(out)
    except (OSError, json.JSONDecodeError, subprocess.TimeoutExpired) as exc:
        return {"ok": False, "error": {"code": "INVOKE_EXCEPTION", "message": str(exc)}}
    finally:
        try:
            os.remove(code_file)
        except OSError:
            pass
