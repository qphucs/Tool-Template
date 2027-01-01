"""Cất bản sao khung mẫu ngay khi học công thức.

Tạo mẫu cần cả thư mục project gốc trên CapCut (hiệu ứng, lớp phủ, font…), không chỉ công thức.
Bản sao giúp bạn xoá project gốc trên CapCut mà vẫn tạo mẫu được. Cấu trúc:

    data/templates/<draft_id>/
        project/        bản sao nguyên thư mục project CapCut
        media/          ảnh, clip, nhạc mà khung dùng từ ngoài thư mục project (vd thư mục Downloads)
        archive.json    tên project, lúc cất, đường dẫn gốc → file trong media/

Công thức ghi lại ``source.backup`` = "templates/<draft_id>". Khi tạo mẫu, tool dùng project gốc nếu
còn, mất thì dùng bản sao. File ngoài nào đã bị xoá thì lấy từ media/.
"""
from __future__ import annotations

import json
import re
import shutil
from datetime import datetime
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parents[2] / "data"
TEMPLATES_DIR = DATA_DIR / "templates"
INDEX = "archive.json"


def _safe(name: str) -> str:
    return re.sub(r'[<>:"/\\|?*]+', "_", name).strip() or "template"


def _walk_paths(node, found: set[str]) -> None:
    if isinstance(node, dict):
        for k, v in node.items():
            if k == "path" and isinstance(v, str) and v:
                found.add(v)
            else:
                _walk_paths(v, found)
    elif isinstance(node, list):
        for v in node:
            _walk_paths(v, found)


def _is_capcut_cache(path: str) -> bool:
    # hiệu ứng, sticker, font tải về nằm trong thư mục của CapCut; CapCut tự tải lại khi cần
    p = path.replace("\\", "/").lower()
    return "/capcut/" in p or "/jianyingpro/" in p


def external_media(content: dict, project: Path) -> list[Path]:
    """Các file ảnh/clip/nhạc khung dùng từ ngoài thư mục project (và ngoài bộ nhớ đệm CapCut)."""
    found: set[str] = set()
    _walk_paths(content, found)
    root = str(project.resolve()).lower()
    out = []
    for raw in sorted(found):
        if "placeholder" in raw or _is_capcut_cache(raw):
            continue
        p = Path(raw)
        if not p.is_absolute() or not p.is_file() or str(p.resolve()).lower().startswith(root):
            continue
        out.append(p)
    return out


def backup_dir(formula: dict) -> Path | None:
    rel = formula.get("source", {}).get("backup")
    if not rel:
        return None
    folder = DATA_DIR / rel
    return folder if (folder / "project" / "draft_content.json").is_file() else None


def archive_source(formula: dict) -> Path | None:
    """Cất bản sao project gốc và các file ngoài nó dùng; ghi ``source.backup`` vào công thức.

    Trả về thư mục bản sao, hoặc None nếu project gốc không còn để sao."""
    src = Path(formula["source"]["folder"])
    content_file = src / "draft_content.json"
    if not content_file.is_file():
        return None
    content = json.loads(content_file.read_text(encoding="utf-8"))
    dest = TEMPLATES_DIR / _safe(formula["source"].get("draft_id") or formula["name"])
    tmp = dest.with_name(dest.name + ".tmp")
    shutil.rmtree(tmp, ignore_errors=True)
    shutil.copytree(src, tmp / "project", ignore=shutil.ignore_patterns("*.tmp", "*.tmp-write"))

    files = external_media(content, src)
    music = Path(formula.get("music", {}).get("path") or "")
    if music.is_file() and music not in files:
        files.append(music)
    media: dict[str, str] = {}
    if files:
        (tmp / "media").mkdir()
    for i, f in enumerate(files):
        name = f"{i:03d}_{f.name}"
        shutil.copy2(f, tmp / "media" / name)
        media[str(f)] = f"media/{name}"

    (tmp / INDEX).write_text(json.dumps({
        "draft_id": formula["source"].get("draft_id"),
        "draft_name": formula["source"].get("draft_name"),
        "folder": str(src),
        "archived": datetime.now().isoformat(timespec="seconds"),
        "media": media,
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    shutil.rmtree(dest, ignore_errors=True)
    tmp.rename(dest)
    formula["source"]["backup"] = dest.relative_to(DATA_DIR).as_posix()
    formula["source"]["backup_at"] = datetime.now().isoformat(timespec="seconds")
    return dest


def source_folder(formula: dict) -> Path:
    """Thư mục project để sao ra mẫu mới: project gốc nếu còn, mất thì bản sao đã cất."""
    src = Path(formula["source"]["folder"])
    if (src / "draft_content.json").is_file():
        return src
    backup = backup_dir(formula)
    if backup is not None:
        return backup / "project"
    raise ValueError(f"Project gốc {formula['source'].get('draft_name')!r} đã bị xoá trên CapCut và chưa có "
                     f"bản sao trong data/templates. Mở lại project đó (hoặc khôi phục từ Thùng rác) rồi học lại.")


def _media_map(formula: dict) -> dict[str, Path]:
    backup = backup_dir(formula)
    if backup is None or not (backup / INDEX).is_file():
        return {}
    info = json.loads((backup / INDEX).read_text(encoding="utf-8"))
    return {orig: backup / rel for orig, rel in info.get("media", {}).items()}


def restore_media(content: dict, formula: dict) -> int:
    """Đổi đường dẫn các file ngoài đã bị xoá sang bản trong media/. Trả về số chỗ đã đổi."""
    mapping = {k: v for k, v in _media_map(formula).items() if not Path(k).is_file() and v.is_file()}
    if not mapping:
        return 0
    changed = 0

    def walk(node):
        nonlocal changed
        if isinstance(node, dict):
            for k, v in node.items():
                if k == "path" and isinstance(v, str) and v in mapping:
                    node[k] = mapping[v].as_posix()
                    changed += 1
                else:
                    walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(content)
    return changed


def localize(formula: dict) -> dict:
    """Nhạc gốc của khung đã bị xoá thì trỏ sang bản trong media/ (chỉ trong bộ nhớ)."""
    music = formula.get("music", {}).get("path")
    if music and not Path(music).is_file():
        copy = _media_map(formula).get(music)
        if copy is not None and copy.is_file():
            formula["music"]["original_path"] = music
            formula["music"]["path"] = str(copy)
    return formula


def status(formula: dict) -> str:
    """Một dòng ngắn cho danh sách công thức."""
    alive = (Path(formula["source"]["folder"]) / "draft_content.json").is_file()
    if backup_dir(formula) is not None:
        return "đã cất bản sao" if alive else "dùng bản sao (project gốc đã xoá)"
    return "chưa cất bản sao" if alive else "⚠ mất project gốc"
