#!/usr/bin/env python3
#
# tools/integration-gate/runner/manager_write.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Write protocol the gate proves for the manager: own lock file, ledger hash, compare-and-swap.

The swap detects a concurrent change and restores it; it is no isolation guarantee, because a
reader can see the new version during the short window before the restore.
"""

import ctypes
import fcntl
import hashlib
import multiprocessing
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

        ``before_commit`` is a test seam that runs between the hash compare and the swap. A foreign
        change in that window is detected and restored, but readers may briefly see the new content.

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
            # After the swap the temporary file holds the displaced content, which is deleted only
            # once it is verified or restored; until then a failure leaves it for diagnosis.
            keep = False
            try:
                if before_commit is not None:
                    before_commit()
                _exchange(temporary, path)
                keep = True
                # A foreign write in the window between compare and swap shows up in the
                # displaced file; the swap is reverted, so a reader can see the new version briefly.
                if sha256(temporary) != self.hashes[name]:
                    _exchange(temporary, path)
                    keep = False
                    raise ExternalChangeError(name)
                keep = False
            finally:
                if not keep:
                    temporary.unlink(missing_ok=True)
            self.adopt(name)

    def _write_temporary(self, lines: Iterable[str]) -> Path:
        fd, temporary = tempfile.mkstemp(dir=self.directory, prefix=".mgr-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                handle.write("".join(f"{line}\n" for line in lines))
                handle.flush()
                os.fchmod(handle.fileno(), 0o644)
                os.fsync(handle.fileno())
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise
        return Path(temporary)

    def commit(self, name: str, lines: Iterable[str]) -> None:
        """Unconditional replace for adopting a known state (bootstrap, restore)."""
        temporary = self._write_temporary(lines)
        try:
            temporary.replace(self.directory / name)
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
        self.adopt(name)


_MAX_ATTEMPTS = 500


class WorkerRefusedError(TimeoutError):
    def __init__(self, index: int) -> None:
        super().__init__(f"worker {index} was refused {_MAX_ATTEMPTS} times")


_PROOF_TIMEOUT_SECONDS = 60


def _independent_worker(directory: Path, name: str, tag: str, index: int, count: int) -> tuple[list[str], int]:
    """Append ``count`` lines through a ledger of its own; return the accepted lines and refusals."""
    ledger = Ledger(directory)
    accepted: list[str] = []
    refused = 0
    for number in range(count):
        line = f"{tag}-{index}-{number}@example.test|{{SHA512-CRYPT}}!"
        for _attempt in range(_MAX_ATTEMPTS):
            ledger.adopt(name)
            try:
                ledger.update(name, lambda lines, new=line: [*lines, new])
            except ExternalChangeError:
                refused += 1
                continue
            accepted.append(line)
            break
        else:
            raise WorkerRefusedError(index)
    return accepted, refused


def run_independent_writers(directory: Path, name: str, *, tag: str, workers: int, count: int) -> tuple[set[str], int]:
    """Run ``workers`` processes with independent ledgers; return all accepted lines and the refusals.

    A refused write is a detected conflict; the proof is that every accepted line is in the file
    and no refused one is.
    """
    context = multiprocessing.get_context("fork")
    with context.Pool(workers) as pool:
        results = pool.starmap_async(
            _independent_worker, [(directory, name, tag, index, count) for index in range(workers)]
        ).get(timeout=_PROOF_TIMEOUT_SECONDS)
    return {line for accepted, _refused in results for line in accepted}, sum(refused for _a, refused in results)
