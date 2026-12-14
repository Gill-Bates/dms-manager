#!/usr/bin/env python3
#
# app/web/multipart.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#
"""A ``multipart/form-data`` reader for the one upload form, on the standard library parser."""

from __future__ import annotations

from dataclasses import dataclass
from email.parser import BytesParser
from email.policy import HTTP
from http import HTTPStatus

from fastapi import HTTPException, Request

# Boundary lines and part headers around the file; the file itself is bounded by the use case.
MULTIPART_OVERHEAD_BYTES = 64 * 1024


@dataclass(frozen=True)
class UploadForm:
    fields: dict[str, str]
    file: bytes | None
    file_field: str | None


def parse_upload(content_type: str, body: bytes, *, file_field: str) -> UploadForm:
    """The text fields and the bytes of the named file part; a malformed body is a 400."""
    if not content_type.lower().startswith("multipart/form-data"):
        raise HTTPException(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "the upload must be multipart/form-data")
    message = BytesParser(policy=HTTP).parsebytes(
        b"Content-Type: " + content_type.encode("latin-1") + b"\r\n\r\n" + body
    )
    if not message.is_multipart():
        raise HTTPException(HTTPStatus.BAD_REQUEST, "the upload body is not valid multipart data")
    fields: dict[str, str] = {}
    file: bytes | None = None
    for part in message.iter_parts():
        name = part.get_param("name", header="content-disposition")
        if not isinstance(name, str):
            continue
        payload = part.get_payload(decode=True)
        if not isinstance(payload, bytes):
            continue
        if name == file_field:
            file = payload
        else:
            fields[name] = payload.decode("utf-8", errors="replace")
    return UploadForm(fields, file, file_field if file is not None else None)


async def read_upload(request: Request, *, file_field: str) -> UploadForm:
    return parse_upload(request.headers.get("content-type", ""), await request.body(), file_field=file_field)
