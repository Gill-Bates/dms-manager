# Dashboard metrics

The dashboard opens with a status header and four core cards. Spam rate, the mail traffic chart and the quota table
are optional tiles that are hidden by default. Use *Edit dashboard* to move and resize tiles and *Edit widgets* to show
or hide them; *Reset layout* hides the optional tiles again.

## Status header

The header shows one of five states, the time the page was last updated and the single most important next action. The page time is the time the page was rendered. It does not say that a check succeeded.

| State | Meaning |
| --- | --- |
| Healthy | DMS is running and every check is verified. |
| Degraded | DMS runs, but a check, a pending change or a drift needs attention. |
| Failed | DMS is unreachable or its activation failed. |
| Setup required | Setup is not complete. |
| Verification pending | Some data is not verified yet, for example service status or traffic. |

The dashboard header carries the readiness state; no page shows a separate readiness banner. The DNS item uses the cached lookup of the mail domain's MX, SPF, DKIM and DMARC records; see [First start](../first-start.md).

## Core cards

A card shows a value only when its data source works. Otherwise it shows *Unavailable* or *Unknown*, never a made-up
value or a green state.

| Card | Shows | Needs |
| --- | --- | --- |
| System status | DMS health, services, last successful check, verification state | Service probes; *Unknown* until they succeed |
| Mail flow | Queue, delivery state and a compact 24 hour traffic figure | A readable queue socket, see [Mail queue monitoring](mail-queue.md#availability), and a readable `mail.log`, see [Mail log access](#mail-log-access) |
| Open issues | Pending changes and differences from the saved configuration, both opening *Changes*, and relevant warnings | none |
| Mailboxes | Number of mailboxes and domains, aggregated quota warnings | Mailbox management on the real adapter |

### Last successful check

The System status card shows the time of the latest drift check that read the complete DMS state (the check behind the [differences on the *Changes* page](changes-and-drift.md#differences-from-the-saved-configuration)). It is the only time on the dashboard that stands for a successful check.

- *Never verified* appears while no complete check exists.
- A later failed or incomplete check does not change the time. The mail server line shows the current state, for example *Degraded* or *Failed*.
- With the simulated adapter the line shows *Not applicable*, because no real DMS is checked.

Missing data appears in a short guidance list below the cards, with a link to the fix.

## Optional tiles

| Tile | Shows | Needs |
| --- | --- | --- |
| Spam rate | Share of spam among scanned messages, last 24 hours | Rspamd statistics, see [Rspamd access](#rspamd-access) |
| Mail traffic – last 24 hours | Inbound and outbound mail over time, with range buttons | Readable `mail.log` |
| Quota usage per mailbox | Dovecot quota per mailbox | Quota master account, see [First start](../first-start.md#quota-master-account) |

Quota details also form the *Quota monitoring* section of the *Mailboxes* page. The quota tile and the Mailboxes card
link there.

With the simulated adapter, which runs when no managed directory is configured, the dashboard shows demo data.

## Time ranges

The time-series tiles offer these ranges. The API serves the same data at
`GET /api/v1/metrics/timeseries?metric=<name>&range=<range>`.

| Range | Resolution |
| --- | --- |
| 24 h | 5 minutes |
| 7 d | 15 minutes |
| 30 d | 1 hour |
| 90 d | 6 hours |
| 1 y | 1 day |

Timestamps are UTC with `Z`. By default the manager keeps measurements at 5-minute resolution for 30 days and hourly and daily
aggregates for 366 days. The settings `metrics.retention.raw_days` (30 to 366) and `metrics.retention.aggregate_days`
(366 to 1830) change this; they apply at the next hourly maintenance. The simulated adapter has no stored history and serves only the 24-hour range.

## Gaps and partial data

- A missing measurement is a gap (`gap: true`, `value: null`), never a zero. Charts do not draw a line across a gap.
- A point with incomplete coverage is marked as partial and shows its coverage (valid of expected measurements) in the
  tooltip.
- A point built from more than one data source is marked as mixed. Sources are never added together.
- If the current data source is unavailable, the time-series API returns *Unavailable* without points, even when older points are stored; the tile follows the same availability.

## Operator notes

### Mail log access

Mail traffic is counted from new `mail.log` lines of DMS: connections (`client=`) as inbound and authenticated
submissions (`sasl_username=`) as outbound. It counts what the log shows, not deliveries. The first read only sets a
baseline, so there is no data before the first measurement. Log rotation is detected and the unread rest of the
rotated file is counted when it is readable.

The manager mounts the log directory read-only (`mailserver/logs`). It must be readable for the manager user. After a
DMS restart `mail.log` can be readable by `root` only, which leaves a gap in the chart.

### Rspamd access

The spam rate reads the Rspamd controller of DMS. The controller publishes no port and is reachable on the internal
management network only. The `dms-prepare` job generates a read credential on the first start and stores it as
`/srv/manager-secrets/rspamd-controller-password` (host path `manager/secrets`, root-owned, readable for the manager
group). DMS receives only salted password hashes, through a root-owned file in `mailserver/managed` that the job links as
`mailserver/config/rspamd/custom-commands.conf`. A second, discarded credential protects the privileged controller
actions, so the manager credential can only read statistics. You create nothing by hand. An existing
`rspamd/custom-commands.conf` of your own is never replaced; the statistics then stay unavailable until you set the
controller password yourself and write it to the credential file.

### Stored data

Only metric names, timestamps, counts, gap flags and the data source are stored; no addresses or message content. The
metric store is part of the encrypted management backup, see [Backup & update](backup-restore.md).
