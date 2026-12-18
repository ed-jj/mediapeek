"""mediapeek: on-demand MediaInfo browser for read-only media mounts."""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
import os
import secrets
from pathlib import Path

from fastapi import FastAPI, Query, Request
from fastapi.responses import (FileResponse, JSONResponse, PlainTextResponse, Response,
                               StreamingResponse)
from fastapi.staticfiles import StaticFiles

from . import mediainfo as mi
from .paths import PathError, iter_videos, list_dir, resolve

__version__ = os.environ.get("APP_VERSION", "dev")

STATIC = Path(__file__).parent / "static"
SCAN_MAX_FILES = int(os.environ.get("SCAN_MAX_FILES", "2000"))
AUTH_USER = os.environ.get("BASIC_AUTH_USER", "")
AUTH_PASS = os.environ.get("BASIC_AUTH_PASS", "")
# Reachable without credentials so health checks and PWA metadata work.
AUTH_EXEMPT = {"/healthz", "/manifest.webmanifest", "/icon-192.png", "/icon-512.png",
               "/apple-touch-icon.png", "/icon.svg"}

app = FastAPI(title="mediapeek", version=__version__, docs_url=None, redoc_url=None,
              openapi_url=None)


@app.middleware("http")
async def auth_and_headers(request: Request, call_next):
    if AUTH_USER and AUTH_PASS and request.url.path not in AUTH_EXEMPT:
        if not _check_auth(request.headers.get("authorization", "")):
            return Response("Authentication required", status_code=401,
                            headers={"WWW-Authenticate": 'Basic realm="mediapeek", charset="UTF-8"'})
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
        "manifest-src 'self'; frame-ancestors 'none'")
    return response


def _check_auth(header: str) -> bool:
    scheme, _, value = header.partition(" ")
    if scheme.lower() != "basic" or not value:
        return False
    try:
        user, _, pw = base64.b64decode(value.strip(), validate=True).decode("utf-8").partition(":")
    except (binascii.Error, UnicodeDecodeError):
        return False
    ok_user = secrets.compare_digest(user.encode(), AUTH_USER.encode())
    ok_pass = secrets.compare_digest(pw.encode(), AUTH_PASS.encode())
    return ok_user and ok_pass


@app.exception_handler(PathError)
async def path_error(_: Request, exc: PathError):
    return JSONResponse({"error": str(exc)}, status_code=exc.status)


@app.exception_handler(mi.MediaInfoError)
async def mediainfo_error(_: Request, exc: mi.MediaInfoError):
    return JSONResponse({"error": str(exc)}, status_code=502)


# --------------------------------------------------------------------------
# API

@app.get("/healthz")
async def healthz():
    return {"ok": True, "version": __version__}


@app.get("/api/browse")
async def browse(path: str = Query("", max_length=4096)):
    return await asyncio.to_thread(list_dir, path)


def _crumbs(rel: str) -> list[dict]:
    parts = [p for p in rel.split("/") if p]
    out = [{"name": "Media", "path": ""}]
    for i, p in enumerate(parts[:-1]):
        out.append({"name": p, "path": "/".join(parts[: i + 1])})
    return out


def _logical(path: str) -> str:
    return "/".join(p for p in path.split("/") if p not in ("", "."))


@app.get("/api/info")
async def info(path: str = Query(..., max_length=4096)):
    real = await asyncio.to_thread(resolve, path, want="file")
    data = await mi.run_json(real, parse_speed=mi.FILE_PARSE_SPEED)
    if not mi.recognised(data):
        raise mi.MediaInfoError("MediaInfo did not recognise this file as media")
    rel = _logical(path)
    return {
        "path": rel,
        "name": rel.rsplit("/", 1)[-1],
        "folder": rel.rsplit("/", 1)[0] if "/" in rel else "",
        "crumbs": _crumbs(rel),
        "size": real.stat().st_size,
        "summary": mi.summarize(data),
    }


@app.get("/api/report", response_class=PlainTextResponse)
async def report(path: str = Query(..., max_length=4096)):
    real = await asyncio.to_thread(resolve, path, want="file")
    return await mi.run(real, output="text", parse_speed=mi.FILE_PARSE_SPEED)


@app.get("/api/scan")
async def scan(request: Request, path: str = Query("", max_length=4096),
               recursive: bool = False):
    """Stream NDJSON: a 'start' line with the file count, then one 'row' or
    'error' line per file as each finishes, then 'done'. Nothing is kept
    server-side; closing the connection cancels outstanding mediainfo runs."""
    files = await asyncio.to_thread(lambda: list(iter_videos(path, recursive, SCAN_MAX_FILES + 1)))
    truncated = len(files) > SCAN_MAX_FILES
    files = files[:SCAN_MAX_FILES]

    async def one(rel: str, real: Path) -> dict:
        try:
            size = real.stat().st_size
            data = await mi.run_json(real, parse_speed=mi.SCAN_PARSE_SPEED, limited=True)
            if not mi.recognised(data):
                raise mi.MediaInfoError("Not recognised as a media file")
            return {"type": "row", **mi.scan_row(rel, size, data)}
        except (mi.MediaInfoError, OSError) as e:
            return {"type": "error", "path": rel, "name": rel.rsplit("/", 1)[-1], "error": str(e)}

    async def gen():
        yield json.dumps({"type": "start", "total": len(files), "truncated": truncated,
                          "limit": SCAN_MAX_FILES}) + "\n"
        tasks = [asyncio.create_task(one(rel, real)) for rel, real in files]
        try:
            for fut in asyncio.as_completed(tasks):
                if await request.is_disconnected():
                    break
                yield json.dumps(await fut) + "\n"
            yield json.dumps({"type": "done"}) + "\n"
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    return StreamingResponse(gen(), media_type="application/x-ndjson",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


# --------------------------------------------------------------------------
# Front end

@app.get("/", include_in_schema=False)
async def index():
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})


@app.get("/manifest.webmanifest", include_in_schema=False)
async def manifest():
    return FileResponse(STATIC / "manifest.webmanifest", media_type="application/manifest+json")


@app.get("/sw.js", include_in_schema=False)
async def service_worker():
    return FileResponse(STATIC / "sw.js", media_type="text/javascript",
                        headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"})


for _name in ("icon-192.png", "icon-512.png", "apple-touch-icon.png", "icon.svg"):
    def _make(name=_name):
        async def _icon():
            return FileResponse(STATIC / name)
        return _icon
    app.get(f"/{_name}", include_in_schema=False)(_make())

app.mount("/static", StaticFiles(directory=STATIC), name="static")
