# First steps

Sign in, run the setup wizard and check the result.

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

For HTTPS and access beyond localhost, see [Reverse proxy](../configuration/reverse-proxy.md).

## Setup wizard

The wizard has six steps in this order: Administrator (the account you are signed in with), Mail server identity,
TLS certificate, Recovery package, Summary and Confirmed. The manager and DMS come from one image, so the wizard does
not ask for a DMS version. The activation still checks the declared DMS version and image digest against this release
before it writes any start file, and stops with both values named when they differ. The secure minimal mail server configuration is applied without a choice and is
not a wizard step.

Later changes are staged and applied on the Changes page, not through the setup page, see [Changes and drift](../features/changes-and-drift.md).

### TLS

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

## Readiness in the GUI

The *System status* card on the dashboard shows the operating state (for example *Setup required*, *Verification
pending* or *Healthy*) with its next action and the failed and unknown facts, see
[Dashboard metrics](../features/dashboard-metrics.md#system-status). The dashboard shows no separate production banner. It
never derives readiness from the Docker healthcheck.

## Known limitations

- Until the wizard has finished, DMS does not run and the mail ports stay closed. After the wizard, DMS needs a short
  time to start; the wizard shows *Starting Mail Server* meanwhile.
- The measurement cannot read the start variables of the running container (the manager has no Docker socket). It
  compares the host name from the SMTP greeting and measures the services; the image version and digest are not
  measured and are listed as *not measured*.

## Next steps

[Changes and drift](../features/changes-and-drift.md) describes how later changes are applied, and
[Reverse proxy](../configuration/reverse-proxy.md) how to reach the manager over HTTPS.
