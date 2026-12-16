# Environment variables

The manager reads its operating parameters from environment variables. They are not DMS settings: the GUI manages
those, and neither the Compose file nor an env file carries them.

The Compose stack passes on only the variables marked in the column *Compose*. To set any other variable, add it to
the `environment` section of the `manager` service.

## Keys

Without a valid key the manager does not start. On a new installation the start script of the image generates both keys as
`session-key` and `backup-key` in `manager/secrets`, and the manager reads them from there. A key you set in the
environment wins. Set at most one form per key; setting both is refused.

| Variable | Compose | Meaning |
| --- | --- | --- |
| `DMS_MANAGER_SESSION_KEY` | no | Signing key for sessions and CSRF tokens: at least 32 characters, at least 10 of them different. |
| `DMS_MANAGER_SESSION_KEY_FILE` | no | Path of a file with the session key, at most 4096 bytes. |
| `DMS_MANAGER_BACKUP_KEY` | no | Backup encryption key: base64 text of 32 random bytes. |
| `DMS_MANAGER_BACKUP_KEY_FILE` | no | Path of a file with the backup key. |
| `DMS_MANAGER_BACKUP_PREVIOUS_KEY_FILES` | no | Files with earlier backup keys, separated by `:`, so older backups stay readable. See [Backup & update](../features/backup-restore.md). |

## Server and storage

| Variable | Default | Meaning |
| --- | --- | --- |
| `DMS_MANAGER_HOST` | `127.0.0.1`; `0.0.0.0` in the image | Bind address. |
| `DMS_MANAGER_PORT` | `8000` | Port of the web server. |
| `DMS_MANAGER_LOG_LEVEL` | `WARNING` | Log level of the manager. |
| `DMS_MANAGER_DATABASE` | `/var/lib/dms-manager/manager.sqlite` in the image; otherwise `<data dir>/sqlite/dms-manager.sqlite` | Path of the SQLite database. |
| `DMS_MANAGER_BACKUP_DIR` | `/var/backups/dms-manager` in the image; otherwise `<data dir>/backups` | Directory for management backups. |
| `DMS_MANAGER_DATA_DIR` | `data` in the project directory | Base directory for the two paths above when `python -m app` runs outside the image and neither is set. |
| `DMS_MANAGER_MAX_BODY_BYTES` | `1048576` (1 MiB) | Largest accepted request body, a positive integer. Larger requests get HTTP 413. |
| `DMS_MANAGER_SLOW_REQUEST_SECONDS` | `2` | A UI page that takes at least this many seconds is logged as a warning with its executor share; `0` turns the log off. Every UI response also carries a `Server-Timing` header. |

The directories must be writable for the manager user. Otherwise the manager stops with a log line that names the
path.

## Reverse proxy and limits

| Variable | Compose | Meaning |
| --- | --- | --- |
| `DMS_MANAGER_TRUSTED_PROXIES` | optional | Addresses and networks of trusted proxies. See [Reverse proxy](reverse-proxy.md#trusted-proxies). |
| `DMS_MANAGER_ALLOWED_ORIGINS` | optional | Additional allowed origins for state-changing requests. See [Reverse proxy](reverse-proxy.md#origin-check-behind-tls). |
| `DMS_MANAGER_RATE_LIMIT_<GROUP>` | no | Request limit of one endpoint group, `<requests>/<seconds>`. See [Rate limiting](../security/rate-limiting.md). |

## DMS connection

The manager reaches DMS inside the same container. Once `DMS_MANAGER_DMS_MANAGED_DIR` is set, the host, the config, TLS, log and queue paths and the quota credential and port below default to the in-container locations shown; set one only to deviate.

| Variable | Default | Meaning |
| --- | --- | --- |
| `DMS_MANAGER_DMS_VERSION` | the shipped release | Optional override of the DMS release. See [DMS version](dms-version.md). |
| `DMS_MANAGER_DMS_IMAGE_DIGEST` | the shipped digest | Optional override of the image digest. See [DMS version](dms-version.md). |
| `DMS_MANAGER_DMS_HOST` | `127.0.0.1` | Host of DMS, which runs in the same container; used for the version probes, the Rspamd controller and the quota query. |
| `DMS_MANAGER_DMS_MANAGED_DIR` | `/tmp/docker-mailserver/managed` in the image (the explicit switch to the real adapter, never defaulted) | Managed directory. Without it the manager runs the simulated adapter. See [Installation](../getting-started/installation.md#directories-and-rights). |
| `DMS_MANAGER_SECRETS_DIR` | `/srv/manager-secrets` in the image | Directory with the session key, the backup key and the credentials the root bootstrap generates. |
| `DMS_MANAGER_HOST_HOSTNAME_FILE` | `/srv/host-hostname` (application default, not set in Compose) | Read-only mount of the host's `/etc/hostname`. The setup wizard pre-fills the host name field from it when it holds a fully qualified name; the value is only a suggestion and can be changed. A missing, unreadable or non-file source (Docker creates a missing source as a directory) gives no suggestion. |
| `DMS_MANAGER_DMS_CONFIG_DIR` | `/tmp/docker-mailserver` | DMS config root; the manager reads it and cannot write it. |
| `DMS_MANAGER_DMS_TLS_DIR` | `/etc/dms-certs` | Directory with the DMS certificates, for example `fullchain.pem`. |
| `DMS_MANAGER_SMTP_PORT` | `25` | SMTP port of DMS for the deployment checks. |
| `DMS_MANAGER_SHOWQ_SOCKET` | `/var/mail-state/spool-postfix/public/showq` | Postfix `showq` socket for the mail queue. See [Mail queue](../features/mail-queue.md#availability). |
| `DMS_MANAGER_DMS_LOG_DIR` | `/var/log/mail` | Read-only DMS log directory for log views and mail traffic counting. Without it log data is unavailable. |
| `DMS_MANAGER_RSPAMD_PASSWORD_FILE` | `/srv/manager-secrets/rspamd-controller-password` (application default, not set in Compose) | File with the Rspamd read credential, generated by the root bootstrap. Without it spam statistics are unavailable. See [Dashboard metrics](../features/dashboard-metrics.md#rspamd-access). |
| `DMS_MANAGER_RSPAMD_HOST` | the DMS host | Host of the Rspamd controller. |
| `DMS_MANAGER_RSPAMD_PORT` | `11334` | Port of the Rspamd controller. |
| `DMS_MANAGER_QUOTA_MASTER_FILE` | `/srv/manager-secrets/quota-master.json` | Credential file of the quota master account. Without it quota usage is not queried. See [Installation](../getting-started/installation.md#quota-master-account). |
| `DMS_MANAGER_QUOTA_IMAP_PORT` | `993` | IMAP port with implicit TLS for the quota query. |
| `DMS_MANAGER_QUOTA_TLS_HOSTNAME` | the host name entered in the wizard | Name the IMAP certificate is checked against. The certificate is verified against `mailserver/certs/fullchain.pem`. |
| `DMS_MANAGER_IMAP_PORT` | `993` | IMAP port with implicit TLS for the mailbox password check. |
| `DMS_MANAGER_IMAP_TLS_HOSTNAME` | the DMS host | Name the IMAP certificate is checked against. |
| `DMS_MANAGER_IMAP_CA_FILE` | system trust store | CA file that signs the IMAP certificate. |

## First start

Host name, mail domain, postmaster and TLS are entered only in the setup wizard; there is no variable for them. See
[Getting started](../getting-started/quick-start.md).
