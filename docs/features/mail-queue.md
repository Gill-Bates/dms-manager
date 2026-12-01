# Mail queue monitoring

The *Mail queue* page and the *Mail flow* dashboard card show how many messages the mail server has accepted but not
yet delivered. They only read the queue. DMS Manager never changes it.

## Figures

| Figure | Meaning |
| --- | --- |
| Waiting messages | All messages in the queue, counted once per message, not per recipient. |
| Deferred | Delivery failed for now. The mail server retries later. |
| Active | Messages being delivered right now. |
| Hold | Messages held back until someone releases them. Shown only when the count is reliable. |

The figures cover the combined queue. The total includes messages that have just arrived and are not yet sorted.

## State is not direction

*Deferred*, *Active* and *Hold* describe where a message is in the queue. They do not say whether the message is
inbound or outbound. DMS Manager does not tell inbound and outbound messages apart, so it shows no such split.

Greylisting is not part of the queue. A message that the server turns away before accepting it stays with the sending
server and never appears here.

## What the page can show

The page never shows a made-up value. Each reading is one of four states:

| State | What you see | Meaning |
| --- | --- | --- |
| `0` | *Queue empty*, all figures `0` | The queue was read completely and holds no messages. |
| *Unknown* | *Unknown* instead of numbers, with a reason | The queue could not be read, for example because the socket is missing, refused access, timed out or answered incompletely. This is never shown as `0`. |
| *Unsupported* | *Unsupported* instead of numbers | This installation has no way to read the queue. |
| Outdated | Numbers with an *Outdated* badge | The last successful reading is older than 90 seconds, so the numbers may no longer be correct. |

Below the figures the page shows the time of the last successful measurement. The page refreshes itself every 30
seconds.

## Messages and personal data

The figures are counts only. The page and the tile show no message content, addresses, host names, queue IDs or
subjects.

## What is deliberately not offered

The page has no controls to delete, retry, hold or release messages. Those actions stay unsupported. Reading the queue
is a separate capability from changing it, and the manager has no proven safe way to change it.

## Availability

On a real DMS the manager reads the queue through the Postfix `showq` socket. The shipped Compose files give the manager
the group `postdrop` and a read-only mount of the Postfix `public` directory, and set
`DMS_MANAGER_SHOWQ_SOCKET`. The page shows *Unknown* while the socket is missing, access is denied or the answer is
invalid, never a zero. Without the variable the page shows
*Unsupported*. With the simulated adapter, which runs when no managed directory is configured, the page shows demo
data.
