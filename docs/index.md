---
hide:
  - navigation
---
<p align="center">
  <img class="dms-manager-docs-logo" src="assets/dms-manager-logo.svg" width="320" alt="DMS Manager logo">
</p>
<p align="center">
  <strong>Manage Docker Mailserver without touching its config files.</strong>
</p>
<p align="center">
  <a href="https://github.com/Gill-Bates/dms-manager"><img src="https://img.shields.io/badge/License-Apache--2.0-blue.svg" alt="License"></a>
  <img src="https://img.shields.io/badge/Python-3.14%2B-3776AB?logo=python&logoColor=white" alt="Python 3.14+">
</p>

## What is DMS Manager?

DMS Manager is a web GUI and REST API for the unmodified
[Docker Mailserver](https://github.com/docker-mailserver/docker-mailserver) (DMS) image. You stage changes to
domains, mailboxes, aliases and settings, review the resulting plan and confirm it before anything is written to DMS.
It runs as one container next to DMS and stores its data in SQLite.

| Part | Role |
| --- | --- |
| DMS | The official upstream image, pinned to a reviewed version and digest. |
| Management API and web GUI | One FastAPI application in one container, with a SQLite database. |
| `dms-prepare` | One-shot job that prepares the manager directories and, on a new installation, creates the session and backup key. |

## Features

- [Backup & update](features/backup-restore.md): encrypted management backups and the restore procedure.
- [Dashboard metrics](features/dashboard-metrics.md): mail traffic, spam rate, quota usage and their time ranges.
- [Time & number display](features/browser-locale.md): times and numbers follow your browser.
- [Reverse proxy](configuration/reverse-proxy.md): HTTPS, trusted proxies and the origin check.
- [DMS version declaration](configuration/dms-version.md): when changes to DMS are locked and how to unlock them.

## Quick start

The release image is pulled from the registry. You need neither the source code nor a build token.

```bash
git clone https://github.com/Gill-Bates/dms-manager.git
cd dms-manager/docker
docker compose up -d
```

!!! note "DMS starts after the setup"
    `docker compose up -d` starts the manager and the mail server container. You configure host name, domain,
    postmaster and TLS in the browser; the manager then writes the start files and DMS picks them up at its next
    restart. Until then `mailserver` shows as restarting, which is expected. See [First start](first-start.md).
    The DMS version is part of the release, you do not declare it.

!!! danger "Keep the keys"
    On a new installation `dms-prepare` generates the session and backup key in `docker/manager/secrets`. Copy
    `backup-key` to a place apart from the backups: without it, backups cannot be decrypted. To bring your own
    keys, see [Environment variables](configuration/environment.md#keys).

The manager listens on `127.0.0.1:8000` of the Docker host. Open `http://127.0.0.1:8000/`, sign in as `admin` and
change the initial password, which the manager prints once in its container log (`docker logs dms-manager`).

[First start](first-start.md){ .md-button .md-button--primary }
[Reverse proxy](configuration/reverse-proxy.md){ .md-button }

## Links

[GitHub](https://github.com/Gill-Bates/dms-manager){ .md-button }
[Report a bug](https://github.com/Gill-Bates/dms-manager/issues){ .md-button }
[Licenses](licenses.md){ .md-button }

DMS Manager is released under the Apache-2.0 license (see the `LICENSE` file in the
[repository](https://github.com/Gill-Bates/dms-manager)).
