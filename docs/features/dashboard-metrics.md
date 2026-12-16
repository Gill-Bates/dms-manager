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
| Mail flow | Messages in the queue (missing traffic or spam statistics are shown on the Mail traffic panel and the Anti-Spam statistics tab, not on the card) | A readable queue socket, see [Mail queue monitoring](mail-queue.md#availability), and traffic from a readable `mail.log`, see [Mail log access](#mail-log-access) |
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
| Mail traffic – last 24 hours | Inbound and outbound mail over time, with range buttons | Readable `mail.log` (checked at runtime, see [Mail log access](#mail-log-access)) |
| Quota usage per mailbox | Dovecot quota per mailbox | Quota master account, see [Installation](../getting-started/installation.md#quota-master-account) |
| Services | *All services healthy* with a check icon, or only the services that need attention | Service probes, see [Services tile](#services-tile) |

### Services tile
The tile reads the same service check as the *Services* tab of the *System* page. When every checked service is *Active*, it shows one line, *All services healthy*, and a caption such as *12 checked · 3 not observable*. As soon as a service is *Inactive*, or *Unknown* because its check gave no answer or is outdated, the tile lists only those services with their state and reason, core services first, then Rspamd, then the rest. Each entry links to the row of that service in the *Services* tab of the *System* page. Services that are not observable are not errors and are counted in the caption only; a stopped service is an observed *Inactive* and is listed. When no service has a check, the tile shows *Unknown* instead of *All services healthy*. While the first check runs the tile shows *Analyzing*. A long list scrolls inside the tile.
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
Mail traffic is counted from new `mail.log` lines of DMS: connections (`client=`) as inbound and authenticated
submissions (`sasl_username=`) as outbound. It counts what the log shows, not deliveries. The first read only sets a
baseline, so there is no data before the first measurement. Log rotation is detected and the unread rest of the
rotated file is counted when it is readable.

The manager mounts the log directory read-only (`mailserver/logs`) and checks at runtime whether `mail.log` is readable
for the manager user. DMS 17 creates `mail.log` as `root:root`, `0644` when it is new and `0640` after a restart or a
rotation, so the manager user cannot read it after that without a grant. With the grant in place the group bits show
the ACL mask instead (`0664` was seen for the new file in the gate).
No manual step is needed: on every container start, the root bootstrap (`image-init`) grants the manager user read
access to the log directory with POSIX ACLs. The directory gets a default entry, so a file DMS creates later inherits
the read entry. The former two-container integration gate ran the real grant against DMS 17.0.0 and showed that a reader running as user `10001` kept read access to `mail.log`
and received new lines after a DMS restart (mode `0664` to `0640`, ACL mask lowered to `r--`) and after a rotation.
The named entry for `10001` survived both. Not demonstrated: filesystems other than the one the gate used, other DMS
versions, a read by the production manager container itself, and the unified image. Files already in the directory get the same read
entry, and no DMS file is changed in owner or mode. An ACL mask that already exists is raised to include the read
entry, so other named entries in an existing ACL can gain effective rights.

The bootstrap logs one state for the log directory (`mail log access for the manager` in `docker compose logs`) and does not fail on it, so
the container starts in every state:

| State | Meaning | What you see |
| --- | --- | --- |
| `acl` | Read access granted with ACLs. | Mail traffic and *Logs* show data. |
| `setgid` | The filesystem has no ACL support. The directory was set to group `10001` with the setgid bit instead. | Only files created after the bootstrap ran are readable; a `mail.log` that already exists stays unreadable until DMS recreates it. |
| `unsupported` | The change was refused, for example by the filesystem or because the directory is a symbolic link. | The reason below. |
| `foreign-owner` | The directory belongs to another user, and the bootstrap cannot change it. | The reason below. |
| `not-mounted` | The log directory does not exist in the container. | The reason below. |

In every state without readable `mail.log`, the Mail traffic tile and the *Logs* page show the reason instead of data,
never an empty list, and the chart has a gap for that time. The reason names the ACL requirement: the host filesystem
of `mailserver/logs` must support ACLs, which excludes NFS and CIFS. The access applies to the whole log
directory, see [Security](../security/overview.md#accepted-risks).

### Rspamd access

The spam rate reads the Rspamd controller of DMS. The controller publishes no port and is reachable on the internal
management network only. The root bootstrap generates a read credential on the first start and stores it as
`/srv/manager-secrets/rspamd-controller-password` (host path `manager/secrets`, root-owned, readable for the manager
group). DMS receives only salted password hashes, through a root-owned file in `mailserver/managed` that the bootstrap links as
`mailserver/config/rspamd/custom-commands.conf`. A second, discarded credential protects the privileged controller
actions, so the manager credential can only read statistics. You create nothing by hand. An existing
`rspamd/custom-commands.conf` of your own is never replaced; the statistics then stay unavailable until you set the
controller password yourself and write it to the credential file.

### Stored data

Only metric names, timestamps, counts, gap flags and the data source are stored; no addresses or message content. The
metric store is part of the encrypted management backup, see [Backup & update](backup-restore.md).
