FROM python:3.12-slim AS builder

ARG GALLERY_DL_REF=master

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /build
COPY requirements.txt requirements-dev.txt ./
RUN pip wheel --wheel-dir /wheels -r requirements-dev.txt

RUN git clone --depth 1 https://github.com/mikf/gallery-dl.git /opt/gallery-dl \
    && cd /opt/gallery-dl \
    && if [ "$GALLERY_DL_REF" != "master" ]; then \
         git fetch --depth 1 origin "$GALLERY_DL_REF" && git checkout --detach FETCH_HEAD; \
       fi \
    && pip wheel --wheel-dir /wheels /opt/gallery-dl


FROM python:3.12-slim AS base

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    XDG_CACHE_HOME=/tmp/.cache \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 app \
    && useradd --uid 10001 --gid app --create-home --shell /usr/sbin/nologin app

COPY --from=builder /wheels /wheels
COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-index --find-links=/wheels -r /tmp/requirements.txt gallery-dl \
    && rm -rf /wheels /tmp/requirements.txt

WORKDIR /app
RUN mkdir -p /data/jobs /data/cookies \
    && chown -R app:app /data \
    && chmod 0700 /data/jobs /data/cookies


FROM base AS test

USER root
COPY --from=builder /wheels /wheels
COPY requirements-dev.txt /tmp/requirements-dev.txt
RUN pip install --no-index --find-links=/wheels -r /tmp/requirements-dev.txt \
    && rm -rf /wheels /tmp/requirements-dev.txt

COPY --chown=app:app app ./app
COPY --chown=app:app tests ./tests
COPY --chown=app:app gallery-dl.conf ./gallery-dl.conf

USER app
ENTRYPOINT ["pytest"]


FROM base AS runtime

COPY --chown=app:app app ./app
COPY --chown=app:app gallery-dl.conf ./gallery-dl.conf

USER app

CMD ["python", "-m", "app.main"]
