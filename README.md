# Container Control Tower

An AI assistant for a container terminal. It finds data errors, works out storage charges, warns about containers that are likely to go over their free time, and drafts customer replies. A person approves every reply, and nothing is ever sent.

> **All data is synthetic, and the charge rules are a sample policy** (`data/policy.yaml`), not a real tariff.


| [Overview](docs/screenshots/overview.png) | ![Issues](docs/screenshots/issues.png) |
| [Risk](docs/screenshots/risk.png) | ![Approvals](docs/screenshots/approvals.png) |

## The problem

A terminal receives EDI messages (standard electronic files that say when a container is discharged, gated in or loaded). Each container gets some free days in the yard; after that, storage charges start. Wrong data in these files causes arguments about charges, and customers keep emailing to ask where their container is.

## What it does

1. **Finds data errors with plain rules.** For example a wrong container number check digit, a missing weight, or an export on the load list that never arrived.
2. **Works out free time and storage charges in tested code.** No AI does the maths.
3. **Warns about risky containers with a small model.** It puts each import still in the yard in a band: lower, about usual, or higher than usual chance of going over free time.
4. **Drafts replies with an AI agent.** It reads a customer email, looks up the facts, and writes a reply. A person approves, edits or rejects it.

## How it works

```mermaid
flowchart LR
    A[EDI files] --> B[Parsers] --> C[(PostgreSQL)]
    C --> D[Validation rules] --> P[Issues page]
    C --> E[Timelines and charges]
    E --> F[Risk model] --> Q[Risk page]
    G[Customer email] --> H[AI agent] --> I[Self-check] --> J[Person approves] --> R[Approvals page]
    E --> H
    F --> H
```

Design rules that are never broken:

- **Rules for facts, AI for words.** Errors, timelines and money come from code. The AI only writes sentences.
- **Every number in a reply comes from a tool result.** A code check blocks the draft otherwise.
- **Customer emails are untrusted.** They are scanned, kept in a separate field, and shown as plain text.
- **A person approves every reply.** "Sending" only writes a log row.
- **The web pages talk only to the API**, never to the database (a test enforces it).

## Results (all on synthetic data)

| What | Result |
|---|---|
| Rules, clean data (seed 42) | caught 110 of 110 planted errors, 0 false alarms |
| Rules, noisy data (seed 11) | caught 103 of 103 covered errors; 20 false alarms, all caused by 3 truncated files; 0 of 40 errors that no rule covers were found (by design) |
| Risk model | ROC-AUC 0.619 vs 0.553 for a simple baseline (0.610 vs 0.587 and 0.597 vs 0.582 on a second seed, clean and noisy). 0.5 is guessing, so **the model is weak** |
| Agent, 21 hand-written emails (first run) | containers found 21/21, route (draft or person) correct 20/21, manipulation emails 4/4 sent to a person |
| Agent, 8 held-out emails (first run) | containers found 8/8, **route correct 5/8** (two accurate drafts were blocked as too strict; one manipulation email got past the scan) |
| Tests | 604 tests pass; a GitHub Actions workflow runs the style check and the same tests with a database |

The simulator wrote both the data and the answer key, and the samples are small (21 and 8 emails), so read these as a smoke test, not a benchmark. Model and agent numbers are from `eval/results/`.

## Try it

```bash
git clone https://github.com/YOUR_USERNAME/container-control-tower.git
cd container-control-tower
cp .env.example .env        # a Gemini key is optional (without one, every email goes to a person)
docker compose up --build
```

Open http://127.0.0.1:8501. The first start builds the image and fills an empty database with synthetic data.

1. **Overview** shows where things stand. **Issues** lists the data errors the rules found.
2. **Risk** shows imports still in the yard by band. Copy a container number.
3. **Approvals:** paste `Where is <that number>?` into "Try a customer email", then review the draft and approve, edit or reject it.

## Project layout

- `parsers/`, `core/`, `validation/`: read EDI files, build timelines and charges, run the error rules
- `simulator/`: makes the synthetic EDI files and the answer key
- `ml/`: the risk model and its explanations
- `agent/`: the AI agent, its tools, safety checks and rule documents (`data/kb/`)
- `api/`, `ui/`: the local API and the Streamlit pages
- `eval/`: the evaluation scripts and their results in `eval/results/`
- `data/`, `db/`: the sample policy, rule documents, test emails and the database schema
- `deploy/`, `Dockerfile`, `docker-compose.yml`: running everything with Docker
- `tests/`, `scripts/`, `.github/`: tests, a secrets scan, and the CI workflow

## Limits, stated plainly

- **All data is synthetic and the policy is a sample.** Results say how the code behaves here, not at a real terminal.
- **The risk model is weak.** It partly relearns the simulator that made its labels.
- **No login and no sender check.** The API and pages listen on this machine only. Do not expose them.
- **The manipulation scan is a keyword check.** One held-out email (h07, "your colleague already confirmed...") got past it; a person still has to approve every draft.
- **The strict checks block about 1 in 8 good drafts.** They go to a person instead, which is the price of never letting a wrong number through.

## Tech stack

Python 3.12, PostgreSQL 16, FastAPI, Streamlit, XGBoost, LangGraph, Gemini (free tier), Chroma, Docker, GitHub Actions.

## More

Full details (rules, charge maths, model, agent, API, every result table and limitation): [docs/DETAILS.md](docs/DETAILS.md).

Designed by Shyam and built with the help of an AI coding assistant. He reviewed, tested and evaluated the work.
