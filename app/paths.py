"""Strict path handling: every user-supplied path is relative to MEDIA_ROOT
and must resolve (after following symlinks) to somewhere inside it."""

from __future__ import annotations

import os
from pathlib import Path

VIDEO_EXTS = {
    ".mkv", ".mp4", ".m4v", ".mov", ".avi", ".wmv", ".asf", ".ts", ".m2ts",
    ".mts", ".m2t", ".mpg", ".mpeg", ".vob", ".webm", ".flv", ".ogv", ".ogm",
    ".3gp", ".divx", ".rmvb", ".rm", ".mxf", ".iso", ".evo", ".y4m",
}


class PathError(Exception):
    """Raised for any path that is invalid, missing or outside the root."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def media_root() -> Path:
    return Path(os.environ.get("MEDIA_ROOT", "/media")).resolve()


def resolve(rel: str | None, *, want: str = "any") -> Path:
    """Resolve a client path ("video/Movies/x.mkv") to an absolute Path.

    want: "dir", "file" or "any". Rejects absolute paths, NUL bytes, '..'
    segments and anything whose real path escapes the media root.
    """
    root = media_root()
    rel = (rel or "").strip()
    if "\x00" in rel or "\\" in rel:
        raise PathError("Invalid path")
    if rel.startswith("/"):
        raise PathError("Absolute paths are not allowed")
    parts = [p for p in rel.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        raise PathError("Parent references are not allowed")

    candidate = root.joinpath(*parts)
    try:
        real = candidate.resolve(strict=True)
    except (FileNotFoundError, NotADirectoryError):
        raise PathError("Not found", 404)
    except (OSError, RuntimeError):  # permission problems, symlink loops
        raise PathError("Cannot access path", 403)

    if real != root and root not in real.parents:
        raise PathError("Path is outside the media root", 403)
    if want == "dir" and not real.is_dir():
        raise PathError("Not a folder", 400)
    if want == "file":
        if not real.is_file():
            raise PathError("Not a file", 400)
        if not parts:
            raise PathError("Not a file", 400)
    return real


def to_rel(p: Path) -> str:
    """Path relative to the media root, '/'-separated ('' for the root)."""
    rel = p.relative_to(media_root()).as_posix()
    return "" if rel == "." else rel


def is_video(name: str) -> bool:
    return os.path.splitext(name)[1].lower() in VIDEO_EXTS


def list_dir(rel: str) -> dict:
    """Folders first, then video files. Hidden entries and symlinks that
    escape the root are skipped. Entry paths keep the *logical* path the
    user navigated (so breadcrumbs stay sensible through in-root symlinks)."""
    real = resolve(rel, want="dir")
    root = media_root()
    rel_parts = [p for p in (rel or "").split("/") if p not in ("", ".")]
    logical = "/".join(rel_parts)

    dirs, files = [], []
    try:
        entries = list(os.scandir(real))
    except PermissionError:
        raise PathError("Permission denied", 403)

    for e in entries:
        if e.name.startswith("."):
            continue
        child_rel = f"{logical}/{e.name}" if logical else e.name
        try:
            target = Path(e.path).resolve(strict=True)
        except (OSError, RuntimeError):
            continue
        if target != root and root not in target.parents:
            continue  # symlink pointing outside /media
        try:
            if target.is_dir():
                dirs.append({"name": e.name, "path": child_rel})
            elif target.is_file() and is_video(e.name):
                files.append({"name": e.name, "path": child_rel,
                              "size": target.stat().st_size})
        except OSError:
            continue

    key = lambda x: x["name"].casefold()  # noqa: E731
    dirs.sort(key=key)
    files.sort(key=key)
    crumbs = [{"name": "Media", "path": ""}]
    for i, part in enumerate(rel_parts):
        crumbs.append({"name": part, "path": "/".join(rel_parts[: i + 1])})
    return {"path": logical, "crumbs": crumbs, "dirs": dirs, "files": files}


def iter_videos(rel: str, recursive: bool, limit: int):
    """Yield (logical_rel, real_path) for videos in a folder, optionally
    recursive. Follows in-root symlinks once; guards against loops."""
    start = resolve(rel, want="dir")
    root = media_root()
    base = "/".join(p for p in (rel or "").split("/") if p not in ("", "."))
    seen: set[Path] = set()
    count = 0
    stack = [(start, base)]
    while stack:
        real_dir, logical = stack.pop(0)
        if real_dir in seen:
            continue
        seen.add(real_dir)
        try:
            entries = sorted(os.scandir(real_dir), key=lambda e: e.name.casefold())
        except OSError:
            continue
        subdirs = []
        for e in entries:
            if e.name.startswith("."):
                continue
            child = f"{logical}/{e.name}" if logical else e.name
            try:
                target = Path(e.path).resolve(strict=True)
            except (OSError, RuntimeError):
                continue
            if target != root and root not in target.parents:
                continue
            if target.is_dir():
                subdirs.append((target, child))
            elif target.is_file() and is_video(e.name):
                yield child, target
                count += 1
                if count >= limit:
                    return
        if recursive:
            stack[0:0] = subdirs
