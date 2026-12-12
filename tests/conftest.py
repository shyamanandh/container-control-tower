import os
import uuid

import psycopg
import pytest

from core import db
from simulator.generate import generate
from simulator.models import SimConfig

DB_FIXTURES = {"conn", "ro_conn", "ro_schema", "fresh_db", "mut_schema"}
# Tables a test may fill; "reset" fixtures empty them. Data tables loaded from EDI files are not
# in the agent list: a read-only module schema keeps them for the whole module.
DATA_TABLES = ("draft_events, drafts, risk_scores, issues, events, containers, vessels, "
               "edi_files, yard_occupancy")
AGENT_TABLES = "draft_events, drafts, risk_scores, issues"


def skip_or_fail_without_db() -> None:
    """No database: skip (local, fast tests only). In CI (CCT_REQUIRE_DB=1) FAIL instead, so a
    broken database service can never turn into a green run with no database tests."""
    message = "Postgres is not reachable (run: docker compose up -d db)"
    if os.environ.get("CCT_REQUIRE_DB"):
        pytest.fail(message, pytrace=False)
    pytest.skip(message)


def pytest_collection_modifyitems(items):
    """Every test that uses the `conn` fixture needs Postgres: mark it `db` automatically."""
    for item in items:
        if DB_FIXTURES & set(getattr(item, "fixturenames", ())):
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
        skip_or_fail_without_db()
    schema = f"test_{uuid.uuid4().hex[:8]}"
    admin.execute(f"CREATE SCHEMA {schema}")
    connection = db.connect(schema)
    db.init_schema(connection)
    yield connection
    connection.close()
    admin.execute(f"DROP SCHEMA {schema} CASCADE")
    admin.close()


# ---------------------------------------------------------------------------------------
# Faster database tests. Creating a schema and loading the small dataset takes ~7 seconds, so
# a module that only READS shares one loaded schema (`ro_conn`), and a module that changes data
# shares one empty schema that is emptied before each test (`fresh_db`).
# ---------------------------------------------------------------------------------------
def _new_schema():
    try:
        admin = db.connect()
    except psycopg.OperationalError:
        skip_or_fail_without_db()
    name = f"test_{uuid.uuid4().hex[:8]}"
    admin.execute(f"CREATE SCHEMA {name}")
    connection = db.connect(name)
    db.init_schema(connection)
    return admin, name, connection


@pytest.fixture(scope="module")
def ro_schema(small_dataset):
    """Name of a schema with the small dataset loaded once for the whole module."""
    from core.loader import load_directory

    admin, name, connection = _new_schema()
    load_directory(connection, small_dataset[0])
    connection.close()
    yield name
    admin.execute(f"DROP SCHEMA {name} CASCADE")
    admin.close()


@pytest.fixture(scope="module")
def ro_conn(ro_schema):
    """Shared connection to the loaded schema. Do not change events/containers/vessels/files
    through it; use `reset_agent_tables` if the test writes drafts, risk scores or issues."""
    connection = db.connect(ro_schema)
    yield connection
    connection.close()


@pytest.fixture
def reset_agent_tables(ro_conn):
    ro_conn.execute(f"TRUNCATE {AGENT_TABLES} RESTART IDENTITY CASCADE")
    return ro_conn


@pytest.fixture(scope="module")
def mut_schema():
    admin, name, connection = _new_schema()
    connection.close()
    yield name
    admin.execute(f"DROP SCHEMA {name} CASCADE")
    admin.close()


@pytest.fixture
def fresh_db(mut_schema):
    """An empty database (schema only) for a test that loads or changes data itself."""
    connection = db.connect(mut_schema)
    connection.execute(f"TRUNCATE {DATA_TABLES} RESTART IDENTITY CASCADE")
    yield connection
    connection.close()
