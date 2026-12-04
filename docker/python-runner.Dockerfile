# No package install or app code runs at image startup. Agent selects fixed commands.
FROM python:3.12.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN apt-get update \
    && apt-get install --yes --no-install-recommends ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 microapp \
    && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin microapp \
    && python -m venv /tmp/venv-smoke \
    && /tmp/venv-smoke/bin/python -m pip --version \
    && rm -rf /tmp/venv-smoke \
    && install -d -o 10001 -g 10001 /app
WORKDIR /app
USER 10001:10001
CMD ["/usr/local/bin/python"]
