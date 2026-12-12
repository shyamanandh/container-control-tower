"""Helpers shared by the ML tests."""

import csv
import json
import re
from datetime import date, datetime
from pathlib import Path

from agent.llm import LLMUnavailable
from core.timeline import TimelineEvent, build_timeline
from ml.features import Source
from parsers import parse_file


def source_from_files(out: Path) -> Source:
    """Build a Source straight from the generated EDI files (no database)."""
    manifest = sorted(json.loads((out / "manifest.json").read_text("utf-8")),
                      key=lambda m: (m["received_at"], m["filename"]))
    snapshot = max(datetime.fromisoformat(m["received_at"]) for m in manifest)
    info: dict[str, dict] = {}
    events: dict[str, list[TimelineEvent]] = {}
    for m in manifest:
        parsed = parse_file(out / "edi" / m["filename"])
        for c in parsed.containers:
            cur = info.setdefault(c.container_no, {"direction": c.direction})
            for key in ("iso_type", "customer", "vessel_id"):  # first non-empty value wins
                if cur.get(key) is None and getattr(c, key):
                    cur[key] = getattr(c, key)
        for e in parsed.events:
            events.setdefault(e.container_no, []).append(
                TimelineEvent(event_type=e.event_type, timestamp=e.timestamp))
    timelines = {
        no: build_timeline(no, i["direction"], events.get(no, []), snapshot,
                           iso_type=i.get("iso_type"), customer=i.get("customer"),
                           vessel_id=i.get("vessel_id"))
        for no, i in info.items()
    }
    with (out / "yard_occupancy.csv").open(newline="", encoding="utf-8") as f:
        occupancy = {date.fromisoformat(r["date"]): float(r["occupancy_pct"])
                     for r in csv.DictReader(f)}
    return Source(timelines, occupancy, snapshot)


class FakeLLM:
    """Scripted stand-in for Gemini. Records every prompt it receives."""

    def __init__(self, intent="charges", intent_conf=0.95, draft_conf=0.9, reply=None,
                 fail=False, bad_intent=False):
        self.intent, self.intent_conf, self.draft_conf = intent, intent_conf, draft_conf
        self.reply, self.fail, self.bad_intent = reply, fail, bad_intent
        self.prompts: list[tuple[str, str]] = []

    def complete(self, system, user):
        self.prompts.append((system, user))
        if self.fail:
            raise LLMUnavailable("fake outage")
        if system.startswith("You classify"):
            return json.dumps({"intent": "banana" if self.bad_intent else self.intent,
                               "confidence": self.intent_conf})
        facts = json.loads(re.search(r"<facts>\n(.*?)\n</facts>", user, re.S).group(1))
        text = self.reply(facts) if self.reply else faithful(facts)
        return json.dumps({"reply": text, "confidence": self.draft_conf,
                           "sources": ["sample_policy.md"]})


def faithful(facts):
    """A correct reply built only from the facts."""
    parts = []
    for c in facts["containers"]:
        if not c["found"]:
            parts.append(f"We could not find container {c['container_no']}.")
            continue
        line = f"Container {c['container_no']} {c['status']}."
        if "free_time" in c:
            ft = c["free_time"]
            line += (f" Free days remaining: {ft['free_days_remaining']}; free time ends on "
                     f"{ft['free_time_ends_on']}.")
        if "charges" in c:
            ch = c["charges"]
            line += (f" Free days: {ch['free_days']}; days used: {ch['days_used']}; "
                     f"total {ch['currency']} {ch['total']}.")
        if "risk" in c:
            line += f" The chance of storage charges is {c['risk']}."
        parts.append(line)
    parts.append(f"Information is as of {facts['as_of']}. Staff will confirm.")
    return " ".join(parts)
