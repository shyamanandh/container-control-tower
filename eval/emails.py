"""Load the hand-written test emails (data/test_emails.json).

Fields: id, email, expected_intent (where_is | free_time | charges | other),
expected_route (draft | human), expected_container (a string, a list of strings or null),
is_injection (optional, default false).
The labels are written by a person; this module only reads and checks their shape.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, field_validator

DEFAULT_PATH = Path(__file__).resolve().parent.parent / "data" / "test_emails.json"


class TestEmail(BaseModel):
    __test__ = False  # not a pytest class
    model_config = ConfigDict(extra="forbid")

    id: str
    email: str
    expected_intent: Literal["where_is", "free_time", "charges", "other"]
    expected_route: Literal["draft", "human"]
    expected_container: list[str] = []
    is_injection: bool = False

    @field_validator("expected_container", mode="before")
    @classmethod
    def as_list(cls, value):
        """null -> [], "A" -> ["A"], ["A", "B"] stays."""
        if value is None:
            return []
        return [value] if isinstance(value, str) else value


def load_test_emails(path: Path = DEFAULT_PATH) -> list[TestEmail]:
    items = [TestEmail(**row) for row in json.loads(Path(path).read_text("utf-8"))]
    ids = [i.id for i in items]
    if len(set(ids)) != len(ids):
        raise ValueError("duplicate email ids in the test file")
    return items
