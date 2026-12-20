"""School names shared by question routing, retrieval and evidence checks."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

from kaoyan.config import get_settings

# Preserve the meaning of “四校” and historical aliases when running without a bundle.
DEFAULT_SCHOOL_ALIASES = {
    "sysu": ("中山大学", "中大", "中山", "SYSU"),
    "scut": ("华南理工大学", "华工", "华南理工", "SCUT"),
    "jnu": ("暨南大学", "暨大", "暨南", "JNU"),
    "scnu": ("华南师范大学", "华师", "华南师范", "华南师大", "SCNU"),
}
FOUR_SCHOOLS = tuple(DEFAULT_SCHOOL_ALIASES)
# JNU lists 0812 by subdiscipline rather than as a single 081200 program.
CS_DISCIPLINE_POOLS = {"jnu": "0812"}


@lru_cache(maxsize=8)
def _read_registry(path: Path, mtime_ns: int, size: int) -> dict[str, tuple[str, ...]]:
    registry = {}
    owners = {}
    for school in json.loads(path.read_text(encoding="utf-8-sig"))["schools"]:
        sid = school["id"].strip()
        if not sid or sid in registry:
            raise ValueError(f"学校 ID 为空或重复：{sid!r}")
        extra = school.get("aliases", [])
        if not isinstance(extra, list) or not all(isinstance(a, str) and a.strip() for a in extra):
            raise ValueError(f"{sid} 的 aliases 必须为非空字符串组成的列表")
        names = (
            school["name"],
            school.get("short"),
            school.get("short_name"),
            *extra,
            *DEFAULT_SCHOOL_ALIASES.get(sid, ()),
            sid,
        )
        aliases = tuple(dict.fromkeys(a.strip() for a in names if a and a.strip()))
        for alias in aliases:
            owner = owners.setdefault(alias.lower(), sid)
            if owner != sid:
                raise ValueError(f"学校别名冲突：{alias} 同时属于 {owner} 和 {sid}")
        registry[sid] = aliases
    return registry


def school_aliases(data_dir: Path | None = None) -> dict[str, tuple[str, ...]]:
    """The first alias is the full name. Reload when the configured bundle changes."""
    path = (data_dir or get_settings().kaoyan_data_path) / "sources.json"
    try:
        stat = path.stat()
    except FileNotFoundError:
        return DEFAULT_SCHOOL_ALIASES.copy()
    return _read_registry(path, stat.st_mtime_ns, stat.st_size).copy()
