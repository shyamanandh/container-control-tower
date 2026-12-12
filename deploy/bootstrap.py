"""One-shot first-start job: fill an EMPTY database and build the model and the rule index.

  1. wait for Postgres
  2. if the database already holds EDI files, leave the data alone (nothing is regenerated);
     otherwise simulate (seed 42, clean), load, validate and score
  3. the risk model and the rule index live in volumes: they are built only if their files
     are missing

Safe to run again: it never touches a database that already has data.
"""

import time

import httpx
import psycopg
from chromadb.utils.embedding_functions.onnx_mini_lm_l6_v2 import ONNXMiniLM_L6_V2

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


def fetch_embedding_model() -> None:
    """Download the small ONNX embedding model with a patient timeout.

    Chroma downloads it itself on first use, but with a 5 second read timeout that fails on a slow
    link. If the archive is already in place Chroma skips its own download (it checks the SHA256).
    """
    model = ONNXMiniLM_L6_V2
    archive = model.DOWNLOAD_PATH / model.ARCHIVE_FILENAME
    if (model.DOWNLOAD_PATH / model.EXTRACTED_FOLDER_NAME / "model.onnx").exists():
        return
    model.DOWNLOAD_PATH.mkdir(parents=True, exist_ok=True)
    print("bootstrap: downloading the embedding model (about 80 MB, once)")
    with httpx.stream("GET", model.MODEL_DOWNLOAD_URL, timeout=httpx.Timeout(120.0),
                      follow_redirects=True) as response:
        response.raise_for_status()
        with open(archive, "wb") as out:
            for chunk in response.iter_bytes(65536):
                out.write(chunk)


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
                fetch_embedding_model()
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
