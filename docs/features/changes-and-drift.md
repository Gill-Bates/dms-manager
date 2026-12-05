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
| `container_recreate` | The DMS container is recreated outside DMS Manager with an export of the change. No setting of the current list uses this class. |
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

### Settings that need a restart

Settings fall into three groups by how they take effect:

| Group | Settings | Effect |
| --- | --- | --- |
| Normal | Domains, mailboxes, aliases, quotas, metrics retention | The apply takes effect at once. |
| Mail server recreate | Start settings: message and mailbox size limits, greylisting, automatic spam learning and the Postgrey and ClamAV switches | The apply writes the start files. The mail server uses them only after you recreate its container. |
| Container recreate | Settings that need an export for a recreation outside DMS Manager | The apply writes nothing to DMS; the export is applied outside the manager. |

For a start setting, the review names the part *Start settings* and expects an interruption of the mail services.
After the apply has finished, recreate the mail server container with
`docker compose up -d --force-recreate mailserver` in the `docker/` directory; `docker compose restart` does not apply
start settings. The [Mail server settings](mail-server-settings.md) page shows each setting as *Recreate_Pending*,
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
