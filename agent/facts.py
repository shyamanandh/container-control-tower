"""Customer-safe facts: the ONLY thing the drafting model sees about the containers.

Built by plain code from tool results. It contains no risk score and no SHAP reasons (only the
band word), no internal ids, and nothing taken from the customer's email.
"""

from __future__ import annotations

from datetime import datetime

STATE_TEXT = {
    "expected": "is on the vessel's load list and has not gated in yet",
    "gated_in": "has gated in at the terminal",
    "loaded": "has been loaded on the vessel",
    "not_loaded": "was reported as NOT loaded on the vessel",
    "discharged": "has been discharged from the vessel and is in the yard",
    "gated_out": "has left the terminal",
    "unknown": "has no movement information yet",
}
EVENT_TEXT = {
    "load_listed": "listed on the load list", "gate_in": "gated in", "gate_out": "gated out",
    "discharged": "discharged from the vessel", "loaded": "loaded on the vessel",
    "not_loaded": "reported as not loaded",
}
FREE_TIME_KEYS = ("free_days", "days_used", "free_days_remaining", "free_time_ends_on",
                  "free_time_expired", "note")
CHARGE_KEYS = ("currency", "free_days", "days_used", "chargeable_days", "base_days", "base_rate",
               "escalated_days", "escalated_rate", "total", "note")


def already_over(result: dict) -> bool:
    """True if this container is already past its free time (charges have started)."""
    free = result.get("free_time") or {}
    charges = result.get("charges") or {}
    return bool(free.get("free_time_expired")) or (charges.get("chargeable_days") or 0) > 0


def fmt_time(iso: str) -> str:
    return datetime.fromisoformat(iso).strftime("%Y-%m-%d %H:%M")


def build_facts(intent: str | None, containers: list[str], results: dict, as_of: datetime) -> dict:
    """results: {container_no: {"timeline": ..., "charges": ..., "risk": ...}}"""
    out = {"as_of": as_of.strftime("%Y-%m-%d %H:%M"), "containers": []}
    for no in containers:
        r = results.get(no, {})
        tl = r.get("timeline") or {}
        item: dict = {"container_no": no}
        if not tl.get("found"):
            item["found"] = False
            out["containers"].append(item)
            continue
        item.update(found=True, direction=tl["direction"], status=STATE_TEXT[tl["state"]],
                    events=[{"what": EVENT_TEXT.get(e["event_type"], e["event_type"]),
                             "at": fmt_time(e["timestamp"])} for e in tl["events"]])
        # What the model sees depends on the question (it cannot use what it is not given):
        #   where_is  -> the timeline only
        #   free_time and risk_alert -> the timeline + the free-time fields (NO charge totals)
        #   charges   -> the timeline + the charges (+ free-time fields for an import in the yard)
        if intent in ("free_time", "risk_alert"):  # an alert is about the end of free time
            ft = r.get("free_time") or {}
            if ft.get("ok"):
                item["free_time"] = {k: ft[k] for k in FREE_TIME_KEYS if ft.get(k) is not None}
                item["still_in_yard"] = bool(ft["ongoing"])
        elif intent == "charges":
            ch = r.get("charges") or {}
            if ch.get("ok"):
                item["charges"] = {k: ch[k] for k in CHARGE_KEYS if ch.get(k) is not None}
                item["amount_is_so_far"] = bool(ch["ongoing"])
            ft = r.get("free_time") or {}
            if ft.get("ok") and tl["direction"] == "import" and tl["state"] == "discharged":
                # an import still in the yard: the reply can also say when free time ends
                item["free_time"] = {k: ft[k] for k in FREE_TIME_KEYS if ft.get(k) is not None}
                item["still_in_yard"] = bool(ft["ongoing"])
        if intent in ("free_time", "charges", "risk_alert"):
            risk = r.get("risk") or {}
            in_yard = tl["direction"] == "import" and tl["state"] == "discharged"
            # The score predicts "will it go over free time". Once it has, the question is
            # moot, so the band is left out (saying "about usual" there would mislead).
            if risk.get("available") and in_yard and not already_over(r):
                item["risk"] = risk["band"]  # the band word only: no score, no reasons
        out["containers"].append(item)
    return out
