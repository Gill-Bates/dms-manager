# Rate limiting

The manager limits requests per client address and endpoint group. A client over the limit gets HTTP 429 with the
code `rate_limited` and the header `Retry-After` in seconds.

## Groups and defaults

| Group | Applies to | Default |
| --- | --- | --- |
| `login` | `/login`, `/api/v1/auth/login`, and `POST` on `/ui/login` | 10 requests per 60 s |
| `api` | all other paths below `/api/` | 300 requests per 60 s |
| `ui` | all other paths, including `/ui/` | 600 requests per 60 s |
| `static` | `/static/` | 1200 requests per 60 s |
| `health` | `/health` | 120 requests per 60 s |
| `csp-report` | `/csp-report` | 30 requests per 60 s |

Showing the sign-in form is a page view of the `ui` group; only submitting it counts for `login`.

## Route budgets

Costly routes also carry their own budget, counted per client and per route. Both limits apply: a request needs room in
its group and in its route budget. The budget is not configurable.

| Budget | Routes |
| --- | --- |
| 3 per minute | `POST /api/v1/backups/restore`, `POST /api/v1/backups/restore-upload`, `POST /ui/system/backup/restore`, `POST /ui/system/backup/restore-upload`, `POST /api/v1/import/dms-objects`, `POST /api/v1/import/management-data` |
| 5 per minute | `POST /ui/domains/dkim-generate`, `POST /ui/setup/activation/postmaster-login` |
| 10 per minute | `POST /api/v1/backups`, `GET /api/v1/backups/{file}/download`, `POST /ui/system/backup`, `GET /ui/system/backup/download`, `GET /api/v1/export`, `POST /api/v1/diagnostics/dns` and `/tls`, `POST /api/v1/compatibility/detect`, `POST /api/v1/change-sets/{id}/apply`, `/rebase`, `/recheck` and `/external-apply/verify`, `POST /api/v1/drift/adopt`, `/keep` and `/restore`, `POST /ui/domains/dns-refresh`, `/dkim-recheck`, `/spf-recheck`, `/dmarc-recheck` and `/spf-build`, `POST /ui/changes/{id}/confirm`, `/rebase`, `/recheck`, `/reverify` and `/verify-external`, `POST /ui/changes/deviations/adopt`, `/keep` and `/restore` |
| 60 per minute | `POST /ui/ip-enrichment`, `DELETE /api/v1/change-sets/{id}` |

The postmaster sign-in of the setup wizard has a small budget because each call is an IMAP login against DMS.

## Change a limit

Set `DMS_MANAGER_RATE_LIMIT_<GROUP>` to `<requests>/<seconds>`. Write the group in upper case and replace `-` with
`_`, for example for the group `csp-report`:

```bash
DMS_MANAGER_RATE_LIMIT_CSP_REPORT=60/60
```

An invalid value, such as a missing window or zero requests, stops the start with a message that names the variable.
The Compose file does not pass these variables on; add them to the `environment` section of the `manager` service.

## Client address

The limit counts the address of the connecting peer. Behind a reverse proxy every request has the proxy's address
until you list the proxy in `DMS_MANAGER_TRUSTED_PROXIES`. See [Reverse proxy](../configuration/reverse-proxy.md#trusted-proxies).

- IPv6 clients are counted per `/64` prefix: two addresses of one prefix share a budget.
- An IPv4-mapped IPv6 address, such as `::ffff:192.0.2.1`, counts as its IPv4 address.
- The counters live in the memory of the process, so a restart resets them.

## Full client table

The manager tracks at most 10,000 counters. When the table is full, it removes expired counters, at most once per
second. If it is still full, a new client gets HTTP 429 with `Retry-After` (at most 60 s); counters of active clients
are never dropped. An internal error of the limiter also answers HTTP 429 and is logged at most once per minute.

## Sign-in lock and private addresses

Five failed sign-ins within 15 minutes lock the account and the source address. For a source in `10.0.0.0/8`,
`172.16.0.0/12` or `192.168.0.0/16` only the account is locked, so one private address, such as a shared proxy, cannot lock
out other users. The failure is logged with `private=true`. The request limits above still apply to such a source.

## Live update stream

Every page load opens one `GET /ui/events` stream, so stream starts have no budget of their own; the `ui` group limit
applies. At most 200 streams are open in the manager at once.
Beyond that a new stream gets HTTP 503 with `Retry-After: 10`; closing a stream frees its slot. The manager logs the
refusal at most once per minute.
