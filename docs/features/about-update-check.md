# About and update check

The *About* page lists the running DMS Manager version and tells you whether a newer release exists. Every signed-in
role can open it. The page is read-only.

## What the page shows

| Panel | Content |
| --- | --- |
| Application | Manager version, build and a link to the source repository. |
| Manager update check | Whether a newer DMS Manager release exists, with the latest version and a link to its release page. |
| DMS releases | The DMS release shipped with this manager and the latest published DMS release. For information only. |

## Update check states

The check never reports *Correct* without a successful answer from GitHub.

| State | When | Meaning |
| --- | --- | --- |
| Analyzing | The first check has not finished yet. | The page refreshes itself. |
| Unknown | The check failed, or no release can be compared. | The reason is shown. It does not mean the manager is up to date. |
| Correct | The latest release equals the running version. | No newer release is published. |
| Action required | A newer manager release exists. | See the release page for the changes. |
| Information | A newer DMS release exists. | See below. |

The page stops waiting after a few refreshes and shows *Unknown* with the reason.
Until a GitHub Release exists for the manager, GitHub answers 404 and the manager result is *Unknown* with the reason
that no release has been published yet. Tag releases publish one automatically.

## DMS result is information only

A newer DMS release is shown for information. It does not mean that an upgrade is safe for your setup. The manager
ships a tested DMS release. Follow [DMS version](../configuration/dms-version.md) to change it.

## Outbound request

The manager sends one HTTPS `GET` per check and subject to `api.github.com`, with a fixed repository path for the
manager and for DMS, each ending in `releases/latest`. The request carries only an `Accept` header and a
`User-Agent` with the manager version. It sends no project data, no credentials and no address from your setup, and
the target cannot be configured. The request has a 5 second timeout, follows at most three redirects, only on `api.github.com`, and reads at most 256 KiB.
The result is cached for 24 hours and refreshed in the background after the setup wizard is complete. A failed check
is retried after one hour. If GitHub limits requests (HTTP 403 or 429), no request is sent until the wait that GitHub
names is over, or for one hour if it names none. Opening the page never starts a request. Outbound HTTPS access to `api.github.com` is
needed; without it the result stays *Unknown* and the manager keeps running.
