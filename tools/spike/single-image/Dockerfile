# syntax=docker/dockerfile:1
# Spike image: the pinned DMS image plus the manager. Built from the context run.sh assembles; never published.
ARG PYTHON_IMAGE=python:3.14.10-slim@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604
# No default: run.sh passes the digest from app/adapters/dms_release.json, so a missing value fails the build.
ARG DMS_IMAGE
FROM ${PYTHON_IMAGE} AS manager-build
ENV UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/dms-manager/venv \
    PIP_DISABLE_PIP_VERSION_CHECK=1
RUN apt-get update && apt-get upgrade -y \
    && apt-get install --yes --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir uv==0.13.10
# The interpreter lives under /opt/dms-manager, apart from the system Python of the DMS image.
RUN mkdir -p /opt/dms-manager/python/bin /opt/dms-manager/python/lib \
    && cp -a /usr/local/bin/python3.14 /opt/dms-manager/python/bin/ \
    && cp -a /usr/local/lib/python3.14 /usr/local/lib/libpython3.14.so* /opt/dms-manager/python/lib/ \
    && rm -rf /opt/dms-manager/python/lib/python3.14/site-packages/* \
        /opt/dms-manager/python/lib/python3.14/test /opt/dms-manager/python/lib/python3.14/idlelib \
        /opt/dms-manager/python/lib/python3.14/tkinter /opt/dms-manager/python/lib/python3.14/turtledemo
WORKDIR /build
COPY pyproject.toml uv.lock ./
# The token of the private library repository is a BuildKit secret and never lands in a layer.
RUN --mount=type=secret,id=release_token,required=true \
    GIT_TERMINAL_PROMPT=0 GIT_CONFIG_COUNT=2 \
    GIT_CONFIG_KEY_0=credential.https://github.com/Gill-Bates/python-libraries.git.helper \
    GIT_CONFIG_VALUE_0='!f() { echo username=x-access-token; echo "password=$(cat /run/secrets/release_token)"; }; f' \
    GIT_CONFIG_KEY_1=credential.useHttpPath GIT_CONFIG_VALUE_1=true \
    uv sync --locked --no-dev --no-install-project --python /opt/dms-manager/python/bin/python3.14
COPY --chmod=u=rwX,go=rX app /opt/dms-manager/app
COPY --chmod=u=rwX,go=rX pyproject.toml /opt/dms-manager/pyproject.toml
COPY --chmod=u=rwX,go=rX .agents/contracts /opt/dms-manager/.agents/contracts
# The overlay replaces modules of app/ in this image only; the repository's app/ stays unchanged.
COPY --chmod=u=rwX,go=rX tools/spike/single-image/overlay/app /opt/dms-manager/app

FROM ${DMS_IMAGE}
ARG MANAGER_REVISION=unknown
ARG SPIKE_AREA_HASH=unknown
LABEL org.dms-spike.manager-revision=${MANAGER_REVISION} \
      org.dms-spike.spike-area-hash=${SPIKE_AREA_HASH}
ENV GIT_SHA=${MANAGER_REVISION}
COPY --from=manager-build /opt/dms-manager /opt/dms-manager
COPY --chmod=0644 tools/spike/single-image/supervisor/spike.conf /etc/supervisor/conf.d/spike.conf
COPY --chmod=0755 tools/spike/single-image/bootstrap/spike-init /opt/dms-spike/bootstrap/spike-init
COPY --chmod=0755 tools/spike/single-image/executor/executor.py /opt/dms-spike/executor/executor.py
COPY --chmod=0755 tools/spike/single-image/wrappers/manager-launch /opt/dms-spike/wrappers/manager-launch
# ClamAV wrappers (task 12): root-owned, no arguments; clamav-common.sh is sourced and never run.
COPY --chmod=0755 tools/spike/single-image/wrappers/clamav-common.sh tools/spike/single-image/wrappers/clamav-on tools/spike/single-image/wrappers/clamav-off /opt/dms-spike/wrappers/
# Abort path (task 7): replaced only when the file still is the v17.0.0 original, so a DMS bump cannot silently lose the patch.
RUN echo "a8334f56531ad55b34692c371577d36d0a0910b475bc438241b6aef73222df5e  /usr/local/bin/helpers/error.sh" | sha256sum -c -
COPY --chmod=0644 tools/spike/single-image/patches/error.sh /usr/local/bin/helpers/error.sh
# The manager user keeps the UID of the two-container image and the postdrop group for the showq socket.
RUN groupadd --system --gid 10001 dmsmanager \
    && useradd --system --uid 10001 --gid 10001 --groups postdrop --no-create-home --shell /usr/sbin/nologin dmsmanager \
    && echo /opt/dms-manager/python/lib >/etc/ld.so.conf.d/dms-spike-python.conf && ldconfig \
    && mkdir -p /usr/local/lib/dms-spike/pristine && cp -a /etc/logrotate.d/clamav-* /usr/local/lib/dms-spike/pristine/ \
    && sed -i '/^\[program:mailserver\]/,/^\[program:cron\]/ s/^autostart=true$/autostart=false/' \
        /etc/supervisor/conf.d/dms-services.conf \
    && awk '/^\[program:mailserver\]/{f=1;next} /^\[/{f=0} f&&/^autostart=false$/{ok=1} END{exit !ok}' \
        /etc/supervisor/conf.d/dms-services.conf \
    && cd /opt/dms-manager && /opt/dms-manager/venv/bin/python -c "import app, fastapi, sqlite3, ssl, uvicorn"
