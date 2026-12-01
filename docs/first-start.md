# First start

The first start is two steps: `docker compose up -d`, then the setup wizard in the browser. When the wizard
finishes, the mail server runs and the manager has checked it technically. There is no second command on the host,
no variable to set and no confirmation to tick.

## Start the stack

The image is built from source with the BuildKit secret `release_token` (see the [home page](index.md#quick-start)).
Then start the stack from the `docker/` directory:

```bash
docker compose up -d
```

No mail server file, domain, host name, TLS mode or version is needed for this. The DMS version and its image digest
come with the released manager and are fixed in the Compose file; you never enter them.

- `dms-prepare` is a one-shot job that runs on every `up`. It creates the manager directories, hands them to the
  manager user, links the managed files into the DMS config directory and, on a new installation only, generates the
  session key and the backup key in `manager/secrets` (`session-key`, `backup-key`, mode `0400`) and the quota master
  credential (see [Quota master account](#quota-master-account)). Existing keys and credentials are never overwritten
  or replaced. If keys are missing on an existing installation, the job stops with a message instead of creating new
  ones. The manager mounts `manager/secrets` read-only.
- The manager starts after it and is available on `http://127.0.0.1:8000/`.
- The mail server container starts too, but it cannot run yet: the settings it reads do not exist until the wizard
  has written them.

!!! note "The mail server shows as restarting until the wizard is done"
    `docker compose ps` lists `mailserver` as restarting, and `docker compose logs mailserver` shows it stopping at
    start. That is expected. Docker restarts the container with a growing delay, up to about one minute. Once the
    wizard has written its files, the next restart picks them up and the mail server runs. Nothing needs to be
    started by hand.

!!! danger "Keep the keys"
    Export the recovery package in the wizard (below) or copy `manager/secrets/backup-key` to a place apart from the
    backups. A different key does not decrypt earlier backups. See [Backup & update](features/backup-restore.md).

## Initial administrator

On an empty user table the manager creates the user `admin` and prints a random initial password in the
container log; a restart prints it again until it is changed:

```bash
docker logs dms-manager
```

Sign in at `http://127.0.0.1:8000/`. Until you change the password, only the password change is allowed; API and
administration access stay locked, and you sign in again with the new password. Existing users are never replaced or
reset on a restart.

The password is also kept in `.bootstrap-admin-credentials` (mode `0600`) next to the database until it is changed.
The file is not part of the management backup.

For HTTPS and access beyond localhost, see [Reverse proxy](configuration/reverse-proxy.md).

## Set up the mail server in the browser

On the first page view after the first sign-in, an administrator sees the dialog *New setup detected* with the
question *Do you want to start the setup wizard now?*. *Yes* opens `/ui/setup`. *No* closes the dialog until the next
sign-in or browser session. *Don't ask me again* hides it in this browser for good. While the setup is offered, the
sidebar also has a *Setup* entry, so the wizard stays reachable. Until the wizard has started DMS, the dashboard shows
*Unavailable* because the DMS version is not confirmed and the configuration is not read.

The page *Setup* is a guided page. It is offered only while no DMS configuration exists and no desired state is
confirmed. On an existing installation it does not appear. Only one administrator works on the setup at a time;
another one can take it over after the 30-minute lease ran out, or at once with their password.

1. Identity: FQDN of the mail server, first mail domain, postmaster address (`postmaster@<domain>`) and the
   postmaster password. Placeholder names such as `example.com` or `localhost` are rejected. These values are
   entered here and nowhere else. The password is stored only as a hash.
2. TLS: `self-signed` (local test only), `existing` (your own certificate, checked for chain, host name, validity and
   key) or `external` (you manage TLS, nothing is checked). Only a certificate that a public root trusts counts as
   production ready.
3. Mail server baseline: a read-only step. The manager applies a secure, minimal configuration for the DMS version of
   the release: SMTP, IMAP, TLS and Rspamd spam protection are enabled; optional services (ManageSieve, greylisting,
   automatic spam learning, ClamAV, POP3 and the others) stay disabled. You enable optional features later in
   Settings; nothing needs your acknowledgement here.
4. Recovery package: export the backup key and the recovery data and confirm that you stored them. You cannot
   continue without it.
5. Summary: review, warnings and effects. The one primary action is *Set up and start the mail server*.

The primary action writes the configuration and then shows *Checks in progress...* with a checklist: configuration
written, mail server reachable, TLS and configuration, postmaster authentication. The checks run by themselves in this
order and tick off one after the other; you do not test anything by hand. The page ends on a completion page that
links to the dashboard.

### What the manager writes

The manager writes everything DMS needs into `mailserver/managed` and its neighbours; nobody edits, copies or moves
these files, and Git never contains them:

- One value file per start setting in `mailserver/managed/start/` (for example `OVERRIDE_HOSTNAME`), each holding one
  bare value. The Compose file points DMS at them with fixed `<NAME>__FILE` variables, so the DMS image itself stays
  unchanged, without an entrypoint or command override. The files hold no secrets.
- The postmaster account with the password from the wizard, in `postfix-accounts.cf`. The password you typed is the one
  that logs in.
- For `self-signed`, the certificate and key in `mailserver/certs`.
- The quota master account (see [Quota master account](#quota-master-account)).

DMS reads these files when its container starts. The manager has no Docker socket and does not restart anything: the
restart policy of the mail server does.

### Verification

After the files are written, the page measures the running mail server instead of trusting a checkbox: the SMTP
greeting and host name, the TLS certificate on SMTP and IMAPS, and a login of the postmaster with the wizard
password, which must be accepted, while a wrong password must be refused. Every check is shown as passed, failed or
unknown. A value that cannot be observed stays *Unknown*. The mail server gets a start window of five minutes,
because DMS needs a restart and a start of its own. Inside the window, a missing answer only means the check is
still running and no message appears; after it, a failed or unknown measurement counts as a failure.

Every check shows one of five states: *Pending*, *Checking*, *Passed*, *Action required* or *Failed*. A green tick
means that the check really passed. Only a real error or the end of the start window shows one message with the
failed check, the affected value and what to do. Ports, probe results and `docker compose` hints sit behind *Show
technical details*. *Try again* appears only where a new attempt makes sense, and it starts a new start window. If the
page cannot read the status, it says so instead of showing an endless spinner. The manager stays reachable meanwhile.

!!! note "After a manager restart the postmaster password is asked for again"
    The manager keeps the plaintext postmaster password only in memory, for the login check, and never stores it.
    If the manager restarts before the check succeeded, the setup page asks for the postmaster password again, but only
    once the mail server is reachable and its certificate and configuration passed. The password is used once for a
    fresh login check against the running mail server, with the certificate verified against the host name, and
    dropped right after. The result is shown as its own state: verified only after a successful login;
    refused password, unreachable mail server and a failed check are different messages. Until then the dashboard
    shows *Verification pending* and links to the setup page.

!!! warning "Running is not production ready"
    *Mail server running* means the measured checks passed. *Ready for public production* is a separate statement:
    it needs a publicly trusted certificate and DNS records, which the manager cannot measure from inside the
    stack. Self-signed TLS is never production ready. Set DNS records (MX, SPF, DKIM, DMARC, reverse DNS)
    yourself. The Docker healthcheck only says that a process answers.

Later changes to start parameters go through the normal Change_Set and apply path, not through the setup page.

## Setups of the former two-step flow

Earlier releases needed `tools/activate-dms.sh`, a `dms` Compose profile, a `dms-bootstrap` job and a generated
`mailserver/managed/dms.env`. None of them exists any more, and nothing is converted. If the manager finds
`mailserver/managed/dms.env` or `manager/secrets/.bootstrap-mailbox-credentials` at start, it logs a warning and shows
the finding with its recovery step on the setup page. The step is:

1. In the directory that holds `docker-compose.yml`: `docker compose --profile dms down`, using the old Compose file.
2. Replace `docker-compose.yml` with the one of the current release.
3. Remove the old file: `rm mailserver/managed/dms.env`, or the credentials file named in the finding.
4. `docker compose up -d`, then finish the setup wizard.

Existing mail data stays in `mailserver/mail` and is not touched. Remove no other file.

## Directories and rights

All data are bind mounts below `docker/`, next to the Compose file. The `mailserver/` and `manager/` directories are
excluded from Git.

| Host path below `docker/` | Content |
| --- | --- |
| `mailserver/config` | DMS configuration; the managed files appear in it as links |
| `mailserver/certs` | TLS files; the manager writes the self-signed certificate here |
| `mailserver/mail`, `state`, `logs` | Mailboxes, state, logs |
| `mailserver/managed` | Start value files, accounts and managed files, written by the manager and read-only for DMS |
| `manager/data`, `manager/backups` | Manager database and backups |
| `manager/secrets` | Session and backup key, quota master credential (`quota-master.json`) |

You create nothing by hand. `dms-prepare` creates the manager directories and hands them to uid/gid `10001`.
`mailserver/certs` is owned by `10001:10001` with mode `0755` so that DMS, which reads it as root, can read it; the
private key keeps mode `0600`. `mailserver/managed` is `root:10001` with mode `1775` (sticky), and `dovecot-quotas.cf` in it is a regular file
`root:10001` with mode `0664` that `dms-prepare` creates empty or verifies (see [Quota file](security/overview.md#accepted-risks)).
Files directly in the other directories that belong to another user are corrected; symbolic links and subdirectories are not touched. If a
directory is a symbolic link or a regular file, `dms-prepare` stops with exit code 4 and names the path. A quota file
that is a link, hard-linked or not a regular file is refused (exit code 4) and never replaced; move it away by hand.
On a host with `fs.protected_regular=2`, `root` cannot append to a manager-owned file in `managed/` with `>>`; use
`dd oflag=append conv=notrunc,nocreat` instead.

The manager mounts the DMS config directory **read-only**. DMS runs `user-patches.sh` from it as root, so a writable
mount would let a compromised manager run code in the mail server. `dms-prepare` therefore creates the links
(`<config>/postfix-accounts.cf -> managed/postfix-accounts.cf`, and the same for the other managed files) as root with
`CAP_CHOWN` and no network, and never replaces an existing entry. The job has no ports and no Docker socket. The
manager keeps `cap_drop: ALL`.

## TLS

=== "self-signed"
    The manager creates a key and a certificate with a SAN for the host name of the wizard (365 days) in
    `mailserver/certs`. Mail clients warn about it. Use it for a first start and tests, not in production.
=== "existing"
    Paste the certificate chain (leaf first) and the unencrypted private key into the wizard. The manager checks that
    the key matches the certificate, that no certificate of the chain has expired, that the chain is in order and
    that the host name of the wizard is covered. It then installs `fullchain.pem` (mode `0644`) and `privkey.pem`
    (mode `0600`) in `mailserver/certs` itself; you copy nothing by hand. The database keeps only the fingerprint,
    the trust level and the expiry date, never the key. The start settings point DMS at these files, and DMS reads
    them at its next start.
=== "external"
    An externally managed special case: the manager does not install, check or renew the certificate. You place
    `fullchain.pem` and `privkey.pem` in `mailserver/certs` for the host name of the wizard before the mail server
    starts, and you renew them. The TLS check of the page then judges what DMS presents.
A publicly trusted certificate needs a domain you control and an ACME client of your choice that writes into
`mailserver/certs`.

## Quota master account

Mailbox quota usage is read through the Dovecot master account `dms-manager-quota`. On a new installation
`dms-prepare` generates its random password before the setup wizard runs and stores it in
`manager/secrets/quota-master.json` (owner `root`, group `10001`, mode `0440`): the manager reads it through its
group and can neither replace it nor change its mode. When the wizard activates the configuration, the manager only
installs the matching hash in `dovecot-masters.cf`. It never generates a credential and never changes an existing
master entry that does not match; it stops with an error instead.

`dms-prepare` generates the credential only on a demonstrably new installation: the data, backup, managed and
certificate directories are missing or empty, the DMS config directory holds nothing but the `dms-prepare` links, and
`manager/secrets` holds nothing but the keys and this credential. A credential that already exists and is valid is
kept as it is, also after an interrupted first start. A damaged one (wrong content, owner or mode, a link instead of
a file, or a master entry in `dovecot-masters.cf` that does not match it) stops `dms-prepare` with the message
"Nothing was changed"; restore the file from your recovery copy, or remove it together with the master entry.

The quota query connects to the mail server over the internal network and checks its certificate against the
certificate in `mailserver/certs` (`fullchain.pem`) and the host name you entered in the wizard. Certificate and host
name verification are always on.

A master user can technically open any mailbox. The manager logs in as `<mailbox>*dms-manager-quota` over IMAP with
implicit TLS on port 993 in the internal management network and sends only `CAPABILITY`, `LOGIN`,
`GETQUOTAROOT INBOX` and `LOGOUT`. There is no plain-text fallback.

On an existing installation no credential is generated. The quota section reports "master account not provisioned" until you
create the account and store its credential (password of at least 24 characters):

```bash
PASSWORD="$(openssl rand -base64 33)"
docker compose exec mailserver setup dovecot-master add dms-manager-quota "$PASSWORD"
printf '%s\n' "$PASSWORD" | docker compose run --rm -T dms-prepare python -m app.provisioning quota-master --password-stdin
unset PASSWORD
```

A private CA needs no extra file: its chain is the `fullchain.pem` in `mailserver/certs`. Set
`DMS_MANAGER_QUOTA_TLS_HOSTNAME` only when the certificate carries another name than the one entered in the wizard.

## Restarts and existing installations

| Situation | Behavior |
| --- | --- |
| Empty directories | The wizard is offered; the manager writes the first configuration. |
| Configured installation | Nothing changes on `up` or a restart; the setup is not offered. |
| DMS data without manager configuration | Treated as an existing installation: nothing is written and the setup is not offered. You bring your own TLS. |
| Interrupted setup | The setup is offered again; the manager writes only files that do not exist yet and refuses to replace a different postmaster account or certificate, naming the file. |
| Missing permissions on a directory | `dms-prepare` or the manager stops with a message that names the path and the user. |

`docker compose run --rm dms-prepare python -m app.provisioning installation-state` prints `fresh`, `pending`,
`complete` or `existing`.

### Reset after a failed first start

Only while no DMS data exist (no mailbox used, no mail stored):

```bash
docker compose down
sudo rm -rf docker/mailserver/config docker/mailserver/certs docker/mailserver/managed/start
```

Then run `docker compose up -d` and the wizard again. `mailserver/mail` and `mailserver/state` stay untouched.

## Migrate existing data

Earlier layouts kept the data in Docker named volumes (`dms-manager_manager-data`, `manager-backups`,
`manager-secrets`, `dms-data`, `dms-state`, `dms-logs`, `dms-config`, `dms-tls`) or in `docker/.data/`. The current
layout uses the bind mounts above. There is no migration tool; the repository contains no tested procedure for it
either. Copy by hand, and keep the source until you verified the result.

1. Stop the stack: `docker compose down`. Do not use `-v`.
2. Make a backup of every source volume or directory.
3. Copy each source with its owners, modes and links into its target, for example
   `docker run --rm -v dms-manager_dms-data:/from:ro -v "$PWD/mailserver/mail":/to alpine cp -a /from/. /to/`.
   Targets: `manager-data` to `manager/data`, `manager-backups` to `manager/backups`, `manager-secrets` to
   `manager/secrets`, `dms-data` to `mailserver/mail`, `dms-state` to `mailserver/state`, `dms-logs` to
   `mailserver/logs`, `dms-config` to `mailserver/config`, `dms-tls` to `mailserver/certs`. From `docker/.data/`
   copy the same subdirectories.
4. Compare source and target before the first start (`diff -rq`).

An empty bind directory is no substitute for a volume: a new manager directory with no keys looks like a new
installation only if all directories are empty. If some data exist but a key is missing, the manager stops and names
the file instead of creating a new key, and a new key would not open the old backups. Keep the keys and mailboxes
together. Existing environment keys (`DMS_MANAGER_SESSION_KEY`, `DMS_MANAGER_BACKUP_KEY`) still work and win over the
files in `manager/secrets`. An existing installation gets no setup page. This procedure has not been run against real
volumes.

## Optional security hardening

`docker compose up -d` needs no host command, and nothing below is required. Compose cannot set the mount option
`nosymfollow`, so a default install lets DMS follow a symbolic link placed in `mailserver/managed`. Only a manager
that is already compromised can plant one; see [Accepted risks](security/overview.md#accepted-risks). To remove
this risk, make the directory its own mount point with the option (`D` is the path to
`docker/mailserver/managed`):

```bash
sudo install -d -m 0755 "$D"
sudo mount --bind "$D" "$D"
sudo mount -o remount,bind,nosymfollow,nosuid,nodev "$D"
findmnt -no OPTIONS "$D"   # must contain nosymfollow
```

Add a bind entry with these options to `/etc/fstab` so the mount survives a reboot. DMS sees the mount at its next
container start.

## Readiness in the GUI

The dashboard shows the operating state (*Setup required*, *Not yet production ready* and so on) with the failed and
the unknown facts. It never derives readiness from the Docker healthcheck.

## Known limitations

- Until the wizard has written its files, the mail server container restarts with a growing delay. After the wizard,
  the start can take up to about a minute longer, because Docker waits before the next restart.
- The measurement cannot read the start variables of the running container (the manager has no Docker socket). It
  compares the host name from the SMTP greeting and measures the services; the image version and digest are not
  measured and are listed as *not measured*.
