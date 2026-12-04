# Release builds may additionally pin this versioned base by digest.
FROM python:3.12.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /srv/microcapsule
COPY requirements.lock.txt /tmp/requirements.lock.txt
RUN python -m pip install --no-cache-dir -r /tmp/requirements.lock.txt \
    && rm /tmp/requirements.lock.txt \
    && groupadd --gid 10001 microcapsule \
    && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin microcapsule \
    && install -d -m 0770 -o 10002 -g 10001 /run/microcapsule-agent \
    && ln -s /opt/microcapsule-docker/config/config.ini /srv/microcapsule/config.ini
COPY app /srv/microcapsule/app
COPY static /srv/microcapsule/static
COPY templates /srv/microcapsule/templates
COPY alembic /srv/microcapsule/alembic
COPY alembic.ini /srv/microcapsule/alembic.ini
COPY --chmod=0555 docker/entrypoint-platform.sh /usr/local/bin/entrypoint-platform.sh
USER 10001:10001
EXPOSE 8080 8081
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 CMD ["/usr/local/bin/entrypoint-platform.sh", "--healthcheck"]
ENTRYPOINT ["/usr/local/bin/entrypoint-platform.sh"]
