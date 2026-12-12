"""Synthetic terminal simulator (clean and noisy modes).

Run:  python -m simulator.generate --mode clean --seed 42 --out data/generated/clean
      python -m simulator.generate --mode noisy --seed 7 --out data/generated/noisy

Noisy mode = clean mode + error types no rule covers (errors.plant_new_errors) + messy
formatting and damaged files (noise.py). The answer key lists every one of them.

Output folder:
    edi/*.edi            COPRAR / CODECO / COARRI files, named by send time
    manifest.json        one entry per file (for the edi_files table later)
    ground_truth.json    the answer key (planted errors, true delays, negative controls)
    yard_occupancy.csv   yard occupancy % per day

Everything is driven by ONE random.Random(seed), so the same seed gives identical files.
All data is synthetic. Simulator settings (counts, dates) are not policy values; free days
and rates live in data/policy.yaml and are only READ here to print a summary.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import random
import statistics
from collections import defaultdict
from datetime import date, datetime, time, timedelta
from pathlib import Path

import yaml

from core import iso6346
from simulator import edi, noise
from simulator.errors import NEW_KINDS, assert_valid_clean_data, plant_errors, plant_new_errors
from simulator.models import HALF_DAY, Box, MessageSpec, Row, SimConfig, Vessel

ROOT = Path(__file__).resolve().parents[1]

CUSTOMERS = [
    ("C01", "Northwind Foods"), ("C02", "Bluefin Apparel"), ("C03", "Granite Steel Works"),
    ("C04", "Lumen Electronics"), ("C05", "Harbor Fresh Produce"), ("C06", "Orchid Furniture"),
    ("C07", "Summit Auto Parts"), ("C08", "Cobalt Chemicals"), ("C09", "Meadow Paper"),
    ("C10", "Atlas Toys"), ("C11", "Pioneer Tools"), ("C12", "Juniper Home Goods"),
]
OWNER_CODES = ["ZQAU", "KRTU", "VLXU", "NBDU", "HJWU", "PLMU", "DRFU", "SXCU"]  # made up
TYPE_CHOICES = ["22G1", "42G1", "45G1", "20G1", "22R1", "45R1", "22U1", "42U1"]
TYPE_WEIGHTS = [40, 25, 15, 8, 5, 3, 2, 2]
VESSEL_WORDS = [
    "Aurora", "Borealis", "Cormorant", "Dolphin", "Eclipse", "Falcon", "Galileo", "Horizon",
    "Illyria", "Jasmine", "Kestrel", "Lyra", "Mistral", "Nautilus", "Orion", "Pegasus",
    "Quasar", "Regatta", "Sirocco", "Triton", "Umbra", "Vanguard", "Wanderer", "Xenia",
    "Yarrow", "Zephyr", "Albatross", "Beacon", "Cascade", "Drake", "Ember", "Fjord",
    "Gannet", "Harrier", "Ibis", "Juno", "Kodiak", "Lagoon", "Meridian", "Narwhal",
    "Osprey", "Pelican", "Quill", "Raven", "Stellar", "Tern", "Ursa", "Voyager",
]


def _m(dt: datetime) -> datetime:
    """Floor to the minute (EDI timestamps have minute precision)."""
    return dt.replace(second=0, microsecond=0)


# --------------------------------------------------------------------------- vessels / yard
def build_vessels(cfg: SimConfig, rng: random.Random) -> tuple[dict[str, Vessel], datetime]:
    vessels: dict[str, Vessel] = {}
    t = cfg.start
    names = VESSEL_WORDS[:]
    rng.shuffle(names)
    for i in range(cfg.n_vessels):
        t = t + timedelta(hours=rng.uniform(34, 52))
        arrival = _m(t)
        vid = f"V{i + 1:03d}"
        vessels[vid] = Vessel(
            id=vid,
            name=f"MV {names[i % len(names)]}",
            voyage=f"{rng.randint(1, 99):03d}E",
            arrival=arrival,
            cutoff=arrival + timedelta(hours=36),
            departure=_m(arrival + timedelta(hours=120 + rng.uniform(-6, 6))),
        )
    as_of = _m(max(v.arrival for v in vessels.values()) + timedelta(hours=12))
    for v in vessels.values():
        if as_of < v.cutoff:
            v.status = "arrived"
        elif as_of < v.departure:
            v.status = "working"
        else:
            v.status = "departed"
    return vessels, as_of


def build_occupancy(
    vessels: dict[str, Vessel], as_of: datetime, rng: random.Random
) -> dict[date, float]:
    """Yard occupancy (0-100 %) per day: base + vessels in port + weekly pattern + noise."""
    first = min(v.arrival for v in vessels.values()).date() - timedelta(days=3)
    out: dict[date, float] = {}
    day = first
    # a few days past as_of are simulated too (future discharges need them); they are not written
    while day <= as_of.date() + timedelta(days=3):
        in_port = sum(v.arrival.date() <= day <= v.departure.date() for v in vessels.values())
        occ = 0.55 + 0.06 * in_port + 0.05 * math.sin(2 * math.pi * day.weekday() / 7)
        occ += rng.gauss(0, 0.04)
        out[day] = round(min(0.98, max(0.30, occ)) * 100, 1)
        day += timedelta(days=1)
    return out


# --------------------------------------------------------------------------- containers
def _import_gate_out(
    rng: random.Random, discharge: datetime, cust_mult: float, vessel_mult: float, occ_pct: float
) -> datetime:
    """Gate-out = discharge + dwell. Dwell is a product of several noisy effects, not one rule."""
    base = math.exp(rng.gauss(math.log(2.0), 0.6))  # lognormal noise around ~2 days
    days = base * cust_mult * vessel_mult * (1 + 1.5 * (occ_pct / 100 - 0.70))
    if rng.random() < 0.08:  # random customs/other hold that no feature can see
        days += rng.uniform(2, 7)
    t = discharge + timedelta(days=days)
    # weekend effect: gate-outs late Saturday / Sunday often slip to Monday
    if (t.weekday() == 5 and t.hour >= 12) or t.weekday() == 6:
        if rng.random() < 0.7:
            monday = (t + timedelta(days=(7 - t.weekday()))).replace(hour=7, minute=0)
            t = monday + timedelta(minutes=rng.randint(0, 300))
    # business hours only (06:00-20:00)
    if t.hour < 6:
        t = t.replace(hour=6 + rng.randint(0, 2), minute=rng.randint(0, 59))
    elif t.hour >= 20:
        t = (t + timedelta(days=1)).replace(hour=6 + rng.randint(0, 2), minute=rng.randint(0, 59))
    return _m(t)


def build_boxes(
    cfg: SimConfig,
    vessels: dict[str, Vessel],
    occupancy: dict[date, float],
    rng: random.Random,
) -> list[Box]:
    cust_mult = {cid: rng.uniform(0.7, 1.5) for cid, _ in CUSTOMERS}
    used: set[str] = set()
    boxes: list[Box] = []
    for v in vessels.values():
        vessel_mult = rng.lognormvariate(0, 0.15)
        for _ in range(rng.randint(*cfg.boxes_per_vessel)):
            direction = "export" if rng.random() < cfg.export_share else "import"
            iso_type = rng.choices(TYPE_CHOICES, TYPE_WEIGHTS)[0]
            low, high = (4000, 22000) if iso_type[0] == "2" else (6000, 28000)
            weight = rng.randint(low // 10, high // 10) * 10
            while True:
                no = iso6346.make_number(rng.choice(OWNER_CODES), rng.randint(0, 999999))
                if no not in used:
                    used.add(no)
                    break
            cid, cname = rng.choice(CUSTOMERS)
            box = Box(no, direction, iso_type, weight, cid, cname, v.id)
            if direction == "export":
                gap_h = min(84.0, rng.expovariate(1 / 29)) + 1  # hours before cutoff
                box.gate_in_time = _m(v.cutoff - timedelta(hours=gap_h))
                span_h = (v.departure - v.cutoff).total_seconds() / 3600
                box.load_time = _m(v.cutoff + timedelta(hours=rng.uniform(2, span_h - 2)))
                box.load_state = "loaded" if v.status == "departed" else "pending"
            else:
                box.discharge_time = _m(v.arrival + timedelta(hours=rng.uniform(3, 36)))
                occ = occupancy[box.discharge_time.date()]
                box.gate_out_time = _import_gate_out(
                    rng, box.discharge_time, cust_mult[cid], vessel_mult, occ
                )
            boxes.append(box)
    return boxes


# --------------------------------------------------------------------------- messages
def _with_duplicates(rows: list[Row]) -> list[Row]:
    out: list[Row] = []
    for r in rows:
        out.append(r)
        if r.box.duplicate_in_first_message:
            out.append(Row(r.box, r.event_time, r.not_loaded))
    return out


def build_messages(
    boxes: list[Box], vessels: dict[str, Vessel], as_of: datetime, rng: random.Random
) -> list[MessageSpec]:
    specs: list[MessageSpec] = []
    by_vessel: dict[str, list[Box]] = defaultdict(list)
    for b in boxes:
        by_vessel[b.vessel_id].append(b)

    for v in vessels.values():
        group = by_vessel[v.id]
        exports = [b for b in group if b.direction == "export"]
        imports = [b for b in group if b.direction == "import"]

        # COPRAR: load list, sent ~3 days before arrival
        send = _m(v.arrival - timedelta(days=3) + timedelta(hours=rng.uniform(-6, 6)))
        specs.append(MessageSpec("COPRAR", "load_list", send, v,
                                 _with_duplicates([Row(b) for b in exports])))

        # COARRI discharge: one report per 12h window while the vessel is working
        buckets: dict[int, list[Box]] = defaultdict(list)
        later: dict[int, list[Box]] = defaultdict(list)  # N4: also named in the NEXT message
        for b in imports:
            if b.discharge_time <= as_of:
                k = int((b.discharge_time - v.arrival) / HALF_DAY)
                buckets[k].append(b)
                if b.duplicate_next_message:
                    later[k + 1].append(b)
        for k in sorted(buckets):
            ordered = sorted(buckets[k], key=lambda x: x.discharge_time)
            rows = [Row(b, b.discharge_time) for b in ordered]
            rows += [Row(b, b.discharge_time) for b in later.get(k, [])]  # N4 repeats
            send = min(v.arrival + HALF_DAY * (k + 1) + timedelta(minutes=15), as_of)
            specs.append(MessageSpec("COARRI", "discharge", send, v, _with_duplicates(rows)))

        # COARRI load confirmation: one report shortly after departure
        if v.status == "departed":
            rows = []
            for b in sorted(exports, key=lambda x: x.load_time or v.departure):
                if b.load_state == "loaded":
                    rows.append(Row(b, b.load_time, vessel_id=b.wrong_vessel_id))
                elif b.load_state == "not_loaded":
                    rows.append(Row(b, None, not_loaded=True))
                # 'absent' containers are simply not listed
            send = min(_m(v.departure + timedelta(hours=rng.uniform(1, 3))), as_of)
            specs.append(MessageSpec("COARRI", "load_confirmation", send, v, rows))

    # CODECO: one gate-in file and one gate-out file per day (all vessels mixed)
    for purpose, attr, direction in (
        ("gate_in", "gate_in_time", "export"),
        ("gate_out", "gate_out_time", "import"),
    ):
        days: dict[date, list[Box]] = defaultdict(list)
        for b in boxes:
            t = getattr(b, attr)
            if b.direction == direction and t is not None and t <= as_of:
                days[t.date()].append(b)
        for day in sorted(days):
            ordered = sorted(days[day], key=lambda x: getattr(x, attr))
            rows = [Row(b, getattr(b, attr) + timedelta(hours=b.time_shift_hours))
                    for b in ordered]
            send = min(datetime.combine(day, time(23, 55)), as_of)
            specs.append(MessageSpec("CODECO", purpose, send, None, rows))

    specs = [s for s in specs if s.rows]  # never write an empty message
    order = {"COPRAR": 0, "CODECO": 1, "COARRI": 2}
    specs.sort(key=lambda s: (s.send_time, order[s.message_type], s.purpose))
    for i, s in enumerate(specs, start=1):
        s.seq = i
        s.filename = f"{s.send_time:%Y%m%dT%H%M}_{s.message_type}_{s.purpose}_{i:04d}.edi"
        for r in s.rows:
            if s.filename not in r.box.files:
                r.box.files.append(s.filename)
    return specs


# --------------------------------------------------------------------------- answer key
def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat(timespec="minutes") if dt else None


def _state(b: Box, v: Vessel, as_of: datetime) -> str:
    if b.direction == "import":
        if b.gate_out_time and b.gate_out_time <= as_of:
            return "gated_out"
        return "discharged" if b.discharge_time <= as_of else "not_yet_discharged"
    if v.status == "departed":
        return {"loaded": "loaded", "not_loaded": "not_loaded"}.get(b.load_state, "gated_in")
    return "gated_in" if b.gate_in_time and b.gate_in_time <= as_of else "expected"


def summarize_imports(boxes: list[Box], as_of: datetime, free_days: int) -> dict:
    """Dwell summary over imports discharged by as_of (uses TRUE gate-out times)."""
    dwell = [
        (b.gate_out_time - b.discharge_time).total_seconds() / 86400
        for b in boxes
        if b.direction == "import" and b.discharge_time <= as_of
    ]
    dwell.sort()
    n = len(dwell)
    return {
        "n_imports_discharged": n,
        "free_days_import_from_policy": free_days,
        "share_dwell_over_free_days": round(sum(d > free_days for d in dwell) / n, 3),
        "median_dwell_days": round(statistics.median(dwell), 2),
        "mean_dwell_days": round(statistics.fmean(dwell), 2),
        "p90_dwell_days": round(dwell[int(0.9 * (n - 1))], 2),
        "n_still_in_yard_at_as_of": sum(
            b.direction == "import" and b.discharge_time <= as_of and b.gate_out_time > as_of
            for b in boxes
        ),
        "note": "uses true simulated gate-out times, including ones after as_of",
    }


COVERED = {"R1", "R2", "R3", "R4", "R5", "R7"}


def build_ground_truth(
    cfg: SimConfig, mode: str, boxes: list[Box], vessels: dict[str, Vessel],
    specs: list[MessageSpec], as_of: datetime, summary: dict,
) -> dict:
    planted = []
    for b in boxes:
        if b.planted is None:
            continue
        details: dict = {}
        if b.planted == "R1":
            details = {"original_valid_no": b.original_no}
        elif b.planted == "R2":
            details = {"original_weight": b.original_weight, "weight_in_file": b.weight}
        elif b.planted == "R3":
            details = {"original_type": b.original_type, "type_in_file": b.iso_type}
        covered = b.planted in COVERED
        if b.planted == "N2":
            details = {"gate_out_stamped_hours_late": b.time_shift_hours}
        elif b.planted == "N3":
            details = {"vessel_in_load_list": b.vessel_id, "vessel_in_confirmation":
                       b.wrong_vessel_id}
        planted.append({
            # rule_id is None for the new error types: NO rule is written for them
            "rule_id": b.planted if covered else None, "kind_id": b.planted,
            "variant": b.planted_variant, "container_no": b.container_no,
            "vessel_id": b.vessel_id, "files": b.files, "covered_by_rules": covered,
            "expected_rules": [b.planted] if covered else [], "details": details,
        })
    order = {"R1": 1, "R2": 2, "R3": 3, "R4": 4, "R5": 5, "R7": 7}
    if mode == "noisy":
        order |= {k: 10 + i for i, k in enumerate(NEW_KINDS)}
    planted.sort(key=lambda p: (order[p["kind_id"]], p["container_no"]))

    def controls(pred):
        return [b.container_no for b in boxes if b.planted is None and pred(b)]

    return {
        "meta": {"mode": mode, "seed": cfg.seed, "as_of": _iso(as_of), "n_files": len(specs),
                 "note": "All data is synthetic."},
        "vessels": [{"id": v.id, "name": v.name, "voyage": v.voyage, "status": v.status,
                     "arrival_time": _iso(v.arrival), "export_cutoff": _iso(v.cutoff),
                     "departure_time": _iso(v.departure)} for v in vessels.values()],
        "containers": [{
            "container_no": b.container_no, "direction": b.direction, "iso_type": b.iso_type,
            "weight": b.weight, "customer": b.customer_name, "vessel_id": b.vessel_id,
            "discharge_time": _iso(b.discharge_time), "gate_out_time": _iso(b.gate_out_time),
            "gate_in_time": _iso(b.gate_in_time), "load_time": _iso(b.load_time),
            "dwell_days": round((b.gate_out_time - b.discharge_time).total_seconds() / 86400, 3)
            if b.direction == "import" else None,
            "state_at_as_of": _state(b, vessels[b.vessel_id], as_of), "planted": b.planted,
        } for b in boxes],
        "planted_errors": planted,
        "planted_counts": {r: sum(p["kind_id"] == r for p in planted) for r in order.keys()},
        "negative_controls": {
            "r5_not_due_cutoff_not_passed": controls(
                lambda b: b.direction == "export" and vessels[b.vessel_id].status == "arrived"
                and (b.gate_in_time is None or b.gate_in_time > as_of)),
            "r7_not_due_vessel_not_departed": controls(
                lambda b: b.direction == "export" and vessels[b.vessel_id].status == "working"
                and b.gate_in_time is not None and b.gate_in_time <= as_of),
            "imports_still_in_yard": controls(
                lambda b: b.direction == "import" and b.discharge_time <= as_of
                and b.gate_out_time > as_of),
        },
        "import_dwell_summary": summary,
    }


# --------------------------------------------------------------------------- main
def apply_file_noise(cfg: SimConfig, specs: list[MessageSpec], texts: dict[str, str],
                     rng: random.Random):
    """Damage some files and make others messy. Returns (texts, formatting_noise, corrupted)."""
    texts = dict(texts)
    n = len(specs)
    protected = lambda s: any(r.box.planted for r in s.rows)  # noqa: E731 - keep planted cases
    middle = [s for i, s in enumerate(specs)
              if 0.1 * n <= i <= 0.9 * n and 3 <= len(s.rows) <= 40 and not protected(s)]
    corrupted = []
    for s in sorted(rng.sample(middle, min(cfg.n_truncated_files, len(middle))),
                    key=lambda s: s.seq):
        texts[s.filename] = noise.truncate(texts[s.filename], rng)
        corrupted.append({
            "filename": s.filename, "kind": "truncated", "message_type": s.message_type,
            "purpose": s.purpose,
            "containers_lost": sorted({r.box.container_no for r in s.rows}),
            "note": "the whole file is rejected by the parser, so these rows are never loaded",
        })
    damaged = {c["filename"] for c in corrupted}
    formatting = []
    for s in specs:
        if s.filename in damaged or rng.random() >= cfg.share_messy_files:
            continue
        kinds = noise.pick_kinds(rng)
        numbers: list[str] = []
        if "lowercase_number" in kinds:
            plain = sorted({r.box.container_no for r in s.rows if not r.box.planted})
            numbers = sorted(rng.sample(plain, min(len(plain), rng.randint(1, 3))))
            if not numbers:
                kinds.remove("lowercase_number")
        if not kinds:
            continue
        texts[s.filename] = noise.make_messy(texts[s.filename], kinds, numbers)
        formatting.append({"filename": s.filename, "kinds": kinds, "lowercased": numbers,
                           "containers": sorted({r.box.container_no for r in s.rows}),
                           "expect": "loads_clean"})
    return texts, formatting, corrupted


def _free_days_import() -> int:
    policy = yaml.safe_load((ROOT / "data" / "policy.yaml").read_text(encoding="utf-8"))
    return int(policy["free_days"]["import"])


def generate(cfg: SimConfig, out_dir: Path, mode: str = "clean") -> dict:
    if mode not in ("clean", "noisy"):
        raise ValueError(f"unknown mode {mode!r}")
    rng = random.Random(cfg.seed)
    vessels, as_of = build_vessels(cfg, rng)
    occupancy = build_occupancy(vessels, as_of, rng)
    boxes = build_boxes(cfg, vessels, occupancy, rng)
    plant_errors(boxes, vessels, cfg, rng, as_of)
    if mode == "noisy":
        plant_new_errors(boxes, vessels, cfg, rng, as_of)
    assert_valid_clean_data(boxes)
    specs = build_messages(boxes, vessels, as_of, rng)

    edi_dir = out_dir / "edi"
    edi_dir.mkdir(parents=True, exist_ok=True)
    for old in edi_dir.glob("*.edi"):  # no stale files from an earlier run
        old.unlink()
    manifest = []
    texts = {s.filename: edi.build_text(s) for s in specs}
    formatting_noise, corrupted = [], []
    if mode == "noisy":
        texts, formatting_noise, corrupted = apply_file_noise(cfg, specs, texts, rng)
    for s in specs:
        # newline="" keeps CRLF files exactly as the noise step wrote them
        (edi_dir / s.filename).write_text(texts[s.filename], encoding="utf-8", newline="")
        manifest.append({"filename": s.filename, "message_type": s.message_type,
                         "purpose": s.purpose, "received_at": _iso(s.send_time),
                         "vessel_id": s.vessel.id if s.vessel else None,
                         "n_lines": len(s.rows)})

    # build_messages filled box.files, so the answer key can be built now
    summary = summarize_imports(boxes, as_of, _free_days_import())
    truth = build_ground_truth(cfg, mode, boxes, vessels, specs, as_of, summary)
    if mode == "noisy":
        truth["formatting_noise"] = formatting_noise
        truth["corrupted_files"] = corrupted
        truth["meta"]["note"] = ("All data is synthetic. NOISY mode: planted_errors with "
                                 "rule_id null are error types no rule covers; "
                                 "formatting_noise files must load without issues; "
                                 "corrupted_files are cut off and cannot be parsed.")

    def dump(name: str, data) -> None:
        (out_dir / name).write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8",
                                    newline="\n")

    truth_as_of = as_of
    dump("manifest.json", manifest)
    dump("ground_truth.json", truth)
    with (out_dir / "yard_occupancy.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["date", "occupancy_pct"])
        for day, pct in occupancy.items():
            if day > truth_as_of.date():
                break
            w.writerow([day.isoformat(), pct])
    return truth


def main() -> None:
    p = argparse.ArgumentParser(description="Container terminal EDI simulator")
    p.add_argument("--mode", default="clean", choices=["clean", "noisy"])
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--vessels", type=int, default=SimConfig.n_vessels)
    p.add_argument("--out", type=Path, default=ROOT / "data" / "generated" / "clean")
    args = p.parse_args()
    truth = generate(SimConfig(seed=args.seed, n_vessels=args.vessels), args.out, args.mode)
    print(f"Wrote {truth['meta']['n_files']} EDI files to {args.out}")
    print("Vessel status:", {s: sum(v['status'] == s for v in truth['vessels'])
                             for s in ("arrived", "working", "departed")})
    print("Planted:", truth["planted_counts"])
    print("Import dwell summary:", json.dumps(truth["import_dwell_summary"], indent=2))


if __name__ == "__main__":
    main()
