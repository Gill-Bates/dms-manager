# syntax=docker/dockerfile:1
FROM ghcr.io/astral-sh/uv:0.12.1@sha256:cf4eedcaa81655197f625739489effcbe71b61ceb1506f332c3facae5deceded AS uv

FROM python:3.14-slim@sha256:22eafb370920ad8b429e0aec3fff433e0669968519f5d60469d83729c138b28b

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /gate
# uv checks every download against the hashes in uv.lock; --locked rejects a lock that lags pyproject.toml.
RUN --mount=from=uv,source=/uv,target=/usr/local/bin/uv \
    --mount=type=bind,source=pyproject.toml,target=/tmp/project/pyproject.toml \
    --mount=type=bind,source=uv.lock,target=/tmp/project/uv.lock \
    UV_PROJECT_ENVIRONMENT=/opt/venv UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy \
    uv sync --project /tmp/project --locked --only-group integration-gate --no-build --no-cache
ENV PATH="/opt/venv/bin:$PATH"
COPY tools/integration-gate/runner ./runner
USER 2000:2000
CMD ["python", "-m", "runner"]
