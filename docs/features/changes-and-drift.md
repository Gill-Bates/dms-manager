# Changes and drift

Nothing reaches DMS directly. The GUI and the API stage changes, show the resulting plan and write to DMS only
after an administrator confirms it. In the GUI, the *Changes* page holds the whole workflow: your staged
changes, review and apply, the results and the differences between the saved configuration and the mail server.
The counter in the top bar shows how many changes are staged and opens *Changes*.

## Stage changes

Changes made in *Domains*, *Mailboxes*, *Aliases* and *Anti-Spam* are staged in your own change set. Staging
changes only the manager's own database; DMS stays unchanged until the changes are applied. A password is hashed
immediately, and no page shows it again.

*Changes* lists your staged changes, one row per change with the value before and after. For each change you
can:

| Action | Effect |
| --- | --- |
| Edit | Opens the change in its area. |
| Remove | Removes this change from your change set. |
| Remove all | Discards the whole change set after a confirmation. |

Changes another administrator staged appear in a panel of their own. Only that administrator can edit or remove
them. An administrator with `changeset.apply` can review and apply them separately; they are never mixed with yours.

Staging needs the permission `config.stage`, applying needs `changeset.apply`. See
[Authentication & roles](../security/authentication.md#roles).

## When the mail server is not connected

While the mail server is not connected, *Changes* starts with the notice *Mail server not connected* (badge
*Unavailable*), with the reason and the next step. Other states have their own notice, for example *Mail server version
not confirmed*; see [The mail server is not connected](../troubleshooting.md#the-mail-server-is-not-connected). The notice
and the state come from the same source as on every other page.

In this state the buttons that need DMS are disabled, and each points to the notice as its reason:

- Per change set: *Review and apply*, *Apply*, *Apply in two steps* and *Update to the latest state* are disabled for a
  [blocked change set](#blocked-change-sets). A set that holds only changes of settings the manager owns keeps them.
- For the whole page: *Check again* (in the cart and in the results), *Check running configuration* and *Restore* are
  disabled.
- *Remove*, *Remove all* and *Discard* stay available.

The server refuses the same actions with the code `dms_not_connected`, so a stale page or an API client cannot get
around the disabled buttons: prepare, apply and update for a blocked set, *Check again*, the check of a finished apply
and *Check running configuration* for every set.

### Blocked change sets

A change set that is open (staged or in review) and holds at least one change for DMS is *blocked* while the mail
server is not connected. The set shows *Waiting for the mail server* with the badge *Unavailable* and stays as it is: it
is neither discarded nor applied automatically. A set that holds only changes of settings the manager owns is never
blocked. The state is derived from the connection each time the page is read; it is not stored, so it ends by itself when
the mail server is connected again, also when a different mail server replaces the previous one.

You decide for each blocked change set:

| Action | Effect |
| --- | --- |
| Check again | Validates the set against the current mail server state and returns a review to *Staged*. It applies nothing and writes nothing to DMS. It is offered on every open set of yours and usable only while the mail server is connected; otherwise it is refused with `dms_not_connected`. |
| Discard | Removes the whole change set; DMS and the saved configuration stay as they are. It needs no connection. |

Both actions need `config.stage`; in the GUI they work on your own change sets, and a user without the permission sees
the state and no action. Each is recorded in the audit log as `changeset.recheck` or `changeset.discard` with the user, the source address
and the change set; a refusal is recorded with its code, a missing permission as `denied`. A failing *Check again*
(closed set, unreadable inventory) keeps the set unchanged.

The REST API offers the same actions:

| Route | Effect |
| --- | --- |
| `POST /api/v1/change-sets/{id}/recheck` | Check again; answers the set, `valid` and `applied: false`. Limited like the apply routes. |
| `DELETE /api/v1/change-sets/{id}` | Discard. |

Both refuse with the common error format: 503 `dms_not_connected` (Check again, rebase, prepare, apply and the external
verification), 404 `change_set_not_found`, 409
`status_conflict` and 403 for a missing permission. Every change set answer carries the flag `blocked`.

## Review and apply

1. *Review and apply* checks the change set and prepares the plan. The review shows the number of changes, the
   affected mail server parts, whether an interruption is expected, whether the DMS container has to be
   recreated and whether a management backup is taken first. *Technical details* holds the plan, the base
   revision, the content digest, the apply classes and the plan steps.
2. *Apply* runs exactly this plan. The confirmation belongs to this content, base revision and plan; any change
   to them voids it, and you review again.

When the checks reject the changes, the review lists the reasons and offers no *Apply*. When the changes mix
settings that need a container recreation with other changes, *Apply in two steps* splits them. Both steps stay
in your changes and are applied one after the other, each with its own confirmation.

| Apply class | Effect |
| --- | --- |
| `runtime_change` | Takes effect at once, for example domains, mailboxes, aliases and the metrics retention. |
| `service_reload` | A service reloads its configuration. |
| `mail_server_recreate` | A start setting: you recreate the mail server container yourself, see [Settings that need a restart](#settings-that-need-a-restart). |
| `operational_action` | A single action such as a DNS or TLS check. |
| `unsupported` | No proven way to write the setting. |

## Results

After *Apply* you stay on *Changes*. The results part below your changes updates while the apply runs and shows
the result of every change as a labelled badge.

| Result | Meaning and next step |
| --- | --- |
| Applying changes | The apply runs; the page shows how many steps are done. |
| Changes applied | Shown only when the apply is not fully verified: every change was applied, but a change marked as unknown cannot be read back from the mail server. |
| Changes partly applied | Some changes reached the mail server, others did not. Use *Check again*, review the differences and stage the missing changes again. |
| Changes not applied | No change could be confirmed on the mail server. Use *Check again* and stage the changes again. |
| Changes not applied, with *Update to the latest state* | The saved configuration changed after the review, so the changes were not confirmed. *Update to the latest state* moves your changes onto it; then review and apply again. |
| Saved, not effective yet | Waits for the external apply of an export, see [Settings that need a restart](#settings-that-need-a-restart). |

An apply is not transactional: nothing is repeated or undone automatically. *Check again* only reads the mail
server and compares it with the changes; it executes nothing. An apply in which every change was applied and
verified against the mail server shows only a short confirmation and no result box. Every other outcome keeps the box
with the result of each change. *Recent changes* lists the finished change sets, newest first; open a row to see the
journal, the run times and the execution plan of a succeeded run.

The manager remembers the earlier values of a running apply only in memory. If the manager restarts before a
*Restore* of that apply, the earlier values are gone: the restore changes nothing and reports that the values
could not be restored, so check them with *Check again* and stage the right values again.

### Settings that need a restart

Settings fall into three groups by how they take effect:

| Group | Settings | Effect |
| --- | --- | --- |
| Normal | Domains, mailboxes, aliases, quotas, metrics retention | The apply takes effect at once. |
| Mail server recreate | Start settings, all settings of [Mail server settings](mail-server-settings.md), for example size limits, greylisting, TLS level, DNSBL, SRS, relay host and report settings | The apply writes the start files. The mail server uses them only after you recreate its container. |
| Container recreate | Settings that need an export for a recreation outside DMS Manager | The apply writes nothing to DMS; the export is applied outside the manager. |

For a start setting, the review names the part *Start settings* and expects an interruption of the mail services.
After the apply has finished, recreate the mail server container with
`docker compose up -d --force-recreate mailserver` in the `docker/` directory. A restart (`docker compose restart`)
takes over only parts of a start setting and can leave the mail server inconsistent; only the recreate is supported.
Until then the result of the apply reads *Saved, not effective* and shows this step; a written value file is never
reported as *Verified*. The [Mail server settings](mail-server-settings.md) page shows each setting as *Recreate_Pending*,
*Effective* or *Applied_Unverified* until you have done so.

An apply of the container recreate class ends in *Saved, not effective yet*: the mail server keeps running with the old
settings until the DMS container is recreated outside DMS Manager. Holders of `changeset.apply` see the export with
its reference, the environment file, the Compose override and the instructions. After you have applied the export and
recreated the container, *Check the running configuration* compares the running configuration with the changes; only
then they count as applied.

## Starting point

The starting point is the saved configuration that later changes are compared with. After the setup wizard has
verified the mail server, DMS Manager creates it automatically from the mail server's current state; you do
nothing. It is created only when the mail server holds nothing but what the setup created, when the state was read
completely and when no apply is running. Settings that cannot be read stay *Unknown* and are never treated as
verified.

If the automatic step was refused, you can still stage changes, but not apply them. *Changes* then names the reason
and shows the settings that were read. A holder of `reconciliation.decide` can accept the shown state with *Use the
current mail server state as the starting point*. This changes nothing on the mail server. Without that permission
the page only explains the reason.

While the mail server is not connected, or its first read has not finished, the starting point section shows the badge
*Analyzing* instead of a read error. The message *The mail server state could not be read completely* appears only when
the mail server is connected and a read fails.

## Differences from the saved configuration

The differences part of *Changes* compares the saved configuration with what DMS actually holds, and the services
the profile wants running with the observed service state. The check only reports; a value that cannot be
observed stays *Unknown*, and an incomplete check is marked as such. Each difference shows the saved value, the
mail server value and the known cause. Deciding needs the permission `reconciliation.decide`.

| Action | Effect |
| --- | --- |
| Restore | Stages the saved value in your changes; it is applied through the normal review and apply. Also needs `config.stage`. |
| Keep | Records the difference as intended, with a reason and your user name. |
| Use the mail server's values | Saves all shown mail server values as the saved configuration after a confirmation. It changes nothing on the mail server and cannot be undone. |

The API offers the same actions below `/api/v1/drift`, see [REST API overview](../api/overview.md#areas).
