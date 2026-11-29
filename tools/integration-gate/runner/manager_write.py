#!/usr/bin/env python3
#
# tools/integration-gate/runner/manager_write.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Write protocol the gate proves for the manager: own lock file, ledger hash, compare-and-swap."""

import ctypes
import fcntl
import hashlib
import os
import tempfile
from collections.abc import Callable, Iterable
from contextlib import contextmanager
from pathlib import Path

LOCK_NAME = ".manager.lock"
_AT_FDCWD = -100
_RENAME_EXCHANGE = 2
_libc = ctypes.CDLL(None, use_errno=True)


def _exchange(first: Path, second: Path) -> None:
    """Atomically swap two directory entries (renameat2 RENAME_EXCHANGE)."""
    if _libc.renameat2(_AT_FDCWD, os.fsencode(first), _AT_FDCWD, os.fsencode(second), _RENAME_EXCHANGE) != 0:
        errno = ctypes.get_errno()
        raise OSError(errno, os.strerror(errno), str(second))


class ExternalChangeError(Exception):
    """The file differs from the ledger: somebody else wrote it; nothing was changed."""

    def __init__(self, name: str) -> None:
        super().__init__(f"{name} changed outside the manager")


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class Ledger:
    """Hash of every managed file as the manager last wrote or adopted it."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.hashes: dict[str, str] = {}

    def adopt(self, name: str) -> None:
        self.hashes[name] = sha256(self.directory / name)

    @contextmanager
    def locked(self):
        # flock on the data file would not survive the rename that swaps its inode.
        with (self.directory / LOCK_NAME).open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)

    def update(
        self,
        name: str,
        change: Callable[[list[str]], list[str]],
        *,
        before_commit: Callable[[], None] | None = None,
    ) -> None:
        """Apply ``change`` to the lines of ``name``.

        ``before_commit`` is a test seam that runs between the hash compare and the swap.

        Raises:
            ExternalChangeError: the content differed from the ledger before or at the swap; the
                foreign content is left in place.
        """
        path = self.directory / name
        with self.locked():
            if sha256(path) != self.hashes[name]:
                raise ExternalChangeError(name)
            lines = change(path.read_text(encoding="utf-8").splitlines())
            temporary = self._write_temporary(lines)
            if before_commit is not None:
                before_commit()
            # The swap leaves the displaced file in ``temporary``; a foreign write in the window
            # between compare and swap shows up there and is swapped back.
            _exchange(temporary, path)
            displaced = sha256(temporary)
            if displaced != self.hashes[name]:
                _exchange(temporary, path)
                temporary.unlink()
                raise ExternalChangeError(name)
            temporary.unlink()
            self.adopt(name)

    def _write_temporary(self, lines: Iterable[str]) -> Path:
        fd, temporary = tempfile.mkstemp(dir=self.directory, prefix=".mgr-", suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write("".join(f"{line}\n" for line in lines))
            handle.flush()
            os.fchmod(handle.fileno(), 0o644)
            os.fsync(handle.fileno())
        return Path(temporary)

    def commit(self, name: str, lines: Iterable[str]) -> None:
        """Unconditional replace for adopting a known state (bootstrap, restore)."""
        self._write_temporary(lines).replace(self.directory / name)
        self.adopt(name)
