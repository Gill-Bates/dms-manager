#!/usr/bin/env python3
#
# docker/image/pristine.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Pristine store of the configuration trees that DMS `_setup()` modifies (ADR-005 Patch_Inventory, HD3).

`build` runs once at image build, before any setup: it copies the trees into a root-owned read-only store and
writes `manifest.json` with type, mode, owner and SHA-256 of every entry; the Dockerfile pins the manifest hash.
`restore` runs in the executor before a retried DMS start: it makes the live trees equal to the store again.
The restore walks use directory file descriptors and never follow a link; the build uses os.walk and shutil.copytree.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
import stat
import sys
from pathlib import Path
from typing import Any

MANIFEST_NAME = "manifest.json"
TREE_NAME = "tree"
_COPY_CHUNK = 1024 * 1024
MIN_ARGUMENTS = 4
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
_FILE_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC


class PristineError(Exception):
    """The store is not trustworthy or a tree could not be restored."""


def _digest(path: Path) -> str:
    sha = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(_COPY_CHUNK):
            sha.update(chunk)
    return sha.hexdigest()


def _scan(path: Path, base: Path) -> dict[str, dict[str, Any]]:
    entries: dict[str, dict[str, Any]] = {}
    for current, directories, files in os.walk(path, followlinks=False):
        for name in [*directories, *files]:
            full = Path(current) / name
            info = full.lstat()
            entry: dict[str, Any] = {"mode": stat.S_IMODE(info.st_mode), "uid": info.st_uid, "gid": info.st_gid}
            if stat.S_ISLNK(info.st_mode):
                entry.update(type="link", target=str(full.readlink()))
            elif stat.S_ISDIR(info.st_mode):
                entry["type"] = "dir"
            elif stat.S_ISREG(info.st_mode):
                if info.st_nlink > 1:
                    message = f"{full}: hard links are not supported"
                    raise PristineError(message)
                entry.update(type="file", sha256=_digest(full))
            else:
                message = f"{full}: only files, directories and links are supported"
                raise PristineError(message)
            entries["/" + str(full.relative_to(base))] = entry
    return entries


def build(store: Path, trees: list[str], owner: int = 0, base: Path = Path("/")) -> None:
    """Copy `trees` into `store` and write the manifest; a tree that does not exist is recorded as absent."""
    manifest: dict[str, Any] = {"trees": {}, "entries": {}}
    store.mkdir(parents=True, exist_ok=True)
    for tree in sorted(trees):
        wanted = Path(tree)
        root = base / wanted.relative_to("/")
        if not wanted.is_absolute() or ".." in wanted.parts or root.is_symlink():
            message = f"{tree}: not an absolute path without links"
            raise PristineError(message)
        if not root.exists():
            manifest["trees"][tree] = None
            continue
        info = root.lstat()
        manifest["trees"][tree] = {"mode": stat.S_IMODE(info.st_mode), "uid": info.st_uid, "gid": info.st_gid}
        manifest["entries"].update(_scan(root, base))
        destination = store / TREE_NAME / wanted.relative_to("/")
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(root, destination, symlinks=True)
    for path, entry in manifest["entries"].items():
        if entry["type"] == "file":
            target = store / TREE_NAME / Path(path).relative_to("/")
            target.chmod(0o444)
            os.chown(target, owner, owner)
    for directory in [
        store / TREE_NAME,
        *(p for p in (store / TREE_NAME).rglob("*") if p.is_dir() and not p.is_symlink()),
    ]:
        directory.chmod(0o555)
        os.chown(directory, owner, owner)
    manifest_path = store / MANIFEST_NAME
    manifest_path.write_text(json.dumps(manifest, sort_keys=True, indent=1) + "\n", encoding="utf-8")
    manifest_path.chmod(0o444)
    os.chown(manifest_path, owner, owner)
    store.chmod(0o555)
    os.chown(store, owner, owner)


def load_manifest(store: Path, owner: int = 0) -> dict[str, Any]:
    """Read the manifest only from a store that nobody but `owner` can write to."""
    for path in (store, store / MANIFEST_NAME):
        info = path.lstat()
        if info.st_uid != owner or info.st_mode & 0o022 or stat.S_ISLNK(info.st_mode):
            message = f"{path}: not owned by uid {owner} or writable by others"
            raise PristineError(message)
    try:
        manifest = json.loads((store / MANIFEST_NAME).read_text(encoding="utf-8"))
        trees = manifest["trees"]
        entries = manifest["entries"]
    except (OSError, ValueError, KeyError, TypeError) as error:
        message = f"the pristine manifest is unreadable: {error}"
        raise PristineError(message) from error
    for tree in trees:
        if not isinstance(tree, str) or not tree.startswith("/etc/") or ".." in Path(tree).parts:
            message = f"{tree!r}: a pristine tree must be an absolute path below /etc"
            raise PristineError(message)
    return {"trees": trees, "entries": entries}


def _names(directory_fd: int) -> list[str]:
    with os.scandir(directory_fd) as scan:
        return [item.name for item in scan]


def _open_dir(parent_fd: int, name: str) -> int:
    return os.open(name, _DIR_FLAGS, dir_fd=parent_fd)


def _remove(parent_fd: int, name: str) -> None:
    info = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
    if not stat.S_ISDIR(info.st_mode):
        os.unlink(name, dir_fd=parent_fd)
        return
    child = _open_dir(parent_fd, name)
    try:
        for entry in _names(child):
            _remove(child, entry)
    finally:
        os.close(child)
    os.rmdir(name, dir_fd=parent_fd)


def _same_file(directory_fd: int, name: str, entry: dict[str, Any], source: Path) -> bool:
    try:
        descriptor = os.open(name, _FILE_FLAGS, dir_fd=directory_fd)
    except OSError:
        return False
    with os.fdopen(descriptor, "rb") as handle:
        info = os.fstat(handle.fileno())
        if (stat.S_IMODE(info.st_mode), info.st_uid, info.st_gid) != (entry["mode"], entry["uid"], entry["gid"]):
            return False
        sha = hashlib.sha256()
        while chunk := handle.read(_COPY_CHUNK):
            sha.update(chunk)
    return sha.hexdigest() == entry["sha256"] and source.is_file()


def _unlink_quiet(directory_fd: int, name: str) -> None:
    with contextlib.suppress(FileNotFoundError):
        os.unlink(name, dir_fd=directory_fd)


def _write_file(directory_fd: int, name: str, entry: dict[str, Any], source: Path) -> None:
    temporary = f".pristine-{name}.new"
    _unlink_quiet(directory_fd, temporary)
    source_fd = os.open(source, _FILE_FLAGS)
    try:
        target_fd = os.open(
            temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=directory_fd
        )
        try:
            sha = hashlib.sha256()
            with (
                os.fdopen(source_fd, "rb", closefd=False) as reader,
                os.fdopen(target_fd, "wb", closefd=False) as writer,
            ):
                while chunk := reader.read(_COPY_CHUNK):
                    sha.update(chunk)
                    writer.write(chunk)
            if sha.hexdigest() != entry["sha256"]:
                message = f"{source}: the store file does not match its manifest hash"
                raise PristineError(message)
            os.fchown(target_fd, entry["uid"], entry["gid"])
            os.fchmod(target_fd, entry["mode"])
            os.fsync(target_fd)
        finally:
            os.close(target_fd)
        os.rename(temporary, name, src_dir_fd=directory_fd, dst_dir_fd=directory_fd)
    except BaseException:
        _unlink_quiet(directory_fd, temporary)
        raise
    finally:
        os.close(source_fd)


def _apply_metadata(descriptor: int, entry: dict[str, Any]) -> None:
    os.fchown(descriptor, entry["uid"], entry["gid"])
    os.fchmod(descriptor, entry["mode"])


def _sync_directory(directory_fd: int, directory: str, store: Path, entries: dict[str, Any]) -> None:
    desired = {Path(path).name: entry for path, entry in entries.items() if str(Path(path).parent) == directory}
    for name in _names(directory_fd):
        if name not in desired:
            _remove(directory_fd, name)
    for name, entry in sorted(desired.items()):
        path = f"{directory.rstrip('/')}/{name}"
        source = store / TREE_NAME / Path(path).relative_to("/")
        try:
            current = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
        except FileNotFoundError:
            current = None
        kind = entry["type"]
        if current is not None:
            current_kind = (
                "link" if stat.S_ISLNK(current.st_mode) else "dir" if stat.S_ISDIR(current.st_mode) else "file"
            )
            if current_kind != kind or (kind == "link" and os.readlink(name, dir_fd=directory_fd) != entry["target"]):
                _remove(directory_fd, name)
                current = None
        if kind == "link":
            if current is None:
                os.symlink(entry["target"], name, dir_fd=directory_fd)
            os.chown(name, entry["uid"], entry["gid"], dir_fd=directory_fd, follow_symlinks=False)
        elif kind == "dir":
            if current is None:
                os.mkdir(name, 0o700, dir_fd=directory_fd)
            child = _open_dir(directory_fd, name)
            try:
                _apply_metadata(child, entry)
                _sync_directory(child, path, store, entries)
            finally:
                os.close(child)
        elif not _same_file(directory_fd, name, entry, source):
            _write_file(directory_fd, name, entry, source)


def _open_parent(root: Path, tree: str) -> tuple[int, str]:
    parts = Path(tree).relative_to("/").parts
    descriptor = os.open(root, _DIR_FLAGS)
    try:
        for part in parts[:-1]:
            try:
                child = _open_dir(descriptor, part)
            except FileNotFoundError:
                os.mkdir(part, 0o755, dir_fd=descriptor)
                child = _open_dir(descriptor, part)
            os.close(descriptor)
            descriptor = child
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor, parts[-1]


def restore(store: Path, root: Path = Path("/"), owner: int = 0) -> list[str]:
    """Make every pristine tree below `root` equal to the store again; returns the trees that were handled."""
    manifest = load_manifest(store, owner)
    handled: list[str] = []
    for tree, meta in sorted(manifest["trees"].items()):
        parent_fd, name = _open_parent(root, tree)
        try:
            try:
                present = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
            except FileNotFoundError:
                present = None
            if meta is None:
                if present is not None:
                    _remove(parent_fd, name)
            else:
                if present is not None and not stat.S_ISDIR(present.st_mode):
                    _remove(parent_fd, name)
                    present = None
                if present is None:
                    os.mkdir(name, 0o700, dir_fd=parent_fd)
                top = _open_dir(parent_fd, name)
                try:
                    _apply_metadata(top, meta)
                    _sync_directory(top, tree, store, manifest["entries"])
                finally:
                    os.close(top)
        finally:
            os.close(parent_fd)
        handled.append(tree)
    return handled


def main(argv: list[str]) -> int:
    if len(argv) < MIN_ARGUMENTS or argv[1] != "build":
        sys.stderr.write("usage: pristine.py build STORE TREE...\n")
        return 2
    build(Path(argv[2]), argv[3:])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
