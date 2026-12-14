#!/usr/bin/env python3
#
# tests/web/test_multipart.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#
"""The multipart reader of the backup upload keeps the bytes of the file exactly."""

from __future__ import annotations

import os

import pytest
from fastapi import HTTPException

from app.web.multipart import parse_upload

BOUNDARY = "----dms-boundary"
CONTENT_TYPE = f"multipart/form-data; boundary={BOUNDARY}"


def _body(file: bytes) -> bytes:
    head = f'--{BOUNDARY}\r\nContent-Disposition: form-data; name="reauth_password"\r\n\r\nsecret\r\n'
    file_head = (
        f'--{BOUNDARY}\r\nContent-Disposition: form-data; name="file"; filename="b.dmsbak"\r\n'
        "Content-Type: application/octet-stream\r\n\r\n"
    )
    return head.encode() + file_head.encode() + file + f"\r\n--{BOUNDARY}--\r\n".encode()


def test_the_file_bytes_survive_line_breaks_nul_bytes_and_boundary_look_alikes() -> None:
    payload = b"DMSMBAK2\r\n\x00\xff\xfe" + os.urandom(4096) + b"\r\n--" + BOUNDARY.encode() + b"x\r\n\r\n"
    form = parse_upload(CONTENT_TYPE, _body(payload), file_field="file")
    assert form.file == payload
    assert form.fields == {"reauth_password": "secret"}


def test_an_empty_file_part_is_an_empty_file_and_a_missing_part_is_none() -> None:
    assert parse_upload(CONTENT_TYPE, _body(b""), file_field="file").file == b""
    assert parse_upload(CONTENT_TYPE, _body(b""), file_field="other").file is None


@pytest.mark.parametrize("content_type", ["application/x-www-form-urlencoded", "text/plain", ""])
def test_a_body_that_is_no_multipart_form_is_refused(content_type: str) -> None:
    with pytest.raises(HTTPException):
        parse_upload(content_type, b"a=b", file_field="file")
