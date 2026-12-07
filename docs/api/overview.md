# REST API overview

The REST API under `/api/v1` lets scripts and other tools work with DMS Manager. Sign-in is described in
[API authentication](authentication.md).

## Interactive documentation

The running manager serves its own reference. Both addresses need a signed-in session or an API key.

| Address | Content |
| --- | --- |
| `/api/v1/docs` | Interactive documentation (Swagger UI). |
| `/api/v1/openapi.json` | OpenAPI schema with every endpoint, parameter and response. |

The schema is the complete endpoint list. This page names only the areas.

## Health

| Address | Authentication | Answer |
| --- | --- | --- |
| `GET /health` | none | `{"status": "ok"}` |
| `GET /api/v1/health` | none | `{"status": "ok"}` |

Both report only that the manager runs. Use `GET /api/v1/system/status` for the state of the manager and DMS.

## Areas

| Area | Example paths | Content |
| --- | --- | --- |
| Account | `/auth/login`, `/auth/logout`, `/me` | Sign-in, the signed-in account, dashboard layout and theme. |
| Mail objects | `/domains`, `/mailboxes`, `/aliases`, `/quotas`, `/dkim/{domain}` | Read access to domains, mailboxes, aliases, target quotas and DKIM state. |
| Change sets | `/change-sets`, `/change-sets/{id}/diff` | Stage, review, rebase and apply changes. |
| Settings | `/settings/status`, `/settings/{key}/states` | Availability and states of the managed settings. |
| Mail server | `/mail-server/settings`, `/mail-server/adoption`, `/mail-server/adoption/report-recreated` | Start settings with their states, and the recreate step the operator still has to do. See [Mail server settings](../features/mail-server-settings.md). |
| Drift | `/drift/state`, `/drift/check`, `/drift/keep`, `/drift/restore` | Detect drift and decide how to reconcile it. |
| DMS | `/services`, `/capabilities`, `/rspamd/statistics`, `/logs/{category}` | Service states, capabilities, spam statistics and log lines. |
| Monitoring | `/dashboard/tiles`, `/metrics/timeseries` | Dashboard tiles and time series. |
| System | `/system/status`, `/compatibility` | State of the manager and DMS, DMS version and capabilities. |
| Diagnostics | `/diagnostics/dns`, `/diagnostics/tls` | DNS and TLS checks for a domain. |
| Backup and transfer | `/backups`, `/backups/restore`, `/export`, `/import/management-data`, `/import/dms-objects` | Encrypted backups, export, and the import of management data and a preview of DMS objects. |
| Administration | `/users`, `/roles`, `/api-keys`, `/audit` | Users, roles, API keys and the audit log. |

All example paths are relative to `/api/v1`. Backup behavior is described in [Backup & update](../features/backup-restore.md).

## Errors

Every error answers with this JSON body and the same value in the response header `X-Correlation-ID`.

```json
{
  "code": "csrf_failed",
  "message": "the CSRF token is missing or invalid",
  "correlation_id": "<32 hex characters>",
  "details": null
}
```

`details` appears only where it helps, for example the list of invalid fields for `validation_error`.
For `unresolved_conflicts`, `details.conflicts` lists each conflict with the other change set that
causes it: `kind` (`overlapping_key`, `shared_dependency` or `stale_base_revision`), `key`, `related_key`
and `other_change_set_id`. A caller without the permission to view change sets gets only `kind` and
`count` for each kind. Setting values never appear.

| Status | Typical codes | Meaning |
| --- | --- | --- |
| 401 | `unauthenticated` | No valid session or API key. |
| 403 | `forbidden`, `csrf_failed`, `reauth_required` | Missing permission, failed CSRF check, or a password confirmation is required. See [Troubleshooting](../troubleshooting.md). |
| 404 | `not_found` | Unknown path or object. |
| 409 | `duplicate_address`, `stale_base_revision`, `unresolved_conflicts`, `apply_busy` | Conflict with the current state. `unresolved_conflicts`: a change set with open conflicts cannot enter review or be applied. |
| 413 | | Request body above the limit. See [Environment variables](../configuration/environment.md#server-and-storage). |
| 422 | `validation_error` | The request violates the schema or a validation rule. |
| 428 | `password_change_required` | The initial password must be changed first. |
| 429 | `rate_limited` | Too many requests; the header `Retry-After` gives the seconds to wait. See [Rate limiting](../security/rate-limiting.md). |
| 501 | `not_supported` | No proven integration path exists: filter rules, spam training and the mail queue when no queue socket is configured. |

## Simulated data

While the manager runs without a real DMS adapter, answers of the areas that read DMS carry the response header
`X-DMS-Simulated: true`. The Compose stack runs the real adapter only when the declared DMS version is accepted, see
[DMS version](../configuration/dms-version.md).
