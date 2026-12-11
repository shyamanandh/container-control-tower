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
.venv\Scripts\python -m pytest
.venv\Scripts\ruff check .
```
