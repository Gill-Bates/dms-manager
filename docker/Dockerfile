# syntax=docker/dockerfile:1
# Unified image (ADR-005): the pinned DMS image plus the manager, the bootstrap, the Privileged_Executor and the wrappers.
# The digest must equal app/adapters/dms_release.json; tests/deploy/test_compose_policy.py and tests/tools/test_workflow_contracts.py enforce it.
ARG DMS_IMAGE=ghcr.io/docker-mailserver/docker-mailserver@sha256:ba792084209b4b88340583553f2a8dba051dbc56ce84389fd267e0606d72efd5
ARG PYTHON_IMAGE=python:3.14.10-slim@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604

# Named build context `wheels` (--build-context wheels=<dir>): the checked gillbates-* wheels of this run.
# Without it the install below fails; the empty stage only keeps `docker build --check` working.
FROM scratch AS wheels
FROM ${PYTHON_IMAGE} AS manager-build
SHELL ["/bin/bash", "-o", "pipefail", "-c"]
ENV UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/dms-manager/venv \
    PIP_DISABLE_PIP_VERSION_CHECK=1
RUN apt-get update && apt-get upgrade -y \
    && apt-get install --yes --no-install-recommends ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir uv
# The interpreter lives under /opt/dms-manager, apart from the system Python of the DMS image.
RUN mkdir -p /opt/dms-manager/python/bin /opt/dms-manager/python/lib \
    && cp -a /usr/local/bin/python3.14 /opt/dms-manager/python/bin/ \
    && cp -a /usr/local/lib/python3.14 /usr/local/lib/libpython3.14.so* /opt/dms-manager/python/lib/ \
    && rm -rf /opt/dms-manager/python/lib/python3.14/site-packages/* \
        /opt/dms-manager/python/lib/python3.14/test /opt/dms-manager/python/lib/python3.14/idlelib \
        /opt/dms-manager/python/lib/python3.14/tkinter /opt/dms-manager/python/lib/python3.14/turtledemo
WORKDIR /build
COPY pyproject.toml uv.lock ./
# The gillbates-* libraries come as wheels built once per run (docker/Dockerfile.wheels); this stage has no git, compiler or token.
# pip, not uv, installs the wheels: uv adds uv_cache.json, which the private-package check rejects. `uv export --frozen` needs no network: tools/private_wheels.py ties pyproject.toml, uv.lock and the wheels together instead.
RUN --mount=type=bind,from=wheels,target=/tmp/libs-wheels \
    --mount=type=bind,source=tools/private_wheels.py,target=/tmp/private_wheels.py \
    python3 /tmp/private_wheels.py --lock uv.lock --pyproject pyproject.toml requirements >/dev/null \
    && python3 /tmp/private_wheels.py --lock uv.lock verify /tmp/libs-wheels >/dev/null \
    && uv export --frozen --no-dev --no-emit-project --no-annotate --no-header | grep -v '^gillbates-' >/tmp/public-requirements.txt \
    && uv venv --python /opt/dms-manager/python/bin/python3.14 /opt/dms-manager/venv \
    && uv pip install --python /opt/dms-manager/venv/bin/python --require-hashes --no-deps -r /tmp/public-requirements.txt \
    && pip --python /opt/dms-manager/venv/bin/python install --no-cache-dir --no-compile --no-deps /tmp/libs-wheels/gillbates_*.whl \
    && rm /tmp/public-requirements.txt
COPY app /opt/dms-manager/app
COPY pyproject.toml /opt/dms-manager/pyproject.toml
COPY .agents/contracts /opt/dms-manager/.agents/contracts
# Explicit modes: symbolic COPY --chmod X is not applied to directories by every builder.
RUN find /opt/dms-manager/app /opt/dms-manager/.agents -type d -exec chmod 0755 {} + \
    && find /opt/dms-manager/app /opt/dms-manager/.agents /opt/dms-manager/pyproject.toml -type f -exec chmod 0644 {} +

FROM ${DMS_IMAGE}
ARG GIT_SHA="unknown"
ENV GIT_SHA=${GIT_SHA} \
    DMS_MANAGER_HOST=0.0.0.0 \
    DMS_MANAGER_DATABASE=/var/lib/dms-manager/manager.sqlite \
    DMS_MANAGER_BACKUP_DIR=/var/backups/dms-manager \
    DMS_MANAGER_SECRETS_DIR=/srv/manager-secrets \
    DMS_MANAGER_DMS_MANAGED_DIR=/tmp/docker-mailserver/managed \
    DMS_MANAGER_EXECUTOR_RUN_DIR=/run/dms-executor \
    DMS_MANAGER_EXECUTOR_DATA_DIR=/var/lib/dms-manager
# Start values: DMS reads one value file per variable below the managed mount (value_file_pointers() of the v17 adapter).
ENV DEFAULT_RELAY_HOST__FILE=/tmp/docker-mailserver/managed/start/DEFAULT_RELAY_HOST \
    ENABLE_AMAVIS__FILE=/tmp/docker-mailserver/managed/start/ENABLE_AMAVIS \
    ENABLE_CLAMAV__FILE=/tmp/docker-mailserver/managed/start/ENABLE_CLAMAV \
    ENABLE_DNSBL__FILE=/tmp/docker-mailserver/managed/start/ENABLE_DNSBL \
    ENABLE_FAIL2BAN__FILE=/tmp/docker-mailserver/managed/start/ENABLE_FAIL2BAN \
    ENABLE_FETCHMAIL__FILE=/tmp/docker-mailserver/managed/start/ENABLE_FETCHMAIL \
    ENABLE_GETMAIL__FILE=/tmp/docker-mailserver/managed/start/ENABLE_GETMAIL \
    ENABLE_MANAGESIEVE__FILE=/tmp/docker-mailserver/managed/start/ENABLE_MANAGESIEVE \
    ENABLE_OPENDKIM__FILE=/tmp/docker-mailserver/managed/start/ENABLE_OPENDKIM \
    ENABLE_OPENDMARC__FILE=/tmp/docker-mailserver/managed/start/ENABLE_OPENDMARC \
    ENABLE_POLICYD_SPF__FILE=/tmp/docker-mailserver/managed/start/ENABLE_POLICYD_SPF \
    ENABLE_POP3__FILE=/tmp/docker-mailserver/managed/start/ENABLE_POP3 \
    ENABLE_POSTGREY__FILE=/tmp/docker-mailserver/managed/start/ENABLE_POSTGREY \
    ENABLE_RSPAMD__FILE=/tmp/docker-mailserver/managed/start/ENABLE_RSPAMD \
    ENABLE_RSPAMD_VALKEY__FILE=/tmp/docker-mailserver/managed/start/ENABLE_RSPAMD_VALKEY \
    ENABLE_SPAMASSASSIN__FILE=/tmp/docker-mailserver/managed/start/ENABLE_SPAMASSASSIN \
    ENABLE_SRS__FILE=/tmp/docker-mailserver/managed/start/ENABLE_SRS \
    LOGROTATE_COUNT__FILE=/tmp/docker-mailserver/managed/start/LOGROTATE_COUNT \
    LOGROTATE_INTERVAL__FILE=/tmp/docker-mailserver/managed/start/LOGROTATE_INTERVAL \
    LOGWATCH_INTERVAL__FILE=/tmp/docker-mailserver/managed/start/LOGWATCH_INTERVAL \
    LOGWATCH_RECIPIENT__FILE=/tmp/docker-mailserver/managed/start/LOGWATCH_RECIPIENT \
    LOGWATCH_SENDER__FILE=/tmp/docker-mailserver/managed/start/LOGWATCH_SENDER \
    MARK_SPAM_AS_READ__FILE=/tmp/docker-mailserver/managed/start/MARK_SPAM_AS_READ \
    MOVE_SPAM_TO_JUNK__FILE=/tmp/docker-mailserver/managed/start/MOVE_SPAM_TO_JUNK \
    OVERRIDE_HOSTNAME__FILE=/tmp/docker-mailserver/managed/start/OVERRIDE_HOSTNAME \
    PFLOGSUMM_RECIPIENT__FILE=/tmp/docker-mailserver/managed/start/PFLOGSUMM_RECIPIENT \
    PFLOGSUMM_SENDER__FILE=/tmp/docker-mailserver/managed/start/PFLOGSUMM_SENDER \
    PFLOGSUMM_TRIGGER__FILE=/tmp/docker-mailserver/managed/start/PFLOGSUMM_TRIGGER \
    POSTFIX_MAILBOX_SIZE_LIMIT__FILE=/tmp/docker-mailserver/managed/start/POSTFIX_MAILBOX_SIZE_LIMIT \
    POSTFIX_MESSAGE_SIZE_LIMIT__FILE=/tmp/docker-mailserver/managed/start/POSTFIX_MESSAGE_SIZE_LIMIT \
    POSTFIX_REJECT_UNKNOWN_CLIENT_HOSTNAME__FILE=/tmp/docker-mailserver/managed/start/POSTFIX_REJECT_UNKNOWN_CLIENT_HOSTNAME \
    POSTMASTER_ADDRESS__FILE=/tmp/docker-mailserver/managed/start/POSTMASTER_ADDRESS \
    POSTSCREEN_ACTION__FILE=/tmp/docker-mailserver/managed/start/POSTSCREEN_ACTION \
    REPORT_RECIPIENT__FILE=/tmp/docker-mailserver/managed/start/REPORT_RECIPIENT \
    REPORT_SENDER__FILE=/tmp/docker-mailserver/managed/start/REPORT_SENDER \
    RSPAMD_CHECK_AUTHENTICATED__FILE=/tmp/docker-mailserver/managed/start/RSPAMD_CHECK_AUTHENTICATED \
    RSPAMD_GREYLISTING__FILE=/tmp/docker-mailserver/managed/start/RSPAMD_GREYLISTING \
    RSPAMD_HFILTER__FILE=/tmp/docker-mailserver/managed/start/RSPAMD_HFILTER \
    RSPAMD_HFILTER_HOSTNAME_UNKNOWN_SCORE__FILE=/tmp/docker-mailserver/managed/start/RSPAMD_HFILTER_HOSTNAME_UNKNOWN_SCORE \
    RSPAMD_LEARN__FILE=/tmp/docker-mailserver/managed/start/RSPAMD_LEARN \
    SPOOF_PROTECTION__FILE=/tmp/docker-mailserver/managed/start/SPOOF_PROTECTION \
    SRS_EXCLUDE_DOMAINS__FILE=/tmp/docker-mailserver/managed/start/SRS_EXCLUDE_DOMAINS \
    SRS_SENDER_CLASSES__FILE=/tmp/docker-mailserver/managed/start/SRS_SENDER_CLASSES \
    SSL_CERT_PATH__FILE=/tmp/docker-mailserver/managed/start/SSL_CERT_PATH \
    SSL_KEY_PATH__FILE=/tmp/docker-mailserver/managed/start/SSL_KEY_PATH \
    SSL_TYPE__FILE=/tmp/docker-mailserver/managed/start/SSL_TYPE \
    TLS_LEVEL__FILE=/tmp/docker-mailserver/managed/start/TLS_LEVEL \
    TZ__FILE=/tmp/docker-mailserver/managed/start/TZ
COPY --from=manager-build /opt/dms-manager /opt/dms-manager
# Fails the build when the shipped interpreter cannot import the manager, instead of a runtime crash loop.
RUN cd /opt/dms-manager && PYTHONDONTWRITEBYTECODE=1 /opt/dms-manager/venv/bin/python -c "import app.container"
COPY --chmod=0644 docker/image/supervisor/image.conf /etc/supervisor/conf.d/image.conf
COPY --chmod=0755 docker/image/bootstrap/image-init /opt/dms-image/bootstrap/image-init
COPY --chmod=0755 docker/image/executor.py /opt/dms-image/executor/executor.py
COPY --chmod=0644 docker/image/pristine.py /opt/dms-image/executor/pristine.py
COPY --chmod=0755 docker/image/wrappers/manager-launch /opt/dms-image/wrappers/manager-launch
# ClamAV wrappers: root-owned, no arguments; clamav-common.sh is sourced and never run.
COPY --chmod=0755 docker/image/wrappers/clamav-common.sh docker/image/wrappers/clamav-on docker/image/wrappers/clamav-off /opt/dms-image/wrappers/
# Postgrey wrappers: root-owned, no arguments; the two *-common.sh files are sourced and never run.
COPY --chmod=0755 docker/image/wrappers/dms-common.sh docker/image/wrappers/postgrey-common.sh docker/image/wrappers/postgrey-on docker/image/wrappers/postgrey-off /opt/dms-image/wrappers/
# Fail2ban wrappers: root-owned, no arguments; fail2ban-common.sh is sourced and never run.
COPY --chmod=0755 docker/image/wrappers/fail2ban-common.sh docker/image/wrappers/fail2ban-on docker/image/wrappers/fail2ban-off /opt/dms-image/wrappers/
# Rspamd and Sieve wrapper: root-owned, no arguments, convergent (it is its own counter wrapper).
COPY --chmod=0755 docker/image/wrappers/rspamd-apply /opt/dms-image/wrappers/
# Anti-spam lists wrapper: root-owned, no arguments, convergent; it installs the config the executor generated.
COPY --chmod=0755 docker/image/wrappers/rspamd-lists-apply /opt/dms-image/wrappers/
# Postfix and Dovecot wrapper: root-owned, no arguments, convergent; it reads the pristine main.cf copied further down.
COPY --chmod=0755 docker/image/wrappers/postfix-apply /opt/dms-image/wrappers/
# SRS wrapper: root-owned, no arguments, convergent; switching on needs the state directory /var/mail-state.
COPY --chmod=0755 docker/image/wrappers/srs-apply /opt/dms-image/wrappers/
# POP3 and ManageSieve wrapper: root-owned, no arguments, convergent; it reads the pristine Dovecot files.
COPY --chmod=0755 docker/image/wrappers/dovecot-apply /opt/dms-image/wrappers/
# Reports and log rotation wrapper: root-owned, no arguments, convergent; it reads the logwatch copies taken further down.
COPY --chmod=0755 docker/image/wrappers/reports-apply /opt/dms-image/wrappers/
# Pristine store of the trees DMS _setup() modifies, taken before any change of this image; a DMS update changes the manifest
# hash and fails the build on purpose (ADR-005 Patch_Inventory). The executor restores it before a retried start.
RUN /opt/dms-manager/venv/bin/python /opt/dms-image/executor/pristine.py build /opt/dms-image/pristine \
        /etc/amavis /etc/clamav /etc/cron.d /etc/cron.daily /etc/cron.weekly /etc/dovecot /etc/fail2ban /etc/logrotate.d \
        /etc/opendkim /etc/opendmarc /etc/postfix /etc/postgrey /etc/rspamd \
    && echo "be7c0472b8423f4264b8a83ef2adbe32b08e9261a15ba55adc2121718b1a449e  /opt/dms-image/pristine/manifest.json" | sha256sum -c -
# Abort path: replaced only when the file still is the v17.0.0 original, so a DMS bump cannot silently lose the patch.
RUN echo "a8334f56531ad55b34692c371577d36d0a0910b475bc438241b6aef73222df5e  /usr/local/bin/helpers/error.sh" | sha256sum -c -
COPY --chmod=0644 docker/image/patches/error.sh /usr/local/bin/helpers/error.sh
# step-cli is unused by DMS and the manager; purged to drop its Go findings (ADR-005 Patch_Inventory holds the search to repeat).
RUN dpkg --purge step-cli && ! test -e /usr/bin/step-cli && ! test -L /usr/bin/step
# The manager user has the postdrop group for the showq socket; the manager itself starts through setpriv without capabilities.
RUN groupadd --system --gid 10001 dmsmanager \
    && useradd --system --uid 10001 --gid 10001 --groups postdrop --no-create-home --shell /usr/sbin/nologin dmsmanager \
    && echo /opt/dms-manager/python/lib >/etc/ld.so.conf.d/dms-image-python.conf && ldconfig \
    && mkdir -p /usr/local/lib/dms-image/pristine && cp -a /etc/logrotate.d/clamav-* /usr/local/lib/dms-image/pristine/ \
    && mkdir -p /usr/local/lib/dms-image/pristine/postfix && cp -a /etc/postfix/main.cf /etc/postfix/master.cf /usr/local/lib/dms-image/pristine/postfix/ \
    && mkdir -p /usr/local/lib/dms-image/pristine/reports \
    # The DMS image ships neither file; its setup only appends to them, so the clean state is an empty file.
    && : >/usr/local/lib/dms-image/pristine/reports/logwatch.conf && : >/usr/local/lib/dms-image/pristine/reports/clam-update.conf \
    && install -d -o 10001 -g 10001 -m 0700 /var/lib/dms-manager /var/backups/dms-manager \
    # Only [program:mailserver] changes; the pinned DMS file has 18 autostart=false and this one autostart=true, so a DMS bump that
    # moves or adds one fails the count. `cat >` keeps the owner and mode of the original file.
    && awk '/^\[/{s=($0=="[program:mailserver]")} s&&/^autostart=true$/{$0="autostart=false"} 1' \
        /etc/supervisor/conf.d/dms-services.conf >/tmp/dms-services.conf \
    && cat /tmp/dms-services.conf >/etc/supervisor/conf.d/dms-services.conf && rm /tmp/dms-services.conf \
    && test "$(grep -c '^autostart=false$' /etc/supervisor/conf.d/dms-services.conf)" = 19 \
    && ! grep -q '^autostart=true$' /etc/supervisor/conf.d/dms-services.conf \
    && awk '/^\[program:mailserver\]/{f=1;next} /^\[/{f=0} f&&/^autostart=false$/{ok=1} END{exit !ok}' \
        /etc/supervisor/conf.d/dms-services.conf \
    && cd /opt/dms-manager && /opt/dms-manager/venv/bin/python -c "import app, fastapi, sqlite3, ssl, uvicorn"
# Same import as UID 10001 with the launcher's setpriv, environment and working directory; `python -c` puts the working directory
# first on sys.path, as `-m app` does. On failure it prints permissions and the resolved packages before failing the build.
RUN cd /opt/dms-manager \
    && if ! env PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 HOME=/nonexistent \
        setpriv --reuid=10001 --regid=10001 --init-groups --inh-caps=-all --ambient-caps=-all --bounding-set=-all --no-new-privs -- \
        /opt/dms-manager/venv/bin/python -c "import app.container"; then \
        echo "ERROR: import app.container failed as UID 10001" >&2; \
        ls -ln /opt/dms-manager/app /opt/dms-manager/app/adapters >&2; \
        stat /opt/dms-manager/app/adapters/base.py >&2; \
        env PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 HOME=/nonexistent \
            setpriv --reuid=10001 --regid=10001 --init-groups --inh-caps=-all --ambient-caps=-all --bounding-set=-all --no-new-privs -- \
            /opt/dms-manager/venv/bin/python -c "import sys, app; print('sys.path', sys.path, file=sys.stderr); print('app.__file__', app.__file__, file=sys.stderr); import app.adapters as a; print('app.adapters.__path__', list(a.__path__), file=sys.stderr)"; \
        exit 1; \
    fi
# ENTRYPOINT, CMD and USER of the DMS image stay unchanged: root as PID 1 is required for DMS, Supervisord and the executor.
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
    CMD ["/opt/dms-manager/venv/bin/python", "-c", "import urllib.request as u; u.urlopen('http://127.0.0.1:8000/health', timeout=3)"]
