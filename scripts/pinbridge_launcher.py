"""Zero-friction Windows launcher for PinBridge Studio.

- If PinBridge Studio is already running on 127.0.0.1:8765, opens the browser immediately.
- Otherwise starts Uvicorn cleanly, waits until /api/overview responds HTTP 200, and opens the browser.
"""
from __future__ import annotations

import threading
import time
import urllib.error
import urllib.request
import webbrowser

HOST = "127.0.0.1"
PORT = 8765
URL = f"http://{HOST}:{PORT}/"
HEALTH_URL = f"http://{HOST}:{PORT}/api/overview"


def _is_alive() -> bool:
    try:
        with urllib.request.urlopen(HEALTH_URL, timeout=1.5) as resp:
            return resp.status == 200
    except (urllib.error.URLError, TimeoutError, OSError):
        return False


def _open_browser_when_ready() -> None:
    for _ in range(40):
        if _is_alive():
            webbrowser.open(URL)
            return
        time.sleep(0.25)


def main() -> None:
    if _is_alive():
        print(f"PinBridge Studio 已在运行 → {URL}，正在为你打开浏览器...")
        webbrowser.open(URL)
        return

    print(f"正在启动 PinBridge Studio → {URL}")
    print("提示：保持本窗口运行即可在浏览器及嘉立创EDA专业版插件中使用，按 Ctrl+C 退出。")
    t = threading.Thread(target=_open_browser_when_ready, daemon=True)
    t.start()

    import uvicorn

    uvicorn.run("pinbridge.studio.app:app", host=HOST, port=PORT, reload=False)


if __name__ == "__main__":
    main()
