"""Build distributable release artifacts for the current PinBridge version:
1. JLCEDA Pro Extension package: dist/pinbridge-lceda-extension-v<version>.eext
2. Windows Zero-Friction QuickStart bundle: dist/PinBridge-v<version>-Windows-QuickStart.zip
"""
from __future__ import annotations

import math
import shutil
import struct
import zipfile
import zlib
from pathlib import Path

from pinbridge import __version__

ROOT = Path(__file__).resolve().parents[1]
EXT_DIR = ROOT / "extensions" / "lceda-pro-extension"
DIST_DIR = ROOT / "dist"
VERSION = __version__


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
    # 1. Rounded squircle deep pine gradient background + subtle gold inner rim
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

    # 2. Left Gold IC Pins
    draw_seg(11 * s, 24 * s, 19 * s, 24 * s, 3.2 * s, gold)
    draw_seg(19 * s, 24 * s, 24 * s, 29 * s, 3.2 * s, gold)
    draw_seg(11 * s, 32 * s, 21 * s, 32 * s, 3.2 * s, gold)
    draw_seg(11 * s, 40 * s, 19 * s, 40 * s, 3.2 * s, gold)
    draw_seg(19 * s, 40 * s, 24 * s, 35 * s, 3.2 * s, gold)

    # 3. Right Mint Software Output Lanes
    draw_seg(40 * s, 29 * s, 45 * s, 24 * s, 3.2 * s, mint)
    draw_seg(45 * s, 24 * s, 53 * s, 24 * s, 3.2 * s, mint)
    draw_seg(43 * s, 32 * s, 53 * s, 32 * s, 3.2 * s, mint)
    draw_seg(40 * s, 35 * s, 45 * s, 40 * s, 3.2 * s, mint)
    draw_seg(45 * s, 40 * s, 53 * s, 40 * s, 3.2 * s, mint)

    # 4. Center Bridge Arch (pillars + semicircle)
    draw_seg(22 * s, 39 * s, 22 * s, 28 * s, 3.6 * s, gold_hi)
    draw_seg(42 * s, 39 * s, 42 * s, 28 * s, 3.6 * s, gold_hi)
    pts = [(32 * s + 10 * s * math.cos(math.pi + math.pi * i / 28), 28 * s + 10 * s * math.sin(math.pi + math.pi * i / 28)) for i in range(29)]
    for i in range(len(pts) - 1):
        draw_seg(pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1], 3.6 * s, gold_hi)

    # 5. White 45-deg Differential Span Deck
    draw_seg(22 * s, 32 * s, 28 * s, 32 * s, 2.6 * s, white)
    draw_seg(28 * s, 32 * s, 31 * s, 29 * s, 2.6 * s, white)
    draw_seg(31 * s, 29 * s, 33 * s, 29 * s, 2.6 * s, white)
    draw_seg(33 * s, 29 * s, 36 * s, 32 * s, 2.6 * s, white)
    draw_seg(36 * s, 32 * s, 42 * s, 32 * s, 2.6 * s, white)

    # 6. Precision Via Pads
    draw_circle(22 * s, 41.5 * s, 4.4 * s, gold_hi)
    draw_circle(22 * s, 41.5 * s, 2.2 * s, pine_dk)
    draw_circle(42 * s, 41.5 * s, 4.4 * s, mint)
    draw_circle(42 * s, 41.5 * s, 2.2 * s, pine_dk)
    draw_circle(32 * s, 18 * s, 2.6 * s, gold_hi)

    # Encode standard PNG
    raw_rows = b"".join(b"\x00" + bytes(rgba[y * w * 4 : (y + 1) * w * 4]) for y in range(h))

    def chunk(ctype: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", zlib.crc32(ctype + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
    png_bytes = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw_rows, 9)) + chunk(b"IEND", b"")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(png_bytes)


def _zip_write_bytes(zf: zipfile.ZipFile, arcname: str, data: bytes) -> None:
    """Write a member with fixed timestamp/permissions so rebuilding yields byte-identical archives."""
    info = zipfile.ZipInfo(arcname, date_time=(1980, 1, 1, 0, 0, 0))
    info.compress_type = zipfile.ZIP_DEFLATED
    info.create_system = 0
    info.external_attr = 0o100644 << 16
    zf.writestr(info, data)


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


def build_windows_quickstart_zip(eext_path: Path) -> Path:
    out_zip = DIST_DIR / f"PinBridge-v{VERSION}-Windows-QuickStart.zip"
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

    guide_txt = (
        f"PinBridge v{VERSION} — Windows 零门槛快速上手说明（需 Python 3.11+）\n"
        "============================================================\n\n"
        "一、双击启动可视化工作台与 AI Agent\n"
        "  1. 解压本压缩包到任意不含特殊符号的文件夹（例如 D:\\PinBridge）。\n"
        "  2. 直接双击【PinBridge-一键启动.bat】。\n"
        "  3. 首次运行会自动校验 Python 3.11+、创建隔离环境并安装依赖，完成后自动打开 http://127.0.0.1:8765。\n\n"
        "二、安装嘉立创EDA专业版扩展插件（推荐）\n"
        "  1. 打开嘉立创EDA专业版（v4.1.126+），点击顶部菜单：设置 → 扩展 → 扩展管理器。\n"
        f"  2. 点击【导入】，选择本目录中的 extensions\\pinbridge-lceda-extension-v{VERSION}.eext。\n"
        "  3. 启用后顶部菜单栏会出现【PinBridge】菜单，一键体检当前工程、反审代码或导出 A4 评审报告。\n\n"
        "三、接入 Antigravity / Cursor / Claude Code / Codex / Trae 等 AI 客户端（14 工具 MCP + 三文档 Skill）\n"
        "  详见 docs/MCP_INTEGRATION_GUIDE.md 与 skills/pinbridge/SKILL.md（含 references/ 工程师审板清单与真实案例库）。\n\n"
        "四、本包本地自测与 CI 复现（PowerShell 5.1）\n"
        "  本包已包含 tests/、extensions/pinbridge-lceda-extension-v"
        f"{VERSION}.eext 与 .github/workflows/ci.yml，可按顺序执行：\n"
        "    python -m venv .venv\n"
        "    .\\.venv\\Scripts\\Activate.ps1\n"
        "    pip install -e \".[dev]\"\n"
        "    pytest -q\n"
        "    ruff check src tests scripts\n"
    )

    with zipfile.ZipFile(out_zip, "w", zipfile.ZIP_DEFLATED) as zf:
        prefix = f"PinBridge-v{VERSION}"
        _zip_write_bytes(zf, f"{prefix}/使用说明.txt", guide_txt.encode("utf-8"))
        eext_bytes = eext_path.read_bytes()
        # Preserve exact extensions/<name>.eext path referenced by README.md and regression tests.
        _zip_write_bytes(zf, f"{prefix}/extensions/{eext_path.name}", eext_bytes)
        for rel in [*include_top_files, *include_single_files]:
            fp = ROOT / rel
            if fp.is_file():
                _zip_write_bytes(zf, f"{prefix}/{rel}", fp.read_bytes())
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
                _zip_write_bytes(zf, f"{prefix}/{fp.relative_to(ROOT).as_posix()}", fp.read_bytes())
    return out_zip


if __name__ == "__main__":
    eext = build_eext()
    qzip = build_windows_quickstart_zip(eext)
    print(f"[OK] JLCEDA Pro Extension -> {eext} ({eext.stat().st_size:,} bytes)")
    print(f"[OK] Windows QuickStart   -> {qzip} ({qzip.stat().st_size:,} bytes)")
