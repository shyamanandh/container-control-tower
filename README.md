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
- **Data is synthetic and the free-time rules are a SAMPLE POLICY** (see `data/policy.yaml`).
