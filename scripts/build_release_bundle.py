"""Build distributable release artifacts for the current PinBridge version:
1. JLCEDA Pro Extension package:
   - dist/pinbridge-lceda-extension-v<version>.eext (also copied to extensions/)
2. Windows Zero-Install Portable bundle (with bundled Python 3.12 embeddable runtime + pre-installed deps):
   - dist/PinBridge-v<version>-Windows-Portable.zip
3. macOS Portable bundle (with executable Launch_PinBridge_Studio.command):
   - dist/PinBridge-v<version>-macOS-Portable.zip
"""
from __future__ import annotations

import argparse
import math
import shutil
import struct
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
import zlib
from pathlib import Path

from pinbridge import __version__

ROOT = Path(__file__).resolve().parents[1]
EXT_DIR = ROOT / "extensions" / "lceda-pro-extension"
DIST_DIR = ROOT / "dist"
VERSION = __version__

EMBED_PY_VERSION = "3.12.10"
EMBED_PY_URL = f"https://www.python.org/ftp/python/{EMBED_PY_VERSION}/python-{EMBED_PY_VERSION}-embed-amd64.zip"

RUNTIME_DEPS = [
    "fastapi>=0.115.0",
    "uvicorn>=0.32.0",
    "pydantic>=2.9.0",
    "pyyaml>=6.0.2",
    "httpx>=0.27.0",
    "typer>=0.12.5",
    "rich>=13.9.0",
    "python-dotenv>=1.0.1",
]


def _render_brand_logo_png(out_path: Path, size: int = 128) -> None:
    """Render a crisp anti-aliased 128x128 PNG of the PinBridge Pine-Gold-Mint logo (zero external deps)."""
    w = h = size
    rgba = bytearray(w * h * 4)

    def blend(px: int, py: int, r: int, g: int, b: int, a: float) -> None:
        if px < 0 or py < 0 or px >= w or py >= h or a <= 0:
            return
        idx = (py * w + px) * 4
        oa = rgba[idx + 3] / 255.0
        na = a + oa * (1.0 - a)
        if na <= 0:
            return
        rgba[idx] = int((r * a + rgba[idx] * oa * (1.0 - a)) / na)
        rgba[idx + 1] = int((g * a + rgba[idx + 1] * oa * (1.0 - a)) / na)
        rgba[idx + 2] = int((b * a + rgba[idx + 2] * oa * (1.0 - a)) / na)
        rgba[idx + 3] = int(min(255, round(na * 255)))

    def draw_seg(x1: float, y1: float, x2: float, y2: float, width: float, col: tuple[int, int, int]) -> None:
        rad = width * 0.5
        minx = max(0, int(min(x1, x2) - rad - 2))
        maxx = min(w - 1, int(max(x1, x2) + rad + 2))
        miny = max(0, int(min(y1, y2) - rad - 2))
        maxy = min(h - 1, int(max(y1, y2) + rad + 2))
        dx, dy = x2 - x1, y2 - y1
        l2 = dx * dx + dy * dy
        for py in range(miny, maxy + 1):
            for px in range(minx, maxx + 1):
                t = 0.0 if l2 == 0 else max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / l2))
                d = math.hypot(px - (x1 + t * dx), py - (y1 + t * dy))
                if d < rad + 1.0:
                    alpha = max(0.0, min(1.0, rad + 0.6 - d))
                    blend(px, py, col[0], col[1], col[2], alpha)

    def draw_circle(cx: float, cy: float, r_outer: float, col: tuple[int, int, int], r_inner: float = 0.0) -> None:
        minx, maxx = max(0, int(cx - r_outer - 2)), min(w - 1, int(cx + r_outer + 2))
        miny, maxy = max(0, int(cy - r_outer - 2)), min(h - 1, int(cy + r_outer + 2))
        for py in range(miny, maxy + 1):
            for px in range(minx, maxx + 1):
                d = math.hypot(px - cx, py - cy)
                if d < r_outer + 1.0 and d >= max(0.0, r_inner - 1.0):
                    a_out = max(0.0, min(1.0, r_outer + 0.6 - d))
                    a_in = 1.0 if r_inner <= 0 else max(0.0, min(1.0, d - (r_inner - 0.6)))
                    blend(px, py, col[0], col[1], col[2], a_out * a_in)

    s = size / 64.0
    pad = 2.0 * s
    rad = 15.0 * s
    for py in range(h):
        for px in range(w):
            qx = max(abs(px - w / 2.0) - (w / 2.0 - pad - rad), 0.0)
            qy = max(abs(py - h / 2.0) - (h / 2.0 - pad - rad), 0.0)
            sd = math.hypot(qx, qy) - rad
            if sd < 1.0:
                a = max(0.0, min(1.0, 0.7 - sd))
                t = (px + py) / (2.0 * size)
                br = int(56 * (1 - t) + 27 * t)
                bg = int(90 * (1 - t) + 48 * t)
                bb = int(88 * (1 - t) + 47 * t)
                blend(px, py, br, bg, bb, a)
                if -2.4 * s < sd < -0.8 * s:
                    blend(px, py, 218, 170, 62, 0.42 * a)

    gold = (224, 174, 62)
    gold_hi = (242, 205, 109)
    mint = (66, 212, 168)
    white = (245, 250, 249)
    pine_dk = (27, 48, 47)

    draw_seg(11 * s, 24 * s, 19 * s, 24 * s, 3.2 * s, gold)
    draw_seg(19 * s, 24 * s, 24 * s, 29 * s, 3.2 * s, gold)
    draw_seg(11 * s, 32 * s, 21 * s, 32 * s, 3.2 * s, gold)
    draw_seg(11 * s, 40 * s, 19 * s, 40 * s, 3.2 * s, gold)
    draw_seg(19 * s, 40 * s, 24 * s, 35 * s, 3.2 * s, gold)

    draw_seg(40 * s, 29 * s, 45 * s, 24 * s, 3.2 * s, mint)
    draw_seg(45 * s, 24 * s, 53 * s, 24 * s, 3.2 * s, mint)
    draw_seg(43 * s, 32 * s, 53 * s, 32 * s, 3.2 * s, mint)
    draw_seg(40 * s, 35 * s, 45 * s, 40 * s, 3.2 * s, mint)
    draw_seg(45 * s, 40 * s, 53 * s, 40 * s, 3.2 * s, mint)

    draw_seg(22 * s, 39 * s, 22 * s, 28 * s, 3.6 * s, gold_hi)
    draw_seg(42 * s, 39 * s, 42 * s, 28 * s, 3.6 * s, gold_hi)
    pts = [
        (32 * s + 10 * s * math.cos(math.pi + math.pi * i / 28), 28 * s + 10 * s * math.sin(math.pi + math.pi * i / 28))
        for i in range(29)
    ]
    for i in range(len(pts) - 1):
        draw_seg(pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1], 3.6 * s, gold_hi)

    draw_seg(22 * s, 32 * s, 28 * s, 32 * s, 2.6 * s, white)
    draw_seg(28 * s, 32 * s, 31 * s, 29 * s, 2.6 * s, white)
    draw_seg(31 * s, 29 * s, 33 * s, 29 * s, 2.6 * s, white)
    draw_seg(33 * s, 29 * s, 36 * s, 32 * s, 2.6 * s, white)
    draw_seg(36 * s, 32 * s, 42 * s, 32 * s, 2.6 * s, white)

    draw_circle(22 * s, 41.5 * s, 4.4 * s, gold_hi)
    draw_circle(22 * s, 41.5 * s, 2.2 * s, pine_dk)
    draw_circle(42 * s, 41.5 * s, 4.4 * s, mint)
    draw_circle(42 * s, 41.5 * s, 2.2 * s, pine_dk)
    draw_circle(32 * s, 18 * s, 2.6 * s, gold_hi)

    raw_rows = b"".join(b"\x00" + bytes(rgba[y * w * 4 : (y + 1) * w * 4]) for y in range(h))

    def chunk(ctype: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", zlib.crc32(ctype + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
    png_bytes = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw_rows, 9)) + chunk(b"IEND", b"")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(png_bytes)


def _zip_write_bytes(zf: zipfile.ZipFile, arcname: str, data: bytes, executable: bool = False) -> None:
    """Write a member with fixed timestamp/permissions so rebuilding yields deterministic archives."""
    info = zipfile.ZipInfo(arcname, date_time=(1980, 1, 1, 0, 0, 0))
    info.compress_type = zipfile.ZIP_DEFLATED
    info.create_system = 3 if executable else 0  # 3 = Unix so macOS/Linux unzip preserves +x bit
    info.external_attr = (0o100755 if executable else 0o100644) << 16
    zf.writestr(info, data)


def _iter_repo_payload_files() -> list[tuple[str, Path]]:
    include_top_files = [
        "PinBridge-一键启动.bat",
        "pyproject.toml",
        "README.md",
        "LICENSE",
        "CONTRIBUTING.md",
        ".gitattributes",
    ]
    include_dirs = [
        "src",
        "chips",
        "schemas",
        "examples",
        "skills",
        "config",
        "docs",
        "scripts",
        "tests",
        "extensions/lceda-pro-extension",
        "acceptance_evidence",
        "eval_reports",
    ]
    include_single_files = [
        ".github/workflows/ci.yml",
    ]
    skip_parts = {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".git", ".venv", ".pinbridge_tmp"}

    items: list[tuple[str, Path]] = []
    for rel in [*include_top_files, *include_single_files]:
        fp = ROOT / rel
        if fp.is_file():
            items.append((rel, fp))
    for dname in include_dirs:
        dpath = ROOT / dname
        if not dpath.is_dir():
            continue
        for fp in sorted(dpath.rglob("*"), key=lambda p: p.relative_to(ROOT).as_posix()):
            if not fp.is_file():
                continue
            if any(part in skip_parts or part.endswith(".egg-info") for part in fp.parts):
                continue
            low_name = fp.name.lower()
            if dname == "config" and low_name != "providers.example.yaml":
                continue
            if (
                low_name == ".env"
                or low_name.startswith(".env.")
                or low_name == ".eval_run.lock"
                or low_name == "providers.local.yaml"
                or fp.suffix.lower() in (".pyc", ".pyo", ".key", ".pem", ".epro2")
            ):
                continue
            items.append((fp.relative_to(ROOT).as_posix(), fp))
    return items


def build_eext() -> Path:
    DIST_DIR.mkdir(parents=True, exist_ok=True)
    _render_brand_logo_png(EXT_DIR / "images" / "logo.png", size=128)
    lic_src = ROOT / "LICENSE"
    if lic_src.is_file():
        shutil.copy2(lic_src, EXT_DIR / "LICENSE")

    out_eext = DIST_DIR / f"pinbridge-lceda-extension-v{VERSION}.eext"
    with zipfile.ZipFile(out_eext, "w", zipfile.ZIP_DEFLATED) as zf:
        for fp in sorted(EXT_DIR.rglob("*"), key=lambda p: p.relative_to(EXT_DIR).as_posix()):
            if fp.is_file():
                _zip_write_bytes(zf, fp.relative_to(EXT_DIR).as_posix(), fp.read_bytes())
    shutil.copy2(out_eext, ROOT / "extensions" / out_eext.name)
    return out_eext


def _prepare_windows_embed_runtime(stage_dir: Path) -> Path:
    """Download Python 3.12 embeddable zip (cached in temp) and pre-install PinBridge runtime deps."""
    cache_zip = Path(tempfile.gettempdir()) / f"pinbridge_python-{EMBED_PY_VERSION}-embed-amd64.zip"
    if not cache_zip.is_file() or cache_zip.stat().st_size < 1_000_000:
        print(f"[build] Downloading Python {EMBED_PY_VERSION} Windows embeddable runtime...")
        urllib.request.urlretrieve(EMBED_PY_URL, cache_zip)

    runtime_dir = stage_dir / "runtime"
    runtime_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(cache_zip, "r") as zf:
        zf.extractall(runtime_dir)

    # Enable `import site`, bundled `Lib\site-packages`, and `..\src` in python312._pth
    pth_files = list(runtime_dir.glob("python*._pth"))
    if not pth_files:
        raise RuntimeError("embeddable Python zip missing python*._pth")
    pth_file = pth_files[0]
    lines = [
        ln for ln in pth_file.read_text(encoding="utf-8").splitlines()
        if ln.strip() and not ln.strip().startswith("#")
    ]
    for extra in ("Lib\\site-packages", "..\\src", "import site"):
        if extra not in lines:
            lines.append(extra)
    pth_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

    site_packages = runtime_dir / "Lib" / "site-packages"
    site_packages.mkdir(parents=True, exist_ok=True)

    # Install Windows x64 cp312 binary wheels into runtime/Lib/site-packages
    pip_cmd = [
        sys.executable,
        "-m",
        "pip",
        "install",
        "--only-binary=:all:",
        "--platform",
        "win_amd64",
        "--python-version",
        "3.12",
        "--implementation",
        "cp",
        "--target",
        str(site_packages),
        "--no-compile",
        "--upgrade",
        *RUNTIME_DEPS,
    ]
    res = subprocess.run(pip_cmd, capture_output=True, text=True, check=False)
    if res.returncode != 0:
        # Fallback for pure-python sdists if any wheel is missing
        fallback_cmd = [
            sys.executable,
            "-m",
            "pip",
            "install",
            "--target",
            str(site_packages),
            "--no-compile",
            "--upgrade",
            *RUNTIME_DEPS,
        ]
        res2 = subprocess.run(fallback_cmd, capture_output=True, text=True, check=False)
        if res2.returncode != 0:
            raise RuntimeError(f"pip target install failed:\n{res2.stdout}\n{res2.stderr}")

    # Trim __pycache__ and unused metadata bloat to keep portable zip slim
    for cache_dir in list(site_packages.rglob("__pycache__")):
        shutil.rmtree(cache_dir, ignore_errors=True)
    return runtime_dir


def build_windows_portable_zip(eext_path: Path, embed_python: bool = True) -> Path:
    out_zip = DIST_DIR / f"PinBridge-v{VERSION}-Windows-Portable.zip"
    prefix = f"PinBridge-v{VERSION}-Windows-Portable"

    launch_bat = (
        "@echo off\r\n"
        "chcp 65001 >nul\r\n"
        "setlocal EnableDelayedExpansion\r\n"
        f"title PinBridge Studio v{VERSION} — Windows 零安装便携版\r\n"
        "cd /d \"%~dp0\"\r\n"
        "set \"PYTHONPATH=%~dp0src;%PYTHONPATH%\"\r\n"
        "echo ============================================================\r\n"
        f"echo   PinBridge Studio v{VERSION} (Windows Portable — 零 Python 安装)\r\n"
        "echo ============================================================\r\n"
        "echo.\r\n"
        "set \"PY_EXE=%~dp0runtime\\python.exe\"\r\n"
        "if exist \"%PY_EXE%\" goto :RUN\r\n"
        "set \"PY_EXE=%~dp0.venv\\Scripts\\python.exe\"\r\n"
        "if exist \"%PY_EXE%\" goto :RUN\r\n"
        "echo [提示] 未找到内置 runtime，回退至 PinBridge-一键启动.bat...\r\n"
        "call \"%~dp0PinBridge-一键启动.bat\" %*\r\n"
        "exit /b %errorlevel%\r\n"
        ":RUN\r\n"
        "echo [OK] 已加载内置 Python 3.12 便携运行时，正在启动 PinBridge Studio（自动探测端口 8765–8772）...\r\n"
        "\"%PY_EXE%\" \"%~dp0scripts\\pinbridge_launcher.py\" %*\r\n"
        "if errorlevel 1 (\r\n"
        "    echo.\r\n"
        "    echo [提示] PinBridge Studio 已退出。按任意键关闭窗口。\r\n"
        "    pause >nul\r\n"
        ")\r\n"
    )

    pinbridge_cli_bat = (
        "@echo off\r\n"
        "chcp 65001 >nul\r\n"
        "setlocal\r\n"
        "set \"PYTHONPATH=%~dp0src;%PYTHONPATH%\"\r\n"
        "if exist \"%~dp0runtime\\python.exe\" (\r\n"
        "    \"%~dp0runtime\\python.exe\" -m pinbridge.cli %*\r\n"
        "    exit /b %errorlevel%\r\n"
        ")\r\n"
        "python -m pinbridge.cli %*\r\n"
    )

    guide_txt = (
        f"PinBridge v{VERSION} — Windows 零安装便携版使用说明\n"
        "============================================================\n\n"
        "一、60 秒零门槛启动（无需本机安装 Python！）\n"
        "  1. 解压本压缩包到任意不含特殊符号的目录（如 D:\\PinBridge）。\n"
        "  2. 直接双击【Launch_PinBridge_Studio.bat】。\n"
        "  3. 自动使用内置 Python 3.12 便携运行时启动 Studio，自动选择空闲端口（8765–8772）并打开浏览器。\n\n"
        "二、命令行（CLI / 硬件 CI 门禁）零安装直接运行\n"
        "  在解压目录打开 PowerShell / CMD，直接执行：\n"
        "    .\\pinbridge.bat --version\n"
        "    .\\pinbridge.bat check examples\\stm32f103_industrial_node\n"
        "    .\\pinbridge.bat check examples\\ai_drawn_broken_complex_board --junit report.xml\n\n"
        "三、安装嘉立创EDA专业版扩展插件（推荐，支持 8765–8772 自动多端口探测）\n"
        "  1. 嘉立创EDA专业版 → 设置 → 扩展 → 扩展管理器 → 导入。\n"
        f"  2. 选择本目录中的 extensions\\pinbridge-lceda-extension-v{VERSION}.eext。\n"
        "  3. 启用后顶部菜单栏出现【PinBridge】菜单，一键查看连接状态、体检当前工程或导出评审单。\n\n"
        "四、开源与免费审板反馈\n"
        "  GitHub 仓库：https://github.com/yxwh11888-xy/PinBridge\n"
        "  试用反馈 / 免费审板 Issue：https://github.com/yxwh11888-xy/PinBridge/issues/new/choose\n"
    )

    with tempfile.TemporaryDirectory(prefix="pinbridge_win_portable_") as td:
        stage_dir = Path(td)
        runtime_dir = _prepare_windows_embed_runtime(stage_dir) if embed_python else None

        with zipfile.ZipFile(out_zip, "w", zipfile.ZIP_DEFLATED) as zf:
            _zip_write_bytes(zf, f"{prefix}/Launch_PinBridge_Studio.bat", launch_bat.encode("utf-8"))
            _zip_write_bytes(zf, f"{prefix}/pinbridge.bat", pinbridge_cli_bat.encode("utf-8"))
            _zip_write_bytes(zf, f"{prefix}/QUICKSTART_WINDOWS.txt", guide_txt.encode("utf-8"))
            _zip_write_bytes(zf, f"{prefix}/extensions/{eext_path.name}", eext_path.read_bytes())

            for rel, fp in _iter_repo_payload_files():
                _zip_write_bytes(zf, f"{prefix}/{rel}", fp.read_bytes())

            if runtime_dir is not None and runtime_dir.is_dir():
                for fp in sorted(runtime_dir.rglob("*"), key=lambda p: p.relative_to(runtime_dir).as_posix()):
                    if fp.is_file():
                        _zip_write_bytes(
                            zf,
                            f"{prefix}/runtime/{fp.relative_to(runtime_dir).as_posix()}",
                            fp.read_bytes(),
                        )
    return out_zip


def build_macos_portable_zip(eext_path: Path) -> Path:
    out_zip = DIST_DIR / f"PinBridge-v{VERSION}-macOS-Portable.zip"
    prefix = f"PinBridge-v{VERSION}-macOS-Portable"

    launch_command = (
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        'SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"\n'
        'cd "$SCRIPT_DIR"\n\n'
        'echo "============================================================"\n'
        f'echo "  PinBridge Studio v{VERSION} (macOS Portable)"\n'
        'echo "============================================================"\n'
        'echo ""\n\n'
        'VENV_PY="$SCRIPT_DIR/.venv/bin/python"\n'
        'if [ ! -x "$VENV_PY" ]; then\n'
        '  echo "[1/3] 首次运行：检测本机 Python 3.11+ 环境..."\n'
        '  SYS_PY=""\n'
        '  for cand in python3.12 python3.11 python3 /opt/homebrew/bin/python3 /usr/local/bin/python3; do\n'
        '    if command -v "$cand" >/dev/null 2>&1; then\n'
        '      if "$cand" -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" 2>/dev/null; then\n'
        '        SYS_PY="$cand"\n'
        '        break\n'
        '      fi\n'
        '    fi\n'
        '  done\n'
        '  if [ -z "$SYS_PY" ]; then\n'
        '    echo "[错误] 未检测到 Python 3.11+。"\n'
        '    echo "  推荐安装方式：brew install python@3.12  或从 https://www.python.org/downloads/macos/ 安装。"\n'
        '    read -r -p "按回车键退出..." _\n'
        '    exit 1\n'
        '  fi\n'
        '  echo "[2/3] 正在创建隔离虚拟环境 (.venv) 并安装依赖（仅首次约 30 秒）..."\n'
        '  "$SYS_PY" -m venv "$SCRIPT_DIR/.venv"\n'
        '  "$VENV_PY" -m pip install --upgrade pip >/dev/null 2>&1 || true\n'
        '  if ! "$VENV_PY" -m pip install -e "$SCRIPT_DIR"; then\n'
        '    echo "[提示] 默认源安装失败，自动切换清华 TUNA 镜像重试..."\n'
        '    "$VENV_PY" -m pip install -e "$SCRIPT_DIR" -i https://pypi.tuna.tsinghua.edu.cn/simple || \\\n'
        '    "$VENV_PY" -m pip install -e "$SCRIPT_DIR" -i https://mirrors.aliyun.com/pypi/simple/\n'
        '  fi\n'
        'fi\n\n'
        'echo "[3/3] 正在启动 PinBridge Studio（自动探测空闲端口 8765–8772 并打开浏览器）..."\n'
        'exec "$VENV_PY" "$SCRIPT_DIR/scripts/pinbridge_launcher.py" "$@"\n'
    )

    guide_txt = (
        f"PinBridge v{VERSION} — macOS 便携版使用说明\n"
        "============================================================\n\n"
        "一、首次运行提示（macOS Gatekeeper 安全机制说明）\n"
        "  由于本开源便携包未附带 Apple Developer 付费公证签名，macOS 首次直接双击可能会弹出「无法验证开发者」提示。\n"
        "  请按以下任一方式首次启动（仅首次需要）：\n"
        "    • 方式 A（推荐）：在 Finder 中右键点击【Launch_PinBridge_Studio.command】→ 选择【打开】→ 在弹窗中点击【打开】。\n"
        "    • 方式 B（终端）：cd 到解压目录后执行：xattr -dr com.apple.quarantine . && ./Launch_PinBridge_Studio.command\n\n"
        "二、自动环境初始化与多端口启动\n"
        "  1. 首次启动会自动检测本机 Python 3.11+，在当前目录创建独立 .venv 并安装依赖（自动支持国内镜像回退）。\n"
        "  2. 自动检测 8765–8772 空闲端口并打开浏览器进入 PinBridge Studio。\n\n"
        "三、安装嘉立创EDA专业版扩展插件\n"
        "  嘉立创EDA专业版 → 设置 → 扩展 → 扩展管理器 → 导入：\n"
        f"    extensions/pinbridge-lceda-extension-v{VERSION}.eext\n"
        "  插件已内置 8765–8772 多端口自动探测，无感直连本地 Studio。\n\n"
        "四、开源与免费审板反馈\n"
        "  GitHub 仓库：https://github.com/yxwh11888-xy/PinBridge\n"
        "  试用反馈 / 免费审板 Issue：https://github.com/yxwh11888-xy/PinBridge/issues/new/choose\n"
    )

    with zipfile.ZipFile(out_zip, "w", zipfile.ZIP_DEFLATED) as zf:
        _zip_write_bytes(
            zf,
            f"{prefix}/Launch_PinBridge_Studio.command",
            launch_command.encode("utf-8"),
            executable=True,
        )
        _zip_write_bytes(zf, f"{prefix}/QUICKSTART_MACOS.txt", guide_txt.encode("utf-8"))
        _zip_write_bytes(zf, f"{prefix}/extensions/{eext_path.name}", eext_path.read_bytes())

        for rel, fp in _iter_repo_payload_files():
            if rel == "PinBridge-一键启动.bat":
                continue
            _zip_write_bytes(zf, f"{prefix}/{rel}", fp.read_bytes())
    return out_zip


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build PinBridge .eext + Windows/macOS Portable bundles.")
    parser.add_argument(
        "--skip-embed-python",
        action="store_true",
        help="Skip bundling Windows Python 3.12 embeddable runtime (for fast dry-runs on non-Windows hosts).",
    )
    parser.add_argument(
        "--only",
        choices=["all", "eext", "windows", "macos"],
        default="all",
        help="Build only a specific artifact (default: all).",
    )
    args = parser.parse_args(argv)

    eext = build_eext()
    print(f"[OK] JLCEDA Pro Extension -> {eext} ({eext.stat().st_size:,} bytes)")

    if args.only in ("all", "windows"):
        win_zip = build_windows_portable_zip(eext, embed_python=not args.skip_embed_python)
        print(f"[OK] Windows Portable     -> {win_zip} ({win_zip.stat().st_size:,} bytes)")

    if args.only in ("all", "macos"):
        mac_zip = build_macos_portable_zip(eext)
        print(f"[OK] macOS Portable       -> {mac_zip} ({mac_zip.stat().st_size:,} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
