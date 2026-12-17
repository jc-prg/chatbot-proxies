# Code runner: Python and Node.js, each run in its own sandbox (see server.py / sandbox.py).
FROM node:24-bookworm-slim AS node

FROM python:3.12-slim-bookworm

# extra Python packages available to scripts (space-separated pip requirement specs)
ARG PY_PACKAGES="numpy pandas pyyaml regex python-dateutil beautifulsoup4"

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
RUN apt-get update \
 && apt-get install -y --no-install-recommends iptables iproute2 util-linux libstdc++6 \
 && rm -rf /var/lib/apt/lists/*
COPY --from=node /usr/local/bin/node /usr/local/bin/node
RUN pip install ${PY_PACKAGES}
# mount points: /runs (run directories), /ws (workspace), /workspace (key root inside a sandbox), /mnt/* (staging)
RUN mkdir -p /runs /ws /workspace /mnt/run /mnt/ws

WORKDIR /app
COPY server.py sandbox.py ./
COPY tests ./tests

# runs as root inside the container (with only the capabilities given in docker-compose.yml): it needs them to
# build each sandbox; scripts run as SCRIPT_UID/SCRIPT_GID without capabilities
EXPOSE 8790
HEALTHCHECK --interval=30s --timeout=5s --start-period=5s \
  CMD python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8790/health', timeout=3)"
CMD ["python3", "-I", "server.py"]
