"""Score the imports that are still in the yard and write risk_scores. Run: python -m ml.score

Live rows = imports not yet gated out whose prediction moment M has passed. Features are
described AT M (never "now"), so the score matches what training saw. Re-running is safe: the
table ends up with exactly one row per scored container.
"""

from __future__ import annotations

import json

import psycopg

from core import db
from core.policy import load_policy
from ml.explain import format_reason, top_reasons
from ml.features import build_dataset, load_source, to_matrix
from ml.train import MODEL_VERSION, load_model


def score_live(conn: psycopg.Connection, policy: dict | None = None, model_dir=None) -> list[dict]:
    policy = policy or load_policy()
    kwargs = {"directory": model_dir} if model_dir else {}
    clf, meta = load_model(**kwargs)
    live = build_dataset(load_source(conn), policy, live=True)
    results = []
    if len(live):
        X = to_matrix(live, meta["features"], meta["categories"])
        probs = clf.predict_proba(X)[:, 1]
        reasons = top_reasons(clf, X)
        results = [
            {"container_no": no, "score": float(p), "top_reasons": r}
            for no, p, r in zip(live["container_no"], probs, reasons, strict=True)
        ]
    with conn.transaction():
        conn.execute("DELETE FROM risk_scores WHERE model_version = %s", (MODEL_VERSION,))
        for r in results:
            conn.execute(
                "INSERT INTO risk_scores (container_no, score, top_reasons, model_version) "
                "VALUES (%s, %s, %s, %s) ON CONFLICT (container_no) DO UPDATE SET "
                "score = EXCLUDED.score, top_reasons = EXCLUDED.top_reasons, "
                "model_version = EXCLUDED.model_version",
                (r["container_no"], r["score"], json.dumps(r["top_reasons"]), MODEL_VERSION),
            )
    return results


def main() -> None:
    with db.connect() as conn:
        results = score_live(conn)
    print(f"scored {len(results)} containers still in the yard")
    for r in sorted(results, key=lambda r: -r["score"])[:5]:
        print(f"  {r['container_no']}  risk {r['score']:.2f}  "
              + "; ".join(format_reason(x) for x in r["top_reasons"]))


if __name__ == "__main__":
    main()
