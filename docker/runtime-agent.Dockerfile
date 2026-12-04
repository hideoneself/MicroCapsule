# Runtime agent deliberately contains only the UDS server and its stdlib policy/transport.
FROM python:3.12.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /srv/microcapsule
RUN python -m pip install --no-cache-dir --no-deps uvicorn==0.34.2 click==8.1.8 h11==0.16.0 \
    && groupadd --gid 10001 microcapsule \
    && useradd --uid 10002 --gid 10001 --no-create-home --shell /usr/sbin/nologin runtime-agent \
    && install -d -m 0770 -o 10002 -g 10001 /run/microcapsule-agent
COPY app/__init__.py app/runtime_agent.py app/runtime_agent_policy.py app/runtime_protocol.py app/docker_engine.py /srv/microcapsule/app/
COPY --chmod=0555 docker/entrypoint-agent.sh /usr/local/bin/entrypoint-agent.sh
USER 10002:10001
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 CMD ["/usr/local/bin/entrypoint-agent.sh", "--healthcheck"]
ENTRYPOINT ["/usr/local/bin/entrypoint-agent.sh"]
