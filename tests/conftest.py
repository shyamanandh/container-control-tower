import uuid

import psycopg
import pytest

from core import db
from simulator.generate import generate
from simulator.models import SimConfig


def pytest_collection_modifyitems(items):
    """Every test that uses the `conn` fixture needs Postgres: mark it `db` automatically."""
    for item in items:
        if "conn" in getattr(item, "fixturenames", ()):
            item.add_marker(pytest.mark.db)


@pytest.fixture(scope="session")
def small_dataset(tmp_path_factory):
    """A small simulator run (8 vessels) shared by the parser, loader and validation tests."""
    out = tmp_path_factory.mktemp("small_clean")
    truth = generate(SimConfig(seed=3, n_vessels=8, boxes_per_vessel=(10, 20)), out)
    return out, truth


@pytest.fixture
def conn():
    """A connection to a throwaway Postgres schema (skipped if the database is not running)."""
    try:
        admin = db.connect()
    except psycopg.OperationalError:
        pytest.skip("Postgres is not reachable (run: docker compose up -d db)")
    schema = f"test_{uuid.uuid4().hex[:8]}"
    admin.execute(f"CREATE SCHEMA {schema}")
    connection = db.connect(schema)
    db.init_schema(connection)
    yield connection
    connection.close()
    admin.execute(f"DROP SCHEMA {schema} CASCADE")
    admin.close()
