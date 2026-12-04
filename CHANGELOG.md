## [Unreleased]

## [0.4.0] - Unreleased
- `New` The mail server start settings (service switches for Postgrey and ClamAV, greylisting, automatic spam learning, message and mailbox size limits) are managed in the GUI. The manager writes them as start files, and a change shows as saved until the mail server container has restarted and the running value confirms it.
- `New` The *Domains* page has a DKIM tab and an SPF tab. DKIM shows the published key with an automatic evaluation and can generate a key in the staging area; SPF builds and checks a record. Lookups run in the background and the page shows the cached result.
- `New` Aliases, forwardings, catch-all and regular-expression aliases have their own creation page.
- `New` Removing a domain stages the removal of its mailboxes, address aliases and catch-all in one step after you type the domain name. The preflight check rejects a change set that removes a domain without them.
- `New` The dashboard hero tiles (System status, Mail flow, Open issues, Mailboxes) are dashboard widgets that you arrange with *Edit dashboard* and *Edit widgets*.
- `New` The login page and the header show the DMS Manager logo.
- `Changed` The version check retries a failed attestation with an exponential backoff.
- `Changed` Status wording and badges follow one vocabulary, "Antispam" is written "Anti-Spam".
- `Changed` The manager database has a new schema. An existing database of an earlier version is refused unchanged and backups of an older schema cannot be restored; see [the release notes](docs/configuration/release-notes.md).
- `Changed` `dms-prepare` refuses an existing session or backup key with a mode other than `0400`, `0600` or `0440` (for example `0644`) and names the `chmod` command. Existing installations with such keys stop at the next `docker compose up` until the mode is corrected; no key is changed or rotated.
- `Changed` `dms-prepare` refuses an existing session or backup key with a mode other than `0400`, `0600` or `0440` (for example `0644`) and names the `chmod` command. Existing installations with such keys stop at the next `docker compose up` until the mode is corrected; no key is changed or rotated.
## [0.2.0] - 2026-12-01
- tbd

<details markdown="1">
<summary>Previous versions...</summary>

## [0.1.0] - 2026-11-29
- `New` Initial release of the project

</details>
