# Installation

What the image needs and creates on the host. For the start commands, see [Quick start](quick-start.md).

## Build the image

The private libraries pinned in `uv.lock` come into the image as wheels, never from git. Build the wheels first with
`docker/Dockerfile.wheels`; this step needs the BuildKit secret `python_libraries_token`, a token with read access to
the private `python-libraries` repository. The token never lands in an image layer; pass it from an environment
variable and never write it into a file of the repository. The image build itself needs no token. It takes the
directory as the named build context `wheels` and fails without it:

```bash
export RELEASE_TOKEN=<token>
docker build -f docker/Dockerfile.wheels --target export --secret id=python_libraries_token,env=RELEASE_TOKEN \
  --output type=local,dest=wheels .
docker build --build-context wheels=wheels -f docker/Dockerfile -t dms-manager:local .
```

In Compose, give the service `build.additional_contexts` with `wheels: ../wheels`.
In CI the same wheels are built once per run and architecture (`01-ci.yml`), tested, and shipped by `03-docker-build.yml`.

## What every start does

The container is one image with DMS, the manager and a small root executor. Its start script (`image-init`) runs on
every start as root. It creates the manager directories, hands them to the manager user and, on a new installation
only, generates the session key and the backup key in `manager/secrets` (`session-key`, `backup-key`), the quota
master credential (see [Quota master account](#quota-master-account)) and the Rspamd controller credential (see
[Rspamd access](../features/dashboard-metrics.md#rspamd-access)). The keys belong to `root` and the manager group with
mode `0440`: the manager reads them and can neither replace nor rewrite them. Existing keys and credentials are never
overwritten or replaced; an existing key is accepted only with exactly that owner and mode. Any other mode or owner
stops the start with the path and the command
`chown 0:10001 <file> && chmod 0440 <file>`; the script never changes the file itself. `chmod` does not undo an
exposure: if others could read the key, rotate it only with a recovery plan, because a rotated backup key cannot
decrypt older backups. If keys are missing on an existing installation, the start stops and creates no new ones until
you restore them.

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
`root:10001` with mode `0640` that the start script creates empty or verifies (see [Quota file](../security/overview.md#accepted-risks)).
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

## Restarts and existing installations

| Situation | Behavior |
| --- | --- |
| Empty directories | The wizard is offered; the manager writes the first configuration. |
| Configured installation | Nothing changes on `up` or a restart; the setup is not offered. |
| DMS data without manager configuration | Treated as an existing installation: nothing is written and the setup is not offered. You bring your own TLS. |
| Interrupted setup (`partial`) | The setup is offered again; the manager writes only files that do not exist yet and refuses to replace a different postmaster account or certificate, naming the file. |
| Manager database of an older schema | The manager refuses to start and leaves the database unchanged. See the [release notes](../configuration/release-notes.md). |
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
that is already compromised can plant one; see [Accepted risks](../security/overview.md#accepted-risks). To remove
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
