# mediapeek

A small self-hosted web app that shows **MediaInfo** details for your video files.
It is built for phones: big tap targets, dark mode, and you can install it as a PWA.

- **Nothing runs until you ask.** There is no background scanning, no watcher and no
  database. A file is read only when you tap it or press **Scan this folder**.
- **Browse** the read-only mounts under `/media`. Each subfolder of `/media` is a library.
  You get breadcrumbs and a filter box. Folders are listed first, then video files with
  their sizes.
- **File view** shows tidy cards:
  - **General:** container, duration, size, overall bitrate, title, writing app, chapter count.
  - **Video:** codec, profile/level/tier, resolution, aspect ratio, fps, bit depth, chroma,
    HDR (Dolby Vision profile, HDR10, HDR10+, HLG), mastering display, MaxCLL/MaxFALL,
    colour info, bitrate, scan type, encoder.
  - **Audio (each track):** codec (for example "Dolby TrueHD with Dolby Atmos" or
    "DTS-HD MA + DTS:X"), channels and layout, language, title, bitrate, sample rate,
    bit depth, delay, default/forced flags.
  - **Subtitles (each track):** format, language, title, forced/default flags.
  - **Full report:** a collapsible panel with the plain-text `mediainfo` output and a copy button.
- **Scan this folder** runs `mediainfo` on the videos in the current folder. Tick
  **Subfolders** to include them too. Results stream in as each file finishes, in a compact
  list you can sort by name, resolution, codec, HDR, audio, size or bitrate. The filter box
  applies to the results as well. Results live only in the page's memory, so a refresh
  clears them. **Stop** cancels the scan and kills any `mediainfo` processes still running.

## Deploy with Dockge / Docker Compose

```yaml
services:
  mediapeek:
    image: ghcr.io/ed-jj/mediapeek:latest
    container_name: mediapeek
    restart: unless-stopped
    ports:
      - "8086:8080"
    environment:
      - PUID=1026
      - PGID=100
      - TZ=Europe/London
      # Optional basic auth (leave unset on LAN/Tailscale):
      # - BASIC_AUTH_USER=ed
      # - BASIC_AUTH_PASS=change-me
    volumes:
      - /mnt/video:/media/video:ro
      - /mnt/video-sports:/media/sports:ro
    read_only: true
    tmpfs:
      - /tmp
    security_opt:
      - no-new-privileges:true
```

Then open `http://<host>:8086`. You can add more libraries by mounting more folders
under `/media/<name>:ro`.

> The first time the workflow pushes to GHCR, the package is **private**. If you want to
> pull it without logging in, go to GitHub → your profile → Packages → mediapeek →
> Package settings and change the visibility to **public**. Otherwise run
> `docker login ghcr.io` on the host first.

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `PUID` / `PGID` | `1000` / `1000` | The user and group the app runs as. The entrypoint switches from root to these IDs with `setpriv`. |
| `TZ` | – | Time zone. |
| `BASIC_AUTH_USER` / `BASIC_AUTH_PASS` | unset | If both are set, every page and API call needs HTTP basic auth. `/healthz`, the manifest and the icons stay open. |
| `MEDIAINFO_TIMEOUT` | `30` | Seconds before a `mediainfo` run is killed, so a stalled NFS read can't hang the app. |
| `SCAN_PARSE_SPEED` | `0` | MediaInfo `--ParseSpeed` for folder scans (see below). |
| `FILE_PARSE_SPEED` | `0.5` | `--ParseSpeed` for the single-file view (MediaInfo's default). |
| `MEDIAINFO_CONCURRENCY` | `2` | How many files a scan reads at once. Keep it low on NFS. The single-file view doesn't wait in this queue. |
| `SCAN_MAX_FILES` | `2000` | Upper limit on the number of files in one scan. |
| `MEDIA_ROOT` | `/media` | Root folder. You shouldn't need to change this. |

### Fast parse

Folder scans use `--ParseSpeed=0`, MediaInfo's header-only "fast parse". I compared it
with the default (0.5) on H.264, HEVC HDR10, HLG, MP4, MKV and interlaced TS files.
Codec, profile, resolution, bit depth, HDR/DV metadata, audio and subtitle tracks all came
out the same. The only difference: on files without statistics tags, the measured frame
rate can be missing. In that case mediapeek falls back to the stream's nominal frame rate.
The single-file view uses the default parse speed, so its details are complete.

## Security

- Every path is checked strictly. Paths are relative to `/media` and get resolved after
  following symlinks. Absolute paths, `..`, backslashes and NUL bytes are refused, and so
  is anything that ends up outside `/media`, including symlinks that point out of it.
  Symlinks that stay inside `/media` work.
- Mount libraries `:ro`. The app never writes to them.
- `mediainfo` is started directly with an argument list (no shell) and `--` before the
  file path. Each run has a timeout and is killed if the client goes away.
- The app runs as `PUID:PGID` with no capabilities and works with a read-only container
  filesystem. It sends a strict CSP (no inline scripts) and `nosniff`/`DENY` frame headers.
- There's no authentication by default, because it's meant for LAN or Tailscale use.
  Set `BASIC_AUTH_USER`/`BASIC_AUTH_PASS` if you expose it, and put it behind HTTPS
  (basic auth over plain HTTP sends the password in the clear).

## Installing as an app (PWA)

- **iPhone/iPad:** in Safari, Share → *Add to Home Screen*. This works over plain HTTP.
- **Android/Chrome:** the full install prompt needs HTTPS. Over Tailscale,
  `tailscale serve --bg --https=443 http://localhost:8086` gives you
  `https://<machine>.<tailnet>.ts.net`. Over plain HTTP you can still use
  *Add to Home screen*.

The service worker caches nothing. It's only there so the app can be installed, which
means the info you see is always live.

## Releases

The GitHub Action runs the tests, then builds a `linux/amd64` image and pushes it to
`ghcr.io/ed-jj/mediapeek`:

- pushing a tag `v1.2.3` → `1.2.3`, `1.2`, `1`, `latest`
- pushing to `main` → `edge` (plus `sha-…`)

```sh
git tag v0.1.0 && git push origin v0.1.0
```

## Development

```sh
sudo apt install mediainfo ffmpeg          # ffmpeg is only needed by the tests
pip install -r requirements.txt -r requirements-dev.txt
MEDIA_ROOT=/path/to/media uvicorn app.main:app --reload --port 8080
python -m pytest -q
```

There is no build step for the front end: it's plain HTML/CSS/JS in `app/static/`.

### API

| Endpoint | Returns |
|---|---|
| `GET /api/browse?path=video/Movies` | folders and video files (with sizes) |
| `GET /api/info?path=…` | summary used by the file view |
| `GET /api/report?path=…` | plain-text `mediainfo` report |
| `GET /api/scan?path=…&recursive=1` | NDJSON stream: `start`, one `row`/`error` per file, then `done` |
| `GET /healthz` | liveness check |
