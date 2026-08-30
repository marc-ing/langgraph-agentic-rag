# syntax=docker/dockerfile:1
FROM python:3.13-slim-trixie@sha256:7ce4b6dfe35e55397b7cda544f8a13f191b7ae28dc5aad71fe664dbc9bc2623f AS converter

ARG DEBIAN_FRONTEND=noninteractive

RUN sed -i 's|http://deb.debian.org|https://deb.debian.org|g' /etc/apt/sources.list.d/debian.sources \
    && rm -f /etc/apt/apt.conf.d/docker-clean

RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt,sharing=locked \
    apt-get -o Acquire::Retries=3 -o Acquire::http::Timeout=30 update \
    && apt-get -o Acquire::Retries=5 -o Acquire::http::Timeout=30 install -y --no-install-recommends \
        ca-certificates \
        fonts-liberation \
        fonts-noto-cjk \
        libreoffice-writer-nogui \
    && groupadd --system --gid 10001 converter \
    && useradd --system --uid 10001 --gid converter --no-create-home converter \
    && install -d -o 10001 -g 10001 -m 0770 /run/doc-converter

WORKDIR /opt/doc-converter
COPY --chmod=0555 server.py /opt/doc-converter/server.py

USER 10001:10001
EXPOSE 8080

ENTRYPOINT ["python3", "/opt/doc-converter/server.py"]

FROM python:3.13-slim-trixie@sha256:7ce4b6dfe35e55397b7cda544f8a13f191b7ae28dc5aad71fe664dbc9bc2623f AS gateway

RUN groupadd --system --gid 10001 converter \
    && groupadd --system --gid 10002 gateway \
    && useradd --system --uid 10002 --gid gateway --groups converter --no-create-home gateway

WORKDIR /opt/doc-converter
COPY --chmod=0555 gateway.py /opt/doc-converter/gateway.py

ENV PYTHONDONTWRITEBYTECODE=1
USER 10002:10002
EXPOSE 8080

ENTRYPOINT ["python3", "/opt/doc-converter/gateway.py"]
