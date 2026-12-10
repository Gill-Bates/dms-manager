#!/usr/bin/env python3
#
# app/provisioning/__main__.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""`python -m app.provisioning {bootstrap|prepare|keys|installation-state|quota-master}`: the root preparation steps."""

from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from .inputs import InputError, directories, log_access_directory, managed_directory
from .keys import KeysInvalidError, KeysMissingError, provision_keys
from .master import (
    MASTER_USER,
    MASTERS_FILE,
    MIN_PASSWORD_LENGTH,
    MasterMaterial,
    QuotaMasterError,
    prepare_secret_dir,
    provision_credential,
    store_secret,
)
from .prepare import (
    LOG_ACCESS_ACL,
    grant_log_access,
    link_managed_files,
    owned_directories,
    prepare,
    protect_quota_file,
)
from .rspamd import provision_rspamd
from .service import ProvisioningError, StorageError, log
from .state import detect_installation_state, is_first_install

if TYPE_CHECKING:
    from collections.abc import Sequence

EXIT_OK = 0
EXIT_INPUT = 2
EXIT_STATE = 3
EXIT_STORAGE = 4
QUOTA_FILE_OWNER = 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.provisioning", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser(
        "prepare",
        help="hand the manager directories over, create keys on a new installation and link the managed files",
    )
    commands.add_parser(
        "bootstrap",
        help="root steps of the unified image: keys, quota master credential, directories, links, log access, Rspamd",
    )
    commands.add_parser("installation-state", help="print fresh, partial or existing without writing")
    key_step = commands.add_parser(
        "keys", help="create the session and backup key on a new installation; run it before prepare"
    )
    key_step.add_argument("--directory", type=Path, required=True, help="the manager-secrets directory")
    commands.add_parser(
        "quota-master", help="store the Dovecot master password for the quota read (existing installations)"
    ).add_argument("--password-stdin", action="store_true", required=True, help="read the password from stdin")
    arguments = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(levelname)s dms-provisioning: %(message)s")
    try:
        commands_by_name = {
            "prepare": _prepare_manager,
            "bootstrap": lambda: _prepare_manager(strict_keys=True),
            "keys": lambda: _keys(arguments.directory),
            "installation-state": _installation_state,
            "quota-master": _quota_master,
        }
        return commands_by_name[arguments.command]()
    except InputError as error:
        return _fail(EXIT_INPUT, f"invalid input: {error}")
    except (ProvisioningError, QuotaMasterError) as error:
        return _fail(EXIT_STATE, str(error))
    except StorageError as error:
        return _fail(EXIT_STORAGE, str(error))


def _fail(code: int, message: str) -> int:
    log.error("%s", message)
    return code


def _prepare_manager_secrets(directory: Path) -> None:
    try:
        prepare_secret_dir(directory)
    except OSError as error:
        message = f"cannot prepare {directory}: {error.strerror or error}"
        raise StorageError(message) from error


def _keys(directory: Path, *, fresh: bool | None = None, strict: bool = True) -> int:
    """Existing installations may bring their keys through the environment, so a missing key only warns.

    `fresh` is the first-install evidence taken before anything was written; without it, it is taken now with the
    same definition as the quota master credential. An existing key file the manager cannot use always fails: it
    is never replaced and the manager would not start.
    """
    if fresh is None:
        config_dir = directories(os.environ)[0]
        fresh = is_first_install(owned_directories(os.environ), directory, config_dir)
    try:
        provision_keys(directory, fresh=fresh)
    except KeysInvalidError:
        raise
    except KeysMissingError as error:
        if strict:
            return _fail(EXIT_STATE, str(error))
        log.warning("%s", error)
    return EXIT_OK


def _prepare_manager(*, strict_keys: bool = False) -> int:
    """Hand over the manager directories, keys and quota master credential, then link the managed files.

    With `strict_keys` (bootstrap of the unified image) a missing key on an existing installation fails.

    Needs no domain, hostname or certificate. The first-install evidence is taken before anything is written and
    the credential is created before the directories are handed over, so a rerun after an interruption sees it.
    """
    config_dir, _, manager_secrets = directories(os.environ)
    first_install = is_first_install(owned_directories(os.environ), manager_secrets, config_dir)
    _prepare_manager_secrets(manager_secrets)
    # The credential comes first: a contradiction aborts before any other file is created.
    _quota_master_credential(manager_secrets, first_install=first_install)
    _keys(manager_secrets, fresh=first_install, strict=strict_keys)
    owned = owned_directories(os.environ)
    prepare(owned, protected=(config_dir, manager_secrets))
    managed = managed_directory(os.environ)
    if managed in owned:
        protect_quota_file(managed, uid=QUOTA_FILE_OWNER)
    link_managed_files(config_dir)
    # A state that grants nothing never fails the job: the manager shows the reason on the Logs page.
    access = grant_log_access(log_access_directory(os.environ))
    log.log(
        logging.INFO if access.state == LOG_ACCESS_ACL else logging.WARNING,
        "mail log access for the manager: %s (%s)",
        access.state,
        access.detail,
    )
    if managed in owned:
        log.info("Rspamd controller access: %s", provision_rspamd(manager_secrets, managed, config_dir))
    return EXIT_OK


def _quota_master_credential(directory: Path, *, first_install: bool) -> None:
    masters_file = managed_directory(os.environ) / MASTERS_FILE
    try:
        created = provision_credential(directory, first_install=first_install, masters_file=masters_file)
    except OSError as error:
        message = f"cannot write the quota master credential to {directory}: {error.strerror or error}"
        raise StorageError(message) from error
    if created:
        log.info("created the quota master credential for %s in %s", MASTER_USER, directory)
    elif not first_install:
        log.info("no quota master credential is generated on an installation that is not a first one")


def _installation_state() -> int:
    config_dir, _, manager_secrets = directories(os.environ)
    sys.stdout.write(f"{detect_installation_state(owned_directories(os.environ), manager_secrets, config_dir)}\n")
    return EXIT_OK


def _quota_master() -> int:
    password = sys.stdin.readline().rstrip("\r\n")
    if len(password) < MIN_PASSWORD_LENGTH:
        return _fail(EXIT_INPUT, f"the master password needs at least {MIN_PASSWORD_LENGTH} characters")
    directory = directories(os.environ)[2]
    try:
        store_secret(directory, MasterMaterial(b"", MASTER_USER, password))
    except OSError as error:
        return _fail(EXIT_STORAGE, f"cannot write the credential to {directory}: {error.strerror or error}")
    log.info("stored the quota master credential for %s in %s", MASTER_USER, directory)
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
