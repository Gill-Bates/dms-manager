# Mail server settings

The *Mail server settings* page changes the settings that the mail server reads from value files at its start
(start settings). It is for administrators who stage and apply changes. The settings use the same staging, review
and apply as every other change, see [Changes and drift](changes-and-drift.md).

## Start settings

The manager writes each start setting as one value file below `mailserver/managed/start/`. The mail server reads
these files when the executor starts or restarts it. Nobody edits the files by hand: a file changed outside the manager is
detected as an external change, and the apply stops without overwriting it.

| Label in the page | Key | Allowed values | Default | Notes |
| --- | --- | --- | --- | --- |
| Message size limit (bytes) | `mail.message_size_limit` | whole number | `10240000` | Largest single message in bytes; `0` means no limit. |
| Mailbox size limit (bytes) | `mail.mailbox_size_limit` | whole number | `0` | Default mailbox size in bytes; `0` means unlimited. |
| Outgoing mail relay (smarthost) | `relay.default_host` | host, `host:port`, `[host]`, `[host]:port` | empty | See [Outgoing mail relay](#outgoing-mail-relay). |
| TLS security level | `tls.level` | `modern`, `intermediate` | `modern` | Cipher profile; `intermediate` accepts a wider set of ciphers for older clients. |
| Sender spoofing protection | `security.sender_spoof_protection.enabled` | on, off | off | Rejects mail from an authenticated user whose sender address is not one of the user's own addresses or aliases. DMS documents a limitation for plus addresses while it is on. |
| Domains excluded from SRS | `forwarding.srs.exclude_domains` | list of lowercase domain names | empty | See [Forwarded mail (SRS)](#forwarded-mail-srs). |
| Sender addresses SRS rewrites | `forwarding.srs.sender_classes` | `envelope_sender`, `header_sender`, `envelope_sender,header_sender` | `envelope_sender` | See [Forwarded mail (SRS)](#forwarded-mail-srs). |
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

Every setting in this table has the apply class `mail_server_restart`: the Privileged_Executor applies it and restarts
the affected services (see [Make a change take effect](#make-a-change-take-effect)).

### Forwarded mail (SRS)

The SRS switch (`forwarding.srs.enabled`) is on *System → Services*; the settings below are on this page and act only
while it is on. The *Forwarding* group shows the observed SRS state and the *Security* group the ClamAV state, each with a link to its row there; a state that cannot be read shows as *Unknown* with the reason. With SRS on, the mail server rewrites the envelope sender of mail it forwards to an external address, so the SPF check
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

The settings with the apply class `mail_server_restart` in the group *Reports* control the reports the mail server
mails to an administrator and the rotation of its own service logs.

- Addresses: every address is one lowercase e-mail address of at most 254 characters. The local part starts with a
  letter or digit and has no `%`, quote, space or `$`. The domain follows the domain rule of the manager.
- Recipient lists (*Mail log summary recipients*, *Logwatch report recipients*): at most 10 different addresses, at most
  256 characters in total. The manager writes the list with a comma between the addresses, which the mail server takes
  as one argument. A semicolon or a space never reaches the value file: an item with one is refused.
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

Both are edited on *Anti-Spam*. Greylisting delays the first message of an unknown sender; the sender's mail server must try again. Automatic spam
learning is off by default, because the mail server learns into one database shared by all mailboxes. Both are
functions of Rspamd: the change is refused while the Rspamd service is disabled. Neither can be read back from the
running mail server, so an applied change stays [Unknown](#adoption-states).

### Host name check, its score and marking spam as read

These three are edited on *Anti-Spam → Filtering* and are not listed on this page. `spam.hfilter.enabled` (default on)
makes Rspamd add score to mail from servers whose host name cannot be resolved; `spam.hfilter.hostname_unknown_score`
sets that score as a whole number from 0 to 20 (default 6; negative values are not accepted). `spam.mark_as_read.enabled`
(default off) delivers mail flagged as spam already marked as read. Applying any of them restarts Rspamd, as for the
other Rspamd settings. They count as effective only when the executor reads the configuration file or the compiled Sieve
script back with the service running; that is a configuration reading, not a scored or filed message.

### Reverse DNS check of senders

`smtp.reject_unknown_client_hostname.enabled` (default off) is edited on *Anti-Spam → Postscreen* and is not listed on this page.
When on, Postfix defers mail from servers whose IP address has no valid reverse DNS name. It works without Rspamd. Applying it
changes one Postfix parameter and reloads Postfix and Dovecot, with no service restart. It counts as effective only when the
executor reads `dms_smtpd_sender_restrictions` back from the running Postfix; that is a configuration reading, not a refused message.

## What the page shows

Each setting shows its states separately. Nothing is derived from another state.

| State | Meaning |
| --- | --- |
| Saved | The value you staged or applied in the manager. |
| Written | The value in the value file. A file that is missing means the mail server default applies. |
| Running | The value read from the running mail server. *Unknown* if the measurement failed or if the mail server does not show this value (the page says which). |

The settings of one topic (today Delivery, Security, Forwarding and Reports) form one option area; a setting you cannot change is shown without a control. Its settings sit side by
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

Stage the change, review it and apply it on the *Changes* page. The review lists the part *Start settings* and
expects an interruption of the mail services. Start settings can be applied in one package together with other
changes.

The Privileged_Executor validates the staged values, installs the value files, calls the wrapper of the affected
settings group and restarts the affected services. No command is needed on the host and the container is not
recreated. The executor then reads the running state of the service. A setting counts as effective only when that
observation shows the written value, never because the file was written.

### Adoption states

| State | Meaning |
| --- | --- |
| Effective | The running mail server shows the written value. The page names what the observation covers, for example the largest message the SMTP service announces. |
| Unknown | The running mail server does not confirm the written value. The page shows *adoption not confirmed* with the reason: the value is not confirmed yet, the running mail server could not be read, or it shows no value for this setting (for example the announced size for a message size limit of `0`, which carries no number). The manager can neither confirm nor refute the adoption, so the value is never marked as effective. |

### While the manager is writing

While the manager writes, the API reports `writing: true` and the page does not judge the adoption. The time shown for
the write is the time it finished, never its start, so an observation that started earlier is not counted.

## Reset to the default

*Reset to DMS default* stages the removal of the value file. After the apply, the written state is *file missing*
(`never_set`), and the mail server default applies once the executor has applied the removal. A reset is possible only for a
setting that has a stored value and is not fixed by the setup. Staging through the API sends `reset_to_default` for
the key.

## Services you cannot change

The page lists only settings you can change. These service switches are not offered:

| Service | Reason |
| --- | --- |
| Rspamd, OpenDMARC, SPF policy, Amavis, SpamAssassin | Fixed by the setup. The function profile of the mail server does not change here. |
| IMAP | Fixed. The quota query and the health check use it. |
| OpenDKIM and the DKIM signing engine | Unsupported. The manager does not manage OpenDKIM keys. |
| POP3, ManageSieve | Switchable, off by default. Compose publishes port 995 (POP3S) and port 4190 (ManageSieve, STARTTLS); port 110 is not published. Applying a switch restarts Dovecot, so open IMAP sessions reconnect. An installation with its own copy of the Compose file must add both port lines. |
| Fail2ban | Unsupported. Compose does not grant the container right it needs. |
| Fetchmail, Getmail | Unsupported. The manager does not manage their configuration files. |

Host name, mail domain, postmaster and TLS are fixed by the wizard, see [Getting started](../getting-started/quick-start.md).

## Debug log

For the manager log lines and the log level, see [Troubleshooting](../troubleshooting.md#read-the-manager-log).
