# syntax=docker/dockerfile:1

ARG PYTHON_IMAGE=python:3.14.10-slim@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604

FROM ${PYTHON_IMAGE} AS builder
ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1
# git is needed only here for the Git-based dependencies in uv.lock.
RUN apt-get update && apt-get upgrade -y \
    && apt-get install --yes --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir uv==0.13.10
WORKDIR /build
COPY pyproject.toml uv.lock ./
# The token of the private library repository is a BuildKit secret and never lands in a layer.
RUN --mount=type=secret,id=release_token,required=true \
    GIT_TERMINAL_PROMPT=0 GIT_CONFIG_COUNT=2 \
    GIT_CONFIG_KEY_0=credential.https://github.com/Gill-Bates/python-libraries.git.helper \
    GIT_CONFIG_VALUE_0='!f() { echo username=x-access-token; echo "password=$(cat /run/secrets/release_token)"; }; f' \
    GIT_CONFIG_KEY_1=credential.useHttpPath GIT_CONFIG_VALUE_1=true \
    uv sync --locked --no-dev --no-install-project

FROM ${PYTHON_IMAGE} AS runtime
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    DMS_MANAGER_HOST=0.0.0.0 \
    DMS_MANAGER_DATABASE=/var/lib/dms-manager/manager.sqlite \
    DMS_MANAGER_BACKUP_DIR=/var/backups/dms-manager \
    DMS_MANAGER_SECRETS_DIR=/srv/manager-secrets \
    DMS_MANAGER_DMS_MANAGED_DIR=/srv/dms-managed
# pip is removed: the runtime never installs packages, and pip vendors urllib3, msgpack and setuptools.
RUN apt-get update && apt-get upgrade -y \
    && rm -rf /var/lib/apt/lists/* \
    && pip uninstall --yes --root-user-action=ignore pip \
    && groupadd --system --gid 10001 dmsmanager \
    && useradd --system --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin dmsmanager \
    && install -d -o 10001 -g 10001 -m 0700 /var/lib/dms-manager /var/backups/dms-manager
COPY --from=builder /opt/venv /opt/venv
WORKDIR /srv
# A checkout with owner-only file modes must still be readable for the runtime user.
COPY --chmod=u=rwX,go=rX app ./app
COPY --chmod=u=rwX,go=rX pyproject.toml ./
COPY --chmod=u=rwX,go=rX .agents/contracts ./.agents/contracts
ARG GIT_SHA="unknown"
ENV GIT_SHA=${GIT_SHA}
USER 10001:10001
EXPOSE 8000
STOPSIGNAL SIGTERM
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import urllib.request as u; u.urlopen('http://127.0.0.1:8000/health', timeout=3)"]
CMD ["python", "-m", "app"]
