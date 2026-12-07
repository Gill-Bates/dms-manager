# Dashboard metrics

The dashboard opens with four core cards, the hero cards. Spam rate, the mail traffic chart and the quota table are
optional tiles that are hidden by default. Use *Edit dashboard* to move and resize tiles by dragging them in the grid;
*Edit widgets* lists every widget with one *Add* or *Remove* button, and *Reset layout* restores the default layout. The
hero cards are widgets too: you hide and show them like the optional tiles. Hero cards cannot be moved, and tiles
cannot be moved or resized without a pointer. The dashboard has no separate status header and no production banner.

## When the mail server is not connected
While the mail server is not connected, the dashboard shows one notice below the page heading and no cards or tiles. Title, badge, reason and next step are those of the [connection state](../troubleshooting.md#the-mail-server-is-not-connected). While the notice shows *Analyzing*, the page asks again every five seconds and shows the dashboard once the state is confirmed.
If the mail server is connected but a read fails, the dashboard shows *Unknown* with the reason of that read, not the notice.
## System status

The *System status* card carries the operating state of the mail server as one word with an icon. Its link leads to
the most important next action. The only time on the dashboard that stands for a successful check is the
[last successful check](#last-successful-check).

| State | Meaning |
| --- | --- |
| Healthy | Every required mail service answered a current protocol check. |
| Partially verified | Nothing is proven down, but not every required mail service is confirmed by a current check. |
| Degraded | A required mail service is down or a check failed. |
| Failed | The mail server could not be read or its activation failed. |
| Setup required | The mail server is not set up yet. |
| Verification pending | The onboarding verification has not completed yet. |

## Core cards

Every hero card has the same layout: a head row with icon and title, the main value, one summary line, optional fact
lines. Only System status and Open issues show a status badge with its reason, and only for a state that is not normal; Mailboxes and Mail flow never do. The whole card is one link to the page with the details. A card
shows a value only when its data source works. A number that cannot be shown reads *n/a* while the badge or the summary line carries the state and its reason; a value
still being read shows *Analyzing*. Otherwise it shows *Unavailable* or *Unknown*, never a made-up value or
a green state. A state is never shown by colour alone.

| Card | Shows | Needs |
| --- | --- | --- |
| System status | Operating state, services, last successful check | Service probes; *Unknown* until they succeed |
| Mail flow | Messages in the queue (missing traffic or spam statistics are shown on the Mail traffic panel and the Anti-Spam statistics tab, not on the card) | A readable queue socket, see [Mail queue monitoring](mail-queue.md#availability), and traffic from `mail.log`, which is not supported for DMS 17, see [Mail log access](#mail-log-access) |
| Open issues | Pending changes, differences from the saved configuration, failed checks, near-limit mailboxes, deferred mail | none |
| Mailboxes | Number of mailboxes and domains, aggregated quota warnings | Mailbox management on the real adapter |

### Last successful check

The System status card shows the time of the latest drift check that read the complete DMS state (the check behind the [differences on the *Changes* page](changes-and-drift.md#differences-from-the-saved-configuration)). It is the only time on the dashboard that stands for a successful check.

- *Unknown (never verified)* appears while no complete check exists.
- A later failed or incomplete check does not change the time. The mail server line shows the current state, for example *Degraded* or *Failed*.
- With the simulated adapter the line shows *Not applicable*, because no real DMS is checked.

Missing data appears in a short guidance list below the cards, with a link to the fix.

## Optional tiles

| Tile | Shows | Needs |
| --- | --- | --- |
| Spam rate | Share of spam among scanned messages, last 24 hours | Rspamd statistics, see [Rspamd access](#rspamd-access) |
| Mail traffic – last 24 hours | Inbound and outbound mail over time, with range buttons; for DMS 17 the tile shows *Not supported* with the reason in [Mail log access](#mail-log-access) | Readable `mail.log`, not available for DMS 17 |
| Quota usage per mailbox | Dovecot quota per mailbox | Quota master account, see [First start](../first-start.md#quota-master-account) |
| Services | *All services healthy* with a check icon, or only the services that need attention | Service probes, see [Services tile](#services-tile) |

### Services tile
The tile reads the same service check as *System → Services*. When every checked service is *Active*, it shows one line, *All services healthy*, and a caption such as *12 checked · 3 not observable*. As soon as a service is *Inactive*, or *Unknown* because its check gave no answer or is outdated, the tile lists only those services with their state and reason, core services first, then Rspamd, then the rest. Each entry links to the row of that service in *System → Services*. Services that are disabled or not observable are not errors and are counted in the caption only. When no service has a check, the tile shows *Unknown* instead of *All services healthy*. While the first check runs the tile shows *Analyzing*. A long list scrolls inside the tile.
Quota details also form the *Quota monitoring* section of the *Mailboxes* page. The quota tile and the Mailboxes card
link there. In the quota table, *Used*, *Limit* and *Share* show *Analyzing* while the row is read and *n/a* once it is settled
without a number. A mailbox without a quota limit shows the *Disabled* status with the reason, never *Unknown*.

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
Log access is not supported for DMS 17. After a restart and after a rotation `mail.log` is `root:root 0640`, and the
manager gets neither a DMS modification nor the root group. The Mail traffic tile and the *Logs* page therefore show
*Not supported* with this reason, never *Unknown* and never an empty list. Mail traffic is not counted, and the Mail
flow card names the missing traffic statistics.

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
