# Anti-Spam and logs
## Anti-Spam
The *Anti-Spam* page shows the Rspamd statistics and stages the spam settings.
| Setting | Meaning |
| --- | --- |
| `spam.greylisting.enabled` | Greylisting of unknown senders by the spam filter. |
| `spam.learning.auto.enabled` | Automatic spam learning. Off initially, because the mail server learns into one database shared by all mailboxes. |
| `dkim.signing.engine` | The component that signs outgoing mail with DKIM: OpenDKIM or Rspamd. The chosen engine needs its service enabled. |
| `services.<name>.enabled` | Desired state of a mail server service. |
These settings need a restart of the mail server container; see
[Settings that need a restart](changes-and-drift.md#settings-that-need-a-restart). A setting that depends on another
one, such as DKIM signing with Rspamd, is refused until its service is enabled. The spam statistics need the Rspamd
credential, see [Rspamd access](dashboard-metrics.md#rspamd-access).
Training a message as spam or ham and filter rules are not supported: the API answers HTTP 501 `not_supported`.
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
- Search, *Event type* and *Time range* filter on the server, so they cover more than the visible page. Older events
  are on the history pages (100 events per page).
- On the newest page the list updates live through the live update channel of the browser, without reloading and
  without polling. The control shows the state as text: Live, Paused, Reconnecting or Disconnected. Scrolling away from
  the top, opening a row or selecting text pauses the list; *N new events · Show* or the toggle resumes it without
  losing events. After an interrupted connection the list catches up once. The list keeps at most 500 rows; a screen
  reader gets a short summary at most every 15 seconds.
- Reading the log requires the permission to view logs and the Operator role of the adapter, as for the API.
- A missing or unreadable log source is shown as *Unavailable* or *Unreadable*, never as an empty list.
## Services (Preview)
*System → Services (Preview)* is a concept preview of a service overview. Use the dashboard and
`GET /api/v1/services` for the service states.
