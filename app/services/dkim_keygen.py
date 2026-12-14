#!/usr/bin/env python3
#
# app/services/dkim_keygen.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""DKIM key generation into the manager's staging area.

The manager only stages keys. DMS 17 (`setup config dkim` with Rspamd) keeps productive keys in the config root as
`rspamd/dkim/<domain>-<selector>.private` (owner `_rspamd`, mode 0600, directory 0755), records the selector in
`rspamd/dkim_selectors.map` and names the `path` template in `rspamd/override.d/dkim_signing.conf`. Installing a staged
key there is a privileged step that is not implemented, so a staged key does not sign mail. The private key never
leaves the staging file; callers receive only the public DNS TXT record.
"""

from __future__ import annotations

import base64
import contextlib
import errno
import os
import re
import secrets
import stat
from collections.abc import Collection
from dataclasses import dataclass, replace
from pathlib import Path

from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from app.adapters.version_declaration import SHIPPED_RELEASE
from app.schemas.domain import DOMAIN_NAME
from app.services.dkim_record import key_usable

STAGING_DIR = "dkim-staging"
PRODUCTIVE_DIR = Path("rspamd") / "dkim"
SELECTOR_MAP = Path("rspamd") / "dkim_selectors.map"
SIGNING_CONF = Path("rspamd") / "override.d" / "dkim_signing.conf"
# Any `path` template other than the DMS 17 default makes the productive key location unknown.
DMS_PATH_TEMPLATE = f"{SHIPPED_RELEASE.config_root}/{PRODUCTIVE_DIR}/$domain-$selector.private"
KEY_SIZE = 2048
_STAGING_MODE = 0o700
_KEY_MODE = 0o600
_MAX_CONFIG_BYTES = 1 << 20
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_PATH_SETTING = re.compile(r'path\s*=\s*"([^"]*)"\s*;?')
_MAX_DOMAIN = 253
_MAP_FIELDS = 2
_BAD_DOMAIN = "the domain is not a valid DNS name"
_BAD_SELECTOR = "the selector must be one DNS label: letters, digits and inner hyphens, at most 63"
_UNMANAGED = "the domain is not managed by this mail server"
_DOMAINS_UNVERIFIABLE = "the managed domains could not be read"
_INSTALLED = "a DKIM key for this selector is already installed"
_UNVERIFIABLE = "the productive DKIM configuration could not be checked"
_NOT_REGULAR = "the staged key is not a regular file"
_NOT_RSA = "the staged key is not an RSA key"
_UNREADABLE = "the staged key could not be read"
_UNSAFE_STAGING = "the DKIM staging directory must belong to the manager with mode 0700"
_STAGED = "a DKIM key for this selector is already staged"
_NOT_DIRECTORY = "the DKIM staging path is a symbolic link or not a directory"


class DkimKeyError(ValueError):
    """A request the generator refuses; the message is safe to show to the user."""


@dataclass(frozen=True)
class StagedKey:
    domain: str
    selector: str
    record_name: str
    record_value: str
    # Selectors the productive selector map already names for the domain; the staged one is never among them.
    active_selectors: tuple[str, ...] = ()


def normalize_domain(domain: str) -> str:
    value = domain.strip(" ").lower().rstrip(".")
    if len(value) > _MAX_DOMAIN or not DOMAIN_NAME.fullmatch(value):
        raise DkimKeyError(_BAD_DOMAIN)
    return value


def normalize_selector(selector: str) -> str:
    value = selector.strip(" ").lower()
    if not _LABEL.fullmatch(value):
        raise DkimKeyError(_BAD_SELECTOR)
    return value


def key_file_name(domain: str, selector: str) -> str:
    """The DMS 17 Rspamd naming `<domain>-<selector>.private`, proven against `setup config dkim` of the image."""
    return f"{domain}-{selector}.private"


def dns_record(private_key: rsa.RSAPrivateKey, domain: str, selector: str) -> StagedKey:
    der = private_key.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    value = f"v=DKIM1; k=rsa; p={base64.b64encode(der).decode('ascii')}"
    return StagedKey(domain, selector, f"{selector}._domainkey.{domain}", value)


def generate_staged_key(
    managed_dir: Path,
    config_dir: Path | None,
    domain: str,
    selector: str,
    *,
    managed_domains: Collection[str] | None,
) -> StagedKey:
    """Generate an RSA key into `<managed>/dkim-staging/`; never overwrites a staged or a productive key.

    Args:
        managed_dir: The manager's managed directory that holds the staging directory.
        config_dir: The DMS config root, read only to detect productive keys and selectors.
        domain: The requested domain; it must be one of `managed_domains`.
        selector: The requested selector, one DNS label.
        managed_domains: The domains of the authoritative domain list; None when it could not be read.

    Raises:
        DkimKeyError: invalid input, a domain that is not managed, an existing key for the pair, managed domains or
            a productive configuration that cannot be read (fail closed), or an unsafe staging directory.
    """
    domain = normalize_domain(domain)
    selector = normalize_selector(selector)
    if managed_domains is None:
        raise DkimKeyError(_DOMAINS_UNVERIFIABLE)
    if domain not in managed_domains:
        raise DkimKeyError(_UNMANAGED)
    name = key_file_name(domain, selector)
    active = ensure_not_productive(config_dir, domain, selector)
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=KEY_SIZE)
    pem = private_key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    staging = _open_staging(managed_dir)
    try:
        _publish_exclusive(staging, name, pem)
    finally:
        os.close(staging)
    return replace(dns_record(private_key, domain, selector), active_selectors=active)


def ensure_not_productive(config_dir: Path | None, domain: str, selector: str) -> tuple[str, ...]:
    """Refuse unless the DMS config root proves that no productive key or selector entry exists for the pair.

    Only ENOENT counts as absent; any other error, a missing config root, a non-default `path` template or a
    selector map line that is not `<domain> <selector>` refuses. Returns the domain's other mapped selectors.
    """
    if config_dir is None:
        raise DkimKeyError(_UNVERIFIABLE)
    try:
        root = os.open(config_dir, os.O_RDONLY | os.O_DIRECTORY)
    except OSError as error:
        raise DkimKeyError(_UNVERIFIABLE) from error
    try:
        conf = _read_optional(root, SIGNING_CONF)
        if conf is not None and any(template != DMS_PATH_TEMPLATE for template in _path_templates(conf)):
            raise DkimKeyError(_UNVERIFIABLE)
        try:
            os.stat(PRODUCTIVE_DIR / key_file_name(domain, selector), dir_fd=root, follow_symlinks=False)
        except FileNotFoundError:
            pass
        except OSError as error:
            raise DkimKeyError(_UNVERIFIABLE) from error
        else:
            raise DkimKeyError(_INSTALLED)
        active = _mapped_selectors(_read_optional(root, SELECTOR_MAP) or "", domain)
    finally:
        os.close(root)
    if selector in active:
        raise DkimKeyError(_INSTALLED)
    return active


def productive_key_exists(config_dir: Path | None, domain: str, selector: str) -> bool:
    """Whether the productive private key file exists; decided by `stat` only, the key is never opened."""
    if config_dir is None:
        return False
    try:
        key = config_dir / PRODUCTIVE_DIR / key_file_name(normalize_domain(domain), normalize_selector(selector))
        key.lstat()
    except OSError, DkimKeyError:
        return False
    return True


def productive_selectors(config_dir: Path | None, domain: str) -> tuple[str, ...]:
    """Selectors that have a productive private key for the domain, from the key directory listing only.
    The manager can list the directory but never read a key. An unreadable directory yields no selectors.
    """
    if config_dir is None:
        return ()
    try:
        domain = normalize_domain(domain)
        names = [entry.name for entry in (config_dir / PRODUCTIVE_DIR).iterdir()]
    except OSError, DkimKeyError:
        return ()
    prefix, suffix = f"{domain}-", ".private"
    found = []
    for name in names:
        label = name[len(prefix) : -len(suffix)] if name.startswith(prefix) and name.endswith(suffix) else ""
        if _LABEL.fullmatch(label) and productive_key_exists(config_dir, domain, label):
            found.append(label)
    return tuple(sorted(found))


def mapped_selectors(config_dir: Path | None, domain: str) -> tuple[str, ...] | None:
    """The selectors the productive selector map names for the domain; None when the map cannot be read."""
    if config_dir is None:
        return None
    try:
        root = os.open(config_dir, os.O_RDONLY | os.O_DIRECTORY)
    except OSError:
        return None
    try:
        return _mapped_selectors(_read_optional(root, SELECTOR_MAP) or "", normalize_domain(domain))
    except DkimKeyError:
        return None
    finally:
        os.close(root)


def productive_record(config_dir: Path | None, domain: str, selector: str) -> StagedKey | None:
    """The public record of an installed key from its readable `.public.dns.txt` (DMS 17 writes it next to the key)."""
    if config_dir is None:
        return None
    try:
        domain, selector = normalize_domain(domain), normalize_selector(selector)
        root = os.open(config_dir, os.O_RDONLY | os.O_DIRECTORY)
    except OSError, DkimKeyError:
        return None
    try:
        text = _read_optional(root, PRODUCTIVE_DIR / f"{domain}-{selector}.public.dns.txt")
    except DkimKeyError:
        return None
    finally:
        os.close(root)
    value = (text or "").strip()
    if not key_usable(value):
        return None
    return StagedKey(domain, selector, f"{selector}._domainkey.{domain}", value)


def _mapped_selectors(selector_map: str, domain: str) -> tuple[str, ...]:
    selectors = []
    for line in selector_map.splitlines():
        fields = line.split()
        if not fields or fields[0].startswith("#"):
            continue
        if len(fields) != _MAP_FIELDS:
            raise DkimKeyError(_UNVERIFIABLE)
        if fields[0].lower() == domain:
            selectors.append(fields[1].lower())
    return tuple(selectors)


def _read_optional(root: int, relative: Path) -> str | None:
    try:
        handle = os.open(relative, os.O_RDONLY | os.O_NONBLOCK, dir_fd=root)
    except FileNotFoundError:
        return None
    except OSError as error:
        raise DkimKeyError(_UNVERIFIABLE) from error
    try:
        with os.fdopen(handle, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise DkimKeyError(_UNVERIFIABLE)
            data = stream.read(_MAX_CONFIG_BYTES + 1)
    except OSError as error:
        raise DkimKeyError(_UNVERIFIABLE) from error
    if len(data) > _MAX_CONFIG_BYTES:
        raise DkimKeyError(_UNVERIFIABLE)
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as error:
        raise DkimKeyError(_UNVERIFIABLE) from error


def _path_templates(conf: str) -> list[str]:
    templates = []
    for line in conf.splitlines():
        content = line.split("#", 1)[0].strip()
        if content.startswith("path"):
            match = _PATH_SETTING.fullmatch(content)
            templates.append(match.group(1) if match else "")
    return templates


def staged_record(managed_dir: Path, domain: str, selector: str) -> StagedKey | None:
    """The public record of a staged key, or None when none is staged.

    Raises:
        DkimKeyError: the staged entry is not a readable regular file with an RSA key.
    """
    domain = normalize_domain(domain)
    selector = normalize_selector(selector)
    try:
        staging = _open_staging(managed_dir, create=False)
    except FileNotFoundError:
        return None
    try:
        try:
            handle = os.open(key_file_name(domain, selector), os.O_RDONLY | os.O_NOFOLLOW, dir_fd=staging)
        except FileNotFoundError:
            return None
        except OSError as error:
            raise DkimKeyError(_UNREADABLE) from error
        with os.fdopen(handle, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise DkimKeyError(_NOT_REGULAR)
            key = serialization.load_pem_private_key(stream.read(), password=None)
    except (OSError, ValueError, TypeError, UnsupportedAlgorithm) as error:
        if isinstance(error, DkimKeyError):
            raise
        raise DkimKeyError(_UNREADABLE) from error
    finally:
        os.close(staging)
    if not isinstance(key, rsa.RSAPrivateKey):
        raise DkimKeyError(_NOT_RSA)
    return dns_record(key, domain, selector)


def _open_staging(managed_dir: Path, *, create: bool = True) -> int:
    parent = os.open(managed_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if create:
            with contextlib.suppress(FileExistsError):
                os.mkdir(STAGING_DIR, _STAGING_MODE, dir_fd=parent)
        try:
            handle = os.open(STAGING_DIR, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
        except OSError as error:
            if error.errno in {errno.ELOOP, errno.ENOTDIR}:
                raise DkimKeyError(_NOT_DIRECTORY) from error
            raise
    finally:
        os.close(parent)
    info = os.fstat(handle)
    if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != _STAGING_MODE:
        os.close(handle)
        raise DkimKeyError(_UNSAFE_STAGING)
    return handle


def _publish_exclusive(directory: int, name: str, data: bytes) -> None:
    """Write to a random temporary name, then link it to `name`; the final name only ever holds a complete key."""
    if _exists(directory, name):
        raise DkimKeyError(_STAGED)
    temporary = f".{name}.{secrets.token_hex(8)}.tmp"
    handle = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, _KEY_MODE, dir_fd=directory)
    try:
        try:
            view = memoryview(data)
            while view:
                view = view[os.write(handle, view) :]
            os.fsync(handle)
        finally:
            os.close(handle)
        try:
            os.link(temporary, name, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)
        except FileExistsError as error:
            raise DkimKeyError(_STAGED) from error
    finally:
        # Cleanup must not replace the original error; a leftover temporary name holds no published key.
        with contextlib.suppress(OSError):
            os.unlink(temporary, dir_fd=directory)
    os.fsync(directory)


def _exists(directory: int, name: str) -> bool:
    try:
        os.stat(name, dir_fd=directory, follow_symlinks=False)
    except FileNotFoundError:
        return False
    return True
