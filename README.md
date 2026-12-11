# Container Control Tower

Reads a container terminal's EDI files (COPRAR, CODECO, COARRI), finds data errors, builds each
container's timeline, predicts which containers will go over free time, and lets an AI agent draft
alerts and customer replies that a human approves before anything is sent.

> **All data is synthetic. Free-time rules are a SAMPLE POLICY** (`data/policy.yaml`), not a real tariff.

*Work in progress. Full README (architecture, results, limitations) comes in Phase 9.*

## Setup (Windows / PowerShell)

```powershell
py -3.12 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
copy .env.example .env      # then edit .env
docker compose up -d db     # Postgres on localhost:5433
.venv\Scripts\python -m simulator.generate --seed 42   # synthetic EDI files -> data/generated/clean
.venv\Scripts\python -m core.loader                    # parse them and load into Postgres (safe to re-run)
.venv\Scripts\python -m pytest
.venv\Scripts\ruff check .
```

## Validation rules

Run `python -m validation.engine` (writes the `issues` table; safe to re-run) and
`python -m eval.eval_rules` (scores the rules against the simulator's answer key).
All rules are deterministic Python. The snapshot time ("now") is the newest file's received time.

| Rule | Flags | Notes |
|---|---|---|
| R1 | invalid container number | wrong **shape** (3 letters + U/J/Z + 7 digits) **or** wrong ISO 6346 check digit |
| R2 | weight missing or out of range | limits are in `data/policy.yaml` (`validation.weight_kg`), not in code |
| R3 | invalid ISO size/type code | accepted if on a list of ~46 known real codes **or** shaped like an ISO code (see below) |
| R4 | same container twice in one message | one issue per container per message |
| R5 | export on a load list, no gate-in | only exports, only once the vessel's export cutoff is at or before the snapshot |
| R7 | gated-in export not loaded | only after the vessel has departed; see the two forms below |

**R3 is lenient on purpose.** A code passes if it is on the known list, or if it has the shape
`length . width/height . group letter . digit` (for example `22G1`, `L5G1`, `4CG0`). This avoids
false alarms on real codes, but it also means a code that looks right and does not exist
(for example `22G7`) is accepted. Some allowed characters are not confirmed by the public sources
used (length letters `A D E F K P`, width/height digits `1 3 7` and letters `L M N P`, group letter
`A`): they are allowed because wrongly flagging a real code is worse than missing an odd one.
The full ISO 6346 standard is paywalled and was not used.

**R7 has two forms.** (1) The load confirmation lists the container as NOT LOADED. (2) The
container is missing from the load confirmation. Form 2 only runs for a vessel whose load
confirmation has actually been received (some container has a `loaded` / `not_loaded` event for
it), otherwise a late file would flag every export on the vessel.

**Clean-set results are optimistic.** The simulator was written to plant exactly the errors these
rules look for, so catching them is expected. The noisy set (Phase 9), with error types the
rules do not cover, is the real test.

## Known limitations

- **Whole-file rejection on parse errors.** If an EDI file cannot be parsed (truncated, wrong
  segment counts, bad timestamp, unknown BGM code, ...), the whole file is rejected: none of its
  rows are loaded, and one `PARSE` issue is logged. Good rows in a damaged file are not rescued.
- **Snapshot time = newest file.** The EDI files do not say what "now" is, so the system uses the
  newest file's received time as the snapshot time, and derives each vessel's status
  (arrived / working / departed) from it. This can differ slightly from the simulator's own
  snapshot time, so a vessel's status may differ by a few hours of lag.
- **Direction is inferred from the event type.** A container's direction (export / import) is not
  written in the EDI. A load list, gate-in or load report means export; a discharge report or
  gate-out means import. A container seen in conflicting message types keeps the first direction.
- **R7 form 2 can be fooled by partial confirmations.** A vessel counts as "confirmed" as soon as
  one container has a `loaded` / `not_loaded` event, so a confirmation sent in several parts could
  flag containers that are only in a later part. A confirmation with no container lines is invisible.
- **Data is synthetic and the free-time rules are a SAMPLE POLICY** (see `data/policy.yaml`).
