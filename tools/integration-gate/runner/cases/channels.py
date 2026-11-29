#!/usr/bin/env python3
#
# tools/integration-gate/runner/cases/channels.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Socket-bound channels, external recreation and an exported deployment setting."""

import hashlib
import json
import re
import smtplib
import socket
import ssl

from runner.cases.provisioning import ready_mailbox, require
from runner.core import Case, CaseUnsupportedError, Context, Outcome, docker_socket_present
from runner.external import require_external
from runner.mail_probe import (
    HELO_NAME,
    IMAPS_PORT,
    SMTP_PORT,
    imap_accepts,
    imap_connection,
    wait_for,
)


class LocalCommandMissingError(CaseUnsupportedError):
    def __init__(self, missing: object, socket_present: bool, alternative: str) -> None:
        super().__init__(
            f"{missing}; Docker socket present: {socket_present}. {alternative}",
            infeasible=not socket_present,
        )


class LocalCommandFailedError(CaseUnsupportedError):
    def __init__(self, name: str, returncode: int) -> None:
        super().__init__(f"a local '{name}' exited {returncode}; DMS not reached")


class NoRecreateInterfaceError(CaseUnsupportedError):
    def __init__(self, socket_present: bool) -> None:
        super().__init__(
            f"Docker socket present: {socket_present}; no other interface of DMS recreates its container. "
            "Alternative: deployment export applied by the operator",
            infeasible=not socket_present,
        )


class NoRecreateSignalError(CaseUnsupportedError):
    def __init__(self, summary: str) -> None:
        super().__init__(f"no signal tells a recreate from a restart; {summary}")


class PreviousVariantNotRecreatedError(CaseUnsupportedError):
    def __init__(self) -> None:
        super().__init__("the recreation of the previous variant did not complete")


def _command(name: str, alternative: str):
    def run(ctx: Context) -> Outcome:
        try:
            result = ctx.run_command(name)
        except CaseUnsupportedError as missing:
            raise LocalCommandMissingError(missing, docker_socket_present(), alternative) from None
        # A local binary says nothing about reaching the one inside DMS.
        raise LocalCommandFailedError(name, result.returncode)

    return run


def recreate_mechanism(_ctx: Context) -> Outcome:
    raise NoRecreateInterfaceError(docker_socket_present())


def _message_size(ctx: Context) -> int:
    with smtplib.SMTP(ctx.dms_host, SMTP_PORT, local_hostname=HELO_NAME, timeout=10) as client:
        client.ehlo()
        return int(client.esmtp_features["size"])


def _signals(ctx: Context) -> dict[str, str]:
    """Everything the runner can see that might identify a DMS container instance."""
    certificate = ssl.get_server_certificate((ctx.dms_host, IMAPS_PORT), timeout=10)
    with smtplib.SMTP(local_hostname=HELO_NAME, timeout=10) as client:
        banner = client.connect(ctx.dms_host, SMTP_PORT)[1].decode(errors="replace")
    with imap_connection(ctx) as imap:
        greeting = re.sub(r"\d+", "N", imap.welcome.decode(errors="replace"))
    try:
        log = (ctx.log_dir / "mail.log").read_text(encoding="utf-8", errors="replace")
        readable = True
    except PermissionError:
        log, readable = "", False
    return {
        "tls-certificate": hashlib.sha256(certificate.encode()).hexdigest()[:12],
        "smtp-banner": banner,
        "imap-greeting": greeting,
        "container-ip": socket.gethostbyname(ctx.dms_host),
        "mail.log-readable": str(readable),
        "postfix-starts-in-mail.log": str(log.count("starting the Postfix mail system")),
        "versions-in-mail.log": json.dumps(
            sorted(set(re.findall(r"Dovecot v[\d.-]+|daemon started -- version [\d.]+", log)))
        ),
    }


def _cycle(ctx: Context, action: str) -> dict[str, str]:
    """Have DMS restarted or recreated and return the signals once it answers again."""
    require_external(ctx, action)
    ctx.state.pop("tls", None)
    wait_for(ctx, "SMTP after the external action", lambda: _message_size(ctx) > 0)
    return _signals(ctx)


def external_recreate(ctx: Context) -> Outcome:
    address, password, _delay = ready_mailbox(ctx, "persist")
    size = _message_size(ctx)
    first = _signals(ctx)
    restarted = _cycle(ctx, "restart")
    recreated = _cycle(ctx, "recreate-setting")
    new_size = _message_size(ctx)
    wait_for(ctx, "login after recreate", lambda: imap_accepts(ctx, address, password))
    ctx.state["setting"] = (size, new_size)
    on_restart = sorted(k for k in first if first[k] != restarted[k])
    on_recreate = sorted(k for k in first if restarted[k] != recreated[k])
    only_recreate = sorted(set(on_recreate) - set(on_restart))
    summary = (
        f"changed on restart: {on_restart}; changed on recreate: {on_recreate}; "
        f"mail.log readable before/after restart/after recreate: {first['mail.log-readable']}/"
        f"{restarted['mail.log-readable']}/{recreated['mail.log-readable']}; versions: "
        f"{first['versions-in-mail.log']}"
    )
    if not only_recreate:
        raise NoRecreateSignalError(summary)
    return Outcome(
        observations=(summary, f"signals changing only on recreate: {only_recreate}"),
        limitations=("a changed signal on one run is a hint, not a documented interface",),
    )


def deployment_setting(ctx: Context) -> Outcome:
    if "setting" not in ctx.state:
        raise PreviousVariantNotRecreatedError
    before, after = ctx.state["setting"]
    require(
        (before, after) == (10240000, 20480000),
        f"EHLO SIZE {before} -> {after}, expected 10240000 -> 20480000",
    )
    return Outcome(
        observations=(
            f"POSTFIX_MESSAGE_SIZE_LIMIT applied by external recreate: EHLO SIZE {before} -> {after}",
            "a mailbox created before the recreate still logged in",
        ),
        limitations=("only this setting is observable this way; every exported setting needs its own probe",),
    )


def _case(variant: str, run, interface: str) -> Case:
    return Case(
        operation="channels",
        run=run,
        variant=variant,
        interface=interface,
        permissions="no Docker socket in the runner",
        security_boundaries="no execution channel into DMS",
        apply_behavior="recreation is applied externally (run.sh plays the operator)",
    )


CASES = (
    _case("setup", _command("setup", "Alternative: managed files"), "setup CLI"),
    _case(
        "doveadm",
        _command(
            "doveadm",
            "Quota usage: IMAP GETQUOTAROOT needs the mailbox password; training: Rspamd controller, not tested",
        ),
        "doveadm CLI",
    ),
    _case("postqueue", _command("postqueue", "No alternative tested"), "postqueue CLI"),
    _case("postsuper", _command("postsuper", "No alternative tested"), "postsuper CLI"),
    _case("recreate-mechanism", recreate_mechanism, "Docker API"),
    _case("external-recreate", external_recreate, "SMTP, IMAP, TLS, log volume"),
    _case("deployment-setting", deployment_setting, "SMTP EHLO SIZE"),
)
