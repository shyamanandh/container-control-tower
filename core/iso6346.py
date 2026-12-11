"""ISO 6346 helpers: container number check digit and (sample) size/type codes.

A container number looks like  CSQU 305438 3
  - 3 letters  = owner code
  - 1 letter   = category (U = freight container)
  - 6 digits   = serial number
  - 1 digit    = check digit, computed from the first 10 characters.
"""

from __future__ import annotations

import re

# Letters get values 10..38, skipping multiples of 11 (11, 22, 33).
_LETTER_VALUES: dict[str, int] = {}
_value = 10
for _ch in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
    if _value % 11 == 0:
        _value += 1
    _LETTER_VALUES[_ch] = _value
    _value += 1

_NUMBER_RE = re.compile(r"[A-Z]{3}[UJZ]\d{7}")

# --- ISO 6346 size/type code (4 characters, e.g. 22G1) -------------------------------------
# 1st = length, 2nd = width/height, 3rd+4th = type group + detail.
# The pattern is deliberately LENIENT: it accepts anything that looks like an ISO size/type
# code, because wrongly flagging a real code is worse than missing an odd one.
#   1st: 1-5 (10/20/30/40/45 ft) or a length letter. Confirmed in public sources: B C G H L M N.
#        A D E F K P are not confirmed, but allowed.
#   2nd: digits (confirmed: 0 2 4 5 6 8 9; 1 3 7 allowed) or the newer letters C D E F
#        (confirmed); L M N P are not confirmed, but allowed.
#   3rd: type group letter. Confirmed: G V R H U T B P S. A is not confirmed, but allowed.
#   4th: any digit (the detail digit differs by group, so we do not restrict it).
_TYPE_CODE_RE = re.compile(r"[1-5A-P][0-9C-FL-NP][GVRHUTBPSA][0-9]")

# Real codes seen in public code tables (Wikipedia "ISO 6346" overview, 2026). Any code on this
# list is always accepted, even if the pattern above were ever too strict for it.
KNOWN_TYPE_CODES: frozenset[str] = frozenset(
    {
        "20G0", "20G1", "20H0", "20P1", "20T0", "20T1", "20T2", "20T3", "20T4", "20T5",
        "20T6", "20T7", "20T8", "22B0", "22G0", "22G1", "22H0", "22P1", "22P3", "22R1",
        "22S1", "22T0", "22U1", "22V0", "22V2", "25G0", "26G0", "28T8", "28U1", "28V0",
        "29P0", "2EG0", "42G0", "42G1", "42R1", "42U1", "45B3", "45G0", "45G1", "45P3",
        "45R1", "45U1", "4CG0", "L0G1", "L2G1", "L5G1",
    }
)  # fmt: skip


def check_digit(first_ten: str) -> int:
    """Check digit for the first 10 characters (owner + category + serial)."""
    if len(first_ten) != 10:
        raise ValueError("need exactly 10 characters")
    total = 0
    for position, char in enumerate(first_ten):
        value = _LETTER_VALUES[char] if char.isalpha() else int(char)
        total += value * (2**position)
    return (total % 11) % 10


def has_valid_shape(container_no: str) -> bool:
    """3 letters + U/J/Z + 7 digits (the last digit is the check digit)."""
    return _NUMBER_RE.fullmatch(container_no) is not None


def is_valid(container_no: str) -> bool:
    """True if the number has the right shape AND the right check digit."""
    if not has_valid_shape(container_no):
        return False
    return check_digit(container_no[:10]) == int(container_no[10])


def make_number(owner_code: str, serial: int) -> str:
    """Build a valid container number from a 4-letter owner code (ending in U) and a serial."""
    first_ten = f"{owner_code}{serial:06d}"
    return f"{first_ten}{check_digit(first_ten)}"


def is_valid_type_code(code: str) -> bool:
    """On the known list, OR shaped like an ISO size/type code (see the pattern above)."""
    return code in KNOWN_TYPE_CODES or _TYPE_CODE_RE.fullmatch(code) is not None
