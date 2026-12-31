"""Zero-friction Windows launcher for PinBridge Studio.

- If PinBridge Studio is already running on the target port (verified via /api/overview JSON), open browser immediately.
- If the port is occupied by another (non-Studio) process, print a clear Chinese diagnostic (with PID via netstat, never killing
  foreign processes), then either auto-fallback to a nearby free port (with explicit notice about `.eext` 8765 default) or,
  with `--strict-port`, exit cleanly telling the user to free the port or pass `--port`.
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser

HOST = "127.0.0.1"
PORT = 8765


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="PinBridge Studio 零门槛启动器（自动检测 8765 端口占用并友好回退）")
    parser.add_argument("--host", default=HOST, help=f"监听地址（默认 {HOST}）")
    parser.add_argument("--port", type=int, default=PORT, help=f"首选监听端口（默认 {PORT}）")
    parser.add_argument(
        "--strict-port",
        action="store_true",
        help="端口被非 Studio 进程占用时不自动回退，直接退出并给出释放端口或 --port 提示",
    )
    parser.add_argument("--no-browser", action="store_true", help="启动后不自动打开浏览器（调试用）")
    return parser.parse_args(argv)


def _is_alive(port: int = PORT, host: str = HOST) -> bool:
    """Return True only when a real PinBridge Studio /api/health or /api/overview responds (HTTP 200 + JSON)."""
    for ep in ("/api/health", "/api/overview"):
        health_url = f"http://{host}:{port}{ep}"
        try:
            with urllib.request.urlopen(health_url, timeout=1.5) as resp:
                if getattr(resp, "status", 200) != 200:
                    continue
                raw = resp.read(65536)
            data = json.loads(raw.decode("utf-8", errors="replace"))
            if isinstance(data, dict) and (data.get("ok") is True or "version" in data):
                return True
        except (urllib.error.URLError, TimeoutError, OSError, ValueError):
            continue
    return False


def _is_port_free(port: int, host: str = HOST) -> bool:
    """Probe bind without SO_REUSEADDR (Windows SO_REUSEADDR would mask an active listener)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind((host, port))
        return True
    except OSError:
        return False


def _find_listening_pid(port: int) -> int | None:
    """Best-effort lookup of the PID listening on `port` (diagnostic only — NEVER terminates it)."""
    if os.name != "nt":
        return None
    try:
        proc = subprocess.run(
            ["netstat", "-ano"],
            capture_output=True,
            text=True,
            timeout=4,
            check=False,
        )
        suffix = f":{port}"
        for line in (proc.stdout or "").splitlines():
            parts = line.split()
            if len(parts) >= 5 and "LISTENING" in parts and parts[1].endswith(suffix):
                pid_str = parts[-1]
                if pid_str.isdigit() and int(pid_str) > 0:
                    return int(pid_str)
    except (OSError, subprocess.SubprocessError):
        return None
    return None


def _find_free_port(host: str, start_port: int, span: int = 20) -> int | None:
    for candidate in range(max(1024, start_port), max(1024, start_port) + span):
        if _is_port_free(candidate, host):
            return candidate
    return None


def _open_browser_when_ready(port: int, host: str = HOST) -> None:
    url = f"http://{host}:{port}/"
    for _ in range(80):
        if _is_alive(port, host):
            webbrowser.open(url)
            return
        time.sleep(0.25)


def run_server(host: str, port: int) -> None:
    import uvicorn

    uvicorn.run("pinbridge.studio.app:app", host=host, port=port, reload=False)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    host, port = args.host, args.port
    url = f"http://{host}:{port}/"

    if _is_alive(port, host):
        print(f"PinBridge Studio 已在运行 → {url}，正在为你打开浏览器...")
        if not args.no_browser:
            webbrowser.open(url)
        return 0

    if not _is_port_free(port, host):
        pid = _find_listening_pid(port)
        pid_text = str(pid) if pid is not None else "未识别"
        print("=" * 64)
        print(f"[端口占用提醒] 端口 {port}（{host}:{port}）已被其他程序占用，且该服务未响应 PinBridge Studio 接口。")
        print(f"  占用进程 PID：{pid_text}（可执行命令查看详情：netstat -ano | findstr :{port}）")
        print("  说明：PinBridge 不会擅自结束其他程序的进程，请按需自行核对处理。")

        if args.strict_port:
            print(f"  已指定 --strict-port：不自动回退。请先释放端口 {port}，或手动指定其他端口：")
            print(f"    PinBridge-一键启动.bat --port {port + 1}")
            print("=" * 64)
            return 2

        fallback = _find_free_port(host, port + 1)
        if fallback is None:
            print(f"  在 {port + 1}–{port + 20} 范围内未找到空闲端口，请手动指定其他端口，例如：")
            print(f"    PinBridge-一键启动.bat --port {port + 100}")
            print("=" * 64)
            return 2

        print(f"[自动回退] 已为你切换到空闲端口 {fallback} → http://{host}:{fallback}/")
        print(f"  提示：若希望固定使用 {port}，可稍后关闭占用程序并重新运行本启动器；也可手动指定端口：")
        print(f"    PinBridge-一键启动.bat --port {fallback}")
        if port == 8765:
            print("  特别说明：嘉立创EDA 扩展插件（.eext v0.5.0+）已支持 8765–8772 自动多端口探测，")
            print("            在备用端口运行期间也可自动无感直连 PinBridge Studio。")
        print("=" * 64)
        port = fallback
        url = f"http://{host}:{port}/"

    print(f"正在启动 PinBridge Studio → {url}")
    print("提示：保持本窗口运行即可在浏览器中使用（插件直连需服务运行在 8765），按 Ctrl+C 退出。")
    if not args.no_browser:
        t = threading.Thread(target=_open_browser_when_ready, args=(port, host), daemon=True)
        t.start()

    try:
        run_server(host, port)
    except KeyboardInterrupt:
        return 0
    except OSError as exc:
        print(f"[错误] 端口 {port} 绑定失败（{exc}）。请换用空闲端口重试，例如：PinBridge-一键启动.bat --port {port + 1}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
