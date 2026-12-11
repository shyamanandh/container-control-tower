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

_NUMBER_RE = re.compile(r"^[A-Z]{3}[UJZ]\d{7}$")

# Sample list of valid ISO size/type codes (reference data for the demo).
# First char = length (2 = 20ft, 4 = 40ft), second = height/width, then type group + detail.
VALID_TYPE_CODES: frozenset[str] = frozenset(
    {"20G1", "22G1", "42G1", "45G1", "22R1", "45R1", "22U1", "42U1"}
)


def check_digit(first_ten: str) -> int:
    """Check digit for the first 10 characters (owner + category + serial)."""
    if len(first_ten) != 10:
        raise ValueError("need exactly 10 characters")
    total = 0
    for position, char in enumerate(first_ten):
        value = _LETTER_VALUES[char] if char.isalpha() else int(char)
        total += value * (2**position)
    return (total % 11) % 10


def is_valid(container_no: str) -> bool:
    """True if the number has the right shape AND the right check digit."""
    if not _NUMBER_RE.match(container_no):
        return False
    return check_digit(container_no[:10]) == int(container_no[10])


def make_number(owner_code: str, serial: int) -> str:
    """Build a valid container number from a 4-letter owner code (ending in U) and a serial."""
    first_ten = f"{owner_code}{serial:06d}"
    return f"{first_ten}{check_digit(first_ten)}"


def is_valid_type_code(code: str) -> bool:
    return code in VALID_TYPE_CODES
