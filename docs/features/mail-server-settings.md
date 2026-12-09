# Mail server settings

The *Mail server settings* page changes the settings that the mail server reads only when its container starts
(start settings). It is for administrators who stage and apply changes. The settings use the same staging, review
and apply as every other change, see [Changes and drift](changes-and-drift.md).

## Start settings

The manager writes each start setting as one value file below `mailserver/managed/start/`. The mail server reads
these files when its container starts. Nobody edits the files by hand: a file changed outside the manager is
detected as an external change, and the apply stops without overwriting it.

| Label in the page | Key | Allowed values | Default | Notes |
| --- | --- | --- | --- | --- |
| Message size limit (bytes) | `mail.message_size_limit` | whole number | `10240000` | Largest single message in bytes; `0` means no limit. |
| Mailbox size limit (bytes) | `mail.mailbox_size_limit` | whole number | `0` | Default mailbox size in bytes; `0` means unlimited. |
| DNS block list check | `smtp.dnsbl.enabled` | on, off | off | Rejects connecting servers that a DNS block list names. |
| Postscreen action | `smtp.postscreen.action` | `enforce`, `drop`, `ignore` | `enforce` | What the SMTP pre-screen does with a failing client: `enforce` rejects the mail, `drop` ends the connection, `ignore` only logs. |
| Outgoing mail relay (smarthost) | `relay.default_host` | host, `host:port`, `[host]`, `[host]:port` | empty | See [Outgoing mail relay](#outgoing-mail-relay). |
| TLS security level | `tls.level` | `modern`, `intermediate` | `modern` | Cipher profile; `intermediate` accepts a wider set of ciphers for older clients. |
| Sender spoofing protection | `security.sender_spoof_protection.enabled` | on, off | off | Rejects mail from an authenticated user whose sender address is not one of the user's own addresses or aliases. DMS documents a limitation for plus addresses while it is on. |
| Rewrite the sender of forwarded mail (SRS) | `forwarding.srs.enabled` | on, off | off | See [Forwarded mail (SRS)](#forwarded-mail-srs). |
| Domains excluded from SRS | `forwarding.srs.exclude_domains` | list of lowercase domain names | empty | See [Forwarded mail (SRS)](#forwarded-mail-srs). |
| Sender addresses SRS rewrites | `forwarding.srs.sender_classes` | `envelope_sender`, `header_sender`, `envelope_sender,header_sender` | `envelope_sender` | See [Forwarded mail (SRS)](#forwarded-mail-srs). |
| Greylisting | `spam.greylisting.enabled` | on, off | off | Needs the Rspamd service. |
| Automatic learning | `spam.learning.auto.enabled` | on, off | off | Needs the Rspamd service. |
| Move spam to Junk folder | `spam.move_to_junk.enabled` | on, off | on | Delivers mail marked as spam into the Junk folder instead of the inbox. |
| Spam check for authenticated senders | `spam.check_authenticated.enabled` | on, off | off | Needs the Rspamd service. Can mark mail from your own users as spam. |
| Postgrey service | `services.postgrey.enabled` | on, off | off | Service switch. |
| ClamAV service | `services.clamav.enabled` | on, off | off | Service switch. |
| Mail log summary report | `reports.pflogsumm.trigger` | `daily_cron`, `logrotate` | no value | See [Reports and log rotation](#reports-and-log-rotation). |
| Mail log summary recipients | `reports.pflogsumm.recipient` | list of lowercase e-mail addresses | empty | See [Reports and log rotation](#reports-and-log-rotation). |
| Mail log summary sender | `reports.pflogsumm.sender` | one lowercase e-mail address | no value | See [Reports and log rotation](#reports-and-log-rotation). |
| Logwatch report interval | `reports.logwatch.interval` | `none`, `daily`, `weekly` | `none` | See [Reports and log rotation](#reports-and-log-rotation). |
| Logwatch report recipients | `reports.logwatch.recipient` | list of lowercase e-mail addresses | empty | See [Reports and log rotation](#reports-and-log-rotation). |
| Logwatch report sender | `reports.logwatch.sender` | one lowercase e-mail address | no value | See [Reports and log rotation](#reports-and-log-rotation). |
| Report recipient (all reports) | `reports.recipient` | one lowercase e-mail address | no value | See [Reports and log rotation](#reports-and-log-rotation). |
| Report sender (all reports) | `reports.sender` | one lowercase e-mail address | no value | See [Reports and log rotation](#reports-and-log-rotation). |
| Log rotation interval | `logs.rotation.interval` | `daily`, `weekly`, `monthly` | `weekly` | See [Reports and log rotation](#reports-and-log-rotation). |
| Rotated log files kept | `logs.rotation.count` | whole number from 1 to 999 | `4` | See [Reports and log rotation](#reports-and-log-rotation). |

Every setting in this table has the apply class `mail_server_recreate`: after the apply, the mail server container
must be recreated (see [Make a change take effect](#make-a-change-take-effect)).

!!! note "Not yet proven against a real mail server"
    The integration checks SS-11 (sender spoofing protection, TLS security level, DNS block list check, Postscreen
    action, Move spam to Junk folder, Spam check for authenticated senders), SS-12 (the three SRS settings), SS-13
    (the outgoing mail relay), SS-15A (the separator of the report recipient lists) and SS-15B (the report and log
    rotation settings) are defined but have not run against a real DMS image. How the mail server reacts to
    these settings is therefore not confirmed. None of them can be read back from the running mail server, so an
    applied change stays *Applied_Unverified*.

### Forwarded mail (SRS)

With SRS on, the mail server rewrites the envelope sender of mail it forwards to an external address, so the SPF check
of the receiving server still passes.

- Domains excluded from SRS: lowercase domain names, no name twice, at most 256 characters as a comma list. Mail of
  an excluded domain is forwarded without rewriting. An empty list rewrites for every domain. A non-empty list is only
  accepted while SRS is enabled.
- Sender addresses SRS rewrites: the envelope sender (default), the header sender, or both.
- The mail server keeps its SRS secret in the persistent mail state directory. A restore without that directory
  creates a new secret, so earlier rewritten senders can no longer be verified.

### Outgoing mail relay

The setting names one smarthost that relays all outgoing mail. Enter a lowercase host name or an IP address, with an
optional port from 1 to 65535: `host`, `host:port`, `[host]` or `[host]:port`. Brackets skip the MX lookup. The value
has at most 255 characters. Digits and dots, or text with a colon, must be a valid IP address.

An empty value means direct delivery. Relay credentials are not supported: the manager stores no login for the relay,
so it works only for a relay that accepts mail without one.

### Reports and log rotation

The settings with the apply class `mail_server_recreate` in the group *Reports* control the reports the mail server
mails to an administrator and the rotation of its own service logs.

- Addresses: every address is one lowercase e-mail address of at most 254 characters. The local part starts with a
  letter or digit and has no `%`, quote, space or `$`. The domain follows the domain rule of the manager.
- Recipient lists (*Mail log summary recipients*, *Logwatch report recipients*): at most 10 different addresses, at most
  256 characters in total. The manager writes the list with a comma between the addresses. Whether the mail server
  accepts the comma as separator is unproven, see the note above (SS-15A). A semicolon or a space never reaches the
  value file: an item with one is refused.
- *Report recipient (all reports)* takes one address, not a list, because the DMS documentation names a single address
  for it. With an empty list, the mail log summary goes to the postmaster address and the logwatch report to the
  general report recipient or the postmaster address.
- *Mail log summary report*: `daily_cron` sends the summary of the previous day every day, `logrotate` sends it when
  the mail log is rotated (see *Log rotation interval*). Without a value, no summary is sent. *Logwatch report
  interval* `none` sends no logwatch report; `daily` and `weekly` send one at that interval.
- Senders (*Mail log summary sender*, *Logwatch report sender*): without a value, the general *Report sender (all
  reports)* is used; without that too, the mail server uses its own default.
- *Log rotation interval* and *Rotated log files kept* set how often the mail server rotates its own service logs and
  how many rotated files it keeps per service log. The output that Docker collects with `docker logs` is not rotated
  by these settings.

For a setting without a default, *Reset to DMS default* removes the value file; an empty value is refused.

- Enter a size as a whole number of bytes in decimal digits, up to 9223372036854775807. The manager passes the digits
  on unchanged, so a large value is never rounded.
- The mailbox size limit must be `0` or at least the message size limit, and then the message size limit is above `0`.
- With IMAP active, the mailbox size limit is the default quota of every mailbox that has no quota entry of its own.
  A mailbox with its own quota keeps it. Both limits are rounded down to whole 1000000 bytes for IMAP; a value below
  1000000 gives `0` there.
- A message size limit that is too small loses bounce messages. The mail server accepts no mail while the free queue
  space is below 1.5 times the limit.

### Greylisting and automatic spam learning

Greylisting delays the first message of an unknown sender; the sender's mail server must try again. Automatic spam
learning is off by default, because the mail server learns into one database shared by all mailboxes. Both are
functions of Rspamd: the change is refused while the Rspamd service is disabled. Neither can be read back from the
running mail server, so an applied change stays [Applied_Unverified](#adoption-states).

## What the page shows

Each setting shows its states separately. Nothing is derived from another state.

| State | Meaning |
| --- | --- |
| Saved | The value you staged or applied in the manager. |
| Written | The value in the value file. A file that is missing means the mail server default applies. |
| Running | The value read from the running mail server. *Unknown* if the measurement failed or if the mail server does not show this value (the page says which). |

The settings of one topic (today Delivery, Security, Forwarding, Spam, Reports and Services) form one option area; a setting you cannot change is shown without a control. Its settings sit side by
side in two columns on a wide screen and in one column on a narrow one. Change as many of them as you like, then select
the single *Stage changes* button at the end of the area: it stages only the settings whose value you changed and
reports "No changes to stage." if you changed none. A setting that is blocked, read-only for your role or already staged
shows no control. If one value is refused, the others of the same submit are still staged and the notice names the
refused setting.

Every setting on this page is a mail server start setting. While the mail server is not connected, its version is
not confirmed or no adapter fits it, the page shows the shared notice with the reason from the readiness check and
the next step instead of the settings, and offers no control; the server refuses a stage or reset sent anyway. A
failed read with a confirmed version shows *Unknown* with its reason and no notice.

The origin of the written value is one of these (`value_source` in the API):

| Value source | Meaning |
| --- | --- |
| `never_set` | No value file exists. The mail server uses its own default. |
| `explicit_default` | A value file exists and holds the default value. |
| `user_override` | A value file holds a value that differs from the default. |
| `profile_fixed` | The setup wizard or the function profile set the value; it cannot be changed here. |

A missing value file is never shown as the default value.

## Make a change take effect

1. Stage the change, review it and apply it on the *Changes* page. The review lists the part *Start settings* and
   expects an interruption of the mail services.
2. After the apply has finished, recreate the mail server container. Run this command in the `docker/` directory of
   the project:

    ```bash
    docker compose up -d --force-recreate mailserver
    ```

!!! warning "`docker compose restart` is not enough"
    DMS skips most of its setup when the same container starts again, so a restart takes over only parts of a changed value file and can leave the mail server inconsistent: in the integration check the mail server still showed the old value after a restart and the new one after a recreate. Only recreating the
    container makes it read the value files again.

The manager has no Docker access and never recreates the mail server. It also does not claim that you did. Until the
running mail server shows the written value, the setting stays *Recreate_Pending*, or *Applied_Unverified* where the
value cannot be observed. `POST /api/v1/mail-server/adoption/report-recreated` records that you recreated the
container, as *reported by the operator, not proven*. It changes no state.

### Adoption states

| State | Meaning |
| --- | --- |
| Recreate_Pending | The value is written and the running mail server does not show it yet. Run the command above. |
| Effective | A measurement that started after the write shows the written value. It proves only what the page names as covered, for example the largest message the SMTP service announces. |
| Applied_Unverified | The value is written and verified, but the mail server shows no value for this setting. The page shows *adoption not confirmed* and the time of the write. Run the command after that time. The manager can neither confirm nor refute the adoption, so the value is never marked as effective. |

Of the settings above, only the message size limit has a running value. All others stay *Applied_Unverified*, and so
does a message size limit of `0`, because the mail server then announces no number.

### While the manager is writing

The command appears only after the write has finished and was verified. While the manager writes, the page shows no
command and the API reports `writing: true`. Do not recreate the mail server in this time. The manager cannot detect
a recreation during the write. The time shown for the write is the time it finished, never its start, so a recreation
that began earlier is not counted.

## Reset to the default

*Reset to DMS default* stages the removal of the value file. After the apply, the written state is *file missing*
(`never_set`), and the mail server default applies once the container is recreated. A reset is possible only for a
setting that has a stored value and is not fixed by the setup. Staging through the API sends `reset_to_default` for
the key.

## Services you cannot change

The page lists only settings you can change. These service switches are not offered:

| Service | Reason |
| --- | --- |
| Rspamd, OpenDMARC, SPF policy, Amavis, SpamAssassin | Fixed by the setup. The function profile of the mail server does not change here. |
| IMAP | Fixed. The quota query and the health check use it. |
| OpenDKIM and the DKIM signing engine | Unsupported. The manager does not manage OpenDKIM keys. |
| POP3, ManageSieve | Unsupported. Compose does not publish their ports. |
| Fail2ban | Unsupported. Compose does not grant the container right it needs. |
| Fetchmail, Getmail | Unsupported. The manager does not manage their configuration files. |

Host name, mail domain, postmaster and TLS are fixed by the wizard, see [First start](../first-start.md).

## Debug log

For the manager log lines and the log level, see [Troubleshooting](../troubleshooting.md#read-the-manager-log).
