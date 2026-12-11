from pathlib import Path

INIT_SQL = Path(__file__).resolve().parents[1] / "db" / "init.sql"

TABLES = [
    "vessels",
    "containers",
    "events",
    "yard_occupancy",
    "edi_files",
    "issues",
    "risk_scores",
    "drafts",
    "draft_events",
]


def test_init_sql_defines_all_tables():
    sql = INIT_SQL.read_text(encoding="utf-8").lower()
    for table in TABLES:
        assert f"create table if not exists {table} " in sql or (
            f"create table if not exists {table}(" in sql
        ), f"missing table: {table}"
