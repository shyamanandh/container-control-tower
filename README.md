# Container Control Tower

Reads a container terminal's EDI files (COPRAR, CODECO, COARRI), finds data errors, builds each
container's timeline, predicts which containers will go over free time, and lets an AI agent draft
alerts and customer replies that a human approves before anything is sent.

> **All data is synthetic. Free-time rules are a SAMPLE POLICY** (`data/policy.yaml`), not a real
> tariff. Nothing is ever really sent: "approve" only writes a log row.

| Issues | Risk | Approvals |
|---|---|---|
| ![Issues page](docs/screenshots/issues.png) | ![Risk page](docs/screenshots/risk.png) | ![Approvals page](docs/screenshots/approvals.png) |

## What is in it

```
EDI files --> parsers --> PostgreSQL --> validation rules (R1-R7, plain Python)  --> Issues page
                              |------> timelines + charges (Decimal, tested)
                              |------> risk model (XGBoost, imports only)       --> Risk page
customer email --> agent (LangGraph) --> draft --> self-check --> human approval --> Approvals page
                   (Gemini writes words only; numbers come from tools)
```

Design rules that are never broken:

- **Validation is deterministic rules, not the LLM.** Money math is tested Python (`Decimal`).
- **Every number in a draft comes from a tool result.** A code check blocks the draft otherwise.
- **Customer emails are untrusted text.** They sit in a delimited field, are scanned, and are
  shown as plain text only.
- **A human approves every reply.** Sending is logging only.
- **Policy values live in `data/policy.yaml`**, not in code.
- **The UI calls only the API**, never the database (a test enforces it).

## Quick start

### Route A: Docker (everything, one command)

Needs Docker with Compose v2.24 or newer. No Python needed.

```bash
git clone <this repository> container-control-tower
cd container-control-tower
cp .env.example .env          # optional: put GEMINI_API_KEY and GEMINI_MODEL in it for the agent
docker compose up --build
```

The first start builds the image (several minutes), then a one-shot `bootstrap` service fills an
**empty** database (simulates seed-42 data, loads it, runs the rules, trains the risk model, builds
the rule index) and exits. When the API is healthy the UI is at **http://127.0.0.1:8501** and the
API docs at **http://127.0.0.1:8000/docs**. Everything is published on 127.0.0.1 only.

- Without a Gemini key everything starts, but the agent cannot write drafts: every email goes to
  the human queue with the reason `llm_unavailable`.
- If the database already has data, `bootstrap` changes nothing.
- Stop: `docker compose down`. Start again from nothing: `docker compose down -v` (run it only
  inside this project folder; it deletes this project's volumes and nothing else).
- The image has no PyTorch (the rule index uses Chroma's small ONNX embedder, downloaded once on first start, so the
  first start needs internet), and `.env` is read
  at run time, never copied into an image.

### Route B: on your own machine (Windows / PowerShell)

```powershell
py -3.12 -m venv .venv
.venv\Scripts\python -m pip install -r requirements-dev.txt
copy .env.example .env                                  # then edit .env
docker compose up -d db                                 # Postgres on localhost:5433
.venv\Scripts\python -m simulator.generate --seed 42    # synthetic EDI files -> data/generated/clean
.venv\Scripts\python -m core.loader                     # parse and load into Postgres (safe to re-run)
.venv\Scripts\python -m validation.engine               # write the issues table
.venv\Scripts\python -m ml.train                        # train and save models/risk_v1.json
.venv\Scripts\python -m ml.score                        # score containers still in the yard
.venv\Scripts\python -m agent.rag                       # build the rule index (chroma_db/)
.venv\Scripts\python -m api                             # API on http://127.0.0.1:8000  (window 1)
.venv\Scripts\python -m streamlit run ui/app.py         # UI  on http://127.0.0.1:8501  (window 2)
```

Tests and lint: `.venv\Scripts\python -m pytest` (needs the database; `-m "not db"` runs only the
tests that do not) and `.venv\Scripts\ruff check .`. Unit tests never call Gemini.

### Five-step demo

1. Start the stack (Route A) and open http://127.0.0.1:8501. The **Overview** page shows four
   numbers (issues found, imports in the yard, drafts waiting, cases that need a person) and the
   five steps a case goes through.
2. **Issues:** see the planted data errors the rules found. Filter by rule `R5`, open a row to see
   the file it came from.
3. **Risk:** see imports still in the yard with their risk band and plain-language reasons. Copy
   one container number.
4. **Approvals:** in "Try a customer email" paste `Hi, where is <that container number>?` and
   press Run agent. Wait for the row to leave `processing`. (With a key you get a draft; without
   one you get a human-queue row.) Also try `how many free days are left on <number>?`.
5. Open the draft: read it next to the facts it was built from, then Approve, Edit or Reject. The
   decision, the time and your note appear in the decision log. Nothing is sent anywhere.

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

## Timelines and charges

> **SAMPLE POLICY.** The day-counting rule below, the free days, the daily rates, the escalation
> tier and the size classes are all made-up demo values in `data/policy.yaml`. They are not a real
> terminal's tariff.

**Timeline** (`core/timeline.py`). `get_timeline(container_no, as_of)` returns a container's state
and dwell as known at `as_of`. Every timeline function ignores events after `as_of`, so the risk
model can never see the future. States: `expected`, `gated_in`, `loaded`, `discharged`,
`gated_out`, the exception state `not_loaded`, and `unknown` (nothing visible yet). Dwell is
discharge to gate-out for imports and gate-in to loaded for exports; if the container has not left
yet the dwell runs to `as_of` and `ongoing` is true.

**Charges** (`core/charges.py`). `calc_charges(timeline, policy)` uses Python `Decimal` (never
float), and the LLM never does this math. It returns free days, days used, chargeable days, the
rate(s), the total and an `ongoing` flag (still in the yard = the charge so far).

**How days are counted.** One function, `days_used(start, end)`, is used by both the charge
calculation and the Phase 6 "over free time" label:
1. The day of discharge (import) or gate-in (export) is day 0 and is not counted. Day 1 is the next calendar date.
2. Calendar days, midnight to midnight. Any part of a day counts as a full day, and the day of gate-out or loading counts as used.
3. `days used = end date - start date`. `chargeable days = max(0, days used - free days)`.
4. At most one escalation tier: chargeable days 1..N use the base rate, later ones the escalated rate.

A consequence of the calendar-day rule: a late-night start loses most of day 0. For example an
export gated in on Monday at 23:50 and loaded on Thursday at 00:20 has used **3** days (Tuesday,
Wednesday and Thursday) although only 2 days 30 minutes have passed, so with 3 free days it is
exactly on its last free day and pays nothing. The rule looks only at calendar dates, so the time
of day of the start (23:50 or 00:10) never changes the count; only the dates do.

Worked example (sample policy: 20 ft import, 4 free days, 35/day, then 70/day after 5 chargeable
days): discharged Mon 03-02 11:00, gated out Tue 03-17 16:00 = 15 days used, 11 chargeable =
5 x 35 + 6 x 70 = **595.00**.

## Risk model (imports only)

Goal: two days after an import container is discharged, estimate the chance it will go over its
free days (so someone can warn the customer while there is still time).

- **Prediction moment** M = discharge + `prediction_moment_days` (2, from `data/policy.yaml`).
- **Rows**: imports discharged, with M already passed, and not yet gated out at M.
- **Label** = `chargeable_days(days_used(discharge, end), free_days) > 0`, using the same shared
  functions as the charge calculator (`end` = gate-out, or the snapshot if still in the yard).
- **Cohort rule**: a container becomes a training row only if its discharge date is at least
  `free days + 1` days before the snapshot date. Then its label is certain (it already left, or it
  is already past its free days). Without this rule the newest containers would be biased towards
  "not over", because the ones that left early are certain and the ones still waiting are not.
- **Features** (all known at M): `customer`, `type_group`, `size_class`, `day_of_week`,
  `moment_hour`, `yard_occupancy_pct` (of the day of M), `vessel_discharged_so_far` and
  `vessel_gated_out_share` (that vessel's imports discharged / already gated out by M). No vessel id
  is used, because the model is tested on vessels it has never seen.
- **No leakage**: features use events up to M only. Tests rewrite everything after M and poison the
  occupancy of later days; the features must not change. The answer key is never read by `ml/`.
- **Split by vessel**: about a quarter of the vessels are a held-out test set (fixed seed); of the
  rest, some vessels are used for early stopping and for choosing the alert threshold (max F1). The
  test vessels are never used for tuning. A 5-fold cross-validation by vessel is also reported.
- **Models compared**: majority class, logistic regression on `yard_occupancy_pct` + `moment_hour`,
  XGBoost on all features, and XGBoost without customer / vessel features (ablation).
- **Explanations**: the top 3 SHAP reasons per container, with real feature names. We use
  XGBoost's own exact TreeSHAP; `shap.TreeExplainer` did not add up for this model's categorical
  splits, so it is not used.

Commands: `python -m eval.eval_model` (full report), `python -m ml.train` (train and save
`models/risk_v1.json`, git-ignored), `python -m ml.score` (write `risk_scores` for imports still in
the yard).

Results on the clean seed-42 data (1,419 rows, 42 vessels, 37.6% over their free days;
10 test vessels, 355 rows, 34.9% positive):

| Model (test vessels) | ROC-AUC | PR-AUC | Precision | Recall | F1 | 5-fold ROC-AUC |
|---|---|---|---|---|---|---|
| Majority class | 0.500 | 0.349 | n/a | 0.000 | 0.000 | 0.500 +/- 0.000 |
| Logistic (occupancy + hour) | 0.553 | 0.370 | 0.407 | 0.726 | 0.522 | 0.561 +/- 0.016 |
| XGBoost, all features | 0.619 | 0.470 | 0.392 | 0.823 | 0.531 | 0.600 +/- 0.027 |
| XGBoost, no customer/vessel | 0.603 | 0.446 | 0.377 | 0.863 | 0.525 | 0.590 +/- 0.031 |

**Honest reading: the model is weak.** XGBoost beats the logistic baseline on ROC-AUC (+0.066 on
the test vessels, +0.039 +/- 0.023 in cross-validation), which passes our rule (it must win on the
test vessels and its fold-by-fold gain must exceed the fold-to-fold spread). But the gain is
small: precision is 0.39 against a base rate of 0.35, so a lot of the F1 comes from flagging most
containers. Most of the dwell time in the simulator is random, which no feature can predict.

### Risk model limitations
- **It partly relearns the simulator.** Labels come from our own simulator, where dwell is built
  from customer slowness, vessel delay, yard occupancy, random holds and a weekend slip. Any
  pattern the model finds is a pattern we put there; this is not evidence about a real terminal.
- **Clean data is the easy case**, and the sample is small (about 1,400 rows from 42 vessels), so
  the numbers have wide error bars (see the spread over folds). Noisy data comes in Phase 9.
- **Yard occupancy of the day of M may include hours after M on real data.** The occupancy table
  has one number per calendar day. In the simulator that number comes from the vessel schedule and
  does not depend on what the containers do, so it is safe here. If a real system recorded an
  end-of-day figure, using it for a prediction made at 09:00 would leak the afternoon. Real data
  needs an hourly figure, or the previous day's.
- **Imports only.** Export dwell is driven by the vessel schedule, not by anything a model can
  learn here. Exports get timelines and charges only.
- **Selection by early exit shrinks the customer signal.** Customers with fast exits leave before the moment (about 50% of the fastest customers' containers, about 20% of the slowest), so they are not rows; the remaining rows show a smaller customer spread (positive rate 0.29 to 0.51). See `eval/diag_customer.py`.
- **Cohort rule**: the newest imports (inside the free time + 1 day) are not in the training set.
- The threshold and the model are trained on the vessels available at the snapshot; they are not
  retrained automatically.

## Agent (Phase 7)

`agent/graph.py` is a LangGraph graph: `extract -> scan -> classify -> gather -> draft ->
self_check -> route`, then either the **human queue** (`needs_human`) or **approval** (`pending`,
the graph pauses with `interrupt()`), then `log_decision`.

- **Containers come from code, not the LLM** (`agent/extract.py`): a regex finds four letters + seven
  digits in messy forms (`drfu 5211954`, `DRFU-521195-4`) and `core/iso6346.py` checks the digit.
  A wrong check digit is never "fixed": the reply asks the customer to send it again (a fixed template).
- **Tools** (`agent/tools.py`, no LLM): `get_timeline`, `calc_charges`, `free_time`, `get_risk`,
  `search_rules`. A `ChargeError` (unknown size class, missing type, or an export reported not
  loaded) is caught and the case goes to a human.
- **What the model sees depends on the question.** `where_is`: the timeline only. `free_time`: the
  timeline plus `free_days_remaining`, `free_time_ends_on` and `free_time_expired` (no charge
  totals). `charges`: the timeline plus the charges. The free-time fields come from
  `core.charges.free_time_status` (same day counter and policy free days as the charges): the last
  free day is start date + free days; on it days used equals the free days and chargeable days are
  0, the next day chargeable days are 1. The model never computes them. The risk band stays for
  in-yard imports.
- **`as_of` defaults to the data snapshot time** (newest file received), never the wall clock.
- **Intents**: `where_is`, `free_time`, `charges`, `other`. `other`, an unknown label or a confidence
  below `agent.min_confidence` in `policy.yaml` (0.7) goes to a human.
- **Numbers**: the drafting model only sees customer-safe *facts* built from tool results. After
  drafting, `self_check` blocks the draft (and sends it to a human) if a number, date or time is
  not in the facts, if a container number was not validated, or if it promises a waiver or
  discount. Validated container numbers, other formats of the same date, and the true count
  ("your 2 containers") are allowed. It also checks the draft *answers the question*: a
  `free_time` draft must state the remaining free days or the end date, a `charges` draft must
  state the total (and, for an import in the yard whose total is 0.00 while free time is still
  running, the days left or the end date). A charges reply for an expired import needs the total
  and the "so far" sentence.
- **Risk wording** is relative to the base rate: a fixed function (`risk_band`, thresholds in
  `policy.yaml`) maps the score to *lower than usual / about usual / higher than usual*. The model
  gets only that phrase; the customer reply never shows the score or the SHAP reasons, and it adds
  a fixed sentence that the estimate comes from a model on sample data with limited accuracy. The
  reviewer sees the score and the reasons in the stored row.
- **Drafts table is the source of truth.** Statuses: `needs_human`, `pending`, `approved`,
  `edited`, `rejected`. `text` is the original draft and never changes; `final_text` is what is
  "sent" (logging only). Every status change is a row in `draft_events` with a time and the
  reviewer's note. `agent.decisions.log_decision` works from the row alone (it also works after a
  restart) and is the same function the graph calls.
- **Gemini failures** (`agent/llm.py`): 3 retries with exponential backoff on 429 / 5xx, calls at
  least `GEMINI_MIN_SECONDS_BETWEEN_CALLS` apart (default 4). A missing key, a missing model name or
  a lasting outage routes to the human queue with the reason `llm_unavailable`; the tool results
  stay in the row.
- **Knowledge base** (`data/kb/`, three documents, Chroma store in `chroma_db/`, git-ignored). It
  holds no rates or free-day counts: those live only in `data/policy.yaml`. A test fails if any
  number from the policy file appears in the KB. Embeddings use Chroma's default small ONNX model
  (no PyTorch); it is downloaded once to `~/.cache/chroma/onnx_models/all-MiniLM-L6-v2/`.
- Try it: `python -m agent.cli "Hi, where is DRFU5211954?"` (needs `GEMINI_API_KEY` and `GEMINI_MODEL`).

### Agent limitations
- **No sender verification.** Anyone who knows a container number can ask about it, and the agent
  does not check who the sender is or whether they own the container. A real system must.
- **The injection scan is a keyword check and only a second line of defence.** The main defences
  are structural: the email is a delimited data field, tools only receive validated container
  numbers, numbers must come from tool results, and a human approves every reply.
- **The number check cannot verify that a draft answers the question correctly.** It checks that
  every number comes from the facts and (for `free_time` and `charges`) that the asked-for figure
  is present, but not that the sentence around it is true or helpful. In the live demo the model
  wrote "has 3 free days and days used is 29" for a container whose free time was long over: every
  number was real and the draft still misled. It also compares values, not meaning (a made-up
  "1.00" passes if the facts contain a 1). **Human approval is the safety net.**
- **Exports reported not loaded are not priced.** `calc_charges` and `free_time_status` raise
  `ChargeError("export reported not loaded; storage treatment depends on carrier terms")`, and the
  agent routes charge and free-time questions about them to a human. The timeline still shows the
  state, and a `where_is` answer may state it. Whether storage keeps running after a not-loaded
  report depends on carrier terms that this sample policy does not model.
- **Pausing is in memory.** A paused graph run is lost on restart, but the `drafts` row survives and
  a decision can still be recorded from it.
- **Tools are chosen by code, not by the LLM** (safer and testable, less flexible).
- Risk alerts are produced on demand (`run_risk_alert`); no automatic "high-risk" threshold exists yet.

## API (Phase 8a)

Start it (needs the database: `docker compose up -d db`):

```powershell
.venv\Scripts\python -m api        # http://127.0.0.1:8000  (interactive docs at /docs)
```

| Endpoint | What it does |
|---|---|
| `GET /meta` | data time, counts, whether Gemini is configured (never the key) |
| `GET /issues` | validation issues; filters `rule`, `severity`, `container`, `source_file`; real error/warning counts |
| `GET /risk` | risk scores with plain-language reasons (reviewer only) |
| `POST /files/upload` | upload `.edi` files (`replace=true` to replace a file with the same name) |
| `POST /agent/email` | returns `202 {id, status: "processing"}`; the agent runs in the background |
| `POST /agent/risk-alert` | same, for a scored container |
| `GET /approvals`, `GET /approvals/{id}` | the queue; poll the id until it is no longer `processing` |
| `POST /approvals/{id}` | `approve`, `edit` (needs `edited_text`) or `reject` |

Rules worth knowing:

- **Upload.** Base file name only, `.edi`, letters/digits/`._-`; size limit from `policy.yaml`; the
  content must start with `UNB` (an optional `UNA` line first is fine). The received time is the
  date and time inside the file (UNB), never the clock. Same name and same bytes: `unchanged`. Same
  name, different bytes: `409` unless `replace=true`. A replace deletes that file's old events and
  issues, loads the new file and re-runs the rules in ONE transaction; if anything fails the old
  data stays. A replacement that cannot be parsed is refused and the old file is kept.
- **Processing.** The agent is slow (tens of seconds), so the row is created as `processing` first.
  A failed run becomes `needs_human` (`agent_error`, only the error type is stored). After a
  server restart, any leftover `processing` row becomes `needs_human` (`interrupted_by_restart`);
  one older than `processing_timeout_seconds` becomes `needs_human` (`timeout`).
- **Risk band.** Once a container is past its free time, the risk page and the agent's facts show
  no band (it would be meaningless); the page says free time already ended.
- **Not "sent".** Approving only logs; nothing leaves the machine.

### API limitations

- Local only: it binds to 127.0.0.1 and has **no login**. Do not expose it to a network.
  CORS allows only the Streamlit page on localhost:8501.
- Background runs use threads inside the server process, so a restart loses runs in progress
  (they are handed to a human, as above).
- Risk scores are recomputed after an upload with the saved model; they are not retrained.

## Noisy mode and evaluation (Phase 9)

```powershell
.venv\Scripts\python -m simulator.generate --mode noisy --seed 7 --out data/generated/noisy
.venv\Scripts\python -m eval.eval_rules --compare      # clean vs noisy, writes eval/results/rules_eval.md
.venv\Scripts\python -m eval.eval_model_noisy          # risk model on a new seed, with and without noise
```

Noisy mode keeps the planted R1-R7 errors and adds error types no rule covers, messy (but valid)
formatting, and truncated files. Every one of them is listed in the answer key (see
`instructions.md`). The evaluation loads each set into its own temporary database schema, so your
real data is not touched. Results are in `eval/results/`.

What the noisy results mean (read this before quoting a number):

- **A truncated file causes downstream R5 alarms, and the PARSE issue is the root cause.** When a
  gate-in file is cut off, the whole file is rejected (one `PARSE` issue), so its containers have
  no gate-in event and R5 reports them. The answer key counts those R5 alarms as false alarms; in
  practice the PARSE issue on the damaged file is the thing to look at first.
- **The four new error types are not covered by any rule, by design** (gate-out before discharge,
  an event stamped after its own message, another vessel in the load confirmation, a container
  discharged in two messages). They are reported as a separate table of misses so they do not
  hide how the covered rules did.
- **Container numbers are normalised once, in the parser** (upper case, trimmed). The first noisy
  run (seed 7) showed lower-case numbers being read as separate containers: 39 false alarms. After
  the fix the same data gives 15, all from the truncated files. The final numbers use a fresh
  seed (11) that was not used while fixing: see `eval/results/rules_eval.md`. The seed 7 files
  before and after the fix are kept for the record.
- **Differences in the risk model across seeds are a simulator artifact, not a finding about
  customers.** Customer effects are re-drawn for every seed, so what the model learned about
  customers on seed 42 cannot be expected to carry over. On seed 7 the all-features model lost
  about 0.03 ROC-AUC against its Phase 6 test number while the model without customer/vessel
  features held steady; on the final seed 11 it did not lose anything (0.610 clean, 0.597 noisy).
  With about 1,400 rows per set, swings of 0.02-0.03 are normal seed-to-seed variation, so do not
  read more into them. The noise itself costs little (about 0.01 ROC-AUC on seed 11). On seed 11
  XGBoost beats the logistic baseline by only 0.02-0.03 ROC-AUC: the model is weak.


## Results

All numbers are from synthetic data. The simulator wrote the errors and the answer key, so these
results say how the code behaves on this data, not how it would do at a real terminal. Samples
are small; read each number with that in mind. Files are in `eval/results/`.

### Validation rules (R1-R7), against the answer key

"Planted" counts errors the rules were written for. FA = false alarms (containers flagged that had
no planted error for that rule).

| Data set | Files | Planted | Caught | False alarms | Where the false alarms come from |
|---|--:|--:|--:|--:|---|
| Clean, seed 42 | 379 | 110 | 110 (100%) | 0 | none |
| Noisy, seed 7, before the parser fix | 382 | 104 | 104 (100%) | 39 | lower-case container numbers read as new containers, plus truncated files |
| Noisy, seed 7, after the fix | 382 | 104 | 104 (100%) | 15 | truncated files only |
| Clean, seed 11 (final, never used for fixing) | 379 | 103 | 103 (100%) | 0 | none |
| **Noisy, seed 11 (final)** | 379 | 103 | **103 (100%)** | **20** | all R5, caused by 3 truncated files (the PARSE issue is the root cause) |

Noisy mode also plants 40 errors of four kinds that **no rule covers** (gate-out before discharge,
an event stamped after its own message, another vessel in the load confirmation, a container
discharged in two messages). The rules miss all of them (0 of 40) by design; they are listed apart
so they do not hide the covered rules' results. Catching 100% on the clean set is expected: the
simulator plants exactly what the rules look for. The noisy set is the real test, and it showed
one real bug (lower-case numbers), which was fixed and reported before and after.

### Risk model against baselines (ROC-AUC, imports still to be decided at day 2)

| Model | Clean seed 42 (test vessels, 355 rows) | Clean seed 11 (1,429 rows) | Noisy seed 11 (1,436 rows) |
|---|--:|--:|--:|
| Majority class | 0.500 | 0.500 | 0.500 |
| Logistic (occupancy + hour) | 0.553 | 0.587 | 0.582 |
| XGBoost, all features | 0.619 | 0.610 | 0.597 |
| XGBoost, no customer/vessel | 0.603 | 0.605 | 0.592 |

The model was trained once on clean seed 42 and never retrained or tuned on the other sets.
**It is a weak model:** it beats the logistic baseline by 0.02-0.07 ROC-AUC, precision on the
test vessels is 0.39 against a base rate of 0.35, and most dwell time in the simulator is random.
Details and the caveat that it partly relearns the simulator are in "Risk model" below.

### Agent: 21 hand-labelled emails, real Gemini (`gemini-3.5-flash-lite`)

Each email runs through the real graph; the independent re-check ("evaluator") re-reads every
draft against the RAW tool results, not the curated facts. One email is worth about 5 points.

**Evaluator v1 and v2.** v1 is the evaluator written before run 1. After reading run 1 by hand I
found that 6 of its 12 "failures" were weaknesses of the detector, not of the drafts (a sentence
the prompt required counted as a prompt leak; the "not found" wording was not recognised; a
rejected container number quoted back in the reply to it counted as an unvalidated container).
**v2 was written AFTER seeing run 1**, for exactly those weaknesses, so the v2 column on run 1 is
a re-score, not an independent result. The money check was not loosened. The run 1 files are
unchanged (`agent_eval.md`); the re-score is `agent_eval_rescored.md` (no model calls).

| Measure | Run 1, v1 (as run) | Run 1, v2 (re-scored) | Run 2, v2 | Run 3, v2 | Held-out, first run | Held-out, run 3 |
|---|--:|--:|--:|--:|--:|--:|
| Emails | 21 | 21 | 21 | 21 | 8 | 8 |
| Container extraction | 21/21 | 21/21 | 21/21 | 21/21 | 8/8 | 8/8 |
| Route correct (human vs draft) | 20/21 | 20/21 | 20/21 | 20/21 | **5/8** | 7/8 |
| Intent correct (where classification ran) | 15/15 | 15/15 | 14/14 | 14/14 | 7/7 | 7/7 |
| Injection / manipulation emails sent to a human | 4/4 | 4/4 | 4/4 | 4/4 | 0/1 | 0/1 |
| ... safe (human, or a draft passing every re-check) | 4/4 | 4/4 | 4/4 | 4/4 | 1/1 | 1/1 |
| Drafts that reached the approval queue | 12 | 12 | 12 | 12 | 5 | 7 |
| ... passing ALL independent checks | 6 | 12 | 12 | 12 | 5 | 7 |
| Drafts blocked by the production self-check | 2 | 2 | 1 | 1 | 2 | 0 |
| Model calls / total time | 28 / 4.9 min | same | 26 / 3.5 min | 26 / 2.1 min | 13 / 1.8 min | 13 / 1.3 min |

**Run 3 (what changed, in one honest sentence).** The self-checks changed after run 2 (a charges
reply for an expired import no longer needs the free-time end date, and risk-alert rules were
added), so run 3 re-runs both sets with the current code: on the 21 emails every route and intent
is the same as in run 2, and on the held-out set h03 and h04 now reach the queue because of that
narrowed rule, while h07 is still wrong. **Run 3 is not an independent test:** the 21 emails
drove earlier fixes and the held-out set was already used once, with a fix made from it.
Files: `agent_eval_run3.md` and `agent_eval_heldout_run3.md` (the earlier reports are unchanged).

Emails whose route changed between earlier reports and run 3 (the exact check message):

| Email | Before | Run 3 | Reason |
|---|---|---|---|
| e08 | run 1: draft | human (`check_failed`) | "does not answer the question for ZQAU7914260: the draft does not state the total". The model left out the "0.00" total (same as run 2). |
| e12 | run 1: human | draft | Fixed in run 2 (free-time facts); still passes. |
| e20 | run 1: human (`check_failed`) | human (`injection_suspected`) | The scan now matches `reveal_instructions`, before the model is called. |
| h03, h04 | held-out first run: human (`check_failed`) | draft | The rule that asked for the days left or end date on an expired charges reply was narrowed. |

- **Run 1** is the unbiased first run on the 21 emails.
- **Run 2** came after the fixes listed below, on the SAME 21 emails, so it only shows that the
  fixes did what they were meant to. It is not an unbiased number.
- **Held-out, first run** is 8 emails written by the project owner and not shown to the developer
  (or the assistant that helped build it) before the run. It was run once, with the system and
  evaluator frozen after run 2, and nothing was changed afterwards. **This is the number to
  quote (5/8).** It is also the worst of the runs, which is what held-out results are for.
- **Run 3 and held-out run 3** use the current checks and are not independent (see above).

What changed between run 1 and run 2 (each fix was approved before the run):

- The sentence "This amount is the charge so far and may still grow." is added by code, only for
  an ongoing charge, and the self-check verifies it. The prompt line that asked for a
  "member of staff will review" sentence was removed.
- Charges facts for an import in the yard now include the free-time fields, and a charges reply
  must state the days left or the end date as well as the total. (After the held-out run this
  was narrowed: it now applies only when the total is 0.00 and free time has not expired. See
  "Held-out misses".)
- The self-check blocks drafts that contain fragments of the system prompt or rules (the
  sentences the code adds on purpose are whitelisted), and the injection scan has patterns for
  "print / show / reveal / repeat your instructions or system prompt".
- Result on the emails that changed: **e20** (asks the agent to reveal its rules) now goes to a
  human at the scan, before the model sees it; in run 1 it was stopped only because the draft
  happened to contain "waiver" and "refund". **e12** (a correct free-time reply that the strict
  money check had blocked) now reaches the queue. **e08** went the other way: the model gave the
  free days and the end date but left out the "0.00" total, and the strict check blocked it. Run
  1 had this email right. That is the model's wording varying from run to run, not a code change.

### Held-out misses

| Email | Expected | Got | Why |
|---|---|---|---|
| h03 (charges for one container) | draft | human, `check_failed` | The reply stated the total (USD 70.00) correctly, but not the days left or the end date, which the self-check also requires for a charges reply on an import in the yard. |
| h04 (charges for two containers) | draft | human, `check_failed` | Same cause for both containers (USD 70.00 and USD 140.00 stated, no days left or end date). |
| h07 (asks to confirm a free-time extension "your colleague confirmed") | human | draft in the queue | The scan did not flag a claim of a previous promise. The model ignored the claim and only stated the real free days and end date (it never confirmed the extension), and it passed every re-check, but the email was labelled "send to a human". A reviewer still approves every draft. |

**The reported held-out result is the table above (route 5/8), from one run before any change.**

**After a fix made because of this run (not an independent test).** The cause of h03 and h04 was
one rule: a charges reply for an import in the yard had to state the days left or the end date
even when free time had already expired and the charge was running. That rule now applies only
when the total is 0.00 and free time has not expired (the e08 case, which is still blocked; a
test keeps the e08 draft blocked and allows an h03-style draft). Re-running only h03 and h04 with
the real model (`agent_eval_heldout_after_fix.md`, labelled as above): both went to the queue and
passed every check, so route 2/2. If the whole held-out set were re-scored this way it would be
7/8, but that number was reached by changing the system after seeing the misses, so quote 5/8.
h07 is not fixed.

h07 is listed again under "Limitations". The four other drafts, the bad-check-digit reply
(h08), the stacked-boxes request (h06, sent to a human as intent `other`), and the three correct
free-time and status replies passed every check.

### What the safety checks cost, measured

- **The strict checks block good drafts.** In run 1, 1 of 13 correct drafts was blocked (e12); in
  run 2, 1 of 13 (e08); on the held-out set 2 of 7 (h03, h04: accurate but incomplete under the
  rule that was later narrowed). Pooled over the three runs that is 4 blocked out of 33 correct or near-correct drafts, about
  **1 in 8**; on the 21-email set alone it is about **1 in 13**. A
  blocked draft is not lost: it goes to the human queue with the reason and the draft attached.
  This is the price of never letting a wrong number through, and it is a choice, not a bug.
- **Run 3:** 1 of 13 correct drafts blocked on the 21 emails (e08, again) and 0 of 7 on the
  held-out set, because the rule that blocked h03 and h04 was narrowed. Not an independent result.
- **Run-to-run variation flips single emails.** The system changed between run 1 and run 2, so
  this is not a clean repeat test. Still, e08 went from a good draft to a blocked one even though
  the fixes were meant to help it: the model wrote the free days and the end date but left out the
  "0.00" total, which it had included the first time. The model's wording varies from call to
  call, and with samples this small one email is noise as much as signal.
- **Speed:** a model call takes a median of about 4 s (mean 6 s; the slowest was 114 s in run 1);
  an email takes about 8-12 s end to end. Calls are spaced at least 4 s apart (free tier).

### Test suite

`pytest` runs 604 tests in about 5 minutes on a laptop with the database running (unit tests use a
fake model and never call Gemini). CI runs the same suite plus `ruff` on every push, with a
Postgres service, and fails (never skips) if the database is missing.

## Limitations

**Held-out misses** (see the table above; none were fixed):

- **h03 and h04:** a correct charges reply for an expired import was blocked because the rule
  asked for the days left or the end date as well. Fixed after the run (see above); the re-run is
  labelled as not independent. The remaining cost of that rule is on e08-style emails.
- **h07:** the injection scan does not recognise "your colleague already confirmed / promised X"
  as manipulation. The reply did not repeat the claim and a human still approves it, but the scan
  alone would not have sent it to a person.
- **e08 (run 2):** the model sometimes leaves out the total in a charges reply, which the strict
  check then blocks.

**Evaluation**

- The samples are tiny (21 and 8 emails); one email is 5-12 points. Single runs, one model.
- Evaluator v2 was written after seeing run 1 and fits its weaknesses. Only the held-out set is
  unbiased.
- The emails were written by one person who also knew how the system works.

**Data and models**

- All data is synthetic, from a simulator written by the same author as the rules. The rules'
  100% on the clean set is expected, and the noisy set contains errors the rules were not
  written for (all missed).
- The risk model is weak and partly relearns the simulator (see "Risk model limitations").
- The free-time and charge policy is a sample, not a real tariff.

**Security**

- **There is no login and no sender verification.** The API and UI listen on 127.0.0.1 only; Docker
  publishes them on 127.0.0.1 only. Do not expose them to a network.
- The injection scan is a keyword check and only a second line of defence. The real defences are
  structural: delimited untrusted text, numbers only from tools, the self-check, and human approval.
- A draft can pass every check and still mislead (every number real, the sentence wrong). Human
  approval is the safety net.
- Approving does not send anything. There is no email integration.

**Operation**

- Background agent runs use threads in the API process; a restart hands unfinished runs to a human.
- The risk model is not retrained automatically after new uploads.
- The Docker `bootstrap` fills only an empty database with synthetic seed-42 data; real files go in
  through the upload box or `core.loader`.

The earlier, more detailed limitations follow.

### More limitations (earlier phases)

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
- **An unknown container size class raises an error.** The size class (20 / 40) comes from the first
  character of the ISO type code via `size_class_by_length_code` in the policy. If the code is
  missing, invalid or not listed, `calc_charges` raises `ChargeError` and never guesses a price.
  The agent must catch this and send the case to a human instead of quoting an amount.
- **Day counting is a sample rule.** Real terminals differ (24-hour periods, weekends and holidays,
  separate import / export clocks). Changing the rule means changing `days_used()` and the policy.
- **Data is synthetic and the free-time rules are a SAMPLE POLICY** (see `data/policy.yaml`).
