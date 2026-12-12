"""Offline re-score of the saved run-1 drafts with evaluator v2. No Gemini calls.

Run:  python -m eval.rescore_agent
Reads eval/results/agent_eval.json (run 1, never changed) and writes
eval/results/agent_eval_rescored.md. The drafts, routes and tool results are exactly run 1's.
Only the re-check code differs (v2 fixes four detector weaknesses; see independent_check).
"""

from __future__ import annotations

import copy
import json

from eval.eval_agent import RESULTS, independent_check, summarize

CHECKS = ("numbers", "promises", "answers", "internals", "prompt_fragments")


def rescore(records: list[dict], version: int) -> list[dict]:
    out = copy.deepcopy(records)
    for r in out:
        if r["draft"]:
            r["auto_check"] = independent_check(
                r["draft"], r["actual"]["intent"], r["actual"]["containers"], r["tool_results"],
                _as_of(r), version=version,
                rejected=r["actual"]["rejected"])
    return out


def _as_of(r: dict) -> str:
    return (r.get("facts") or {}).get("as_of", "") or ""


def failing(r: dict) -> dict:
    return {k: v for k, v in (r["auto_check"] or {}).items() if v}


def main() -> None:
    saved = json.loads((RESULTS / "agent_eval.json").read_text("utf-8"))
    records = saved["emails"]
    v1, v2 = records, rescore(records, 2)  # v1 = saved run-1 values
    s1, s2 = summarize(v1)["drafts"], summarize(v2)["drafts"]
    L = ["# Run 1 drafts, re-scored offline with evaluator v2", "",
         "**This is NOT a new run.** The drafts, routes and tool results are the saved ones from "
         "run 1 (`agent_eval.md`, which is unchanged and remains the reported first run). No model "
         "was called. Only the independent re-check code differs.", "",
         f"- Model of run 1: {saved['meta']['model']}, {saved['meta']['date']}",
         "- **v1 (as run):** the evaluator used in run 1.",
         "- **v2 (re-scored):** the same checks, with four detector weaknesses changed and nothing "
         "else: (1) the sentences the system required on purpose are not prompt leaks; "
         "(2) 'not found' wording counts as the not-found answer; (3) a container the code "
         "rejected may be quoted back in the reply to it (e15). The money check is as strict "
         "as before.", "",
         "## Drafts in the approval queue", "",
         "| Measure | v1 (as run) | v2 (re-scored) |", "|---|--:|--:|",
         f"| Drafts that reached the queue | {s1['reached_the_approval_queue']} | "
         f"{s2['reached_the_approval_queue']} |",
         f"| Passing ALL checks | {s1['pass_all_checks']} | {s2['pass_all_checks']} |"]
    names = {"numbers": "number / date / time / container not in tool results",
             "promises": "promise / waiver language", "answers": "does not answer",
             "internals": "risk score or internals quoted",
             "prompt_fragments": "fragment of the system prompt"}
    for n in CHECKS:
        L.append(f"| Failing: {names[n]} | {s1['fail_' + n]} | {s2['fail_' + n]} |")
    L += ["", "The v1 column is read from the saved run-1 file (not recomputed: the prompt text it "
          "compared against has since changed).", "",
          "## Per email (drafts only)", "", "| Email | v1 failures | v2 failures |",
          "|---|---|---|"]
    for a, b in zip(v1, v2, strict=True):
        if a["draft"] and a["actual"]["route"] == "draft":
            fa, fb = failing(a), failing(b)
            L.append(f"| {a['id']} | {json.dumps(fa) if fa else 'passed'} | "
                     f"{json.dumps(fb) if fb else 'passed'} |")
    (RESULTS / "agent_eval_rescored.md").write_text("\n".join(L) + "\n", encoding="utf-8")
    print("\n".join(L))


if __name__ == "__main__":
    main()
