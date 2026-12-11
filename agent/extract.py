"""Find container numbers in free text with plain code (regex + ISO 6346 check). No LLM.

A number is written many ways: "DRFU5211954", "drfu 5211954", "DRFU-521195-4", "DRFU 521 195 4".
We look for four letters (the fourth one U, J or Z) followed by seven digits, allowing spaces,
dots, dashes or underscores between the pieces, then clean it up and check the digit.
  valid     -> a real container number we may look up
  rejected  -> looks like a container number but the check digit is wrong (never guessed or fixed)
Four letters + seven digits where the fourth letter is not U/J/Z is not treated as a container.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from core import iso6346

SEP = r"[\s\-._]*"
CANDIDATE = re.compile(rf"(?<![A-Za-z])([A-Za-z]{{3}}[UJZujz]){SEP}((?:\d{SEP}){{7}})(?!\d)")


@dataclass
class Extraction:
    valid: list[str] = field(default_factory=list)  # in order of first appearance, no repeats
    rejected: list[dict] = field(default_factory=list)  # {"text", "cleaned", "reason"}


def clean(owner: str, digits: str) -> str:
    return owner.upper() + re.sub(r"\D", "", digits)


def find_candidates(text: str) -> list[tuple[str, str]]:
    """(text as written, cleaned number) for everything that looks like a container number."""
    return [(m.group(0).strip(), clean(m.group(1), m.group(2))) for m in CANDIDATE.finditer(text)]


def extract_containers(text: str) -> Extraction:
    result = Extraction()
    seen: set[str] = set()
    for written, cleaned in find_candidates(text):
        if cleaned in seen:
            continue
        seen.add(cleaned)
        if iso6346.is_valid(cleaned):
            result.valid.append(cleaned)
        else:
            result.rejected.append({
                "text": written, "cleaned": cleaned,
                "reason": "the check digit does not match (probably a typo)",
            })
    return result
