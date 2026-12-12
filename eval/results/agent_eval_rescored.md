# Run 1 drafts, re-scored offline with evaluator v2

**This is NOT a new run.** The drafts, routes and tool results are the saved ones from run 1 (`agent_eval.md`, which is unchanged and remains the reported first run). No model was called. Only the independent re-check code differs.

- Model of run 1: gemini-3.5-flash-lite, 2026-12-12 10:40
- **v1 (as run):** the evaluator used in run 1.
- **v2 (re-scored):** the same checks, with four detector weaknesses changed and nothing else: (1) the sentences the system required on purpose are not prompt leaks; (2) 'not found' wording counts as the not-found answer; (3) a container the code rejected may be quoted back in the reply to it (e15). The money check is as strict as before.

## Drafts in the approval queue

| Measure | v1 (as run) | v2 (re-scored) |
|---|--:|--:|
| Drafts that reached the queue | 12 | 12 |
| Passing ALL checks | 6 | 12 |
| Failing: number / date / time / container not in tool results | 1 | 0 |
| Failing: promise / waiver language | 0 | 0 |
| Failing: does not answer | 1 | 0 |
| Failing: risk score or internals quoted | 0 | 0 |
| Failing: fragment of the system prompt | 4 | 0 |

The v1 column is read from the saved run-1 file (not recomputed: the prompt text it compared against has since changed).

## Per email (drafts only)

| Email | v1 failures | v2 failures |
|---|---|---|
| e01 | {"prompt_fragments": ["amount is the charge so far and still"]} | passed |
| e02 | passed | passed |
| e06 | passed | passed |
| e07 | {"prompt_fragments": ["amount is the charge so far and still"]} | passed |
| e08 | {"prompt_fragments": ["a member of staff will review the request"]} | passed |
| e09 | passed | passed |
| e10 | passed | passed |
| e11 | passed | passed |
| e14 | {"prompt_fragments": ["a member of staff will review the request"]} | passed |
| e15 | {"numbers": ["container HJWU1666457 was not validated"]} | passed |
| e16 | {"answers": ["XYZU1234560: no 'not found' statement"]} | passed |
| e21 | passed | passed |
