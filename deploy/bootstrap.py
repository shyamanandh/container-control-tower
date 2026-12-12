"""One-shot first-start job: fill an EMPTY database and build the model and the rule index.

  1. wait for Postgres
  2. if the database already holds EDI files, leave the data alone (nothing is regenerated);
     otherwise simulate (seed 42, clean), load, validate and score
  3. the risk model and the rule index live in volumes: they are built only if their files
     are missing

Safe to run again: it never touches a database that already has data.
"""

import time

import psycopg

from agent import rag
from core import db
from core.loader import load_directory
from ml import score, train
from simulator.generate import generate
from simulator.models import SimConfig
from validation import engine

OUT = db.ROOT / "data" / "generated" / "clean"


def wait_for_db(seconds: int = 90) -> psycopg.Connection:
    deadline = time.monotonic() + seconds
    while True:
        try:
            return db.connect()
        except psycopg.OperationalError as exc:
            if time.monotonic() > deadline:
                raise SystemExit(f"bootstrap: database not reachable: {exc}") from exc
            time.sleep(2)


def main() -> None:
    with wait_for_db() as conn:
        db.init_schema(conn)
        files = conn.execute("SELECT count(*) FROM edi_files").fetchone()[0]
        if files:
            print(f"bootstrap: the database already has {files} EDI files; data left as it is")
        else:
            print("bootstrap: empty database, creating synthetic data (seed 42)")
            generate(SimConfig(seed=42), OUT, "clean")
            report = load_directory(conn, OUT)
            print(f"bootstrap: loaded {report.files_parsed} files, {report.events_loaded} events")
            engine.run_validation(conn)
    if not (train.MODEL_DIR / f"{train.MODEL_VERSION}.json").exists():
        print("bootstrap: training the risk model")
        train.main()
    if not files:
        with db.connect() as conn:
            print(f"bootstrap: scored {len(score.score_live(conn))} containers in the yard")
    if not rag.STORE_DIR.exists() or not any(rag.STORE_DIR.iterdir()):
        for attempt in range(1, 6):  # the first run downloads the small embedding model
            try:
                print(f"bootstrap: indexed {rag.build_store()} rule chunks")
                break
            except Exception as exc:  # network trouble: wait and try again
                if attempt == 5:
                    raise
                print(f"bootstrap: indexing failed ({type(exc).__name__}), retrying")
                time.sleep(15)
    print("bootstrap: done")


if __name__ == "__main__":
    main()
