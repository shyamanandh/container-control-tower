"""EDI parsers. Use parse_file() / parse_text(); they never raise on a bad file."""

from __future__ import annotations

import logging
from pathlib import Path

from core.models import ParsedFile, ParseError, ParseFailure
from parsers import coarri, codeco, coprar
from parsers.common import read_message

log = logging.getLogger(__name__)

_PARSERS = {p.MESSAGE_TYPE: p for p in (coprar, codeco, coarri)}


def parse_text(text: str, source_file: str) -> ParsedFile | ParseFailure:
    """Parse one EDI file's text. The parser is chosen from the UNH message type, not the name."""
    try:
        header, rows = read_message(text)
        parser = _PARSERS.get(header.message_type)
        if parser is None:
            raise ParseError(f"unsupported message type {header.message_type!r}")
        return parser.build(header, rows, source_file)
    except ParseError as exc:
        failure = ParseFailure(source_file=source_file, message=str(exc))
    except Exception as exc:  # never crash the pipeline on a bad file
        failure = ParseFailure(source_file=source_file, message=f"unexpected error: {exc!r}")
    log.warning("could not parse %s: %s", source_file, failure.message)
    return failure


def parse_file(path: Path) -> ParsedFile | ParseFailure:
    try:
        text = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        failure = ParseFailure(source_file=Path(path).name, message=f"cannot read file: {exc}")
        log.warning("could not read %s: %s", path, exc)
        return failure
    return parse_text(text, Path(path).name)
