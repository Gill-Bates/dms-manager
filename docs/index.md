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
It runs in the same container as DMS and stores its data in SQLite.

| Part | Role |
| --- | --- |
| DMS | The official upstream image, pinned to a reviewed version and digest, as the base of the unified image. |
| Management API and web GUI | One FastAPI application with a SQLite database, running without privileges next to DMS. |
| `image-init` and the executor | Root start script and a small root service of the same container. The script prepares the manager directories and, on a new installation, creates the session and backup key, the quota master credential and the Rspamd controller credential; the executor applies what the manager stages and starts DMS after the wizard. |

## Features

- [Changes and drift](features/changes-and-drift.md): the staged changes, review, one confirmation, results and the differences from the saved configuration.
- [Domains, mailboxes and aliases](features/mail-objects.md): staging mail objects.
- [Mail server settings](features/mail-server-settings.md): settings the mail server reads at start, SRS forwarding, the outgoing relay and how a change takes effect.
- [Anti-Spam and logs](features/antispam-logs.md): spam settings, statistics, log views and the service status table.
- [IP geolocation](features/ip-geolocation.md): country, flag and ASN next to IP addresses.
- [Backup & update](features/backup-restore.md): encrypted management backups and the restore procedure.
- [Mail queue](features/mail-queue.md): waiting, deferred, active and held messages, read-only.
- [Dashboard metrics](features/dashboard-metrics.md): mail traffic, spam rate, quota usage and their time ranges.
- [About and update check](features/about-update-check.md): the running version and whether a newer release exists.
- [Time & number display](features/browser-locale.md): times and numbers follow your browser.
- [Reverse proxy](configuration/reverse-proxy.md): HTTPS, trusted proxies and the origin check.
- [DMS version](configuration/dms-version.md): the DMS release the manager supports and when changes to DMS are locked.

## Quick start

The Compose file in `docker/` starts the unified image `docker.cirrio.de/dms-manager:latest`, which holds the pinned
DMS and the manager. To build the image yourself, see [Build the image](first-start.md#build-the-image).

```bash
git clone https://github.com/Gill-Bates/dms-manager.git
cd dms-manager/docker
docker compose up -d
```

!!! note "DMS starts after the setup"
    `docker compose up -d` starts the one container with the manager. You configure host name, domain, postmaster
    and TLS in the browser; the manager then stages the start files, and the executor applies them and starts DMS.
    Until the wizard has finished, the mail ports stay closed, which is expected. See [First start](first-start.md).
    The DMS version is part of the release; you do not enter it.

!!! danger "Keep the keys"
    On a new installation the start script generates the session and backup key in `docker/manager/secrets`. Copy
    `backup-key` to a place apart from the backups: without it, backups cannot be decrypted. To bring your own
    keys, see [Environment variables](configuration/environment.md#keys).

The manager listens on `127.0.0.1:8000` of the Docker host. Open `http://127.0.0.1:8000/`, sign in as `admin` and
change the initial password, which the manager prints in its container log until you change it (`docker logs dms-manager`).
Earlier log lines keep that password, which is invalid after the change.

[First start](first-start.md){ .md-button .md-button--primary }
[Reverse proxy](configuration/reverse-proxy.md){ .md-button }

## Links

[GitHub](https://github.com/Gill-Bates/dms-manager){ .md-button }
[Report a bug](https://github.com/Gill-Bates/dms-manager/issues){ .md-button }
[Licenses](licenses.md){ .md-button }

DMS Manager is released under the Apache-2.0 license (see the `LICENSE` file in the
[repository](https://github.com/Gill-Bates/dms-manager)).
