"""Run the mediainfo CLI (never through a shell) and turn its JSON into
compact, display-ready summaries."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
from pathlib import Path

MEDIAINFO_BIN = os.environ.get("MEDIAINFO_BIN", "mediainfo")
TIMEOUT = float(os.environ.get("MEDIAINFO_TIMEOUT", "30"))
# ParseSpeed 0 = header-only "fast parse". Keeps codec/HDR/DV/tracks, may
# only lose measured frame rate on files without stats tags (we fall back to
# FrameRate_Original). Used for folder scans; single-file view parses more.
SCAN_PARSE_SPEED = os.environ.get("SCAN_PARSE_SPEED", "0")
FILE_PARSE_SPEED = os.environ.get("FILE_PARSE_SPEED", "0.5")
CONCURRENCY = max(1, int(os.environ.get("MEDIAINFO_CONCURRENCY", "2")))

_sem: asyncio.Semaphore | None = None


def _semaphore() -> asyncio.Semaphore:
    global _sem
    if _sem is None:
        _sem = asyncio.Semaphore(CONCURRENCY)
    return _sem


class MediaInfoError(Exception):
    pass


async def run(path: Path, *, output: str = "JSON", parse_speed: str = FILE_PARSE_SPEED,
              timeout: float = TIMEOUT, limited: bool = False) -> str:
    """Run mediainfo on one file with a hard timeout; the process is killed
    if it overruns (e.g. a stalled NFS read)."""
    args = [MEDIAINFO_BIN, f"--ParseSpeed={parse_speed}"]
    if output != "text":
        args.append(f"--Output={output}")
    args += ["--", str(path)]
    # Folder scans share a small concurrency pool so they cannot flood a slow
    # NFS mount; a single-file view skips the queue so it stays responsive.
    async with (_semaphore() if limited else contextlib.nullcontext()):
        try:
            proc = await asyncio.create_subprocess_exec(
                *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                stdin=asyncio.subprocess.DEVNULL)
        except FileNotFoundError:
            raise MediaInfoError("mediainfo binary not found")
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            raise MediaInfoError(f"Timed out after {timeout:g}s")
        except asyncio.CancelledError:  # client went away
            proc.kill()
            await proc.wait()
            raise
    if proc.returncode != 0:
        raise MediaInfoError((err or out).decode("utf-8", "replace").strip()[:300]
                             or f"mediainfo exited {proc.returncode}")
    return out.decode("utf-8", "replace")


async def run_json(path: Path, parse_speed: str = FILE_PARSE_SPEED, limited: bool = False) -> dict:
    raw = await run(path, parse_speed=parse_speed, limited=limited)
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        raise MediaInfoError("mediainfo returned invalid JSON")
    if isinstance(data, list):  # multiple files -> list; we only pass one
        data = data[0] if data else {}
    return data


# --------------------------------------------------------------------------
# Formatting helpers

LANGS = {
    "en": "English", "fr": "French", "de": "German", "es": "Spanish", "it": "Italian",
    "pt": "Portuguese", "nl": "Dutch", "sv": "Swedish", "no": "Norwegian", "nb": "Norwegian",
    "da": "Danish", "fi": "Finnish", "pl": "Polish", "cs": "Czech", "hu": "Hungarian",
    "ru": "Russian", "uk": "Ukrainian", "el": "Greek", "tr": "Turkish", "ar": "Arabic",
    "he": "Hebrew", "hi": "Hindi", "ja": "Japanese", "ko": "Korean", "zh": "Chinese",
    "th": "Thai", "vi": "Vietnamese", "id": "Indonesian", "ro": "Romanian", "bg": "Bulgarian",
    "hr": "Croatian", "sr": "Serbian", "sk": "Slovak", "sl": "Slovenian", "is": "Icelandic",
    "ga": "Irish", "cy": "Welsh", "ms": "Malay", "ta": "Tamil", "te": "Telugu", "fa": "Persian",
    "ca": "Catalan", "eu": "Basque", "gl": "Galician", "et": "Estonian", "lv": "Latvian",
    "lt": "Lithuanian", "zxx": "No linguistic content", "und": "Undetermined",
}


def lang(code: str | None) -> str | None:
    if not code:
        return None
    base = code.split("-")[0].lower()
    name = LANGS.get(base)
    if not name:
        return code
    return f"{name} ({code})" if "-" in code else name


def num(v) -> float | None:
    if v is None:
        return None
    try:
        return float(str(v).split(" / ")[0])
    except ValueError:
        return None


def fmt_bitrate(bps) -> str | None:
    n = num(bps)
    if not n:
        return None
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f} Mb/s"
    return f"{n / 1000:.0f} kb/s"


def fmt_size(b) -> str | None:
    n = num(b)
    if n is None:
        return None
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.2f} {unit}"
        n /= 1024


def fmt_duration(sec) -> str | None:
    n = num(sec)
    if n is None:
        return None
    s = int(round(n))
    h, rem = divmod(s, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def fmt_fps(v) -> str | None:
    n = num(v)
    if not n:
        return None
    known = {23.976: "23.976", 29.97: "29.97", 59.94: "59.94", 119.88: "119.88"}
    for k, label in known.items():
        if abs(n - k) < 0.002:
            return label
    return f"{n:.3f}".rstrip("0").rstrip(".")


def yes(v) -> bool:
    return str(v).strip().lower() in ("yes", "true", "1")


def res_label(w, h, scan: str | None = None) -> str | None:
    w, h = num(w), num(h)
    if not w or not h:
        return None
    if w >= 7000 or h >= 4000:
        label = "4320"
    elif w >= 3200 or h >= 2000:
        label = "2160"
    elif w >= 2200 or h >= 1300:
        label = "1440"
    elif w >= 1700 or h >= 1000:
        label = "1080"
    elif w >= 1100 or h >= 700:
        label = "720"
    else:
        label = str(int(h))
    suffix = "i" if scan and scan.lower().startswith(("interlaced", "mbaff")) else "p"
    return label + suffix


def hdr_label(v: dict) -> str:
    """Short HDR label like 'DV P8 + HDR10', 'HDR10+', 'HLG', 'SDR'."""
    fmt = v.get("HDR_Format", "") or ""
    compat = v.get("HDR_Format_Compatibility", "") or ""
    profile = v.get("HDR_Format_Profile", "") or ""
    transfer = (v.get("transfer_characteristics", "") or "") + " " + \
        (v.get("transfer_characteristics_Original", "") or "")
    parts = []
    if "Dolby Vision" in fmt:
        m = re.search(r"dv[a-z0-9]{2}\.0?(\d+)", profile)
        parts.append(f"DV P{m.group(1)}" if m else "DV")
    if "2094 App 4" in fmt or "HDR10+" in fmt or "HDR10+" in compat:
        parts.append("HDR10+")
    elif "PQ" in transfer or "2084" in transfer or "2086" in fmt or "HDR10" in compat:
        parts.append("HDR10")
    elif "HLG" in transfer or "B67" in transfer or "HLG" in compat:
        parts.append("HLG")
    elif "Vivid" in fmt:
        parts.append("HDR Vivid")
    return " + ".join(parts) if parts else "SDR"


def codec_name(t: dict) -> str | None:
    fmt = t.get("Format")
    if not fmt:
        return t.get("CodecID")
    names = {"AVC": "H.264", "HEVC": "HEVC", "MPEG Video": "MPEG-2", "AV1": "AV1",
             "VP9": "VP9", "VC-1": "VC-1", "MPEG-4 Visual": "MPEG-4"}
    name = names.get(fmt, fmt)
    if fmt == "MPEG Video" and t.get("Format_Version") == "1":
        name = "MPEG-1"
    return name


SHORT_AUDIO = [
    ("Dolby Digital Plus", "DD+"), ("Dolby Digital", "DD"), ("Dolby TrueHD", "TrueHD"),
    (" with Dolby Atmos", " Atmos"), ("DTS-HD Master Audio", "DTS-HD MA"),
    ("DTS-HD High Resolution Audio", "DTS-HD HRA"), ("DTS-HD High Resolution", "DTS-HD HRA"),
]


def audio_codec(t: dict, short: bool = False) -> str | None:
    """Commercial codec name, e.g. 'Dolby TrueHD with Dolby Atmos'
    (short: 'TrueHD Atmos'). Falls back to Format + feature flags."""
    fmt = t.get("Format") or t.get("CodecID")
    add = t.get("Format_AdditionalFeatures", "") or ""
    name = t.get("Format_Commercial_IfAny")
    if not name:
        name = {"AC-3": "Dolby Digital", "E-AC-3": "Dolby Digital Plus",
                "MLP FBA": "Dolby TrueHD"}.get(fmt, fmt)
        if fmt == "DTS":
            name = ("DTS-HD Master Audio" if "XLL" in add else
                    "DTS-HD High Resolution Audio" if "XBR" in add else "DTS")
        elif fmt == "MPEG Audio":
            layer = str(t.get("Format_Profile", "")).replace("Layer ", "")
            name = f"MP{layer}" if layer else "MPEG Audio"
        elif fmt == "AAC" and add:
            name = f"AAC {add}"
        if ("JOC" in add or "16-ch" in add) and name and "Atmos" not in name:
            name += " with Dolby Atmos"
    if fmt == "DTS" and re.search(r"\bX\b", add) and "DTS:X" not in (name or ""):
        name = f"{name} + DTS:X"
    if short and name:
        for a, b in SHORT_AUDIO:
            name = name.replace(a, b)
    return name


def channels_label(t: dict) -> str | None:
    ch = num(t.get("Channels"))
    if not ch:
        return None
    layout = t.get("ChannelLayout", "") or ""
    lfe = "LFE" in layout.split()
    ch = int(ch)
    if ch == 1:
        return "Mono"
    if ch == 2 and not lfe:
        return "Stereo"
    return f"{ch - 1}.1" if lfe else f"{ch}.0"


def _clean(d: dict) -> dict:
    return {k: v for k, v in d.items() if v not in (None, "", [])}


def _nits(v) -> str | None:
    """Newer MediaInfo gives MaxCLL/MaxFALL as bare numbers; older adds units."""
    if v is None:
        return None
    v = str(v)
    return f"{v} cd/m²" if re.fullmatch(r"[\d.]+", v) else v


def _hdr_details(v: dict) -> dict:
    lum = v.get("MasteringDisplay_Luminance")
    prim = v.get("MasteringDisplay_ColorPrimaries")
    return _clean({
        "HDR format": v.get("HDR_Format"),
        "HDR profile": v.get("HDR_Format_Profile"),
        "HDR level": v.get("HDR_Format_Level"),
        "HDR settings": v.get("HDR_Format_Settings"),
        "HDR compatibility": v.get("HDR_Format_Compatibility"),
        "Mastering display": " · ".join(x for x in (prim, lum) if x) or None,
        "MaxCLL": _nits(v.get("MaxCLL")),
        "MaxFALL": _nits(v.get("MaxFALL")),
    })


def summarize(data: dict) -> dict:
    tracks = data.get("media", {}).get("track", []) if data else []
    by_type: dict[str, list[dict]] = {}
    for t in tracks:
        by_type.setdefault(t.get("@type", "Other"), []).append(t)
    g = (by_type.get("General") or [{}])[0]

    general = _clean({
        "Container": g.get("Format") + (f" ({g['Format_Profile']})" if g.get("Format_Profile") else "")
        if g.get("Format") else None,
        "Duration": fmt_duration(g.get("Duration")),
        "Size": fmt_size(g.get("FileSize")),
        "Overall bitrate": fmt_bitrate(g.get("OverallBitRate")),
        "Title": g.get("Title") or g.get("Movie"),
        "Encoded date": g.get("Encoded_Date"),
        "Writing application": g.get("Encoded_Application"),
        "Writing library": g.get("Encoded_Library"),
    })

    videos = []
    for v in by_type.get("Video", []):
        w, h = v.get("Width"), v.get("Height")
        scan = v.get("ScanType")
        fps = v.get("FrameRate") or v.get("FrameRate_Original")
        profile = v.get("Format_Profile")
        if profile and v.get("Format_Level"):
            profile += f"@L{v['Format_Level']}"
        if profile and v.get("Format_Tier"):
            profile += f"@{v['Format_Tier']}"
        colour = " / ".join(x for x in (v.get("colour_primaries"), v.get("transfer_characteristics"),
                                        v.get("matrix_coefficients")) if x) or None
        videos.append({
            "label": res_label(w, h, scan),
            "codec": codec_name(v),
            "hdr": hdr_label(v),
            "fields": _clean({
                "Codec": codec_name(v) + (f" ({v['CodecID']})" if v.get("CodecID") else "")
                if codec_name(v) else None,
                "Profile": profile,
                "Resolution": f"{w}×{h}" if w and h else None,
                "Aspect ratio": v.get("DisplayAspectRatio_String") or (
                    f"{num(v['DisplayAspectRatio']):.2f}:1" if v.get("DisplayAspectRatio") else None),
                "Frame rate": " ".join(x for x in (fmt_fps(fps), "fps",
                                                   f"({v['FrameRate_Mode']})" if v.get("FrameRate_Mode")
                                                   and v.get("FrameRate") else None) if x)
                if fmt_fps(fps) else None,
                "Bit depth": f"{v['BitDepth']}-bit" if v.get("BitDepth") else None,
                "Chroma": " ".join(x for x in (v.get("ColorSpace"), v.get("ChromaSubsampling")) if x) or None,
                "HDR": hdr_label(v),
                **_hdr_details(v),
                "Colour": colour,
                "Colour range": v.get("colour_range"),
                "Bitrate": fmt_bitrate(v.get("BitRate") or v.get("BitRate_Nominal")),
                "Bitrate mode": v.get("BitRate_Mode"),
                "Scan type": " ".join(x for x in (scan, f"({v['ScanOrder']})" if v.get("ScanOrder") else None) if x)
                or None,
                "Stream size": fmt_size(v.get("StreamSize")),
                "Encoder": v.get("Encoded_Library_Name") or v.get("Encoded_Library"),
                "Language": lang(v.get("Language")),
                "Title": v.get("Title"),
                "Default": "Yes" if yes(v.get("Default")) else None,
            }),
        })

    audios = []
    for a in by_type.get("Audio", []):
        sr = num(a.get("SamplingRate"))
        audios.append({
            "codec": audio_codec(a, short=True),
            "channels": channels_label(a),
            "language": lang(a.get("Language")),
            "default": yes(a.get("Default")),
            "forced": yes(a.get("Forced")),
            "fields": _clean({
                "Codec": audio_codec(a),
                "Format": " ".join(x for x in (a.get("Format"), a.get("Format_AdditionalFeatures")) if x) or None,
                "Channels": " ".join(x for x in (channels_label(a), f"({a['ChannelLayout']})"
                                                 if a.get("ChannelLayout") else None) if x) or None,
                "Language": lang(a.get("Language")),
                "Title": a.get("Title"),
                "Bitrate": " ".join(x for x in (fmt_bitrate(a.get("BitRate") or a.get("BitRate_Maximum")),
                                                f"({a['BitRate_Mode']})" if a.get("BitRate_Mode") else None) if x)
                or None,
                "Sample rate": f"{sr / 1000:g} kHz" if sr else None,
                "Bit depth": f"{a['BitDepth']}-bit" if a.get("BitDepth") else None,
                "Compression": a.get("Compression_Mode"),
                "Delay": f"{num(a['Video_Delay']) * 1000:.0f} ms" if num(a.get("Video_Delay")) else None,
                "Stream size": fmt_size(a.get("StreamSize")),
                "Default": "Yes" if yes(a.get("Default")) else "No",
                "Forced": "Yes" if yes(a.get("Forced")) else None,
            }),
        })

    subs = []
    for s in by_type.get("Text", []):
        subs.append(_clean({
            "format": sub_format(s),
            "language": lang(s.get("Language")),
            "title": s.get("Title"),
            "default": yes(s.get("Default")),
            "forced": yes(s.get("Forced")),
            "count": s.get("ElementCount"),
        }))

    chapters = 0
    for m in by_type.get("Menu", []):
        extra = m.get("extra") or {}
        chapters += sum(1 for k in extra if re.match(r"^_\d", k))

    return {
        "general": general,
        "video": videos,
        "audio": audios,
        "subtitles": subs,
        "chapters": chapters,
    }


def recognised(data: dict) -> bool:
    tracks = (data.get("media") or {}).get("track", []) if data else []
    return any(t.get("@type") != "General" for t in tracks) or any(
        t.get("Format") for t in tracks)


SUB_NAMES = {"S_TEXT/UTF8": "SRT", "S_TEXT/ASS": "ASS", "S_TEXT/SSA": "SSA",
             "S_HDMV/PGS": "PGS", "S_VOBSUB": "VobSub", "S_TEXT/WEBVTT": "WebVTT"}


def sub_format(s: dict) -> str | None:
    fmt, cid = s.get("Format"), s.get("CodecID")
    if cid in SUB_NAMES and fmt in (None, "UTF-8", "ASS", "SSA"):
        return SUB_NAMES[cid]
    if fmt == "UTF-8":
        return "SRT"
    return fmt or cid


def scan_row(rel: str, size: int, data: dict) -> dict:
    """Compact row for the folder-scan table (with sortable raw values)."""
    tracks = data.get("media", {}).get("track", []) if data else []
    g = next((t for t in tracks if t.get("@type") == "General"), {})
    v = next((t for t in tracks if t.get("@type") == "Video"), None)
    auds = [t for t in tracks if t.get("@type") == "Audio"]
    row = {
        "path": rel,
        "name": rel.rsplit("/", 1)[-1],
        "size": size,
        "bitrate": num(g.get("OverallBitRate")),
        "duration": num(g.get("Duration")),
        "pixels": 0,
        "res": None, "codec": None, "hdr": None,
        "audio": None,
        "audio_n": len(auds),
    }
    if v:
        row["pixels"] = int((num(v.get("Width")) or 0) * (num(v.get("Height")) or 0))
        row["res"] = res_label(v.get("Width"), v.get("Height"), v.get("ScanType"))
        row["codec"] = codec_name(v)
        row["bit_depth"] = num(v.get("BitDepth"))
        row["hdr"] = hdr_label(v)
    if auds:
        a = next((x for x in auds if yes(x.get("Default"))), auds[0])
        lg = (a.get("Language") or "").split("-")[0].upper()
        row["audio"] = " ".join(x for x in (audio_codec(a, short=True), channels_label(a), lg or None) if x)
    return row
