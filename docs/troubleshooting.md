# Troubleshooting

Find the symptom, then follow the link or the fix. Problems of the one-shot `dms-prepare` job, such as exit code 4, and leftovers of the former
two-step setup are described in [First start](first-start.md#directories-and-rights).

## The manager does not start

The manager logs one line that names the cause and exits.

| Log message | Cause | Fix |
| --- | --- | --- |
| `no session signing key: set DMS_MANAGER_SESSION_KEY or DMS_MANAGER_SESSION_KEY_FILE` | No session key in the environment and none in `manager/secrets`. | Run `docker compose up -d` so `dms-prepare` generates it on a new installation, or set a key, see [Environment variables](configuration/environment.md#keys). On an existing installation restore `session-key` from your recovery copy. |
| `set only one of DMS_MANAGER_SESSION_KEY and DMS_MANAGER_SESSION_KEY_FILE` | Both forms of a key are set. The same message exists for the backup key. | Remove one. |
| `the session signing key must have at least 32 characters`, `... at least 10 distinct characters` | The key is too short or too uniform. | Use a longer, random key. |
| `no backup key: set DMS_MANAGER_BACKUP_KEY or DMS_MANAGER_BACKUP_KEY_FILE` | No backup key in the environment and none in `manager/secrets`. The manager never runs without one. | On a new installation run `docker compose up -d`; on an existing one restore `backup-key` from your recovery copy, or set a key, see [Environment variables](configuration/environment.md#keys). |
| `a key is base64 text of 32 bytes` | The backup key has the wrong format. | Generate a key with `python3 -c 'import base64,secrets; print(base64.b64encode(secrets.token_bytes(32)).decode())'`. |
| `DMS_MANAGER_TRUSTED_PROXIES requires IP addresses or CIDR networks` | The list contains a name, `*` or another invalid entry. | List addresses or networks only. |
| `DMS_MANAGER_RATE_LIMIT_<GROUP> must be <requests>/<seconds> ...` | Invalid limit. | See [Rate limiting](security/rate-limiting.md#change-a-limit). |
| `cannot write <path> as uid <n>: permission denied on <directory>` | The data directories are not writable for the manager user. | Run `docker compose up -d`: the `dms-prepare` job hands the directories to the manager user. |
| `<path> cannot use the WAL journal mode (SQLite kept '<mode>')` | The database lies on a file system that cannot provide SQLite's write-ahead log, for example one without shared memory. | Put the database directory on a local disk. |

## Sign-in and requests

| Symptom | Cause | Fix |
| --- | --- | --- |
| HTTP 403 `csrf_failed` on sign-in or on every change, behind a proxy | The proxy is not trusted, so the manager sees `http` while the browser sends an `https` origin. | [Reverse proxy](configuration/reverse-proxy.md#origin-check-behind-tls) |
| HTTP 403 `csrf_failed`, message `the Origin header is missing` | A session cookie was sent without an `Origin` header, for example by a script. | Use an API key, see [API authentication](api/authentication.md). |
| HTTP 429 `rate_limited` | The request limit of the endpoint group is reached. | Wait for the seconds in `Retry-After`, or raise the limit: [Rate limiting](security/rate-limiting.md). |
| HTTP 429 `too many failed attempts; try again later` | Five failed sign-ins within 15 minutes. | Wait for the time in `Retry-After`. |
| HTTP 428 `password_change_required` | The account still has its initial password. | Change the password in the GUI, see [First start](first-start.md#initial-administrator). |
| HTTP 401 with an API key | The key is invalid, expired or disabled. | Create a new key, see [API authentication](api/authentication.md#create-and-manage-keys). |
| HTTP 413 | The request body is larger than the limit (1 MiB by default). | Send less data, or raise `DMS_MANAGER_MAX_BODY_BYTES`. |

## Changes to DMS are locked

The version of DMS is not confirmed. The field `reason` in `GET /api/v1/system/status` and in the GUI names the cause.
See [DMS version declaration](configuration/dms-version.md#without-a-usable-declaration).

## Dashboard shows gaps or no data

| Symptom | Cause | Fix |
| --- | --- | --- |
| Gaps in mail traffic after a DMS restart | `mail.log` is readable by `root` only. | [Dashboard metrics](features/dashboard-metrics.md#mail-log-access) |
| Spam statistics unavailable | The Rspamd controller password file is missing. | [Dashboard metrics](features/dashboard-metrics.md#rspamd-access) |
| Quota usage unavailable | The reason names the step that failed: `master account not provisioned`, `master account credential unreadable`, `imap unreachable`, `imap tls handshake or certificate verification failed` or `master login rejected`. | [First start](first-start.md#quota-master-account) |

## Stopping and restarting

The manager closes its database cleanly on shutdown: it folds the write-ahead log into the database file. Compose gives
the manager 30 seconds and DMS 1 minute to stop before Docker ends them.

If the final step fails, the manager logs `the final WAL checkpoint failed; the WAL file stays for the next start`.
Keep the file with the suffix `-wal` next to the database. The next start reads it.
