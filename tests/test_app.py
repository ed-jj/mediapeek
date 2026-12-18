import asyncio
import base64
import importlib
import json
import os
import shutil
import subprocess
import sys
import time

import pytest

HAVE_TOOLS = shutil.which("mediainfo") and shutil.which("ffmpeg")


@pytest.fixture(scope="session")
def media(tmp_path_factory):
    root = tmp_path_factory.mktemp("media")
    (root / "video" / "Films").mkdir(parents=True)
    (root / "sports").mkdir()
    (root / "video" / "escape").symlink_to("/etc")
    (root / "video" / "passwd.mkv").symlink_to("/etc/passwd")
    (root / "video" / ".hidden.mkv").write_bytes(b"x")
    (root / "video" / "Films" / "readme.txt").write_text("x")
    (root / "video" / "Films" / "junk.mkv").write_bytes(os.urandom(50_000))
    if HAVE_TOOLS:
        q = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"]
        subprocess.run(q + ["-f", "lavfi", "-i", "testsrc2=s=1920x1080:r=24:d=1", "-f", "lavfi",
                            "-i", "sine=d=1", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac",
                            "-metadata:s:a:0", "language=eng",
                            str(root / "video" / "Films" / "Film 1080p.mkv")], check=True)
        subprocess.run(q + ["-f", "lavfi", "-i", "testsrc2=s=1280x720:r=25:d=1", "-c:v", "libx264",
                            "-preset", "ultrafast", str(root / "sports" / "Match 720p.mp4")], check=True)
    return root


@pytest.fixture()
def client(media, monkeypatch):
    from fastapi.testclient import TestClient
    monkeypatch.setenv("MEDIA_ROOT", str(media))
    from app import main
    return TestClient(main.app)


# ------------------------------------------------------------------ paths

def test_resolve_rejects_escapes(media, monkeypatch):
    monkeypatch.setenv("MEDIA_ROOT", str(media))
    from app.paths import PathError, resolve
    for bad in ["../", "video/../../etc", "/etc/passwd", "video\\..\\x", "video/\x00",
                "video/escape", "video/escape/passwd", "video/passwd.mkv"]:
        with pytest.raises(PathError):
            resolve(bad)
    assert resolve("") == media.resolve()
    assert resolve("video/Films", want="dir").name == "Films"


def test_browse_lists_dirs_then_videos(client):
    r = client.get("/api/browse", params={"path": ""})
    assert r.status_code == 200
    assert [d["name"] for d in r.json()["dirs"]] == ["sports", "video"]
    d = client.get("/api/browse", params={"path": "video"}).json()
    names = [x["name"] for x in d["dirs"]] + [x["name"] for x in d["files"]]
    assert "escape" not in names and "passwd.mkv" not in names and ".hidden.mkv" not in names
    f = client.get("/api/browse", params={"path": "video/Films"}).json()
    assert "readme.txt" not in [x["name"] for x in f["files"]]
    assert all("size" in x for x in f["files"])
    assert [c["path"] for c in f["crumbs"]] == ["", "video", "video/Films"]


@pytest.mark.parametrize("path,code", [("../", 400), ("/etc", 400), ("video/escape", 403),
                                       ("video/passwd.mkv", 403), ("nope", 404)])
def test_api_rejects_bad_paths(client, path, code):
    assert client.get("/api/browse", params={"path": path}).status_code == code
    assert client.get("/api/info", params={"path": path}).status_code == code
    assert client.get("/api/report", params={"path": path}).status_code == code
    assert client.get("/api/scan", params={"path": path}).status_code == code


def test_info_on_folder_is_rejected(client):
    assert client.get("/api/info", params={"path": "video"}).status_code == 400


# ------------------------------------------------------------------ mediainfo

@pytest.mark.skipif(not HAVE_TOOLS, reason="needs mediainfo + ffmpeg")
def test_info_and_report(client):
    r = client.get("/api/info", params={"path": "video/Films/Film 1080p.mkv"})
    assert r.status_code == 200, r.text
    s = r.json()["summary"]
    assert s["general"]["Container"] == "Matroska"
    assert s["video"][0]["label"] == "1080p" and s["video"][0]["codec"] == "H.264"
    assert s["video"][0]["hdr"] == "SDR"
    assert s["audio"][0]["language"] == "English"
    rep = client.get("/api/report", params={"path": "video/Films/Film 1080p.mkv"})
    assert rep.status_code == 200 and "General" in rep.text and "Video" in rep.text


@pytest.mark.skipif(not HAVE_TOOLS, reason="needs mediainfo + ffmpeg")
def test_junk_file_is_reported_not_crashing(client):
    r = client.get("/api/info", params={"path": "video/Films/junk.mkv"})
    assert r.status_code == 502 and "recognise" in r.json()["error"]


@pytest.mark.skipif(not HAVE_TOOLS, reason="needs mediainfo + ffmpeg")
def test_scan_streams_ndjson(client):
    lines = [json.loads(x) for x in client.get("/api/scan", params={"path": "video/Films"}).text.splitlines()]
    assert lines[0] == {"type": "start", "total": 2, "truncated": False, "limit": 2000}
    assert lines[-1]["type"] == "done"
    kinds = {x["name"]: x["type"] for x in lines[1:-1]}
    assert kinds == {"Film 1080p.mkv": "row", "junk.mkv": "error"}
    # not recursive by default
    top = [json.loads(x) for x in client.get("/api/scan", params={"path": "video"}).text.splitlines()]
    assert top[0]["total"] == 0
    rec = [json.loads(x) for x in client.get("/api/scan", params={"path": "video", "recursive": 1}).text.splitlines()]
    assert rec[0]["total"] == 2


def test_timeout_kills_slow_mediainfo(tmp_path, monkeypatch):
    from app import mediainfo as mi
    fake = tmp_path / "slow-mediainfo"
    fake.write_text(f"#!{sys.executable}\nimport time\ntime.sleep(30)\n")
    fake.chmod(0o755)
    monkeypatch.setattr(mi, "MEDIAINFO_BIN", str(fake))
    t = time.monotonic()
    with pytest.raises(mi.MediaInfoError, match="Timed out"):
        asyncio.run(mi.run(tmp_path, timeout=1))
    assert time.monotonic() - t < 5


# ------------------------------------------------------------------ summaries

def _media(*tracks):
    return {"media": {"track": [{"@type": "General", "Format": "Matroska"}, *tracks]}}


def test_hdr_labels():
    from app.mediainfo import hdr_label
    assert hdr_label({"HDR_Format": "Dolby Vision / SMPTE ST 2086", "HDR_Format_Profile": "dvhe.08 / ",
                      "HDR_Format_Compatibility": "HDR10 / HDR10",
                      "transfer_characteristics": "PQ"}) == "DV P8 + HDR10"
    assert hdr_label({"HDR_Format": "Dolby Vision", "HDR_Format_Profile": "dvhe.05",
                      "transfer_characteristics": ""}) == "DV P5"
    assert hdr_label({"HDR_Format": "Dolby Vision / SMPTE ST 2094 App 4",
                      "HDR_Format_Profile": "dvhe.08 / ", "transfer_characteristics": "PQ"}) == "DV P8 + HDR10+"
    assert hdr_label({"HDR_Format": "SMPTE ST 2094 App 4", "HDR_Format_Compatibility": "HDR10+ Profile A",
                      "transfer_characteristics": "PQ"}) == "HDR10+"
    assert hdr_label({"transfer_characteristics": "HLG"}) == "HLG"
    assert hdr_label({"transfer_characteristics": "BT.709"}) == "SDR"


def test_audio_names():
    from app.mediainfo import audio_codec, channels_label
    thd = {"Format": "MLP FBA", "Format_AdditionalFeatures": "16-ch",
           "Format_Commercial_IfAny": "Dolby TrueHD with Dolby Atmos"}
    assert audio_codec(thd) == "Dolby TrueHD with Dolby Atmos"
    assert audio_codec(thd, short=True) == "TrueHD Atmos"
    assert audio_codec({"Format": "E-AC-3", "Format_AdditionalFeatures": "JOC"}, short=True) == "DD+ Atmos"
    assert audio_codec({"Format": "DTS", "Format_AdditionalFeatures": "XLL"}, short=True) == "DTS-HD MA"
    assert audio_codec({"Format": "DTS", "Format_AdditionalFeatures": "XLL X",
                        "Format_Commercial_IfAny": "DTS-HD Master Audio"}) == "DTS-HD Master Audio + DTS:X"
    assert channels_label({"Channels": "8", "ChannelLayout": "L R C LFE Ls Rs Lb Rb"}) == "7.1"
    assert channels_label({"Channels": "2", "ChannelLayout": "L R"}) == "Stereo"


def test_summarize_full():
    from app.mediainfo import scan_row, summarize
    data = _media(
        {"@type": "Video", "Format": "HEVC", "Format_Profile": "Main 10", "Format_Level": "5.1",
         "Format_Tier": "High", "Width": "3840", "Height": "1600", "FrameRate": "23.976", "BitDepth": "10",
         "HDR_Format": "Dolby Vision / SMPTE ST 2086", "HDR_Format_Profile": "dvhe.07 / ",
         "HDR_Format_Compatibility": "Blu-ray / HDR10", "transfer_characteristics": "PQ",
         "ScanType": "Progressive", "BitRate": "65000000"},
        {"@type": "Audio", "Format": "MLP FBA", "Format_AdditionalFeatures": "16-ch",
         "Format_Commercial_IfAny": "Dolby TrueHD with Dolby Atmos", "Channels": "8",
         "ChannelLayout": "L R C LFE Ls Rs Lb Rb", "Language": "en", "Default": "Yes"},
        {"@type": "Audio", "Format": "AC-3", "Channels": "6", "ChannelLayout": "L R C LFE Ls Rs",
         "Language": "fr", "Default": "No"},
        {"@type": "Text", "Format": "PGS", "Language": "en", "Forced": "Yes", "Default": "No"},
        {"@type": "Text", "Format": "UTF-8", "CodecID": "S_TEXT/UTF8", "Language": "de"},
        {"@type": "Menu", "extra": {"_00_00_00_000": "Chapter 1", "_00_10_00_000": "Chapter 2"}},
    )
    s = summarize(data)
    v = s["video"][0]
    assert v["label"] == "2160p" and v["hdr"] == "DV P7 + HDR10"
    assert v["fields"]["Profile"] == "Main 10@L5.1@High"
    assert v["fields"]["Frame rate"].startswith("23.976")
    assert [a["codec"] for a in s["audio"]] == ["TrueHD Atmos", "DD"]
    assert s["audio"][0]["channels"] == "7.1" and s["audio"][0]["default"]
    assert s["subtitles"][0] == {"format": "PGS", "language": "English", "default": False, "forced": True}
    assert s["subtitles"][1]["format"] == "SRT"
    assert s["chapters"] == 2
    row = scan_row("x/y.mkv", 10, data)
    assert row["audio"] == "TrueHD Atmos 7.1 EN" and row["audio_n"] == 2 and row["res"] == "2160p"


# ------------------------------------------------------------------ auth

def test_basic_auth(media, monkeypatch):
    from fastapi.testclient import TestClient
    monkeypatch.setenv("MEDIA_ROOT", str(media))
    monkeypatch.setenv("BASIC_AUTH_USER", "ed")
    monkeypatch.setenv("BASIC_AUTH_PASS", "s3cret:with:colons")
    from app import main
    importlib.reload(main)
    try:
        c = TestClient(main.app)
        assert c.get("/api/browse").status_code == 401
        assert c.get("/").status_code == 401
        assert c.get("/healthz").status_code == 200
        assert c.get("/manifest.webmanifest").status_code == 200
        assert c.get("/api/browse", auth=("ed", "wrong")).status_code == 401
        assert c.get("/api/browse", headers={"Authorization": "Basic !!!"}).status_code == 401
        good = "Basic " + base64.b64encode(b"ed:s3cret:with:colons").decode()
        assert c.get("/api/browse", headers={"Authorization": good}).status_code == 200
    finally:
        monkeypatch.delenv("BASIC_AUTH_USER")
        monkeypatch.delenv("BASIC_AUTH_PASS")
        importlib.reload(main)


def test_static_and_headers(client):
    r = client.get("/")
    assert r.status_code == 200 and "mediapeek" in r.text
    assert "default-src 'self'" in r.headers["content-security-policy"]
    assert client.get("/manifest.webmanifest").json()["display"] == "standalone"
    for p in ("/sw.js", "/icon-192.png", "/icon-512.png", "/apple-touch-icon.png", "/static/app.js"):
        assert client.get(p).status_code == 200, p
