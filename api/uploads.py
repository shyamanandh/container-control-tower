"""EDI upload: check the name and the content, then replace/load in ONE transaction.

Safety rules (each has a test):
  * the name is cut to its base name (both / and \\ count as separators), must look like
    [A-Za-z0-9._-]{1,100}, must end in .edi, and is never used as a path (files are parsed from
    memory and stored only in the database);
  * at most max_upload_bytes per file (read in chunks, stops early);
  * the content must be text that starts with UNB, after an optional UNA line;
  * the received time is the date and time INSIDE the file (UNB), never the wall clock: using
    today's date would move the data snapshot to today and make every container look months late.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import PureWindowsPath

import psycopg

from core.loader import UPDATE_VESSEL_STATUS, load_file
from core.models import ParsedFile, ParseFailure
from parsers import parse_text
from validation.engine import run_validation

NAME_OK = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")
# optional UNA service string advice ("UNA:+.? '", 9 characters), then the UNB header
EDI_START = re.compile(r"\A\s*(?:UNA.{6}\s*)?UNB[+:]", re.DOTALL)
UNB_TIME = re.compile(r"UNB\+[^+]*\+[^+]*\+[^+]*\+(\d{6}):(\d{4})")


class BadUpload(Exception):
    """A file that is refused. `status` is the HTTP status that fits the reason."""

    def __init__(self, reason: str, status: int = 422):
        super().__init__(reason)
        self.reason, self.status = reason, status


def sanitize_filename(raw: str | None) -> str:
    """The safe base name, or BadUpload. Never returns anything with a path in it."""
    if not raw or "\x00" in raw:
        raise BadUpload("the file has no usable name")
    # PureWindowsPath treats both / and \ as separators, so "..\\x", "a/b" and "C:\\x" all work.
    name = PureWindowsPath(raw.replace("/", "\\")).name
    if name in ("", ".", "..") or name != raw.strip() or ":" in raw:
        raise BadUpload("the file name must be a plain name without folders or special characters")
    if not NAME_OK.fullmatch(name):
        raise BadUpload("the file name may only use letters, digits, '.', '_' and '-' "
                        "(at most 100 characters, starting with a letter or digit)")
    if not name.lower().endswith(".edi"):
        raise BadUpload("only .edi files are accepted")
    return name


def display_name(raw: str | None) -> str:
    """A harmless version of a refused name to show in the response."""
    cleaned = re.sub(r"[^A-Za-z0-9._ -]", "?", (raw or "")[:60])
    return cleaned or "(no name)"


def decode_text(data: bytes) -> str:
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise BadUpload("the file is not text (it is not UTF-8)") from None


def looks_like_edi(text: str) -> bool:
    return EDI_START.match(text) is not None


def received_at_from_unb(text: str) -> datetime:
    """The interchange date/time in the UNB header (YYMMDD:HHMM)."""
    m = UNB_TIME.search(text)
    if not m:
        raise BadUpload("the UNB header has no date and time")
    try:
        return datetime.strptime(m.group(1) + m.group(2), "%y%m%d%H%M")
    except ValueError:
        raise BadUpload("the UNB date and time are not valid") from None


def read_limited(file_obj, limit: int, chunk: int = 65536) -> bytes:
    """Read at most `limit` bytes; one byte more means the file is too big (stops early)."""
    parts, total = [], 0
    while True:
        block = file_obj.read(min(chunk, limit + 1 - total))
        if not block:
            break
        parts.append(block)
        total += len(block)
        if total > limit:
            raise BadUpload(f"the file is larger than {limit} bytes", 413)
    return b"".join(parts)


@dataclass
class Accepted:
    name: str
    text: str
    digest: str
    received_at: datetime
    parsed: ParsedFile | ParseFailure
    replaces: bool


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def apply_files(conn: psycopg.Connection, accepted: list[Accepted], policy: dict) -> None:
    """Load every accepted file and re-run the rules, ALL in one transaction.

    A replaced file loses its old events and ALL its old issues first. If anything fails
    (the new file, the rules, the database), the transaction rolls back and the old data stays.
    """
    with conn.transaction():
        for item in accepted:
            if item.replaces:
                conn.execute("DELETE FROM issues WHERE source_file = %s", (item.name,))
            load_file(conn, item.name, {"received_at": item.received_at}, item.parsed,
                      item.digest)
        conn.execute(UPDATE_VESSEL_STATUS)
        run_validation(conn, policy)


def parse_upload(name: str, text: str) -> ParsedFile | ParseFailure:
    return parse_text(text, name)
