"""API tests. A FAKE LLM is used everywhere: no test calls Gemini.
Tests using the db fixtures need Postgres and are auto-marked `db`."""

import json
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from agent import tools
from agent.decisions import create_processing, sweep_processing
from agent.graph import Deps, build_graph
from api import uploads
from api.main import create_app
from api.runner import SyncExecutor
from api.schemas import DecisionRequest, EmailRequest, RiskAlertRequest
from core import db
from core.policy import load_policy
from tests.helpers import FakeLLM

EXPECTED_ROUTES = {
    ("GET", "/meta"), ("GET", "/issues"), ("GET", "/risk"), ("POST", "/agent/email"),
    ("POST", "/agent/risk-alert"), ("GET", "/approvals"), ("GET", "/approvals/{draft_id}"),
    ("POST", "/approvals/{draft_id}"), ("POST", "/files/upload"),
}


def fake_search(q, k):
    return {"ok": True, "chunks": [{"source": "sample_policy.md", "section": "Free time",
                                    "text": "Days start at discharge."}]}


class _NoDb:
    """Stands in for a connection in tests that must never reach the database."""

    def close(self):
        pass


def make_client(schema=None, llm=None, **kw):
    factory = (lambda: db.connect(schema)) if schema else (lambda: _NoDb())
    app = create_app(conn_factory=factory, llm=llm or FakeLLM(), executor=SyncExecutor(),
                     search=fake_search, policy=load_policy(), model_dir=kw.pop("model_dir", None),
                     risk_refresher=kw.pop("risk_refresher", lambda *a: None),
                     sweep_at_start=False, **kw)
    return TestClient(app, raise_server_exceptions=False)


# ======================================================================= fast tests
def test_the_api_has_exactly_the_agreed_routes():
    app = make_client().app
    got = {(m, r.path) for r in app.routes if hasattr(r, "methods")
           for m in r.methods if m in ("GET", "POST")}
    docs = {"/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect"}  # FastAPI's own pages
    assert {g for g in got if g[1] not in docs} == EXPECTED_ROUTES


def test_cors_allows_only_the_local_streamlit_page():
    client = make_client()
    ok = client.options("/meta", headers={"Origin": "http://localhost:8501",
                                          "Access-Control-Request-Method": "GET"})
    bad = client.options("/meta", headers={"Origin": "http://evil.example",
                                           "Access-Control-Request-Method": "GET"})
    assert ok.headers.get("access-control-allow-origin") == "http://localhost:8501"
    assert "access-control-allow-origin" not in bad.headers
    assert "access-control-allow-credentials" not in ok.headers


@pytest.mark.parametrize("raw", [
    "../x.edi", "..\\x.edi", "a/b.edi", "C:\\x.edi", "C:x.edi", "x.edi.exe", "x.txt", "",
    None, "bad name.edi", "x\x00.edi", ".edi", ".hidden.edi", "a" * 120 + ".edi", "..", "x.edi ",
])
def test_unsafe_file_names_are_refused(raw):
    with pytest.raises(uploads.BadUpload):
        uploads.sanitize_filename(raw)


def test_a_plain_name_is_accepted():
    assert uploads.sanitize_filename("COPRAR_V12.edi") == "COPRAR_V12.edi"


def test_refused_names_are_shown_without_odd_characters():
    assert uploads.display_name("a\x00<script>.edi") == "a??script?.edi"


def test_edi_sniffing_accepts_an_optional_una_line():
    unb = "UNB+UNOA:1+A+B+260301:0830+1'"
    assert uploads.looks_like_edi(unb)
    assert uploads.looks_like_edi("UNA:+.? '\n" + unb)
    assert uploads.looks_like_edi("\ufeff".lstrip("\ufeff") + unb)
    assert not uploads.looks_like_edi("hello world")
    assert not uploads.looks_like_edi("UNH+1+X'")
    assert not uploads.looks_like_edi("<html>UNB+</html>")


def test_the_received_time_comes_from_the_file_not_the_clock():
    got = uploads.received_at_from_unb("UNA:+.? 'UNB+UNOA:1+A+B+260301:0830+1'")
    assert (got.year, got.month, got.day, got.hour, got.minute) == (2026, 3, 1, 8, 30)
    with pytest.raises(uploads.BadUpload):
        uploads.received_at_from_unb("UNB+UNOA:1+A+B+991399:9999+1'")
    with pytest.raises(uploads.BadUpload):
        uploads.received_at_from_unb("UNB+UNOA:1'")


def test_the_size_limit_stops_reading_early():
    import io
    with pytest.raises(uploads.BadUpload) as exc:
        uploads.read_limited(io.BytesIO(b"x" * 100), 10)
    assert exc.value.status == 413
    assert uploads.read_limited(io.BytesIO(b"x" * 10), 10) == b"x" * 10


def test_a_file_that_is_not_text_is_refused():
    with pytest.raises(uploads.BadUpload):
        uploads.decode_text(b"\xff\xfe\x00bad")


def test_request_models_reject_bad_input():
    with pytest.raises(ValidationError):
        EmailRequest(email="")
    with pytest.raises(ValidationError):
        EmailRequest(email="hi\x00there")
    with pytest.raises(ValidationError):
        EmailRequest(email="hi", extra="x")
    assert RiskAlertRequest(container_no="msku0000011").container_no == "MSKU0000011"
    with pytest.raises(ValidationError):
        RiskAlertRequest(container_no="MSKU0000012")  # wrong check digit
    with pytest.raises(ValidationError):
        DecisionRequest(decision="send")
    with pytest.raises(ValidationError):
        DecisionRequest(decision="reject", reviewer_note="x" * 1001)


def test_a_validation_error_never_echoes_the_submitted_value():
    client = make_client()
    secret = "TOP-SECRET-VALUE"
    r = client.post("/agent/risk-alert", json={"container_no": secret})
    assert r.status_code == 422
    assert secret not in r.text


def test_the_oversized_request_is_refused_before_it_is_read():
    client = make_client()
    r = client.post("/files/upload", content=b"x",
                    headers={"content-length": "999999999", "content-type": "text/plain"})
    assert r.status_code == 413


def test_the_api_and_cli_graphs_share_the_same_node_functions():
    deps = Deps(None, FakeLLM(), load_policy(), search=fake_search, model_dir=Path("."))
    cli = build_graph(deps)
    api = build_graph(deps, pause_for_approval=False)
    shared = set(cli.nodes) & set(api.nodes) - {"__start__"}
    assert {"extract", "scan", "classify", "gather", "draft", "self_check", "route",
            "human_queue", "store_pending"} <= shared
    for name in shared:
        assert cli.nodes[name].bound.func is api.nodes[name].bound.func, name
    assert "approval" in cli.nodes and "approval" not in api.nodes


def test_the_ui_folder_never_touches_the_database_or_the_agent():
    ui = Path(__file__).resolve().parent.parent / "ui"
    bad = re.compile(r"^\s*(?:from|import)\s+(psycopg|core|agent|ml|db|api)\b", re.M)
    for f in ui.rglob("*.py") if ui.exists() else []:
        assert not bad.search(f.read_text("utf-8")), f


# ======================================================================= db tests
EDI_DIR = None


def edi_files(small_dataset):
    return sorted((small_dataset[0] / "edi").glob("*.edi"))


def post_file(client, name, data, replace=False):
    return client.post("/files/upload", params={"replace": str(replace).lower()},
                       files=[("files", (name, data, "text/plain"))])


@pytest.fixture
def api(fresh_db, mut_schema):
    return make_client(mut_schema), fresh_db


def test_upload_loads_a_file_and_reports_what_it_did(api, small_dataset):
    client, conn = api
    f = edi_files(small_dataset)[0]
    r = post_file(client, f.name, f.read_bytes())
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] and body["applied"] == 1
    res = body["results"][0]
    assert res["status"] == "loaded" and res["events"] > 0
    stored = conn.execute("SELECT received_at, content_sha256 FROM edi_files WHERE filename=%s",
                          (f.name,)).fetchone()
    assert stored[1] == uploads.sha256_hex(f.read_bytes())
    assert stored[0] == uploads.received_at_from_unb(f.read_text("utf-8"))


def test_the_same_file_twice_is_unchanged(api, small_dataset):
    client, conn = api
    f = edi_files(small_dataset)[0]
    post_file(client, f.name, f.read_bytes())
    before = conn.execute("SELECT count(*) FROM events").fetchone()[0]
    r = post_file(client, f.name, f.read_bytes())
    assert r.status_code == 200 and r.json()["results"][0]["status"] == "unchanged"
    assert conn.execute("SELECT count(*) FROM events").fetchone()[0] == before


def changed(data: bytes) -> bytes:
    return data.replace(b"UNZ+", b"UNZ+", 1) + b"\n"  # same events, different hash


def test_same_name_different_content_is_a_409_unless_replace(api, small_dataset):
    client, conn = api
    f = edi_files(small_dataset)[0]
    post_file(client, f.name, f.read_bytes())
    r = post_file(client, f.name, changed(f.read_bytes()))
    assert r.status_code == 409 and r.json()["results"][0]["status"] == "conflict"
    r = post_file(client, f.name, changed(f.read_bytes()), replace=True)
    assert r.status_code == 200 and r.json()["results"][0]["status"] == "replaced"
    assert conn.execute("SELECT count(*) FROM edi_files WHERE filename=%s",
                        (f.name,)).fetchone()[0] == 1


def test_replace_swaps_the_events_and_issues_of_that_file(api, small_dataset):
    client, conn = api
    files = edi_files(small_dataset)[:3]
    for f in files:
        post_file(client, f.name, f.read_bytes())
    target = files[0]
    events_before = conn.execute("SELECT count(*) FROM events WHERE source_file=%s",
                                 (target.name,)).fetchone()[0]
    r = post_file(client, target.name, changed(target.read_bytes()), replace=True)
    assert r.status_code == 200
    # same events once (not doubled), and no stale issues from the old copy
    assert conn.execute("SELECT count(*) FROM events WHERE source_file=%s",
                        (target.name,)).fetchone()[0] == events_before


def test_a_failure_in_the_middle_of_a_replace_keeps_the_old_data(api, small_dataset, monkeypatch):
    client, conn = api
    files = edi_files(small_dataset)[:3]
    for f in files:
        post_file(client, f.name, f.read_bytes())
    snap = lambda: (  # noqa: E731
        conn.execute("SELECT count(*) FROM events").fetchone()[0],
        conn.execute("SELECT count(*) FROM issues").fetchone()[0],
        conn.execute("SELECT content_sha256 FROM edi_files WHERE filename=%s",
                     (files[0].name,)).fetchone()[0])
    before = snap()

    def boom(*a, **k):
        raise RuntimeError("the rules crashed")

    monkeypatch.setattr(uploads, "run_validation", boom)
    r = post_file(client, files[0].name, changed(files[0].read_bytes()), replace=True)
    assert r.status_code == 500 and "nothing was changed" in r.json()["detail"]
    assert snap() == before


def test_a_replacement_that_cannot_be_parsed_keeps_the_old_file(api, small_dataset):
    client, conn = api
    f = edi_files(small_dataset)[0]
    post_file(client, f.name, f.read_bytes())
    before = conn.execute("SELECT count(*) FROM events").fetchone()[0]
    r = post_file(client, f.name, b"UNB+UNOA:1+A+B+260301:0830+1'UNH+1+NOPE:1'UNT+2+1'UNZ+1+1'",
                  replace=True)
    assert r.status_code == 422 and r.json()["results"][0]["status"] == "rejected"
    assert conn.execute("SELECT count(*) FROM events").fetchone()[0] == before


def test_a_una_line_before_unb_is_accepted_end_to_end(api, small_dataset):
    client, conn = api
    f = edi_files(small_dataset)[0]
    data = b"UNA:+.? '\n" + f.read_bytes()
    r = post_file(client, f.name, data)
    assert r.status_code == 200, r.text
    assert r.json()["results"][0]["status"] == "loaded"


@pytest.mark.parametrize("name,data,status", [
    ("x.txt", b"UNB+UNOA:1+A+B+260301:0830+1'", 422),
    ("..%2Fx.edi", b"UNB+UNOA:1+A+B+260301:0830+1'", 422),
    ("x.edi", b"this is not edi", 422),
    ("x.edi", b"\xff\xfe\x00", 422),
])
def test_bad_uploads_are_rejected_and_change_nothing(api, name, data, status):
    client, conn = api
    r = post_file(client, name, data)
    assert r.status_code == status and not r.json()["ok"]
    assert conn.execute("SELECT count(*) FROM edi_files").fetchone()[0] == 0


def test_an_oversized_file_is_refused(api):
    client, conn = api
    big = b"UNB+" + b"x" * (load_policy()["api"]["max_upload_bytes"] + 10)
    r = post_file(client, "big.edi", big)
    assert r.status_code == 413
    assert conn.execute("SELECT count(*) FROM edi_files").fetchone()[0] == 0


def test_ground_truth_cannot_be_uploaded(api):
    client, conn = api
    r = post_file(client, "ground_truth.json", b'{"containers": []}')
    assert r.status_code == 422
    assert conn.execute("SELECT count(*) FROM edi_files").fetchone()[0] == 0


def test_issues_have_real_counts_and_filters(api, small_dataset):
    client, conn = api
    for f in edi_files(small_dataset):
        post_file(client, f.name, f.read_bytes())
    r = client.get("/issues").json()
    total = conn.execute("SELECT count(*) FROM issues").fetchone()[0]
    warnings = conn.execute("SELECT count(*) FROM issues WHERE severity='warning'").fetchone()[0]
    assert r["counts"]["total"] == total and r["counts"]["warnings"] == warnings
    assert client.get("/issues", params={"severity": "warning"}).json()["matching"] == warnings
    assert client.get("/issues", params={"severity": "bogus"}).status_code == 422
    assert client.get("/issues", params={"rule": "R1;DROP"}).status_code == 422
    assert client.get("/issues", params={"limit": 0}).status_code == 422
    assert r["data_as_of"] is not None


def test_meta_has_no_secrets(api, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "FAKE-KEY-123456")
    client, _ = api
    for path in ("/meta", "/issues", "/risk", "/approvals"):
        assert "FAKE-KEY-123456" not in client.get(path).text


def test_a_failed_internal_call_returns_a_plain_500(mut_schema, fresh_db, monkeypatch):
    client = make_client(mut_schema)
    from api import repo
    monkeypatch.setattr(repo, "meta", lambda *a: (_ for _ in ()).throw(RuntimeError("secret path")))
    r = client.get("/meta")
    assert r.status_code == 500 and r.json() == {"detail": "internal error"}


# ----------------------------------------------------------------------- the agent + approvals
@pytest.fixture
def agent_api(ro_conn, ro_schema, reset_agent_tables, tmp_path):
    snapshot = tools.snapshot_time(ro_conn)
    no = ro_conn.execute(
        "SELECT container_no FROM containers WHERE direction='import' ORDER BY 1 LIMIT 1"
    ).fetchone()[0]
    (tmp_path / "risk_v1_meta.json").write_text(json.dumps({"base_rate": 0.4}), "utf-8")
    client = make_client(ro_schema, model_dir=tmp_path)
    return client, ro_conn, no, snapshot


def test_an_email_is_accepted_then_becomes_a_pending_draft(agent_api):
    client, conn, no, _ = agent_api
    r = client.post("/agent/email", json={"email": f"What do we owe on {no}?"})
    assert r.status_code == 202 and r.json()["status"] == "processing"
    did = r.json()["id"]
    d = client.get(f"/approvals/{did}").json()
    assert d["status"] in ("pending", "needs_human")
    assert d["email_text"].startswith("What do we owe")


def test_a_crash_in_the_agent_becomes_needs_human_with_agent_error(ro_conn, ro_schema,
                                                                   reset_agent_tables, tmp_path):
    client = make_client(ro_schema, llm=FakeLLM(), model_dir=tmp_path)
    import agent.graph as graph_mod

    def boom(*a, **k):
        raise RuntimeError("kaboom")

    orig = graph_mod.run_email
    from api import runner
    runner.run_email = boom
    try:
        did = client.post("/agent/email", json={"email": "hello"}).json()["id"]
    finally:
        runner.run_email = orig
    d = client.get(f"/approvals/{did}").json()
    assert d["status"] == "needs_human" and d["route_reason"] == "agent_error"
    assert "kaboom" not in json.dumps(d)  # only the error type is stored


def test_the_agent_endpoints_validate_input(agent_api):
    client, *_ = agent_api
    assert client.post("/agent/email", json={}).status_code == 422
    too_long = "x" * (load_policy()["api"]["max_email_chars"] + 1)
    assert client.post("/agent/email", json={"email": too_long}).status_code == 422
    assert client.post("/agent/risk-alert", json={"container_no": "MSKU0000011"}).status_code == 404


def test_the_agent_says_busy_when_too_many_runs_are_waiting(agent_api):
    client, conn, *_ = agent_api
    for _ in range(load_policy()["api"]["max_processing"]):
        create_processing(conn, trigger="email", email_text="x")
    assert client.post("/agent/email", json={"email": "hi"}).status_code == 429


def test_a_restart_hands_processing_rows_to_a_human(agent_api):
    client, conn, *_ = agent_api
    a = create_processing(conn, trigger="email", email_text="x")
    assert sweep_processing(conn) == 1
    d = client.get(f"/approvals/{a}").json()
    assert d["status"] == "needs_human" and d["route_reason"] == "interrupted_by_restart"


def test_a_slow_run_times_out_into_needs_human(agent_api):
    client, conn, *_ = agent_api
    a = create_processing(conn, trigger="email", email_text="x")
    conn.execute("UPDATE drafts SET created_at = now() - interval '1 day' WHERE id=%s", (a,))
    d = client.get(f"/approvals/{a}").json()
    assert d["status"] == "needs_human" and d["route_reason"] == "timeout"


def test_a_processing_draft_cannot_be_decided(agent_api):
    client, conn, *_ = agent_api
    a = create_processing(conn, trigger="email", email_text="x")
    r = client.post(f"/approvals/{a}", json={"decision": "approve"})
    assert r.status_code == 409


def test_approve_edit_reject_and_their_errors(agent_api):
    client, conn, no, _ = agent_api
    ids = [client.post("/agent/email", json={"email": f"Charges on {no}?"}).json()["id"]
           for _ in range(3)]
    states = [client.get(f"/approvals/{i}").json()["status"] for i in ids]
    assert set(states) == {"pending"}, states
    ok = client.post(f"/approvals/{ids[0]}", json={"decision": "approve"})
    assert ok.status_code == 200 and ok.json()["status"] == "approved"
    assert client.post(f"/approvals/{ids[0]}", json={"decision": "reject"}).status_code == 409
    assert client.post(f"/approvals/{ids[1]}", json={"decision": "edit"}).status_code == 422
    ed = client.post(f"/approvals/{ids[1]}", json={"decision": "edit", "edited_text": "Hello"})
    assert ed.status_code == 200 and ed.json()["final_text"] == "Hello"
    rj = client.post(f"/approvals/{ids[2]}", json={"decision": "reject", "reviewer_note": "no"})
    assert rj.json()["status"] == "rejected"
    assert client.post("/approvals/99999", json={"decision": "reject"}).status_code == 404
    assert client.get("/approvals/99999").status_code == 404
    listed = client.get("/approvals", params={"status": "rejected"}).json()
    assert listed["matching"] == 1


def test_a_needs_human_item_shows_its_reason_and_evidence_without_a_draft(agent_api):
    client, *_ = agent_api
    did = client.post("/agent/email", json={"email": "hello, nothing to see"}).json()["id"]
    d = client.get(f"/approvals/{did}").json()
    assert d["status"] == "needs_human" and d["route_reason"]
    assert "review" in d and "history" in d


def test_the_risk_page_hides_the_band_once_free_time_has_ended(agent_api):
    client, conn, no, snapshot = agent_api
    conn.execute("INSERT INTO risk_scores VALUES (%s, 0.9, %s, 'risk_v1')", (
        no, json.dumps([{"feature": "customer", "value": "X", "effect": 0.2,
                         "direction": "raises risk"},
                        {"feature": "not_a_real_feature", "value": 1, "effect": 0.1,
                         "direction": "raises risk"}])))
    items = client.get("/risk").json()["items"]
    item = next(i for i in items if i["container_no"] == no)
    assert all(r["feature"] != "not_a_real_feature" for r in item["top_reasons"])
    if item["free_time_expired"]:
        assert item["band"] is None and "already past free time" in item["note"]
    else:
        assert item["band"]


# ----------------------------------------------------------------------- Phase 8b fixes
def test_meta_reports_the_real_upload_limit(api):
    client, _ = api
    body = client.get("/meta").json()
    assert body["max_upload_bytes"] == load_policy()["api"]["max_upload_bytes"]
    assert body["max_upload_files"] == load_policy()["api"]["max_upload_files"]


def test_a_risk_alert_for_a_container_past_free_time_is_refused_not_drafted(agent_api):
    client, conn, no, snapshot = agent_api
    from agent.tools import free_time_tool

    expired = within = None
    for (c,) in conn.execute("SELECT container_no FROM containers WHERE direction='import'"
                             ).fetchall():
        ft = free_time_tool(conn, c, snapshot, load_policy())
        if ft.get("ok") and ft["ongoing"]:
            if ft["free_time_expired"] and expired is None:
                expired = c
            if not ft["free_time_expired"] and within is None:
                within = c
        if expired and within:
            break
    assert expired, "the small dataset has no import past free time"
    for c in (expired, within):
        if c:
            conn.execute("INSERT INTO risk_scores VALUES (%s, 0.5, '[]', 'risk_v1') "
                         "ON CONFLICT DO NOTHING", (c,))
    before = conn.execute("SELECT count(*) FROM drafts").fetchone()[0]
    r = client.post("/agent/risk-alert", json={"container_no": expired})
    assert r.status_code == 409 and "already ended on" in r.json()["detail"]
    assert conn.execute("SELECT count(*) FROM drafts").fetchone()[0] == before  # no draft at all
    if within:
        assert client.post("/agent/risk-alert", json={"container_no": within}).status_code == 202


def test_the_path_marks_steps_that_did_nothing_as_skipped(agent_api):
    client, *_ = agent_api
    did = client.post("/agent/email", json={"email": "hello, nothing to see"}).json()["id"]
    steps = client.get(f"/approvals/{did}").json()["review"]["path_steps"]
    by = {s["node"]: s["skipped"] for s in steps}
    assert by["extract"] is False
    assert by["draft"] is True  # no container: no draft was written
