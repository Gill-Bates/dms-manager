# First start

The first start is two steps: `docker compose up -d`, then the setup wizard in the browser. When the wizard
finishes, the mail server runs and the manager has checked it technically. There is no second command on the host,
no variable to set and no confirmation to tick.

## Start the stack

Start the stack from the `docker/` directory. The Compose file uses the image `docker.cirrio.de/dms-manager:latest`; to
build it yourself, see [Build the image](#build-the-image).

```bash
docker compose up -d
```

No mail server file, domain, host name, TLS mode or version is needed for this. The DMS version and its image digest
come with the released manager and are fixed in the Compose file; you never enter them.

- The container is one image with DMS, the manager and a small root executor. Its start script (`image-init`) runs on
  every start as root. It creates the manager directories, hands them to the manager user and, on a new installation
  only, generates the session key and the backup key in `manager/secrets` (`session-key`, `backup-key`), the quota
  master credential (see [Quota master account](#quota-master-account)) and the Rspamd controller credential (see
  [Rspamd access](features/dashboard-metrics.md#rspamd-access)). The keys belong to `root` and the manager group with
  mode `0440`: the manager reads them and can neither replace nor rewrite them. Existing keys and credentials are never
  overwritten or replaced; an existing key is accepted only with exactly that owner and mode. Any other mode or owner
  stops the start with the path and the command
  `chown 0:10001 <file> && chmod 0440 <file>`; the script never changes the file itself. `chmod` does not undo an
  exposure: if others could read the key, rotate it only with a recovery plan, because a rotated backup key cannot
  decrypt older backups. If keys are missing on an existing installation, the start stops and creates no new ones until
  you restore them.
- The manager starts after it and is available on `http://127.0.0.1:8000/`. Only the loopback address publishes the
  manager port; the image listens on all interfaces inside the container.
- DMS does not start yet: the settings it reads do not exist until the wizard has written them. The wizard's last step
  asks the executor to start it. Until the executor reports DMS as running, the wizard shows *Starting Mail Server*;
  then it runs its checks.

The wizard has six steps in this order: Administrator (the account you are signed in with), Mail server identity,
TLS certificate, Recovery package, Summary and Confirmed. The manager and DMS come from one image, so the wizard does
not ask for a DMS version. The activation still checks the declared DMS version and image digest against this release
before it writes any start file, and stops with both values named when they differ. The secure minimal mail server configuration is applied without a choice and is
not a wizard step.

!!! note "DMS runs only after the wizard"
    `docker compose ps` reports the container as healthy as soon as the manager answers. The mail ports stay closed
    until the wizard has finished and DMS has started inside the container. Run no command other than
    `docker compose up -d` for this.

Later changes are staged and applied on the Changes page, not through the setup page, see [Changes and drift](features/changes-and-drift.md).

## Initial administrator

On an empty user table the manager creates the user `admin` and prints a random initial password to the container
output; every start prints it again until it is changed:

```bash
docker logs dms-manager
```

Sign in at `http://127.0.0.1:8000/`. Until you change the password, only the password change is allowed; API and
administration access stay locked (`password_change_required`), and you sign in again with the new password. Existing
users are never replaced or reset on a restart.

The password is also kept in `.bootstrap-admin-credentials` (mode `0600`) in the manager data directory until it is
changed. The file is not part of the management backup.

Lines already written stay in the container log until log rotation or a container recreate. After the change, the
old password is invalid.

For HTTPS and access beyond localhost, see [Reverse proxy](configuration/reverse-proxy.md).

## Build the image

The Dockerfile pins private libraries in `uv.lock`. The build needs the BuildKit secret `release_token`, a token with
read access to the private `python-libraries` repository. Without it the build stops with a message naming the
secret. The token never lands in an image layer; pass it from an environment variable and never write it into a
file of the repository:

```bash
export RELEASE_TOKEN=<token>
docker build --secret id=release_token,env=RELEASE_TOKEN -f docker/Dockerfile -t dms-manager:local .
```

In Compose, declare a top-level `secrets` entry `release_token` with `environment: RELEASE_TOKEN` and list
`release_token` under `build.secrets` of the service.

## Directories and rights

All data are bind mounts below `docker/`, next to the Compose file. The `mailserver/` and `manager/` directories are
excluded from Git.

| Host path below `docker/` | Content |
| --- | --- |
| `mailserver/config` | DMS configuration |
| `mailserver/certs` | TLS files; the executor installs the certificate and key here |
| `mailserver/mail`, `state`, `logs` | Mailboxes, state, logs; the manager reads `logs` and the Postfix queue socket in `state` |
| `mailserver/managed` | Start value files, accounts and managed files, written by the manager and the executor, read by DMS |
| `manager/data`, `manager/backups` | Manager database and backups |
| `manager/secrets` | Session and backup key, quota master credential (`quota-master.json`), Rspamd controller credential (`rspamd-controller-password`) |

You create nothing by hand. `image-init` creates the manager directories and hands them to uid/gid `10001`.
`mailserver/certs` is owned by `root` with mode `0755`; the executor installs the private key there as `root` with mode
`0400`. `mailserver/managed` is `root:10001` with mode `1775` (sticky), and `dovecot-quotas.cf` in it is a regular file
`root:10001` with mode `0640` that the start script creates empty or verifies (see [Quota file](security/overview.md#accepted-risks)).
Files directly in the other directories that belong to another user are corrected; symbolic links and subdirectories are not touched. If a
directory is a symbolic link or a regular file, the start script stops and names the path. A quota file
that is a link, hard-linked or not a regular file is refused and never replaced; move it away by hand.
On a host with `fs.protected_regular=2`, `root` cannot append to a manager-owned file in `managed/` with `>>`; use
`dd oflag=append conv=notrunc,nocreat` instead.

The manager has no write access to the DMS config directory in this model: the executor, which runs as root, installs
managed files for DMS. Compose mounts no Docker socket and drops all capabilities except `CHOWN`, `DAC_OVERRIDE`, `SETUID`, `SETGID`,
`SETPCAP`, `KILL` and `FOWNER`, the set the integration gate measured as the minimum. Without `FOWNER` DMS cannot give
the Postfix `maildrop` directory its mode, and mail that a non-root process hands to `sendmail` (Sieve redirects and
vacation replies) is not accepted.

## TLS

=== "self-signed"
    The manager creates a key and a certificate with a SAN for the host name of the wizard (365 days); the executor
    installs them in `mailserver/certs`. Mail clients warn about it. Use it for a first start and tests, not in production.
=== "existing"
    Paste the certificate chain (leaf first) and the unencrypted private key into the wizard. The manager checks that
    the key matches the certificate, that no certificate of the chain has expired, that the chain is in order and
    that the host name of the wizard is covered. The executor then installs `fullchain.pem` (mode `0644`) and
    `privkey.pem` (`root`, mode `0400`) in `mailserver/certs`; you copy nothing by hand. The database keeps only the fingerprint,
    the trust level and the expiry date, never the key. The start settings point DMS at these files, and DMS reads
    them at its next start.
=== "external"
    An externally managed special case: the manager does not install, check or renew the certificate. You place
    `fullchain.pem` and `privkey.pem` in `mailserver/certs` for the host name of the wizard before the mail server
    starts, and you renew them. The *TLS* column of the Domains page then shows the trust assessed in the setup.
A publicly trusted certificate needs a domain you control and an ACME client of your choice that writes into
`mailserver/certs`.

## Quota master account

Mailbox quota usage is read through the Dovecot master account `dms-manager-quota`. On a new installation
`image-init` generates its random password before the setup wizard runs and stores it in
`manager/secrets/quota-master.json` (owner `root`, group `10001`, mode `0440`): the manager reads it through its
group and can neither replace it nor change its mode. When the wizard activates the configuration, the manager only
installs the matching hash in `dovecot-masters.cf`. It never generates a credential and never changes an existing
master entry that does not match; it stops with an error instead.

`image-init` generates the credential only on a demonstrably new installation: the data, backup, managed and
certificate directories are missing or empty, the DMS config directory holds nothing but the managed links, and
`manager/secrets` holds nothing but the keys and this credential. A credential that already exists and is valid is
kept as it is, also after an interrupted first start. A damaged one (wrong content, owner or mode, a link instead of
a file, or a master entry in `dovecot-masters.cf` that does not match it) stops the start with the message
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
docker compose exec dms-manager setup dovecot-master add dms-manager-quota "$PASSWORD"
printf '%s\n' "$PASSWORD" | docker compose exec -T -w /opt/dms-manager dms-manager /opt/dms-manager/venv/bin/python -m app.provisioning quota-master --password-stdin
unset PASSWORD
```

A private CA needs no extra file: its chain is the `fullchain.pem` in `mailserver/certs`. Set
`DMS_MANAGER_QUOTA_TLS_HOSTNAME` only when the certificate carries another name than the one entered in the wizard.

## Expected messages in the DMS log at the first start
With an empty `mailserver/state`, DMS 17 logs lines like the following once, during its first setup. They are harmless and
come from DMS itself, not from the manager:
```text
chgrp: cannot access '/var/mail-state/spool-postfix/maildrop': No such file or directory
chmod: cannot access '/var/mail-state/spool-postfix/maildrop': No such file or directory
WARN  start-mailserver.sh: File '/tmp/docker-mailserver/postfix-virtual.cf' is missing a final newline - it is not writable, hence it was not fixed - the last line will not be processed!
```
DMS fixes the permissions of the Postfix spool before Postfix has created `maildrop` and `public`; Postfix creates them
right after, and later starts log no such line. The `postfix-virtual.cf` warning is harmless while the file is still
empty: it has no last line to skip. If the `chgrp` or `chmod` lines
come back on a later start, check the owner and mode of `mailserver/state`.
## Restarts and existing installations

| Situation | Behavior |
| --- | --- |
| Empty directories | The wizard is offered; the manager writes the first configuration. |
| Configured installation | Nothing changes on `up` or a restart; the setup is not offered. |
| DMS data without manager configuration | Treated as an existing installation: nothing is written and the setup is not offered. You bring your own TLS. |
| Interrupted setup (`partial`) | The setup is offered again; the manager writes only files that do not exist yet and refuses to replace a different postmaster account or certificate, naming the file. |
| Manager database of an older schema | The manager refuses to start and leaves the database unchanged. See the [release notes](configuration/release-notes.md). |
| Missing permissions on a directory | The start script or the manager stops with a message that names the path and the user. |

`docker compose exec -w /opt/dms-manager dms-manager /opt/dms-manager/venv/bin/python -m app.provisioning installation-state` prints `fresh`, `partial` or
`existing` and writes nothing.

### Reset after a failed first start

Only while no DMS data exist (no mailbox used, no mail stored):

```bash
docker compose down
sudo rm -rf docker/mailserver/config docker/mailserver/certs docker/mailserver/managed/start
```

Then run `docker compose up -d` and the wizard again. `mailserver/mail` and `mailserver/state` stay untouched.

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

The *System status* card on the dashboard shows the operating state (for example *Setup required*, *Verification
pending* or *Healthy*) with its next action and the failed and unknown facts, see
[Dashboard metrics](features/dashboard-metrics.md#system-status). The dashboard shows no separate production banner. It
never derives readiness from the Docker healthcheck.

## Known limitations

- Until the wizard has finished, DMS does not run and the mail ports stay closed. After the wizard, DMS needs a short
  time to start; the wizard shows *Starting Mail Server* meanwhile.
- The measurement cannot read the start variables of the running container (the manager has no Docker socket). It
  compares the host name from the SMTP greeting and measures the services; the image version and digest are not
  measured and are listed as *not measured*.
