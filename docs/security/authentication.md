# Authentication & roles

Users sign in to the GUI with a name and a password. Automation uses [API keys](../api/authentication.md#api-key).
Every action checks the permission of the user or key behind it.

## Roles

| Role (as shown in the GUI) | Permissions |
| --- | --- |
| Administrator | All permissions. They cannot be reduced. |
| Operator | `config.view`, `config.stage`, `operational_action.execute` by default. |
| Read only | `config.view` by default. |

An administrator can change the permissions of Operator and Read only on the administration page. Only the five
permissions marked *assignable* below can be given to them, and the change asks for the administrator's password.

| Permission | Assignable | Allows |
| --- | --- | --- |
| `config.view` | yes | View configuration, state and metrics. |
| `config.stage` | yes | Stage configuration changes. |
| `changeset.apply` | yes | Apply change sets. Default for administrators only. |
| `reconciliation.decide` | yes | Decide how to reconcile drift. Default for administrators only. |
| `operational_action.execute` | yes | Run operational actions such as DNS and TLS checks. |
| `users.manage` | no | Create, change and remove users. |
| `apikeys.manage` | no | Create, change and remove API keys. |
| `settings.manage` | no | Change security settings, create and restore backups. |
| `audit.view` | no | Read the audit log. |

## Sessions and lockout

- A session lasts 8 hours by default. Administrators with `settings.manage` change the duration on the *Security*
  tab of the administration page; the permitted range is 5 minutes to 24 hours.
- A sign-in ends a session that the browser presented before.
- After 5 failed sign-ins within 15 minutes the sign-in is locked for 15 minutes. The failures are counted per user
  name and per client address; either count locks. The answer is HTTP 429 with `Retry-After`.
- A wrong user name, a wrong password and a disabled account give the same answer.
- Sign-in requests are also limited by the `login` group of [Rate limiting](rate-limiting.md).

A new password has 8 to 256 characters and uses three of four character classes (uppercase, lowercase, digit,
special character). It must differ from the account name and must not be a common password.

## Re-authentication

These actions ask for the password of the signed-in user again, and an API key cannot perform them:

- creating a user and changing the role of a user,
- changing permissions of a role,
- changing the session duration,
- creating an API key, and changing one in a way that grants more rights (role, activation, expiry),
- restoring a backup, see [Backup & update](../features/backup-restore.md).

A wrong password is a failed sign-in attempt for the lockout.

## Administration page
The *Administration* page is visible with at least one of the permissions `users.manage`, `apikeys.manage`,
`settings.manage` or `audit.view`. It manages users (create, change the role, activate or deactivate), the
permissions of the roles, API keys, the session duration and shows the audit log. With `settings.manage` the *Data*
tab holds the retention and reset actions described in [Data retention and reset](#data-retention-and-reset).

## Data retention and reset
The *Data* tab of the *Administration* page covers three kinds of data the manager stores itself. It never writes to
DMS and has no change set.

| Data | Retention | Reset |
| --- | --- | --- |
| Dashboard metrics | 30, 90, 180 or 365 days of raw samples; aggregates stay at least 366 days | Deletes all stored metric series |
| Login attempts | 7, 30, 90, 180 or 365 days | Deletes all stored attempts, which also lifts running lockouts |

A retention step applies immediately and writes an audit entry (`data.retention.set`). Dashboard metrics cannot be kept
for 7 days, because the dashboard reads a 30 day range. A reset asks for confirmation and your password, then writes
an audit entry (`data.reset`). The audit log and all other manager data stay untouched. Both actions need the
`settings.manage` permission.
## Initial administrator

The first administrator and its password are created at the first start and must be changed at the first sign-in. See
[First steps](../getting-started/first-steps.md#initial-administrator).
