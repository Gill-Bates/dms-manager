---
hide:
  - navigation
---

# DMS Manager { .hero-title }

<div class="hero" markdown>

<img class="hero__logo dms-manager-docs-logo" src="assets/dms-manager-logo.svg" width="320" alt="DMS Manager logo">

<p class="hero__tagline">
  Manage Docker Mailserver without touching its config files.
</p>

<p>
  <a href="https://github.com/Gill-Bates/dms-manager/releases"><img src="https://img.shields.io/github/v/release/Gill-Bates/dms-manager?logo=github&logoColor=white" alt="GitHub release"></a>
  <a href="https://github.com/Gill-Bates/dms-manager"><img src="https://img.shields.io/badge/License-MPL%202.0-green.svg" alt="License"></a>
  <img src="https://img.shields.io/badge/Python-3.14%2B-3776AB?logo=python&logoColor=white" alt="Python 3.14+">
</p>

[Get started](getting-started/quick-start.md){ .md-button .md-button--primary }
[View on GitHub](https://github.com/Gill-Bates/dms-manager){ .md-button }

</div>

## What is DMS Manager?

DMS Manager is a web GUI and REST API for
[Docker Mailserver](https://github.com/docker-mailserver/docker-mailserver) (DMS). You stage changes to
domains, mailboxes, aliases and settings, review the resulting plan and confirm it before anything is written to DMS.
It runs in the same container as DMS and stores its data in SQLite.

| Part | Role |
| --- | --- |
| DMS | The official upstream image, pinned to a reviewed version and digest, as the base of the unified image, which adds wrapper scripts and one patched DMS helper. |
| Management API and web GUI | One FastAPI application with a SQLite database, running without privileges next to DMS. |
| `image-init` and the executor | Root start script and a small root service of the same container. The script prepares the manager directories and, on a new installation, creates the session and backup key, the quota master credential and the Rspamd controller credential; the executor applies what the manager stages and starts DMS after the wizard. |

## Key features

<div class="grid cards" markdown>

-   :material-source-branch:{ .lg .middle } **Changes and drift**

    ---

    The staged changes, review, one confirmation, results and the differences from the saved configuration.

    [:octicons-arrow-right-24: Changes and drift](features/changes-and-drift.md)

-   :material-email-multiple:{ .lg .middle } **Domains, mailboxes and aliases**

    ---

    Staging mail objects.

    [:octicons-arrow-right-24: Domains, mailboxes and aliases](features/mail-objects.md)

-   :material-cog:{ .lg .middle } **Mail server settings**

    ---

    Settings the mail server reads at start, SRS forwarding, the outgoing relay and how a change takes effect.

    [:octicons-arrow-right-24: Mail server settings](features/mail-server-settings.md)

-   :material-shield-check:{ .lg .middle } **Anti-Spam and logs**

    ---

    Spam settings, statistics, log views and the service status table.

    [:octicons-arrow-right-24: Anti-Spam and logs](features/antispam-logs.md)

-   :material-earth:{ .lg .middle } **IP geolocation**

    ---

    Country, flag and ASN next to IP addresses.

    [:octicons-arrow-right-24: IP geolocation](features/ip-geolocation.md)

-   :material-backup-restore:{ .lg .middle } **Backup & update**

    ---

    Encrypted management backups and the restore procedure.

    [:octicons-arrow-right-24: Backup & update](features/backup-restore.md)

-   :material-tray-full:{ .lg .middle } **Mail queue**

    ---

    Waiting, deferred, active and held messages, read-only.

    [:octicons-arrow-right-24: Mail queue](features/mail-queue.md)

-   :material-chart-line:{ .lg .middle } **Dashboard metrics**

    ---

    Mail traffic, spam rate, quota usage and their time ranges.

    [:octicons-arrow-right-24: Dashboard metrics](features/dashboard-metrics.md)

-   :material-information:{ .lg .middle } **About and update check**

    ---

    The running version and whether a newer release exists.

    [:octicons-arrow-right-24: About and update check](features/about-update-check.md)

-   :material-clock-outline:{ .lg .middle } **Time & number display**

    ---

    Times and numbers follow your browser.

    [:octicons-arrow-right-24: Time & number display](features/browser-locale.md)

-   :material-swap-horizontal:{ .lg .middle } **Reverse proxy**

    ---

    HTTPS, trusted proxies and the origin check.

    [:octicons-arrow-right-24: Reverse proxy](configuration/reverse-proxy.md)

-   :material-tag:{ .lg .middle } **DMS version**

    ---

    The DMS release the manager supports and when changes to DMS are locked.

    [:octicons-arrow-right-24: DMS version](configuration/dms-version.md)

</div>

## Quick start

The Compose file in `docker/` starts the unified image `docker.cirrio.de/dms-manager:latest`, which holds the pinned
DMS and the manager. To build the image yourself, see [Build the image](getting-started/installation.md#build-the-image).

```bash
git clone https://github.com/Gill-Bates/dms-manager.git
cd dms-manager/docker
docker compose up -d
```

!!! note "DMS starts after the setup"
    `docker compose up -d` starts the one container with the manager. You configure host name, domain, postmaster
    and TLS in the browser; the manager then stages the start files, and the executor applies them and starts DMS.
    Until the wizard has finished, the mail ports stay closed, which is expected. See [Getting started](getting-started/quick-start.md).
    The DMS version is part of the release; you do not enter it.

!!! danger "Keep the keys"
    On a new installation the start script generates the session and backup key in `docker/manager/secrets`. Copy
    `backup-key` to a place apart from the backups: without it, backups cannot be decrypted. To bring your own
    keys, see [Environment variables](configuration/environment.md#keys).

The manager listens on `127.0.0.1:8000` of the Docker host. Open `http://127.0.0.1:8000/`, sign in as `admin` and
change the initial password, which the manager prints in its container log until you change it (`docker logs dms-manager`).
Earlier log lines keep that password, which is invalid after the change.

[:material-rocket-launch: Quick start](getting-started/quick-start.md){ .md-button .md-button--primary }
[:material-swap-horizontal: Reverse proxy](configuration/reverse-proxy.md){ .md-button }

## Security

Sign-in with roles and lockout, rate limiting, CSRF protection, the audit log and the accepted risks of the
one-container model are described in the [Security overview](security/overview.md).

## Community & Support

<div class="grid" markdown>

[:fontawesome-brands-github: GitHub Repository](https://github.com/Gill-Bates/dms-manager){ .md-button }
[:material-bug: Report a bug](https://github.com/Gill-Bates/dms-manager/issues){ .md-button }
[:material-history: Changelog](changelog.md){ .md-button }
[:material-scale-balance: Third-party licenses](licenses.md){ .md-button }

</div>

## License

DMS Manager is released under the [Mozilla Public License 2.0](license.md).

---

<p align="center">
  Made with ☕ by <a href="https://github.com/Gill-Bates">Gill-Bates</a>
</p>
