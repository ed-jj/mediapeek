# syntax=docker/dockerfile:1
FROM python:3.13-slim

# MediaInfo from MediaArea's own repository (newer than Debian's package).
ARG MEDIAAREA_REPO_DEB=repo-mediaarea_1.0-28_all.deb
RUN set -eux; \
    apt-get update; \
    apt-get install -y --no-install-recommends ca-certificates curl; \
    curl -fsSL -o /tmp/repo-mediaarea.deb "https://mediaarea.net/repo/deb/${MEDIAAREA_REPO_DEB}"; \
    apt-get install -y --no-install-recommends /tmp/repo-mediaarea.deb; \
    apt-get update; \
    apt-get install -y --no-install-recommends mediainfo; \
    apt-get purge -y --auto-remove curl; \
    rm -rf /tmp/repo-mediaarea.deb /var/lib/apt/lists/*; \
    mediainfo --version

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
COPY --chmod=755 entrypoint.sh /entrypoint.sh

ARG APP_VERSION=dev
ENV APP_VERSION=${APP_VERSION} \
    MEDIA_ROOT=/media \
    PUID=1000 \
    PGID=1000 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

LABEL org.opencontainers.image.title="mediapeek" \
      org.opencontainers.image.description="On-demand MediaInfo browser for video files, built for phones" \
      org.opencontainers.image.source="https://github.com/ed-jj/mediapeek" \
      org.opencontainers.image.licenses="MIT"

EXPOSE 8080
HEALTHCHECK --interval=60s --timeout=5s --start-period=10s \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=4).status == 200 else 1)"

ENTRYPOINT ["/entrypoint.sh"]
CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080", "--no-access-log", "--proxy-headers"]
