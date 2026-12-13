from __future__ import annotations

import json
import os
import shutil
import zipfile
from pathlib import Path
from typing import Any

from pinbridge.eda.detector import EdaDetectionResult, detect_environment


def _get_lceda_project_roots() -> list[Path]:
    """Locate JLCEDA Pro / EasyEDA Pro user project directories from config.json and Documents."""
    roots: list[Path] = []
    home = Path.home()
    docs = home / "Documents"
    for data_dir in (docs / "LCEDA-Pro", docs / "EasyEDA-Pro"):
        cfg = data_dir / "config.json"
        if cfg.is_file():
            try:
                cfg_data = json.loads(cfg.read_text(encoding="utf-8", errors="replace"))
                app_dir = cfg_data.get("APP_PROJECT_DIR")
                if isinstance(app_dir, str) and app_dir.strip():
                    p = Path(app_dir.strip())
                    if p.is_dir():
                        roots.append(p)
                elif isinstance(app_dir, list):
                    for item in app_dir:
                        if isinstance(item, str) and Path(item).is_dir():
                            roots.append(Path(item))
            except (OSError, json.JSONDecodeError):
                pass
        for sub in ("projects", "example-projects"):
            cand = data_dir / sub
            if cand.is_dir():
                roots.append(cand)

    # Deduplicate preserving order
    seen: set[str] = set()
    unique: list[Path] = []
    for r in roots:
        key = str(r.resolve()).lower()
        if key not in seen:
            seen.add(key)
            unique.append(r.resolve())
    return unique


def scan_eprj3_under(root_dir: Path, max_depth: int = 3, max_items: int = 40) -> list[dict[str, Any]]:
    """Find authentic .eprj3 folder projects under root_dir."""
    found: list[dict[str, Any]] = []
    if not root_dir.is_dir():
        return found

    def _walk(cur: Path, depth: int) -> None:
        if depth > max_depth or len(found) >= max_items:
            return
        try:
            entries = sorted(cur.iterdir(), key=lambda x: x.name.lower())
        except OSError:
            return
        eprj_here = [e for e in entries if e.is_file() and e.suffix.lower() in (".eprj3", ".epru")]
        if eprj_here:
            idx_file = eprj_here[0]
            proj_name = idx_file.stem
            if idx_file.suffix.lower() == ".eprj3":
                try:
                    meta = json.loads(idx_file.read_text(encoding="utf-8", errors="replace"))
                    if meta.get("name"):
                        proj_name = str(meta["name"])
                except (OSError, json.JSONDecodeError):
                    pass
            else:
                p2 = cur / "project2.json"
                if p2.is_file():
                    try:
                        meta = json.loads(p2.read_text(encoding="utf-8", errors="replace"))
                        if meta.get("title"):
                            proj_name = str(meta["title"])
                    except (OSError, json.JSONDecodeError):
                        pass
            found.append(
                {
                    "name": proj_name,
                    "folder_name": cur.name,
                    "path": str(cur).replace("\\", "/"),
                    "eprj3_file": str(idx_file).replace("\\", "/"),
                    "has_sch": idx_file.suffix.lower() == ".epru" or any(cur.glob("sch/**/*.esch2")),
                    "has_pcb": idx_file.suffix.lower() == ".epru" or any(cur.glob("pcb/**/*.epcb2")),
                }
            )
            return
        for e in entries:
            if e.is_dir() and not e.name.startswith(".") and e.name not in ("node_modules", ".venv", "__pycache__"):
                _walk(e, depth + 1)

    _walk(root_dir, 0)
    return found


def discover_local_projects(
    repo_root: Path,
    eda_env: EdaDetectionResult | None = None,
) -> dict[str, Any]:
    """Discover active JLCEDA Pro sessions, user local .eprj3 projects, and imported projects."""
    env = eda_env or detect_environment(check_doctor=True)

    # 1. Active JLCEDA Pro sessions (deduplicated, excluding internal .pinbridge_tmp scratch sessions)
    active_sessions: list[dict[str, Any]] = []
    seen_session_dirs: set[str] = set()
    for s in env.sessions or []:
        sp = str(s.get("path") or "").strip()
        proj_dir = ""
        if sp:
            p = Path(sp)
            if p.is_file() and p.suffix.lower() == ".eprj3":
                proj_dir = str(p.parent).replace("\\", "/")
            elif p.is_dir() and any(p.glob("*.eprj3")):
                proj_dir = str(p).replace("\\", "/")
        if not proj_dir:
            continue
        if ".pinbridge_tmp" in proj_dir.replace("\\", "/").split("/"):
            continue
        norm_key = proj_dir.lower()
        if norm_key in seen_session_dirs:
            continue
        seen_session_dirs.add(norm_key)
        active_sessions.append(
            {
                "session_id": s.get("sessionId") or s.get("id") or "",
                "origin": s.get("origin") or "user",
                "title": s.get("title") or Path(proj_dir).name,
                "raw_path": sp.replace("\\", "/"),
                "project_dir": proj_dir,
                "is_eprj3": True,
            }
        )

    # 2. Local JLCEDA Pro projects directories
    lceda_roots = _get_lceda_project_roots()
    user_projects: list[dict[str, Any]] = []
    seen_paths: set[str] = set()
    for r in lceda_roots:
        for item in scan_eprj3_under(r):
            k = item["path"].lower()
            if k not in seen_paths:
                seen_paths.add(k)
                item["source"] = "lceda_local"
                user_projects.append(item)

    # 3. Previously imported projects inside workspace .pinbridge_tmp/imported/
    imported_dir = repo_root / ".pinbridge_tmp" / "imported"
    imported_projects: list[dict[str, Any]] = []
    if imported_dir.is_dir():
        for item in scan_eprj3_under(imported_dir, max_depth=3):
            k = item["path"].lower()
            if k not in seen_paths:
                seen_paths.add(k)
                item["source"] = "imported"
                imported_projects.append(item)

    return {
        "lceda_roots": [str(r).replace("\\", "/") for r in lceda_roots],
        "active_sessions": active_sessions,
        "user_projects": user_projects,
        "imported_projects": imported_projects,
    }


def extract_uploaded_eprj3_zip(zip_bytes: bytes, filename: str, dest_root: Path) -> Path:
    """Safely extract an uploaded .zip/.epro2 archive (strict Path.is_relative_to Zip-Slip + size/entry guard)."""
    import io

    max_entries = 600
    max_total_bytes = 80 * 1024 * 1024  # 80 MB zip-bomb cap

    safe_stem = "".join(ch if ch.isalnum() or ch in ("_", "-") else "_" for ch in Path(filename).stem) or "uploaded_board"
    base_root = dest_root.resolve()
    target_dir = (base_root / safe_stem).resolve()
    if not target_dir.is_relative_to(base_root):
        raise ValueError(f"非法工程文件名（路径越界拦截）: {filename}")

    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        infos = [m for m in zf.infolist() if not m.is_dir()]
        if len(infos) > max_entries:
            raise ValueError(f"压缩包条目数过多（{len(infos)} > {max_entries}），已拦截防 Zip-Bomb。")
        total_uncompressed = sum(max(0, m.file_size) for m in infos)
        if total_uncompressed > max_total_bytes:
            raise ValueError(f"压缩包解压总大小超限（{total_uncompressed // (1024 * 1024)} MB > 80 MB），已拦截。")
        # Pre-validate EVERY member path BEFORE touching disk (atomic safety!)
        validated: list[tuple[zipfile.ZipInfo, Path]] = []
        for member in infos:
            norm_name = member.filename.replace("\\", "/")
            if norm_name.startswith("/") or (len(norm_name) >= 2 and norm_name[1] == ":"):
                raise ValueError(f"检测到绝对路径（Zip-Slip 拦截）: {member.filename}")
            member_path = (target_dir / norm_name).resolve()
            if not member_path.is_relative_to(target_dir):
                raise ValueError(f"检测到非法压缩包路径（Zip-Slip 拦截）: {member.filename}")
            validated.append((member, member_path))

        if target_dir.exists():
            shutil.rmtree(target_dir)
        target_dir.mkdir(parents=True, exist_ok=True)
        for member, member_path in validated:
            member_path.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(member, "r") as src, open(member_path, "wb") as dst:
                shutil.copyfileobj(src, dst)

    # Locate the extracted .eprj3 folder OR .epro2/.epru V3 archive
    eprj_hits = list(target_dir.rglob("*.eprj3"))
    if eprj_hits:
        return eprj_hits[0].parent
    epru_hits = list(target_dir.rglob("*.epru"))
    if epru_hits:
        return epru_hits[0].parent
    raise ValueError("上传的文件中未找到 .eprj3 或 .epru (.epro2 V3格式) 工程数据，请确认导出自嘉立创EDA专业版 v4.1+")


def browse_local_directory(dir_path: str | None = None) -> dict[str, Any]:
    """Safe read-only local directory browser for selecting a .eprj3 folder in Studio."""
    if not dir_path or not dir_path.strip():
        roots = _get_lceda_project_roots()
        start = roots[0] if roots else Path.home() / "Documents"
        if not start.is_dir():
            start = Path.home()
    else:
        start = Path(dir_path.strip()).expanduser().resolve()
        if start.is_file():
            start = start.parent
        if not start.is_dir():
            raise FileNotFoundError(f"目录不存在: {dir_path}")

    parent = str(start.parent).replace("\\", "/") if start.parent != start else ""
    is_eprj3_here = any(start.glob("*.eprj3")) or any(start.glob("*.epru"))
    subdirs: list[dict[str, Any]] = []
    try:
        for entry in sorted(start.iterdir(), key=lambda x: (x.is_file(), x.name.lower())):
            if entry.is_dir() and not entry.name.startswith("."):
                has_eprj = any(entry.glob("*.eprj3")) or any(entry.glob("*.epru"))
                subdirs.append(
                    {
                        "name": entry.name,
                        "path": str(entry).replace("\\", "/"),
                        "is_eprj3": has_eprj,
                    }
                )
            elif entry.is_file() and entry.suffix.lower() in (".epro2", ".epru"):
                subdirs.append(
                    {
                        "name": entry.name,
                        "path": str(entry).replace("\\", "/"),
                        "is_eprj3": True,
                    }
                )
    except PermissionError:
        pass

    # Available drive roots on Windows for quick jump
    drives: list[str] = []
    if os.name == "nt":
        for letter in "CDEFGH":
            d = f"{letter}:/"
            if Path(d).exists():
                drives.append(d)

    return {
        "current_path": str(start).replace("\\", "/"),
        "parent_path": parent,
        "is_eprj3": is_eprj3_here,
        "subdirs": subdirs[:120],
        "drives": drives,
    }
