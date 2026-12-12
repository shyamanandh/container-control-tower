"""NOISY mode, part 2: messy formatting and damaged files (applied to the finished EDI text).

Messy formatting is NOT a data error: a careful reader should load the same data and raise no
issue. Each messy file is recorded in the answer key with what was done, so the evaluation can
tell a false alarm caused by formatting from any other false alarm.

Kinds (what a real mailbox of EDI files looks like):
  crlf             Windows line endings
  blank_lines      an empty line between segments
  indent           segments indented with spaces
  trailing_spaces  spaces after the segment terminator
  una_prefix       the optional UNA service-string line before UNB
  extra_segment    a segment type we do not use (CNT, a control total)
  padded_number    spaces around the container number inside the EQD segment
  lowercase_number the container number written in lower case (some containers of the file)
  zero_padded_weight  the weight written with leading zeros

Damaged file: `truncated` = the text is cut off in the middle (no UNT / UNZ at the end).
"""

from __future__ import annotations

import random
import re

MESSY_KINDS = ("crlf", "blank_lines", "indent", "trailing_spaces", "una_prefix", "extra_segment",
               "padded_number", "lowercase_number", "zero_padded_weight")
EQD_RE = re.compile(r"^(EQD\+CN\+)([^+']+)(\+)", re.MULTILINE)
MEA_RE = re.compile(r"(MEA\+AAE\+G\+KGM:)(\d+)(')")


def make_messy(text: str, kinds: list[str], numbers: list[str]) -> str:
    """Return `text` written in a messier way. `numbers` = containers to write in lower case."""
    for kind in kinds:
        if kind == "lowercase_number":
            for no in numbers:
                text = text.replace(f"EQD+CN+{no}+", f"EQD+CN+{no.lower()}+")
        elif kind == "padded_number":
            text = EQD_RE.sub(lambda m: f"{m.group(1)} {m.group(2)} {m.group(3)}", text)
        elif kind == "zero_padded_weight":
            text = MEA_RE.sub(lambda m: f"{m.group(1)}{int(m.group(2)):08d}{m.group(3)}", text)
        elif kind == "extra_segment":
            # a valid extra segment INSIDE the message, and the UNT segment count is raised by 1
            text = re.sub(r"UNT\+(\d+)\+", lambda m: f"CNT+16:1'\nUNT+{int(m.group(1)) + 1}+",
                          text, count=1)
        elif kind == "trailing_spaces":
            text = text.replace("'\n", "'  \n")
        elif kind == "indent":
            text = "".join("   " + line for line in text.splitlines(keepends=True))
        elif kind == "blank_lines":
            text = text.replace("'\n", "'\n\n")
        elif kind == "una_prefix":
            text = "UNA:+.? '\n" + text
        elif kind == "crlf":
            text = text.replace("\r\n", "\n").replace("\n", "\r\n")
    return text


def truncate(text: str, rng: random.Random) -> str:
    """Cut the file off after a whole segment, somewhere between 40% and 75% of its length."""
    cut = int(len(text) * rng.uniform(0.40, 0.75))
    end = text.find("'\n", cut)
    return text[: end + 2] if end != -1 else text[:cut]


def pick_kinds(rng: random.Random) -> list[str]:
    return sorted(rng.sample(MESSY_KINDS, rng.choice([1, 2])), key=MESSY_KINDS.index)
