"""Validation engine: read the loaded data, run rules R1-R7, write the issues table.

Run:  python -m validation.engine

Safe to re-run: the old R1-R7 issues are deleted and the new ones inserted in ONE transaction
(PARSE issues from the loader are left alone). A unique index on the issues table is a second
safety net against duplicates.
"""

from __future__ import annotations

import psycopg

from core import db
from core.models import Issue
from core.policy import load_policy
from validation.rules import RULES, EventRow, ValidationData, VesselRow, run_rules

# Received order (file time), not insert order, so "first file" never depends on re-loads.
SELECT_EVENTS = """
SELECT e.container_no, e.event_type, e.timestamp, e.vessel_id, e.weight, e.iso_type, e.source_file
FROM events e LEFT JOIN edi_files f ON f.filename = e.source_file
ORDER BY f.received_at, e.source_file, e.id
"""

INSERT_ISSUE = """
INSERT INTO issues (rule_id, severity, container_no, message, source_file)
VALUES (%s, %s, %s, %s, %s)
ON CONFLICT (rule_id, container_no, source_file) DO NOTHING
"""


def load_data(conn: psycopg.Connection, policy: dict | None = None) -> ValidationData:
    events = [EventRow(*row) for row in conn.execute(SELECT_EVENTS).fetchall()]
    directions = dict(conn.execute("SELECT container_no, direction FROM containers").fetchall())
    vessels = {
        r[0]: VesselRow(*r)
        for r in conn.execute("SELECT id, export_cutoff, departure_time FROM vessels").fetchall()
    }
    # Same snapshot time as the vessel status: the newest file we have received.
    snapshot = conn.execute("SELECT max(received_at) FROM edi_files").fetchone()[0]
    return ValidationData(events, directions, vessels, snapshot, policy or load_policy())


def run_validation(conn: psycopg.Connection, policy: dict | None = None) -> list[Issue]:
    issues = run_rules(load_data(conn, policy))
    with conn.transaction():
        conn.execute("DELETE FROM issues WHERE rule_id = ANY(%s)", (list(RULES),))
        with conn.cursor() as cur:
            cur.executemany(
                INSERT_ISSUE,
                [(i.rule_id, i.severity, i.container_no, i.message, i.source_file) for i in issues],
            )
    return issues


def main() -> None:
    with db.connect() as conn:
        issues = run_validation(conn)
    by_rule = {rule: sum(i.rule_id == rule for i in issues) for rule in RULES}
    print(f"{len(issues)} issues written: {by_rule}")


if __name__ == "__main__":
    main()
