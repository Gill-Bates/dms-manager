# Anti-Spam and logs
## Anti-Spam
The *Anti-Spam* page has the tabs *Statistics*, *Filtering*, *Learning* and *Rules*. It shows the Rspamd statistics and stages the spam settings and two service switches.

On the *Filtering* and *Learning* tabs the settings are tiles in two columns (one column on a narrow screen). Switch the tiles you want to change and select *Stage changes* once at the end of the tab: all changed settings are staged together, and settings you did not touch are left alone. If nothing changed, nothing is staged.
| Setting | Meaning |
| --- | --- |
| `spam.greylisting.enabled` | Greylisting of unknown senders by the spam filter. |
| `spam.learning.auto.enabled` | Automatic spam learning. Off initially, because the mail server learns into one database shared by all mailboxes. |
| `services.postgrey.enabled` | The separate Postgrey greylisting service, on the *Filtering* tab. It does not depend on Rspamd. |
| `services.clamav.enabled` | ClamAV virus scanning (tile *Virus scanning*), on the *Filtering* tab. It does not depend on Rspamd. |

All four are start settings: you recreate the mail server container after the apply with
`docker compose up -d --force-recreate mailserver` in the `docker/` directory. A restart is not enough. See
[Mail server settings](mail-server-settings.md) and [Settings that need a restart](changes-and-drift.md#settings-that-need-a-restart).
The two spam settings need the Rspamd service and are refused while it is disabled. The other service switches and the
DKIM signing engine are not set here; the Mail server settings page lists which services can change. The spam statistics need the Rspamd
credential, see [Rspamd access](dashboard-metrics.md#rspamd-access).
The *Rules* tab shows *Allow lists, block lists and scores* and *Filter rules* with the status *Not supported*; it has no controls. Training a message as spam or ham and filter rules are not supported: the API answers HTTP 501 `not_supported`.
## Logs
The *Logs* page shows the DMS log events in the categories SMTP, IMAP, Spam and Security, newest first. It reads the
log directory described in [Mail log access](dashboard-metrics.md#mail-log-access).

- Each event is one row: the time (`HH:mm:ss` in the time zone of your browser), a badge with its type as text
  (Success, Warning, Error or Info), a title and a short detail such as `imap-login · No authentication attempted`.
  A login that ended without any authentication attempt, for example a probe, is Info; only a failed authentication is
  a Warning.
- Open a row to see its details: the full time, the component, the address and the log line itself. A line in a format
  the page does not know is shown as the log line.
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
- A missing or unreadable log source is shown as *Unavailable* or *Unreadable*, never as an empty list.
## Services
*System → Services* shows the services of the mail server with their observed state. A service switch that can be
changed is a start setting and follows the recreate step described in [Mail server settings](mail-server-settings.md).
The page only reads the switches; the row of a changeable service links to the *Anti-Spam* page, where it is staged.
