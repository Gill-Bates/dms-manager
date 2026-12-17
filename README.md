<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="app/static/img/dms-logo-white.svg">
    <img src="app/static/img/dms-logo.svg" width="260 " alt="DMS Manager logo">
  </picture>
</p>
<h1 align="center">Docker Mail Server Manager (DMSM)</h1>

<p align="center">
  <b>Manage Docker Mailserver without touching its config files.</b> A lightweight web GUI and
  REST API for domains, mailboxes and aliases, with a reviewed plan before every change.
</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MPL%202.0-green.svg" alt="License"></a>
  <img src="https://img.shields.io/badge/Python-3.14%2B-3776AB?logo=python&logoColor=white" alt="Python 3.14+">
</p>

<p align="center">
  <a href="https://gill-bates.github.io/dms-manager/"><img src="https://img.shields.io/badge/Documentation-2ea44f?style=for-the-badge&logo=readthedocs&logoColor=white" alt="Documentation"></a>
  <a href="https://gill-bates.github.io/dms-manager/getting-started/quick-start/"><img src="https://img.shields.io/badge/Getting%20started-0a7bbb?style=for-the-badge&logo=docker&logoColor=white" alt="Getting started"></a>
  <a href="CHANGELOG.md"><img src="https://img.shields.io/badge/Changelog-f2a900?style=for-the-badge" alt="Changelog"></a>
</p>

---

## What is DMS Manager?

DMS Manager sits next to an unmodified [Docker Mailserver](https://github.com/docker-mailserver/docker-mailserver)
(DMS) container. Management API and web GUI run as one FastAPI application with SQLite storage.
Changes reach DMS through an apply engine and versioned DMS adapters.

> [!NOTE]
> DMS Manager is in development. The Compose file in `docker/` starts the image
> `docker.cirrio.de/dms-manager:latest`; to build it yourself, see
> [Getting started](https://gill-bates.github.io/dms-manager/getting-started/installation/#build-the-image).

---

## ✨ Highlights

- **Reviewed changes:** a pending change becomes a plan with its apply class and dependencies,
  which you confirm before anything is written.
- **Configuration drift:** differences between the desired and the actual DMS state are shown,
  with restore, keep or adopt per item.
- **REST API** under `/api/v1/` next to the GUI, with roles (Administrator, Operator, Read only).
- **Dashboard:** mailbox quota usage and long-term metrics from an in-process time-series store.
- **Backup and restore:** encrypted management backups from the GUI and the API.
- **Zero-configuration first start:** `docker compose up -d` starts the manager without any mail
  server file, domain or key. A browser wizard collects host name, domain, postmaster and TLS and
  exports the recovery package; the manager then writes the DMS start files, DMS picks them up on its
  next restart, and the GUI shows *Not yet production ready* until the running mail server is verified.
- **Hardened containers:** read-only root file system, all capabilities dropped, non-root manager.

---

## 🚀 Quick start

Try the GUI with demo data on the simulated adapter. No DMS and no persistent database needed.

```sh
uv sync
DMS_MANAGER_DEMO_PASSWORD='<demo-password>' uv run --no-sync python -m app.prototype
```

Open `http://127.0.0.1:8000/` and log in as `admin`, `operator` or `viewer` with that password. It needs 8 to 256
characters from three of the four classes uppercase, lowercase, digit and special character; without the variable
the prototype generates a one-time password and prints it.
`uv sync` needs access to the private Git libraries listed in `uv.lock`.

The full stack starts from the `docker/` directory with `docker compose up -d`. Then sign in and finish the setup
wizard; there is no second command. See [Getting started](https://gill-bates.github.io/dms-manager/getting-started/quick-start/) for
the directories, the keys and the wizard.

> [!WARNING]
> Reachable beyond localhost? Terminate TLS in a reverse proxy and set the trusted proxies.
> [Reverse proxy](https://gill-bates.github.io/dms-manager/configuration/reverse-proxy/)

---

## 📚 Documentation

Full documentation: **<https://gill-bates.github.io/dms-manager/>**
[Getting started](https://gill-bates.github.io/dms-manager/getting-started/quick-start/) ·
[Reverse proxy](https://gill-bates.github.io/dms-manager/configuration/reverse-proxy/) ·
[Backup and update](https://gill-bates.github.io/dms-manager/features/backup-restore/) ·
[Dashboard metrics](https://gill-bates.github.io/dms-manager/features/dashboard-metrics/) ·
[Security](https://gill-bates.github.io/dms-manager/security/overview/) ·
[API](https://gill-bates.github.io/dms-manager/api/overview/) ·
[Changelog](CHANGELOG.md)

Problems or missing features: open an [issue](https://github.com/Gill-Bates/dms-manager/issues/new/choose).

---

> [!IMPORTANT]
> **Disclaimer:** This is an independent open-source project. It is not affiliated with or
> endorsed by the Docker Mailserver project.

---

## License

Released under the [Mozilla Public License 2.0](LICENSE). The Docker image also contains proprietary
`gillbates-*` libraries as compiled modules: personal, non-commercial use as part of the image is allowed, any
commercial use needs prior written permission from the copyright holder. Third-party components retain their
respective licenses, see [Licenses and dependencies](https://gill-bates.github.io/dms-manager/licenses/).
