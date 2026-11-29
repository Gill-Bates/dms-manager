#!/usr/bin/env python3
#
# app/provisioning/__main__.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""`python -m app.provisioning {prepare|provision|status|adopt-managed|credentials [--acknowledge]}`."""

from __future__ import annotations

import argparse
import logging
import os
import sys
from typing import TYPE_CHECKING

from .adopt import adopt_managed
from .inputs import InputError, ProvisioningInputs, directories, load_inputs, managed_directory
from .master import MASTER_USER, MasterMaterial, prepare_secret_dir, store_secret
from .prepare import MANAGER_GID, MANAGER_UID, owned_directories, prepare
from .service import (
    CREDENTIALS_FILE,
    ProvisioningError,
    StorageError,
    acknowledge_credentials,
    classify,
    log,
    note_managed_state,
    provision,
    read_credentials,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

EXIT_OK = 0
EXIT_INPUT = 2
EXIT_STATE = 3
EXIT_STORAGE = 4
MIN_MASTER_PASSWORD = 24


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.provisioning", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("prepare", help="create the manager directories and give them to the manager user")
    commands.add_parser("provision", help="provision an empty DMS config volume, otherwise change nothing")
    commands.add_parser("status", help="print fresh, pending, complete or existing without writing")
    commands.add_parser(
        "adopt-managed",
        help="move the managed files of an existing installation into the managed directory and link them",
    )
    credentials = commands.add_parser("credentials", help="print the initial mailbox credential")
    credentials.add_argument("--acknowledge", action="store_true", help="remove the credential file after printing")
    quota_master = commands.add_parser(
        "quota-master", help="store the Dovecot master password for the quota read (existing installations)"
    )
    quota_master.add_argument(
        "--password-stdin", action="store_true", required=True, help="read the password from stdin"
    )
    arguments = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(levelname)s dms-provisioning: %(message)s")
    try:
        readers = {
            "credentials": lambda: _credentials(acknowledge=arguments.acknowledge),
            "quota-master": _quota_master,
            "status": lambda: _status(load_inputs(os.environ)),
            "adopt-managed": _adopt_managed,
        }
        if arguments.command in readers:
            return readers[arguments.command]()
        inputs = load_inputs(os.environ) if arguments.command == "provision" else None
        # The managed directory is handed to the manager last: root writes the first files into it before that.
        _prepare(last=inputs is not None)
        if inputs is not None and inputs.manager_secrets_dir is not None:
            _prepare_manager_secrets(inputs.manager_secrets_dir)
        if inputs is not None:
            provision(inputs)
            _prepare(only_managed=True)
    except InputError as error:
        return _fail(EXIT_INPUT, f"invalid input: {error}")
    except ProvisioningError as error:
        return _fail(EXIT_STATE, str(error))
    except StorageError as error:
        return _fail(EXIT_STORAGE, str(error))
    return EXIT_OK


def _fail(code: int, message: str) -> int:
    log.error("%s", message)
    return code


def _prepare(*, last: bool = False, only_managed: bool = False) -> None:
    managed = managed_directory(os.environ)
    owned = owned_directories(os.environ)
    selected = [d for d in owned if (d == managed) == only_managed] if last or only_managed else owned
    prepare(selected, protected=directories(os.environ))


def _prepare_manager_secrets(directory: Path) -> None:
    try:
        prepare_secret_dir(directory)
    except OSError as error:
        message = f"cannot prepare {directory}: {error.strerror or error}"
        raise StorageError(message) from error


def _quota_master() -> int:
    password = sys.stdin.readline().rstrip("\r\n")
    if len(password) < MIN_MASTER_PASSWORD:
        return _fail(EXIT_INPUT, f"the master password needs at least {MIN_MASTER_PASSWORD} characters")
    directory = directories(os.environ)[3]
    try:
        store_secret(directory, MasterMaterial(b"", MASTER_USER, password))
    except OSError as error:
        return _fail(EXIT_STORAGE, f"cannot write the credential to {directory}: {error.strerror or error}")
    log.info("stored the quota master credential for %s in %s", MASTER_USER, directory)
    return EXIT_OK


def _status(inputs: ProvisioningInputs) -> int:
    state = classify(inputs)
    sys.stdout.write(f"{state}\n")
    if state in {"complete", "existing"}:
        note_managed_state(inputs)
    return EXIT_OK


def _adopt_managed() -> int:
    owner = (MANAGER_UID, MANAGER_GID) if os.geteuid() == 0 else None
    adopt_managed(directories(os.environ)[0], managed_directory(os.environ), owner=owner)
    return EXIT_OK


def _credentials(*, acknowledge: bool) -> int:
    secrets_dir = directories(os.environ)[2]
    stored = read_credentials(secrets_dir)
    if stored is None:
        log.error("no pending credential in %s (already acknowledged or not provisioned)", secrets_dir)
        return EXIT_STATE
    try:
        sys.stdout.write(f"username: {stored[0]}\npassword: {stored[1]}\n")
        sys.stdout.flush()
    except OSError as error:
        log.error("cannot print the credential, %s kept: %s", CREDENTIALS_FILE, error.strerror or error)
        return EXIT_STORAGE
    if acknowledge:
        acknowledge_credentials(secrets_dir)
        log.info("%s removed", CREDENTIALS_FILE)
    else:
        log.info("kept; rerun with --acknowledge after storing the password to remove it")
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
