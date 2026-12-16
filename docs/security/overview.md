# Security overview

This page lists the protections that are active in a standard installation and links to the page that owns each
detail.

## Access

| Protection | Behavior | Details |
| --- | --- | --- |
| Authentication | Sign-in with name and password, or an API key. Only the health checks need none. | [Authentication & roles](authentication.md), [API authentication](../api/authentication.md) |
| Roles | Administrator, Operator and Read only with separate permissions. | [Authentication & roles](authentication.md#roles) |
| Sign-in lockout | 5 failed sign-ins in 15 minutes lock the sign-in for 15 minutes. | [Authentication & roles](authentication.md#sessions-and-lockout) |
| Rate limiting | Per client address and endpoint group, HTTP 429 above the limit. | [Rate limiting](rate-limiting.md) |
| Audit log | Records sign-ins and changes, with secrets removed. No endpoint changes or deletes an entry. Reading needs the permission `audit.view`. | [REST API overview](../api/overview.md#areas) |

## Requests and browser

| Protection | Behavior |
| --- | --- |
| CSRF protection | A state-changing request with a session cookie needs a matching `Origin` header and the token in `X-CSRF-Token`. See [API authentication](../api/authentication.md#session). |
| Session cookie | `HttpOnly`, `SameSite=Strict`, `Secure` over HTTPS. |
| Request body limit | 1 MiB by default, 16 KiB for `/csp-report`. See [Environment variables](../configuration/environment.md#server-and-storage). |
| Response headers | `X-Content-Type-Options: nosniff`, `Referrer-Policy: same-origin`, `X-Frame-Options: DENY` and a Content-Security-Policy on every response. |

The Content-Security-Policy allows scripts, styles, fonts and connections only from the manager's own address and
images from it and from `data:` URLs. It forbids embedding the pages in a frame. An identical policy runs in report
mode and sends violations to `/csp-report`; the manager logs each one as a warning.

## Data

- Management backups are encrypted with AES-256-GCM. A lost backup key cannot be recovered. See
  [Backup & update](../features/backup-restore.md).
- Passwords are stored as hashes, and API keys as digests.
- Metrics store no addresses or message content, see [Dashboard metrics](../features/dashboard-metrics.md#stored-data).

## Containers

The product is one container that runs DMS, the manager and the root executor. The manager process runs as the
unprivileged user `10001` with all capability sets empty and `no-new-privileges`, set by its `setpriv` launcher. The
container keeps a writable root file system, because DMS needs it, and drops all capabilities except the measured list
in [Installation](../getting-started/installation.md#directories-and-rights). The web port is published on `127.0.0.1` only; put a
[reverse proxy](../configuration/reverse-proxy.md) in front of it for remote access. No container mounts the Docker socket.

The container itself runs without `no-new-privileges`. Postfix accepts mail from a process that does not run as root,
such as the Sieve redirects and vacation replies Dovecot sends as the mail user, only through its setgid program
`postdrop`, and that option disables setgid programs. This is an accepted risk, not a mitigated one: a DMS process
without root can still gain the privileges of the setuid and setgid programs in the image, bounded by the container's
capability list. The manager process is not affected, because its own `no-new-privileges` stays.

DMS reads and writes the managed directory through the same mount as the manager. See
[Installation](../getting-started/installation.md#directories-and-rights).
The only fixed outbound request of the update check goes to `api.github.com` and carries no project data, see [About and update check](../features/about-update-check.md#outbound-request).
The manager also mounts the host file `/etc/hostname` read-only, only to pre-fill the host name in the setup wizard.

## Key files
The session key and the backup key in `manager/secrets` are created by the root bootstrap with owner `root`, group `10001` and mode `0440`. An existing
key with another mode or owner, stops the root bootstrap and the manager does not
start. See [Installation](../getting-started/installation.md#what-every-start-does) for the correction.
## DKIM key staging
An Administrator (permission `settings.manage`) can generate a DKIM key (RSA 2048) in the *DKIM* section of the domain page (*Domains* > pencil). The manager writes it only into `managed/dkim-staging`, a directory of the manager user with mode `0700`; the key
file has mode `0600`. Generation runs only on that explicit, CSRF-protected request, never when the page loads. The
domain must pass the canonical domain-name rule of the manager (lowercase DNS labels with an alphabetic or IDN
top-level label, so IP-like names and numeric top-level labels fail) and must be in the domain list the mail server
reports, the list the *Domains* page shows. The server reads that list for each request and ignores browser data; when
the list is unavailable or only a stale copy exists, no key is generated. The selector is one DNS label. The generator
refuses control characters, a symbolic link, and a foreign or wider staging directory, and it never replaces a staged
key. The key
file name appears only once it holds a complete key, and two simultaneous requests for one pair stage one key.

Before it generates a key, the manager checks the DMS config root (`/tmp/docker-mailserver`, not writable for the manager) for a productive key
of the same pair. DMS 17 `setup config dkim` (Rspamd) stores it as `rspamd/dkim/<domain>-<selector>.private`, records the selector in `rspamd/dkim_selectors.map` and sets the `path`
template in `rspamd/override.d/dkim_signing.conf`. A key file or a map entry for the pair refuses generation. Generation
is also refused when the check cannot prove absence: a missing config root, a permission or other read error, a `path`
template other than the DMS 17 default, or a selector map line other than `<domain> <selector>`.

A map entry for the same domain with another selector does not refuse generation, because a new selector is how a key
is rotated. The result then names the currently active selector from the productive selector map next to the staged
selector, and states that signing has not switched; the TXT record shown belongs to the staged selector only.

The DMS 17 standard permissions are the proven state; the manager adds no privileges:

| Path in the config root | Owner | Mode |
| --- | --- | --- |
| `rspamd/dkim/` | DMS default owner | `0755` |
| `rspamd/dkim/<domain>-<selector>.private` | `_rspamd:_rspamd` | `0600` |
| `rspamd/override.d/dkim_signing.conf` | `_rspamd` | `0644` |
| `rspamd/dkim_selectors.map` | `_rspamd` | `0644` |

The manager user (uid `10001`) can therefore detect that a key file exists but cannot read its content. Any stricter
ownership is a separate architecture decision.

The private key is not logged, not shown and not returned; the page receives only the public DNS TXT record. The audit
log records the action `dkim.key.generate` with the result and the normalized record name, or `(invalid input)` when
the input is not a valid domain and selector; a refused unmanaged domain is recorded as `rejected`. The log contains no
key material.

The manager does not write the productive Rspamd files: it changes neither `rspamd/dkim`, `dkim_signing.conf` nor the
productive selector map. Provisioning of the selector map is prepared but not wired into the root bootstrap.

These states are separate, and none of them implies the next:

| State | What it shows | What it does not show |
| --- | --- | --- |
| Key generated | A private key exists in `managed/dkim-staging`. | That Rspamd can read or use it. |
| Public DNS record present | The DKIM check finds the TXT record at `<selector>._domainkey.<domain>`. | That a matching private key is installed. |
| Key productively installed | The key is in `rspamd/dkim` of the config root under the DMS 17 name and in the selector map. | That mail is signed. The manager cannot reach this state. |
| DKIM signing proven | A sent test mail carries a DKIM signature that verifies against the published record. | Nothing about other domains or selectors. |

Open limitation: the privileged installation stays locked until a live DMS 17 proof exists, in particular that the
manager user `10001` can neither modify nor replace the productive selector map or the private keys.
## Anti-spam lists and training
The allow and block lists, their scores and manual training are not available until the product gate has proven them
on the real image; until then the interface and the REST API report them as not supported.
The manager writes only into its staging directory `executor-staging/spam` (owner `10001`, mode `0700`, created by the
image bootstrap): the validated list document `rules.json` or one training message `message.eml`, at most 1 MiB. The
executor validates the request again, then writes the list source `manager-lists.json`, the map files and the Rspamd
fragment into the root-owned `managed/rspamd` and reloads Rspamd. The manager reads that source but cannot replace it.
A list change counts as applied only when the Rspamd configuration dump shows exactly the manager symbols the lists
define; otherwise the effect is reported as unknown. The audit log records the entry count or the verdict, never an
address, an IP or message content. Training uses the loopback Rspamd controller from the executor and reads no
controller credential. The manager shares that network namespace, so the loopback trust is also open to it. This
trust is pre-existing and is measured by the SECURITY group of the product gate.
## Locked writes

The manager writes to DMS only after the DMS version is confirmed. See
[DMS version](../configuration/dms-version.md).
## Accepted risks
- Queue access of the manager: the manager holds the group `postdrop` and reads the queue counts from the `showq` socket at `spool-postfix/public/showq` in the DMS state directory (`./mailserver/state`, at `/var/mail-state`), which it shares with DMS in the one container. That is wider than the socket needs: with DMS 17 the manager can read what is world-readable there (for example `lib-dovecot/instances`, `lib-postfix`, the `spool-postfix/etc` and `pid` files). The Rspamd and Valkey state directories (mode 750), the Postfix queue directories (mode 700) and the DMS-owned mail are not readable for the manager. The state directory holds no key of the manager and no TLS material. The project accepts this wider read access. File modes do not prevent sending commands to a Unix socket. With the group `postdrop` a compromised manager could in theory reach more than `showq`: the sockets of cleanup, qmgr, flush and sender-cleanup, and the pickup FIFO, so it could submit mail or trigger a flush. It still cannot read the spool files, delete or hold messages or gain capabilities. The project accepts this risk. The manager's empty capability sets and its `no-new-privileges` limit the damage but do not remove the risk. The reader only connects and receives.
- Log access of the manager: the root bootstrap (`image-init`, at every container start) grants the manager user `10001` read access to the whole log directory (`./mailserver/logs`), not only to `mail.log`: a POSIX ACL on the directory, a default entry that every file created there later inherits, and the same read entry on the regular files already present. The manager cannot change the access. Everything DMS logs there, such as rotated copies and other service logs, is readable for a compromised manager, including addresses and client IPs. The grant was demonstrated by the former two-container gate against DMS 17.0.0 (the entry for `10001` survived a restart and a rotation); it is not yet re-measured for the unified image, and only one host filesystem was tested. The grant gives no access to anyone else. Where the filesystem has no ACL support it sets the directory to group `10001` with the setgid bit instead, which covers only files created afterwards. The project accepts this wider read access; it is not mitigated. The bootstrap changes neither owner nor mode of DMS files. When the log directory belongs to another user, for example one the host user created in advance, the bootstrap grants the same access only because it holds `CAP_FOWNER`; without that capability it logs the state `foreign-owner` and grants nothing.
- Start files written by the manager: the manager stages the DMS start value files, the account, alias and quota files and the TLS pair, and the executor validates and installs them (generated for `self-signed`, or the certificate and key you supply in the wizard for `existing`; `external` is never written), and DMS reads them as root at its next restart. A compromised manager can therefore change DMS settings, which is the purpose of the manager. It cannot reach `user-patches.sh` or other executable hooks, because the DMS config directory is owned by root and not writable for it; the root bootstrap creates the links from there into `managed/`. DMS reads `managed/` through the same mount and runs as root, so it can also write there; the manager's writer refuses symbolic links, non-regular files and foreign-writable targets. The host mount option `nosymfollow` for `managed/` is optional hardening and not active in a default install (see the next entry). The TLS private key in `mailserver/certs` is owned by `root` with mode `0400`: the executor installs it from the staging directory and the manager never reads it back. The manager asks the executor's `read-state` TLS area whether key and certificate match each other and the host name and when the certificate expires. The key is never stored in the database, logged or written to a value file. The value files hold no secrets. The quota master credential is generated by the root bootstrap (owner `root`, group `10001`, mode `0440`) in a root-owned `manager/secrets` that the manager can read but not write, and the quota query verifies the certificate and its host name against the installed TLS chain.
- Quota file in `managed/`: DMS 17 runs `: >dovecot-quotas.cf` as root when `-f` fails for that file, which creates the file behind a dangling link at any path DMS can write (confirmed live in a default install). Therefore `managed/` is `root:10001` with mode `1775` and `dovecot-quotas.cf` is a regular file `root:10001`, mode `0640`, created or verified by the root bootstrap (it never changes content and refuses a link, a hard link or a non-regular file). The manager can read the file but not write it; only the executor writes it. As a group member in a sticky directory it does not own, the manager also cannot unlink, rename, replace, `chmod` or `chown` it or move the directory (checked live as uid 10001 against link chains and renames). `-f` stays true, so the branch never runs.
    This one file is written in place and is **not atomic**: readers (DMS) can see a mix of old and new content while a write runs. All other managed files keep the atomic temp-and-rename write. The writer opens the file without following links, checks type, owner, link count and world-write bits on the open descriptor, validates the whole new text (UTF-8, no NUL, size, quota format) first, completes short writes, cuts and fsyncs the file, reads it back and restores the old content on failure.
    Crash recovery: before the file is touched, the complete new content goes to `managed/.dovecot-quotas.cf.pending` (atomic, fsynced, with the hashes before and after). At manager start and before every write, a torn file is completed from that record, or the record is discarded when the file was never touched; the outcome is logged as a warning naming the change set. When a write fails and the rollback fails too, the record stays and the next manager start or write completes the failed write (or discards the record if the file was not changed). An unusable record, including a FIFO or oversized file in its place, refuses further writes with a hint to restore the file from the change-set snapshot and remove the record. Residual risk: a torn file stays visible to DMS until the manager restarts or writes again, and a corrupt record plus a torn file needs a manual restore.
    The account, alias and regexp files are `root:10001` with mode `0640`: the manager reads them, writes only its staging directory `executor-staging/managed`, and the executor installs the validated copy atomically; the quota file has the same owner and mode and is installed in place. After an executor crash during a quota rewrite the file can stay unrecovered until the next executor start or quota install. The layout is required, not optional. The manager refuses quota writes with a message that the root bootstrap must run unless `managed/` is owned by `root`, has the sticky bit and is not world-writable and the quota file is a regular root-owned file; the refusal shows in the failed change. There is no setting that switches the protection off. The same effect through other managed files is not covered by this entry (see the next one).
- Rspamd controller reachability (pre-existing DMS default): DMS starts the Rspamd controller on `0.0.0.0:11334`. The shipped `docker-compose.yml` publishes no controller port, so only processes inside the one container reach it. The controller needs a password, `enable_password` is separate, and `allow_file_and_shm_inputs = false` keeps file and shared-memory inputs off. The manager's credential permits no privileged actions. If you publish port 11334 or add the container to a shared network, others can reach the controller; rely on the passwords and the disabled file inputs and keep the port unpublished. Narrowing `bind_socket` to the management network is a possible future hardening and is not implemented.
- Symbolic links in `managed/` without `nosymfollow`: Compose cannot set the mount option `nosymfollow`, so a default install does not have it; it is optional hardening ([Installation](../getting-started/installation.md#optional-security-hardening)). An already compromised manager could plant symbolic links in `managed/`. DMS runs as root and would follow such a link and could read files reachable inside its own container file system, including its other mounts. That is not automatically harmless: the content can leak through downstream processing, a link can cause a misconfiguration, and a link can make DMS follow it to files in its own container. The creation of files through `dovecot-quotas.cf` is prevented by the layout in the previous entry, as long as that layout is in place. The read-only residual risk is accepted for default operation. DMS also appends one newline byte (`utils.sh:65`, `printf '\n' >> file`, confirmed live) to the target of such a link for `postfix-accounts.cf`, `postfix-virtual.cf` and `dovecot-masters.cf` when the target is an existing, writable file without a final newline; it creates, truncates or overwrites nothing. The project accepts this write effect: the manager can make DMS append one newline byte to an existing file that DMS can write, through a link planted for `postfix-accounts.cf`, `postfix-virtual.cf` or `dovecot-masters.cf` (`utils.sh:65`, guarded by `-w`). DMS creates, truncates or overwrites nothing this way, and a dangling link is not followed. For CRLF files, DMS also runs `sed -i` (`utils.sh:41`): the link in the DMS config directory then becomes a regular copy, and later manager changes no longer reach DMS for that file until the link is restored. The acceptance covers only these two effects; it does not cover any other write effect, code execution in DMS, or access to additional host paths or to Docker. The optional `nosymfollow` host mount closes both. It is not accepted, and the design must keep it impossible, that the manager gains code execution as root in DMS, write access to host paths DMS does not already mount, or access to Docker: the manager writes no executable file, cannot write the DMS config directory, and the container mounts no Docker socket. With the option set on the host, DMS cannot follow the links at all.
