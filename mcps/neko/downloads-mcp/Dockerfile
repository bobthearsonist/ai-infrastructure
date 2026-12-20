# syntax=docker/dockerfile:1
# MCP server for the files the neko browser downloads (see server.py).
FROM python:3.12-slim@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14

# Wheels only, every one checked against the hashes in requirements.txt.
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir --disable-pip-version-check \
      --require-hashes --only-binary :all: -r requirements.txt
COPY server.py ./

# Docker seeds a new named volume from the first image that mounts it, ownership
# included. This directory makes the downloads volume belong to uid 1000, the
# user Chromium runs as in chromium-personal; root-owned, Chromium could not
# save into it.
RUN mkdir /downloads && chown 1000:1000 /downloads && chmod 0700 /downloads

USER 1000:1000
ENV PYTHONUNBUFFERED=1
CMD ["python", "server.py"]
