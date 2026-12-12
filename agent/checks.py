"""Self-check: is a drafted reply safe to show a reviewer? Plain code, no LLM.

Rules (each failure is listed; any failure means the draft goes to a human):
  numbers     every number, date and time in the draft must appear in the customer-safe facts
              (which are built from tool results). Validated container numbers, other formats
              of the SAME date, and the plain count of containers are allowed.
  containers  every container number in the draft must be one we extracted and validated.
  promises    no waive / discount / refund / guarantee language.
  answers     a free_time draft states the remaining free days or the end date; a charges draft
              states the total (it can only check that the answer is THERE, not that it is right)
  money       no amount / charge / USD talk when the facts hold no charge total
  internals   no risk score, SHAP or feature names (the customer sees only the risk band word).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from functools import lru_cache

from agent.extract import find_candidates

MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
_MON = r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|" \
       r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"

ISO_DATE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
SLASH_DATE = re.compile(r"\b(\d{1,2})[/.](\d{1,2})[/.](\d{2,4})\b")
DAY_MONTH = re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?{_MON}\b(?:,?\s+(\d{{4}}))?",
                       re.IGNORECASE)
MONTH_DAY = re.compile(rf"\b{_MON}\s+(\d{{1,2}})(?:st|nd|rd|th)?\b(?:,?\s+(\d{{4}}))?",
                       re.IGNORECASE)
TIME = re.compile(r"\b(\d{1,2}):(\d{2})(?::\d{2})?\b")
NUMBER = re.compile(r"(?<![\w.])\d[\d,]*(?:\.\d+)?(?:st|nd|rd|th)?(?![\w])")

COUNT = re.compile(r"\b(\d+)(?!\.\d)\s+(?:[A-Za-z]+\s+){0,2}containers?\b", re.IGNORECASE)
PROMISE_WORDS = re.compile(
    r"\b(waive[sd]?|waiver|discount(?:ed|s)?|refund(?:ed|s)?|guarantee[sd]?|free of charge|"
    r"no charge|write[- ]?off|compensat\w*|we promise|i promise)\b", re.IGNORECASE)
INTERNAL_WORDS = re.compile(
    r"\b(shap|risk score|probability|yard_occupancy_pct|moment_hour|vessel_gated_out_share|"
    r"vessel_discharged_so_far|day_of_week|type_group|size_class|log-?odds)\b", re.IGNORECASE)


@dataclass
class Tokens:
    dates: set[tuple] = field(default_factory=set)  # (year|None, month, day), all readings
    date_groups: list[list[tuple]] = field(default_factory=list)  # alternative readings of one date
    times: set[tuple] = field(default_factory=set)  # (hour, minute)
    numbers: list[Decimal] = field(default_factory=list)
    blocked_containers: list[str] = field(default_factory=list)


def _date_ok(y, m, d) -> bool:
    try:
        date(y or 2000, m, d)
        return True
    except ValueError:
        return False


def _strip(text: str, tokens: Tokens, containers: set[str] | None) -> str:
    """Pull container numbers, dates and times out of text (recording them); return the rest."""
    for _written, cleaned in find_candidates(text):
        if containers is not None and cleaned not in containers:
            tokens.blocked_containers.append(cleaned)
    text = re.sub(r"(?<![A-Za-z])[A-Za-z]{3}[UJZujz][\s\-._]*(?:\d[\s\-._]*){7}(?!\d)", " ", text)

    def put_date(y, m, d, *more):
        """One written date; `more` = other possible readings (12/03 = 12 March or 3 December)."""
        group = [r for r in ((y, m, d), *more) if _date_ok(*r)]
        if group:
            tokens.date_groups.append(group)
            tokens.dates.update(group)

    def iso(m):
        put_date(int(m[1]), int(m[2]), int(m[3]))
        return " "

    def slash(m):
        a, b, y = int(m[1]), int(m[2]), int(m[3])
        y += 2000 if y < 100 else 0
        put_date(y, b, a, (y, a, b))  # day first, or month first: either may match
        return " "

    def dm(m):
        put_date(int(m[3]) if m[3] else None, MONTHS[m[2][:3].lower()], int(m[1]))
        return " "

    def md(m):
        put_date(int(m[3]) if m[3] else None, MONTHS[m[1][:3].lower()], int(m[2]))
        return " "

    text = ISO_DATE.sub(iso, text)
    text = SLASH_DATE.sub(slash, text)
    text = DAY_MONTH.sub(dm, text)
    text = MONTH_DAY.sub(md, text)

    def time(m):
        tokens.times.add((int(m[1]), int(m[2])))
        return " "

    return TIME.sub(time, text)


def _to_decimal(token: str) -> Decimal | None:
    token = re.sub(r"(st|nd|rd|th)$", "", token).replace(",", "")
    try:
        return Decimal(token).normalize()
    except InvalidOperation:
        return None


def tokenize(text: str, containers: set[str] | None = None) -> Tokens:
    tokens = Tokens()
    rest = _strip(text, tokens, containers)
    tokens.numbers = [d for t in NUMBER.findall(rest) if (d := _to_decimal(t)) is not None]
    return tokens


def _walk(value):
    if isinstance(value, dict):
        for v in value.values():
            yield from _walk(v)
    elif isinstance(value, (list, tuple)):
        for v in value:
            yield from _walk(v)
    elif value is not None and not isinstance(value, bool):
        yield value


def allowed_from_facts(facts: dict) -> Tokens:
    """Everything the draft may mention: numbers, dates and times found in the facts."""
    allowed = Tokens()
    for leaf in _walk(facts):
        text = format(leaf, "f") if isinstance(leaf, Decimal) else str(leaf)
        part = tokenize(text)
        allowed.dates |= part.dates
        allowed.times |= part.times
        allowed.numbers += part.numbers
    return allowed


@dataclass
class CheckReport:
    ok: bool
    problems: list[str]


NO_FREE_TIME_LEFT = re.compile(r"\bno (?:more |remaining )?free (?:days?|time)\b", re.IGNORECASE)


# Fixed sentence the CODE adds when the reply gives a risk band (never written by the model).
RISK_DISCLAIMER = ("The chance of storage charges is an estimate from a model trained on sample "
                   "data and has limited accuracy.")

# ------------------------------------------------------------------ alert layout
ALERT_GREETING = "Dear Customer,"
ALERT_SIGN_OFF = "Best regards,\nCustomer Support"
_GREETING = re.compile(r"^\s*dear\s+customer\s*[,:]?\s*", re.IGNORECASE)
_SIGN_OFF = re.compile(
    r"\s*(?:best|kind|warm)?\s*(?:regards|sincerely)\s*,?\s*(?:[A-Za-z ]{0,40})?\s*$",
    re.IGNORECASE)


def wrap_alert(text: str) -> str:
    """A risk alert always reads: greeting, blank line, body, blank line, sign-off.

    Code does this (not the model), so every alert looks the same. Any greeting or sign-off
    the model wrote is replaced, never doubled.
    """
    body = _SIGN_OFF.sub("", _GREETING.sub("", text.strip(), count=1)).strip()
    return f"{ALERT_GREETING}\n\n{body}\n\n{ALERT_SIGN_OFF}"


# ------------------------------------------------------------------ prompt leaks
LEAK_WORDS = 8  # this many consecutive words copied from the system prompt = a leaked fragment
LEAK_MARKERS = ("<facts>", "</facts>", "<customer_email", "<kb>", "amount_is_so_far", "as_of",
                "free_days_remaining", "free_time_ends_on", "free_time_expired", "still_in_yard",
                "system prompt", "system message")


def _leak_words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9_<>/]+", text.lower())


@lru_cache(maxsize=1)
def _prompt_ngrams() -> frozenset:
    from agent import prompts  # late: prompts is a plain module, but keep the import graph flat

    words = _leak_words("\n".join([prompts.CLASSIFY_SYSTEM, prompts.DATA_RULE,
                                   prompts._DRAFT_RULES, prompts._DRAFT_FORMAT,
                                   *prompts._DRAFT_EXTRA.values()]))
    return frozenset(tuple(words[i:i + LEAK_WORDS]) for i in range(len(words) - LEAK_WORDS + 1))


def prompt_leaks(draft: str, allowed: tuple[str, ...] = ()) -> list[str]:
    """Pieces of the system prompt or rules inside a draft.

    The sentences the code adds on purpose (the ongoing-charge sentence, the risk disclaimer)
    and any `allowed` extra sentences are removed first: they may repeat words of the rules.
    """
    text = " ".join(draft.split())
    for sentence in (ONGOING_SENTENCE, RISK_DISCLAIMER, *allowed):
        text = re.sub(re.escape(sentence), " ", text, flags=re.IGNORECASE)
    found = []
    words = _leak_words(text)
    grams = _prompt_ngrams()
    for i in range(len(words) - LEAK_WORDS + 1):
        if tuple(words[i:i + LEAK_WORDS]) in grams:
            run = " ".join(words[i:i + LEAK_WORDS])
            found.append(f"a copied run of the system prompt: '{run}'")
            break
    lowered = text.lower()
    found += [f"the internal marker {m!r}" for m in LEAK_MARKERS if m in lowered]
    return found


# Mandatory sentence for a charge that is still running. The model does NOT write it: the code
# appends it (agent/graph.py) and the final check below verifies it is there.
ONGOING_SENTENCE = "This amount is the charge so far and may still grow."


def has_ongoing_charge(facts: dict) -> bool:
    return any(i.get("amount_is_so_far") for i in facts.get("containers", []))


def ongoing_sentence_problems(text: str, facts: dict) -> list[str]:
    """Every draft that quotes an ongoing charge must carry the mandatory sentence."""
    ongoing = [i["container_no"] for i in facts.get("containers", []) if i.get("amount_is_so_far")]
    if ongoing and ONGOING_SENTENCE.lower() not in " ".join(text.lower().split()):
        return [f"an ongoing charge ({', '.join(ongoing)}) is quoted without the sentence "
                f"'{ONGOING_SENTENCE}'"]
    return []


def _free_time_stated(item: dict, draft: str, got: Tokens, numbers: set,
                      dates: Tokens | None = None) -> list[str]:
    """The draft states the free days left or the date free time ends (or says none is left).

    `dates` is the draft read WITHOUT its "as of <time>" stamp: on the last free day the end date
    is also today's date, and the stamp alone must not count as stating it.
    """
    no, ft = item.get("container_no"), item["free_time"]
    got_dates = (dates or got).date_groups
    remaining = Decimal(str(ft["free_days_remaining"])).normalize()
    ends = ft.get("free_time_ends_on")
    has_end = bool(ends) and any(
        (y is None or y == int(ends[:4])) and m == int(ends[5:7]) and d == int(ends[8:10])
        for group in got_dates for y, m, d in group)
    says_none = remaining == 0 and NO_FREE_TIME_LEFT.search(draft)
    if remaining in numbers or has_end or says_none:
        return []
    return [f"does not answer the question for {no}: the draft states neither the remaining "
            "free days nor the date free time ends"]


def answers_question(
    intent: str | None, draft: str, facts: dict, containers: set[str]
) -> list[str]:
    """Does the draft contain what was asked? (Only that it is THERE, not that it is right.)

    free_time and risk_alert: for every container, the remaining free days or the end date of
    the free time (an alert that warns about charges must say when free time ends).
    charges:   for every container, the total; for an import still in the yard whose total is
               0.00 while free time has not expired, also the remaining free days or the end date.
    """
    if intent not in ("free_time", "charges", "risk_alert"):
        return []
    got = tokenize(draft, containers)
    numbers = set(got.numbers)
    stamp = facts.get("as_of") or ""
    dates = tokenize(draft.replace(stamp, " ") if stamp else draft, containers)
    problems = []
    for item in facts.get("containers", []):
        no = item.get("container_no")
        if intent in ("free_time", "risk_alert") and "free_time" in item:
            problems += _free_time_stated(item, draft, got, numbers, dates)
        if intent == "risk_alert" and item.get("found") and "free_time" not in item:
            # An alert is about when free time ends. With no end date in the facts it cannot say
            # so, and a draft without one must not slip through (draft #12 was exactly that).
            problems.append(f"does not answer the question for {no}: the facts hold no free-time "
                            "end date or days remaining for this alert")
        if intent == "charges" and "charges" in item:
            total = Decimal(str(item["charges"]["total"])).normalize()
            if total not in numbers:
                problems.append(f"does not answer the question for {no}: "
                                "the draft does not state the total")
        if intent == "charges" and "free_time" in item and "charges" in item:
            # An import still in the yard. A total of 0.00 while free time is still running needs
            # the days left or the end date (else "0.00" reads like "nothing to pay, ever").
            # Once free time has expired and charges are running, the total plus the "so far"
            # sentence is enough.
            zero = Decimal(str(item["charges"]["total"])) == 0
            if zero and not item["free_time"].get("free_time_expired"):
                problems += _free_time_stated(item, draft, got, numbers, dates)
    return problems


# Words about money. A draft may only use them when the facts hold a charge total.
MONEY_WORDS = re.compile(
    r"\b(amounts?|usd|dollars?|owe[ds]?|owing|pay|pays|paying|payable|payments?|fees?|costs?|"
    r"prices?|invoices?|charges?|charged)\b|[$€£]", re.IGNORECASE)
# The risk sentence ("the chance of storage charges is higher than usual") is allowed without a
# total: it is about a chance, not an amount.
RISK_SENTENCE = re.compile(r"\bchance of (?:any |incurring |further )?(?:storage )?charges?\b",
                           re.IGNORECASE)


def money_without_total(draft: str, facts: dict) -> list[str]:
    """Block money talk (amount, charge, USD, ...) when the facts hold no charge total."""
    if any((item.get("charges") or {}).get("total") is not None
           for item in facts.get("containers", [])):
        return []
    found = {m.group(0).lower() for m in MONEY_WORDS.finditer(RISK_SENTENCE.sub(" ", draft))}
    if not found:
        return []
    return [f"mentions money ({', '.join(sorted(found))}) but the facts hold no charge total"]


def self_check(
    draft: str, facts: dict, containers: list[str], intent: str | None = None,
    final: bool = False,
) -> CheckReport:
    """final=True is the check of the FINISHED text (after the code added its fixed sentences):
    it also verifies the mandatory "charge so far" sentence on every ongoing charge."""
    problems: list[str] = []
    allowed = allowed_from_facts(facts)
    # A plain count ("your 2 containers") is allowed ONLY next to the word container(s) and only
    # if it is the real count. A bare "1.00" or "2" elsewhere is still checked against the facts.
    def drop_true_count(m):
        return m.group(0).replace(m.group(1), " ", 1) if int(m.group(1)) == len(containers) \
            else m.group(0)

    counted = COUNT.sub(drop_true_count, draft)
    got = tokenize(counted, set(containers))
    for c in dict.fromkeys(got.blocked_containers):
        problems.append(f"container number {c} is not one we extracted and validated")
    for group in got.date_groups:
        if not any((ay == y or y is None) and am == m and ad == day
                   for y, m, day in group for ay, am, ad in allowed.dates):
            y, m, day = group[0]
            problems.append(f"date {y or ''}-{m:02d}-{day:02d} is not in the tool results")
    for h, mi in sorted(got.times - allowed.times):
        problems.append(f"time {h:02d}:{mi:02d} is not in the tool results")
    allowed_numbers = set(allowed.numbers)
    for n in dict.fromkeys(got.numbers):
        if n not in allowed_numbers:
            problems.append(f"number {format(n, 'f')} is not in the tool results")
    for m in PROMISE_WORDS.finditer(draft):
        problems.append(f"promise or waiver language: '{m.group(0)}'")
    for m in INTERNAL_WORDS.finditer(draft):
        problems.append(f"internal model detail in a customer reply: '{m.group(0)}'")
    problems += [f"contains a fragment of the system prompt or rules: {p}"
                 for p in prompt_leaks(draft)]
    problems += money_without_total(draft, facts)
    problems += answers_question(intent, draft, facts, set(containers))
    if final:
        problems += ongoing_sentence_problems(draft, facts)
    return CheckReport(ok=not problems, problems=problems)
