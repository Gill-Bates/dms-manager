#!/usr/bin/env python3
#
# app/services/dkim_record.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Tag parsing and key judgement of a published DKIM record, shared by the status check and the page overview."""

from __future__ import annotations

import base64
import binascii

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

_ED25519_KEY_BYTES = 32


def parse_tags(record: str) -> dict[str, str]:
    tags: dict[str, str] = {}
    for part in record.split(";"):
        key, separator, value = part.partition("=")
        if separator:
            tags.setdefault(key.strip().lower(), value.strip())
    return tags


def public_key(record: str) -> str:
    """The ``p=`` value without whitespace; empty for a revoked or absent key."""
    return "".join(parse_tags(record).get("p", "").split())


def describe_key(record: str) -> tuple[str | None, int | None]:
    """Key type and size of a published record; the size is None where the key is unusable."""
    tags = parse_tags(record)
    key_type = tags.get("k", "rsa").lower()
    try:
        raw = base64.b64decode(public_key(record), validate=True)
    except binascii.Error, ValueError:
        return key_type, None
    if key_type == "ed25519":
        return key_type, _ED25519_KEY_BYTES * 8 if len(raw) == _ED25519_KEY_BYTES else None
    if key_type != "rsa":
        return key_type, None
    try:
        key = serialization.load_der_public_key(raw)
    except ValueError:
        return key_type, None
    return key_type, key.key_size if isinstance(key, rsa.RSAPublicKey) else None


def key_usable(record: str) -> bool:
    return describe_key(record)[1] is not None
