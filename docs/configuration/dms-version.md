# DMS version

The DMS release belongs to the manager release. The manager checks it against the running mail server with protocol
probes. Without a confirmed version the manager does not write to DMS.

## Where the version comes from

The DMS release, its image digest and the config root are part of the manager release (`app/adapters/dms_release.json`).
`docker/docker-compose.yml` pins the mail server image to exactly that version and digest, and a policy test enforces
it. You enter nothing for it.

The variables `DMS_MANAGER_DMS_VERSION` and `DMS_MANAGER_DMS_IMAGE_DIGEST` are optional overrides for deployments that
run a different image. They are operating parameters, not DMS settings, and the GUI does not manage them. Only
reviewed pairs are accepted; for `17.0.0` this is the digest pinned in `docker/docker-compose.yml`. The probe host and
the managed directory are listed in [Environment variables](environment.md#dms-connection).

## What is checked

- The pair of version and digest is a reviewed combination.
- IMAP `CAPABILITY` contains `IMAP4rev1`, and SMTP `EHLO` offers `starttls`, `size` and `8bitmime`. The probes send no
  credentials.
- The result is cached for 60 seconds and then checked again. A probe that could not reach DMS, for example while the
  mail server starts after a recreate, is repeated after 2, 5 and then every 10 seconds.
- While the version is unconfirmed, the background check of the mail server configuration is repeated after 3, 5, 10
  and then every 30 seconds, and the Dashboard updates by itself once the version is confirmed. No page reload is needed.

## Without a confirmed version

| Situation | Effect |
| --- | --- |
| `DMS_MANAGER_DMS_VERSION` is set to a release without a reviewed adapter | The manager selects no adapter: it neither reads nor writes DMS and reports no capability. The GUI stays reachable and shows the reason. Without the variable the shipped release is used. |
| The digest is missing, the pair is not a reviewed combination or the probes disagree | The version stays unconfirmed and every write to DMS is locked. Reading keeps working. |

The cause is in the `reason` field of `/api/v1/system/status` and `/api/v1/compatibility`, and therefore visible in the
GUI. Only DMS 17.0.0 has a reviewed adapter.

!!! note "The probes show plausibility, not the release"
    A wrong declaration for an image that behaves the same way is not detected, and the declaration is not bound to the
    identity of the running container.
