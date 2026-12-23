# Anti-Spam and logs
## Anti-Spam
The *Anti-Spam* page has the tabs *Statistics*, *Filtering*, *Learning*, *Postscreen* and *Rules*. It shows the Rspamd statistics and stages the spam settings. The service switches for Postgrey, ClamAV and SRS (sender rewriting of forwarded mail) are on *System → Services*. The greylisting setting shows the observed state of Postgrey, and the page links to the Postgrey and Rspamd rows there.

While the mail server is not connected, its version is not confirmed or no adapter fits, the page shows the shared notice of the connection (title, badge, the reason from the readiness check and the link to the next step) instead of service states and the *Rules* tab. *Stage changes* and the switches are disabled with that reason, and the server refuses a change posted anyway. Statistics from the manager's own metric history stay visible.

On the *Filtering*, *Learning* and *Postscreen* tabs the settings are tiles in two columns (one column on a narrow screen). Switch the tiles you want to change and select *Stage changes* once at the end of the tab: all changed settings are staged together, and settings you did not touch are left alone. If nothing changed, nothing is staged.
| Setting | Meaning |
| --- | --- |
| `spam.greylisting.enabled` | Greylisting of unknown senders by the spam filter. |
| `spam.learning.auto.enabled` | Automatic spam learning. Off initially, because the mail server learns into one database shared by all mailboxes. |
| `spam.hfilter.enabled` | On *Filtering*. Adds spam score to mail from servers whose host name cannot be resolved or looks forged (the Rspamd host name filter). On by default. |
| `spam.hfilter.hostname_unknown_score` | On *Filtering*. The score for a server whose host name cannot be resolved: a whole number from 0 to 20, default 6. A higher score makes such mail count as spam sooner, and it lands in Junk while *Move spam to Junk folder* is on. The field is only editable while the host name check is on. |
| `spam.move_to_junk.enabled` | On *Filtering*. Mail marked as spam is delivered into the Junk folder instead of the inbox. On by default. |
| `spam.mark_as_read.enabled` | On *Filtering*. Mail the spam filter marks as spam arrives already read, so it does not show in unread counts and is easier to overlook. Off by default. |
| `spam.check_authenticated.enabled` | On *Filtering*. Also checks mail from authenticated senders, which can mark mail from your own users as spam. Off by default. |
| `smtp.dnsbl.enabled` | On *Postscreen*. Connecting servers are checked against DNS block lists and listed ones are rejected. Off by default. |
| `smtp.reject_unknown_client_hostname.enabled` | On *Postscreen*. Mail from a server whose IP address has no valid reverse DNS name is deferred, so its sender has to retry later. Applies at the Postfix sender check, independent of Rspamd. Off by default; the *Host name check* on *Filtering* is the softer alternative. |
| `smtp.postscreen.action` | On *Postscreen*. What the SMTP pre-screen does with a client that fails its tests: `enforce` rejects the mail, `drop` ends the connection at once, `ignore` only logs the failure and lets the mail through. Default `enforce`. |

With `ignore`, block lists have no effect: the pre-screen does not act on them, so `smtp.dnsbl.enabled` changes nothing.
The tab shows a note when `ignore` is the selected value. *Filtering* shows a note when Rspamd greylisting and Postgrey are both on: the mail server allows it, but first-contact mail is then delayed twice.

All of them are start settings: the executor applies them and restarts the affected services (the three filtering settings above restart Rspamd), and each counts as
effective only when the running mail server confirms it. The host name filter and its score are confirmed from the Rspamd configuration file while Rspamd runs, not from a scored message. See
[Mail server settings](mail-server-settings.md) and [Start settings](changes-and-drift.md#start-settings).
The spam settings on *Filtering* and *Learning* that depend on Rspamd (greylisting, the host name check and its score, learning, checking authenticated senders) are refused while it is disabled. The *Postscreen* tab runs in Postfix and stays available without Rspamd. The service switches are on *System → Services*; the
DKIM signing engine are not set here; the Mail server settings page lists which services can change. The spam statistics need the Rspamd
credential, see [Rspamd access](dashboard-metrics.md#rspamd-access).
## Rules: allow lists, block lists and training

The *Rules* tab holds two lists, the allow list and the block list, and the manual training. Both functions stay
*Not supported* until they are verified on the running mail server. While they are not, the tab shows that status with
the reason, has no controls, and the API answers HTTP 501 `not_supported` without running anything.

Each list has entries of three types and one score:

- *sender*: one address such as `user@example.org`.
- *domain*: one domain such as `example.org`.
- *ip*: one IP address or a CIDR network without host bits, such as `192.0.2.7` or `192.0.2.0/24`.

The score of a list is added to every message that matches one of its entries. It is a number from -50 to 50. Use a
negative score on the allow list and a positive score on the block list. The default scores are -10 and 10. The
thresholds of the spam actions (reject, add header and so on) are not changed here. Entries are stored in lowercase, an
entry cannot appear twice in a list, and the two lists hold at most 1000 entries together. Regular expressions are not
supported.

The table *Active filter entries* is the list of filter rules: one row per entry with its list, type, score and
whether Rspamd's running configuration shows the entry's symbol (*Yes*, *No*, or *Unknown* when that cannot be
observed). Only an administrator sees the forms to save the scores, add an entry and remove selected entries. Each
change replaces both lists in one step. The change is applied by the privileged executor, which validates the entries
again, writes the map files and reloads Rspamd; the manager never writes them. The change counts as applied only when
Rspamd shows the symbols afterwards. Otherwise the notice says that the effect is unknown.

*Manual training* teaches the spam filter one message as spam or as ham (not spam). Paste the complete message with
its headers, at most 256 KiB in the form (1 MiB through the API), and choose the verdict. An operator or an
administrator can train. The learning database is shared by all mailboxes of the server, so a wrong verdict affects
everyone. The manager does not read a mailbox, does not keep the message and records only the verdict in the audit log,
never the message or an entry of a list.

The API offers the same functions: `GET /spam/rules` and `PUT /spam/rules` read and replace the lists,
`GET /filter-rules` returns the active entries, and `POST /spam/training` with a `message` and a `verdict` of `spam` or
`ham` trains one message. An invalid entry answers HTTP 422 `invalid_parameter`. See the interactive API description for
the schemas.

## Logs
The *Logs* page shows the DMS log events in the categories SMTP, IMAP, Spam and Security, newest first. It reads the
log directory described in [Mail log access](dashboard-metrics.md#mail-log-access). The manager checks at runtime
whether `mail.log` is readable. The root bootstrap grants that read access automatically; while it is not readable, for
example on a filesystem without ACL support, the page shows the reason instead of an empty list.

- Each event is one row: the time (`HH:mm:ss` in the time zone of your browser), a badge with its type as text
  (Success, Warning, Error or Info), a title, the component and the client IP when the line has one. On a wide screen
  the row is one line and long values are shortened with an ellipsis; on a narrow screen it shows the time, the badge
  and the title only.
  A login that ended without any authentication attempt, for example a probe, is Info; only a failed authentication is
  a Warning.
- Open a row to see its details: the full time, the event, the detail such as `imap-login · No authentication
  attempted`, the component, the address, the client and the log line itself. The country and network of the client IP
  are shown once, next to the client. A line without a client IP shows them next to the IPs in the log line. A line in a
  format the page does not know is shown as the log line.
- Secrets in log lines, such as passwords, `AUTH` values and `Authorization` headers, are masked on the server before
  anything is shown.
- Search, *Event type* and *Time range* filter on the server, so they cover more than the visible page. There is no
  Search button: a changed selection applies at once, and typing applies about 0.3 seconds after the last keystroke.
  The search matches the typed text anywhere in the masked log line, ignoring case; special characters are literal and
  spaces at the start and end are ignored. Older events are on the history pages (100 events per page).
- On the newest page the list updates live through the live update channel of the browser, without reloading and
  without polling. The control shows the state as text: Live, Paused, Reconnecting or Disconnected. Scrolling away from
  the top, opening a row or selecting text pauses the list; *N new events · Show* or the toggle resumes it without
  losing events. After an interrupted connection the list catches up once. The list keeps at most 500 rows; a screen
  reader gets a short summary at most every 15 seconds.
- Reading the log requires the permission to view logs and the Operator role of the adapter, as for the API.
- Without log access the adapter genuinely lacks, the page shows *Not supported* with its reason. A missing or unreadable log source of a connected mail server is shown as *Unknown* with its reason. None of them is shown as an empty list.
- While the mail server is not connected, its version is not confirmed or no adapter fits, the page does not read the log. It shows the shared notice of the connection (for example *Mail server not connected* with *Unavailable*), the reason from the readiness check and the link to the next step.

## Services

The *Services* tab of the *System* page lists SMTP, Submission and the service switches of the mail server in a table with the columns
*Service*, *Running*, *Last check*, *Details* and *Switch*. A line above the table counts the rows per state: *Active*,
*Inactive* and *Unknown*, plus *Analyzing* while the first check of a service is still running.

| Column | Shows |
| --- | --- |
| Running | The result of a check in the running container: *Active*, *Inactive*, *Unknown* or *Analyzing*. |
| Last check | How long ago the check ran (seconds, minutes or hours). *No check yet* before the first result; *n/a* for a service without a runtime check (the cause is under *Details*). |
| Switch | A switch for a changeable service (Postgrey, ClamAV, POP3, ManageSieve) when you may stage changes and the mail server is connected; flipping it stages the change at once. Every other row names why it has no switch. |
| Details | The cause of the state, the value written to the start files, the default, who can change the switch and whether a change is staged. |

Each row has the anchor `#service-<name>`, for example `#service-imap`; the dashboard Services widget links to it. While the mail server is not connected, its version is not confirmed or no adapter fits, the page shows the shared notice of the connection instead of the table, and the *System* page shows the same state in *DMS version*, *Compatibility*, *Configuration writes* and *Service health*. While the first read is outstanding all of them show *Analyzing*.

A check that failed, is older than 2 minutes or is missing reads *Unknown*; the page never keeps the last *Active*
value. SMTP, Submission, IMAP and Rspamd are checked over the network. ClamAV, Postgrey, OpenDKIM, OpenDMARC, Amavis,
Fail2ban, Fetchmail and Getmail show the state Supervisord reports for their program in the container: a running program
is *Active*, a stopped, exited or failed one is *Inactive* (the cause names the Supervisord state), and an answer that
cannot be read is *Unknown*. A switch that is turned off therefore shows the observed state, normally *Inactive*, not a
state taken from the start files. POP3, ManageSieve, SpamAssassin and the SPF policy service are not programs of their
own (Dovecot, Amavis and Postfix run them): they show *Unknown* with the cause *Not observable* under *Details*.

The table updates when the mail server pushes a change of a service state over the live connection (server-sent
events). It starts no timer to poll. After the connection was lost and restored, the table reloads once. While the
browser tab is hidden, updates wait until it is visible.

A service switch that can be changed is a start setting and is applied as described in
[Mail server settings](mail-server-settings.md). Flipping a switch in the *Switch* column stages the change (see [Changes](changes-and-drift.md)); it takes effect after you apply the
change set. Users who may not stage changes see the reason instead of a switch.
