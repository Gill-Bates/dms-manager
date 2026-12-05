#!/usr/bin/env python3
#
# app/metrics/tsdb_backup.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Pack and unpack the metric store for the encrypted Management_Backup (Task 26.6, ADR-003).
The files hold metric names, timestamps, values, gap flags and sources only, never a mail address. The store is
copied file to file, written to a tar on disk and sealed in blocks of ``CHUNK_BYTES``: each block is one
authenticated frame whose additional data carries its index and a last-block flag, so a dropped, reordered or
truncated frame fails. Memory stays at a few blocks however large the store is; the unpacked size is capped.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import tarfile
import tempfile
from collections.abc import Callable
from pathlib import Path
from tarfile import TarError, TarInfo

from app.metrics.tsdb import MetricStore, is_store_file_name

CHUNK_BYTES = 1024 * 1024
MAX_FRAME_BYTES = 4 * 1024 * 1024
MAX_UNPACKED_BYTES = 2 * 1024**3
_LENGTH_BYTES = 4
_PRIVATE_FILE_MODE = 0o600
Sealer = Callable[[bytes, bytes], bytes]
Opener = Callable[[bytes, bytes], bytes]


class MetricsArchiveError(ValueError):
    """The packed metric data is not a plain archive of series files, or it is damaged or too large."""


def _frame_aad(index: int, *, last: bool) -> bytes:
    return index.to_bytes(8, "big") + (b"\x01" if last else b"\x00")


def pack_sealed(store: MetricStore, target: Path, seal: Sealer) -> tuple[str, int]:
    """Write the sealed snapshot of ``store`` to the new file ``target``; return its SHA-256 and the file count.
    ``seal(block, aad)`` encrypts one block. The scratch space is a directory next to ``target`` and is removed.
    """
    with tempfile.TemporaryDirectory(prefix=".tsdb-pack-", dir=target.parent) as scratch:
        files = Path(scratch) / "files"
        names = store.snapshot_to(files)
        archive_path = Path(scratch) / "series.tar"
        with tarfile.open(archive_path, "w") as archive:
            for name in names:
                info = archive.gettarinfo(files / name, arcname=name)
                info.mode, info.uid, info.gid, info.uname, info.gname = _PRIVATE_FILE_MODE, 0, 0, "", ""
                with (files / name).open("rb") as handle:
                    archive.addfile(info, handle)
        return _seal_file(archive_path, target, seal), len(names)


def _seal_file(source: Path, target: Path, seal: Sealer) -> str:
    digest = hashlib.sha256()
    with source.open("rb") as reader:
        descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, _PRIVATE_FILE_MODE)
        try:
            with os.fdopen(descriptor, "wb") as out:
                block, index = reader.read(CHUNK_BYTES), 0
                while True:
                    following = reader.read(CHUNK_BYTES)
                    sealed = seal(block, _frame_aad(index, last=not following))
                    frame = len(sealed).to_bytes(_LENGTH_BYTES, "big") + sealed
                    out.write(frame)
                    digest.update(frame)
                    if not following:
                        break
                    block, index = following, index + 1
                out.flush()
                os.fsync(out.fileno())
        except BaseException:
            # The exclusive create proved this attempt made ``target``, so only a half-sealed file of ours goes.
            target.unlink(missing_ok=True)
            raise
    return digest.hexdigest()


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(CHUNK_BYTES):
            digest.update(chunk)
    return digest.hexdigest()


def unpack_sealed(source: Path, target: Path, unseal: Opener) -> list[str]:
    """Decrypt ``source`` block by block into a tar and extract its plain, regular, size-bounded members."""
    with tempfile.TemporaryDirectory(prefix=".tsdb-unpack-", dir=target.parent) as scratch:
        archive_path = Path(scratch) / "series.tar"
        _open_file(source, archive_path, unseal)
        return _extract(archive_path, target)


def _open_file(source: Path, archive_path: Path, unseal: Opener) -> None:
    size, total, index = source.stat().st_size, 0, 0
    with source.open("rb") as reader, archive_path.open("wb") as out:
        while reader.tell() < size:
            header = reader.read(_LENGTH_BYTES)
            length = int.from_bytes(header, "big")
            if len(header) < _LENGTH_BYTES or not 0 < length <= MAX_FRAME_BYTES:
                message = "the metric archive is damaged"
                raise MetricsArchiveError(message)
            sealed = reader.read(length)
            if len(sealed) < length:
                message = "the metric archive is damaged"
                raise MetricsArchiveError(message)
            block = unseal(sealed, _frame_aad(index, last=reader.tell() >= size))
            total += len(block)
            if total > MAX_UNPACKED_BYTES:
                message = "the metric archive is too large"
                raise MetricsArchiveError(message)
            out.write(block)
            index += 1
    if index == 0:
        message = "the metric archive is damaged"
        raise MetricsArchiveError(message)


def _extract(archive_path: Path, target: Path) -> list[str]:
    names: list[str] = []
    total = 0
    try:
        with tarfile.open(archive_path, mode="r") as archive:
            for member in archive:
                _check_member(member)
                total += member.size
                if total > MAX_UNPACKED_BYTES:
                    message = "the metric archive is too large"
                    raise MetricsArchiveError(message)
                handle = archive.extractfile(member)
                if handle is None:
                    message = "the metric archive holds an unreadable member"
                    raise MetricsArchiveError(message)
                with handle, (target / member.name).open("wb") as out:
                    shutil.copyfileobj(handle, out, CHUNK_BYTES)
                (target / member.name).chmod(_PRIVATE_FILE_MODE)
                names.append(member.name)
    except TarError as exc:
        message = "the metric archive is damaged"
        raise MetricsArchiveError(message) from exc
    return names


def _check_member(member: TarInfo) -> None:
    if not member.isreg() or not is_store_file_name(member.name):
        message = "the metric archive holds an unexpected member"
        raise MetricsArchiveError(message)
