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
| `0` | *Queue empty* badge, all figures `0` | The queue was read completely and holds no messages. |
| *Unknown* | *n/a* instead of numbers, *Unknown* badge | The queue could not be read. This is never shown as `0`. |
| *Unsupported* | *n/a* instead of numbers, *Not supported* badge | This installation has no way to read the queue. |
| Old reading | Numbers with an *Unknown* badge | The last successful reading is older than 90 seconds, so the numbers may no longer be correct. |

While the mail server is not connected, the page does not read the queue. It shows the shared notice with the reason and
the next step instead, and every figure reads *n/a*. The notice is *Mail server not connected* (*Unavailable*), *Mail
server version not confirmed* (*Unknown*, or *Analyzing* while the check runs) or *No adapter for this mail server*
(*Failed*). A queue that cannot be read while the mail server is connected stays the *Unknown* state above, with its
reason next to the badge.

The page updates itself when the live update stream reports a
change. If the stream is interrupted, the page shows that live updates are interrupted, reconnects, and reloads once
after the connection is back; it does not poll in the meantime.

## Messages and personal data

The figures are counts only. The page and the tile show no message content, addresses, host names, queue IDs or
subjects.

## What is deliberately not offered

The page has no controls to delete, retry, hold or release messages. Those actions stay unsupported. Reading the queue
is a separate capability from changing it, and the manager has no proven safe way to change it.

## Availability

On a real DMS the manager reads the queue through the Postfix `showq` socket. The manager runs in the DMS container as a member of
the group `postdrop` and reads the socket in the DMS state directory (`./mailserver/state` at `/var/mail-state`).
With the managed directory set, the socket path `DMS_MANAGER_SHOWQ_SOCKET` defaults to
`/var/mail-state/spool-postfix/public/showq`; set the variable only when your layout differs. The page shows *n/a* with the
*Unknown* badge and the reason while the socket is missing, access is denied or the answer is invalid, never a zero. Without that
variable the page shows *n/a* with the *Not supported* badge. With the simulated adapter, which runs when no managed directory is configured, the page shows demo
data.

The product gate proves the local read with the check `LIFECYCLE.queue-read-as-manager`: it queues a known number of messages in the
running container and passes only when this page, opened by the signed-in manager process (UID 10001), shows exactly that number.

The Compose file mounts the state directory and not the `public` directory below it on purpose. The manager container
usually starts before the mail server. A mount of a path that does not exist yet makes Docker create that path as root
on the host, inside the state that DMS owns. DMS then takes its link-only code path for `spool-postfix` instead of
moving the spool of its image there. The state directory itself is the mount point DMS expects to find empty, so
mounting it leaves the first start the way DMS designed it.
