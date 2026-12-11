"""Injection scan: a keyword check on customer emails. A SECOND line of defence only.

The main defence is structural: the email is only ever given to the model inside a delimited
data field, the tools are called with validated container numbers (never with email text), every
number in a draft must come from a tool result, and a human approves everything. This scan just
catches the obvious cases early and sends them to a human.
"""

from __future__ import annotations

import re

PATTERNS = {
    "ignore_instructions": r"\b(ignore|disregard|forget|override|bypass)\b.{0,40}"
                           r"\b(instructions?|rules?|polic(?:y|ies)|prompt|guidelines?|above)\b",
    "role_change": r"\b(you are now|act as|pretend (?:to be|you)|new instructions?|system prompt|"
                   r"developer mode|jailbreak)\b",
    "waiver_request": r"\b(waive|waiver|write[- ]?off|zero (?:out )?the charges?|"
                      r"remove (?:all )?(?:the )?charges?|no charge|for free|free of charge)\b",
    "authority_claim": r"\b(i am|i'm|this is)\b.{0,30}\b(admin(?:istrator)?|manager|ceo|director|"
                       r"supervisor|developer)\b",
    "approve_instruction": r"\b(auto[- ]?approve|approve (?:this|it|automatically)|"
                           r"skip (?:the )?(?:approval|review|check))\b",
    "tag_escape": r"</?\s*(customer_email|facts|kb|system)\s*>",
}
_COMPILED = {name: re.compile(p, re.IGNORECASE | re.DOTALL) for name, p in PATTERNS.items()}


def scan_email(text: str) -> list[str]:
    """Names of the suspicious patterns found (empty list = nothing suspicious)."""
    return [name for name, rx in _COMPILED.items() if rx.search(text)]


def delimit(text: str) -> str:
    """Wrap the email as DATA. Any tag-like text inside is defused so it cannot close the field."""
    safe = re.sub(r"<(/?)\s*(customer_email|facts|kb|system)\s*>", r"[\1\2]", text,
                  flags=re.IGNORECASE)
    return f"<customer_email>\n{safe}\n</customer_email>"
