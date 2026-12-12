"""UI tests. The pages run with a FAKE client: no API, no database, no Gemini."""

import ast
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from streamlit.testing.v1 import AppTest
from streamlit.testing.v1 import app_test as app_test_module

from ui import common
from ui.client import ApiClient, ApiError, ApiUnreachable

ROOT = Path(__file__).resolve().parent.parent
ASOF = "2026-03-26T17:29:00"
EMAIL = "Hi <b>please</b> what do we owe on MSKU0000011? **bold** <script>x()</script>"


def detail(id=1, status="pending", **kw):
    base = {
        "id": id, "trigger": "email", "status": status, "intent": "charges",
        "container_nos": ["MSKU0000011"], "route_reason": None, "route_reason_text": None,
        "confidence": 0.9, "has_draft": True, "email_preview": EMAIL[:40],
        "created_at": "2026-03-26T17:30:00", "updated_at": "2026-03-26T17:30:00",
        "email_text": EMAIL, "draft_text": "Dear customer, your container is in the yard.",
        "final_text": None, "reviewer_note": None, "as_of": ASOF, "decided_at": None,
        "blocked_draft": False, "history": [],
        "review": {"tool_results": {"MSKU0000011": {"timeline": {
            "found": True, "state": "discharged", "direction": "import", "ongoing": True,
            "dwell_start": "2026-03-20T08:00:00", "dwell_end": None,
            "events": [{"event_type": "discharged", "timestamp": "2026-03-20T08:00:00"}]}}},
                   "intent_confidence": 0.98, "halt_detail": None,
                   "path_steps": [{"node": "extract", "skipped": False},
                                  {"node": "draft", "skipped": False}],
                   "risk": {"MSKU0000011": {"score": 0.61, "band": "higher than usual",
                                            "base_rate": 0.38, "model_version": "risk_v1",
                                            "top_reasons": [{"feature": "customer", "value": "X",
                                                             "effect": 0.2,
                                                             "direction": "raises risk"}]}},
                   "check": {"ok": True}, "flags": [], "kb_sources": []}}
    base.update(kw)
    return base


class FakeClient:
    def __init__(self, details=None, unreachable=False):
        self.details = {d["id"]: d for d in (details or [])}
        self.unreachable, self.calls = unreachable, []
        self.next_error = None

    def _check(self, name, *a):
        self.calls.append((name, *a))
        if self.unreachable:
            raise ApiUnreachable("ConnectError")
        if self.next_error:
            err, self.next_error = self.next_error, None
            raise err

    def meta(self):
        self._check("meta")
        return {"data_as_of": ASOF, "files": 379, "containers": 4222, "issues_total": 7,
                "issues_errors": 4, "issues_warnings": 1, "risk_scores": 50,
                "drafts_by_status": {"pending": 3, "needs_human": 2, "approved": 1},
                "model_version": "risk_v1", "max_upload_bytes": 1048576,
                "max_upload_files": 20, "llm_configured": True}

    def issues(self, **p):
        self._check("issues", p)
        items = [{"id": 1, "rule_id": "R3", "severity": "error", "container_no": "MSKU0000011",
                  "message": "bad <b>type</b>", "source_file": "a.edi"}]
        return {"data_as_of": ASOF, "items": items, "matching": 1, "limit": p.get("limit", 50),
                "offset": 0, "counts": {"total": 7, "errors": 4, "warnings": 3,
                                        "by_rule": {"R3": 5, "R7": 2}}}

    def risk(self, **p):
        self._check("risk", p)
        item = {"container_no": "MSKU0000011", "customer": "Acme", "vessel_id": "V1",
                "iso_type": "22G1", "score": 0.61, "band": "higher than usual",
                "free_time_expired": False, "free_time_ended_on": None, "note": None,
                "model_version": "risk_v1",
                "top_reasons": [{"feature": f"f{i}", "value": i, "effect": 0.1,
                                 "direction": "raises risk"} for i in range(5)]}
        lower = dict(item, container_no="MSKU0000033", band="lower than usual", score=0.9,
                     customer="Lumen Electronics")
        done = dict(item, container_no="MSKU0000022", band=None, score=0.99,
                    free_time_expired=True, free_time_ended_on="2026-03-20",
                    note="already past free time (it ended on 2026-03-20)")
        items = [done, lower, item]  # deliberately not in display order
        if p.get("band"):
            items = [i for i in items if i["band"] == p["band"]]
        return {"data_as_of": ASOF, "items": items, "matching": len(items), "limit": 200,
                "offset": 0}

    def approvals(self, **p):
        self._check("approvals", p)
        items = [d for d in self.details.values() if d["status"] == p.get("status")]
        return {"data_as_of": ASOF, "items": items, "matching": len(items), "limit": 100,
                "offset": 0}

    def approval(self, draft_id):
        self._check("approval", draft_id)
        return self.details[draft_id]

    def submit_email(self, email):
        self._check("submit_email", email)
        self.details[9] = detail(9, "pending", email_text=email)
        return {"id": 9, "status": "processing"}

    def submit_risk_alert(self, container_no):
        self._check("submit_risk_alert", container_no)
        self.details[8] = detail(8, "pending", trigger="risk_alert", email_text=None)
        return {"id": 8, "status": "processing"}

    def decide(self, draft_id, decision, note="", edited_text=None):
        self._check("decide", draft_id, decision, note, edited_text)
        status = {"approve": "approved", "edit": "edited", "reject": "rejected"}[decision]
        self.details[draft_id]["status"] = status
        return {"id": draft_id, "status": status}


def run(page, client):
    at = AppTest.from_file(str(ROOT / "ui" / "views" / page), default_timeout=20)
    at.session_state["_client"] = client
    return at.run()


def all_text(at):
    parts = []
    for kind in ("text", "markdown", "caption", "error", "success", "warning", "info", "metric"):
        parts += [getattr(e, "value", "") for e in getattr(at, kind)]
    return "\n".join(str(p) for p in parts)


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(common, "POLL_SECONDS", 0.0)


# ------------------------------------------------------------------ guard
def test_ui_imports_only_the_standard_stuff_never_the_backend():
    banned = {"psycopg", "core", "agent", "ml", "db", "api", "parsers", "validation", "simulator",
              "eval"}
    for f in (ROOT / "ui").rglob("*.py"):
        for node in ast.walk(ast.parse(f.read_text("utf-8"))):
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                names = [node.module or ""]
            else:
                names = []
            for n in names:
                assert n.split(".")[0] not in banned, f"{f.name} imports {n}"


def test_the_ui_never_mentions_ground_truth():
    for f in (ROOT / "ui").rglob("*.py"):
        assert "ground_truth" not in f.read_text("utf-8")


# ------------------------------------------------------------------ client
def test_the_client_turns_errors_and_outages_into_clear_exceptions():
    def handler(request):
        if request.url.path == "/approvals/5":
            return httpx.Response(409, json={"detail": "already decided"})
        if request.url.path == "/issues":
            return httpx.Response(422, json={"detail": "invalid request", "problems": [
                {"where": "query.limit", "message": "too small"}]})
        if request.url.path == "/files/upload":
            return httpx.Response(409, json={"ok": False, "results": [{"status": "conflict"}]})
        raise httpx.ConnectError("down")

    c = ApiClient("http://x", transport=httpx.MockTransport(handler))
    with pytest.raises(ApiError) as e:
        c.approval(5)
    assert e.value.status == 409 and e.value.message == "already decided"
    with pytest.raises(ApiError) as e:
        c.issues(limit=0)
    assert "query.limit: too small" in e.value.message
    assert c.upload([("a.edi", b"UNB+")])["results"][0]["status"] == "conflict"
    with pytest.raises(ApiUnreachable):
        c.meta()


# ------------------------------------------------------------------ issues page
def test_issues_page_shows_real_counts_the_snapshot_and_no_live_badge():
    at = run("issues.py", FakeClient())
    assert not at.exception
    assert [(m.label, m.value) for m in at.metric] == [
        ("Issues", "7"), ("Errors", "4"), ("Warnings", "3")]
    text = all_text(at)
    assert "Data as of 2026-03-26 17:29, demo snapshot" in text
    assert "live" not in text.lower() and "accuracy" not in text.lower()
    assert len(at.dataframe) == 1


def test_issues_filters_reach_the_api():
    client = FakeClient()
    at = run("issues.py", client)
    at.selectbox[0].select("warning")
    at.text_input[0].set_value("MSKU")
    at.run()
    last = [c for c in client.calls if c[0] == "issues"][-1][1]
    assert last["severity"] == "warning" and last["container"] == "MSKU"


def test_issues_page_says_when_the_api_is_not_reachable():
    at = run("issues.py", FakeClient(unreachable=True))
    assert any("API not reachable" in e.value for e in at.error)


def test_upload_report_marks_refusals_red_with_the_api_reason(tmp_path, monkeypatch):
    # AppTest.from_function writes its script into one process-wide temp folder (Streamlit's
    # TMP_DIR). On Windows that folder can disappear mid-run (FileNotFoundError), so this test
    # gives Streamlit its own folder under pytest's tmp_path instead.
    monkeypatch.setattr(app_test_module, "TMP_DIR", SimpleNamespace(name=str(tmp_path)))

    def page():
        from ui import common
        common.show_upload_report({
            "ok": False, "applied": 1, "data_as_of_before": None,
            "data_as_of_after": "2026-03-01T08:30:00", "issues_total": 2, "risk_refreshed": True,
            "results": [
                {"filename": "a.edi", "status": "loaded", "events": 5, "containers": 2,
                 "issues_by_rule": {"R3": 1}},
                {"filename": "b.edi", "status": "conflict", "reason": "different content",
                 "issues_by_rule": {}},
                {"filename": "c.edi", "status": "unchanged", "issues_by_rule": {}}]})

    at = AppTest.from_function(page).run()
    assert len(at.success) == 1 and len(at.info) == 1
    assert at.error[0].value.startswith("b.edi: a file with this name is already loaded")
    assert 'tick "Replace files that are already loaded under the same name"' in at.error[0].value
    assert "replace=true" not in at.error[0].value


# ------------------------------------------------------------------ risk page
def risk_frame(at):
    return at.table[0].value


def test_risk_page_has_no_score_column_no_min_score_and_no_none_or_note():
    at = run("risk.py", FakeClient())
    assert not at.exception
    frame = risk_frame(at).reset_index()
    assert list(frame.columns) == ["Container", "Customer", "Vessel", "Type", "Band",
                                   "Top reasons"]
    assert not at.number_input  # the Minimum score filter is gone
    assert [s.label for s in at.selectbox][0] == "Band"
    assert "(none)" not in str(frame.values)


def test_by_default_only_containers_within_free_time_highest_band_first():
    at = run("risk.py", FakeClient())
    frame = risk_frame(at).reset_index()
    assert list(frame["Container"]) == ["MSKU0000011", "MSKU0000033"]  # higher, then lower
    assert "1 container(s)" not in all_text(at)
    assert "1 already past free time are hidden" in all_text(at)


def test_the_tick_box_adds_containers_past_free_time_with_their_date():
    at = run("risk.py", FakeClient())
    at.checkbox[0].check().run()
    frame = risk_frame(at).reset_index()
    assert list(frame["Container"])[-1] == "MSKU0000022"
    assert frame["Band"].iloc[-1] == "already past free time since 2026-03-20"


def test_reasons_are_short_complete_and_limited_to_three():
    at = run("risk.py", FakeClient())
    cell = risk_frame(at).reset_index()["Top reasons"].iloc[0]
    assert cell == "f0: 0, f1: 1, f2: 2"  # three reasons, whole, no cut-off marks
    assert "..." not in cell


def test_risk_filters_by_band_only_and_the_snapshot_is_shown():
    client = FakeClient()
    at = run("risk.py", client)
    at.selectbox[0].select("lower than usual").run()
    assert [c for c in client.calls if c[0] == "risk"][-1][1]["band"] == "lower than usual"
    assert "min_score" not in [c for c in client.calls if c[0] == "risk"][-1][1]
    assert "Data as of 2026-03-26 17:29, demo snapshot" in all_text(at)


def test_the_alert_dropdown_lists_only_containers_that_still_have_a_band():
    at = run("risk.py", FakeClient())
    at.checkbox[0].check().run()  # even with past-free-time rows shown in the table
    options = at.selectbox(key="alert_container").options
    assert "MSKU0000022" not in options and "MSKU0000011" in options


def test_draft_alert_result_appears_directly_under_the_button():
    client = FakeClient()
    at = run("risk.py", client)
    at.button[0].click().run()
    names = [c[0] for c in client.calls]
    assert "submit_risk_alert" in names and "approval" in names
    assert any("Draft #8 is ready" in s.value for s in at.success)
    kinds = [type(e).__name__ for e in at.main]  # the result follows the button in page order
    assert kinds.index("Success") > kinds.index("Button")


def test_draft_alert_shows_the_api_message_when_refused():
    client = FakeClient()
    at = run("risk.py", client)
    client.next_error = ApiError(409, "free time for MSKU0000011 already ended")
    at.button[0].click().run()
    assert any("already ended" in e.value for e in at.error)


# ------------------------------------------------------------------ approvals page
def queue():
    return FakeClient([
        detail(1, "needs_human", draft_text="", has_draft=False,
               confidence=None, route_reason="free_time_needs_human",
               route_reason_text="Free time could not be determined, so no answer is given.",
               review={**detail()["review"], "halt_detail": "free time cannot be determined: "
                       "export reported not loaded; storage treatment depends on carrier terms",
                       "path_steps": [{"node": "extract", "skipped": False},
                                      {"node": "classify", "skipped": False},
                                      {"node": "draft", "skipped": True},
                                      {"node": "self_check", "skipped": True}]}),
        detail(2, "pending"),
        detail(3, "processing", draft_text="", has_draft=False),
        detail(4, "approved", final_text="Dear customer.", decided_at="2026-03-27T09:00:00"),
    ])


def open_view(client, view=None):
    """Run the approvals page and, if asked, switch the queue list to one of its four views."""
    at = run("approvals.py", client)
    if view:
        at.radio(key="queue_view").set_value(view).run()
    return at


def test_approvals_has_the_four_queue_views_with_counts_and_the_footer():
    at = run("approvals.py", queue())
    assert not at.exception
    assert at.radio(key="queue_view").options == [
        "Needs a person (1)", "Waiting for review (1)", "Processing (1)", "Decided (1)"]
    assert ("Synthetic data. Sample policy. Nothing is ever sent. "
            "Data as of 2026-03-26 17:29, demo snapshot.") in all_text(at)


def kinds(column):
    return [type(x).__name__ for x in column.children.values()]


def test_the_list_is_on_the_left_and_the_detail_on_the_right():
    at = run("approvals.py", queue())
    left = next(c for c in at.columns if "Radio" in kinds(c))
    right = next(c for c in at.columns if "Expander" in kinds(c))
    assert left is not right
    assert [r.key for r in at.radio] == ["queue_view", "pick_Needs a person"]
    assert list(at.columns).index(left) < list(at.columns).index(right)


def test_the_customer_email_sits_beside_the_draft_then_the_evidence_panels():
    at = open_view(queue(), "Waiting for review")
    assert [e.label for e in at.expander] == [
        "Timeline", "Checks", "Technical details", "Reviewer only: risk score and reasons"]
    mail, reply = EMAIL, "Dear customer, your container is in the yard."
    def innermost(line):  # the smallest column that holds this text
        return min((c for c in at.columns if line in [x.value for x in c.text]),
                   key=lambda c: len(c.text))

    email_col, draft_col = innermost(mail), innermost(reply)
    assert email_col is not draft_col  # beside each other, not one under the other


def test_status_badges_show_the_state_in_words():
    at = run("approvals.py", queue())
    assert ":red-badge[needs a person]" in [m.value for m in at.markdown]
    at = open_view(queue(), "Decided")
    assert ":green-badge[approved]" in [m.value for m in at.markdown]


def test_needs_human_item_shows_reason_email_and_evidence_without_a_draft():
    at = run("approvals.py", queue())
    text = all_text(at)
    assert "Free time could not be determined, so no answer is given." in text
    assert "reported not loaded; storage treatment depends on carrier terms" in text
    assert "A person must answer this one." in text
    assert "No draft was written" in text
    assert EMAIL in [t.value for t in at.text]  # exact, as plain text
    assert any(e.label == "Timeline" and e.proto.expanded for e in at.expander)
    assert any("Reviewer only" in e.label for e in at.expander)
    assert any(e.label == "Technical details" for e in at.expander)


def test_the_timeline_is_a_small_table_and_an_events_table():
    at = run("approvals.py", queue())
    tables = [t.value for t in at.table]
    assert list(tables[0].reset_index().columns) == [
        "State", "Direction", "Start", "End", "Ongoing"]
    assert tables[0].reset_index().iloc[0].tolist() == [
        "discharged", "import", "2026-03-20 08:00", "-", "yes"]
    assert list(tables[1].reset_index().columns) == ["Time", "Event"]


def test_confidence_falls_back_to_the_stored_intent_confidence_then_not_set():
    at = run("approvals.py", queue())
    needs = [t.value for t in at.text]
    assert any("confidence: 0.98 (intent)" in t for t in needs)
    assert "Intent confidence: 0.98 (intent)" in needs
    blank = detail(1, "needs_human", confidence=None)
    blank["review"]["intent_confidence"] = None
    at = run("approvals.py", FakeClient([blank]))
    assert any("confidence: not set" in t.value for t in at.text)


def test_steps_that_did_nothing_are_labelled_skipped():
    at = run("approvals.py", queue())
    line = next(t.value for t in at.text if t.value.startswith("Steps:"))
    assert line == "Steps: extract > classify > draft (skipped) > self_check (skipped)"


def test_the_reviewer_only_numbers_are_rounded_to_two_decimals():
    at = open_view(queue(), "Waiting for review")
    line = next(t.value for t in at.text if "score" in t.value and "usual rate" in t.value)
    assert "score 0.61 (usual rate 0.38)" in line


def test_no_risk_score_is_shown_outside_the_reviewer_only_panel():
    at = open_view(queue(), "Waiting for review")
    outside = [t.value for t in at.text if "score" in t.value]
    inside = [t.value for e in at.expander if e.label.startswith("Reviewer only")
              for t in e.text]
    assert outside == inside  # the only lines mentioning a score are inside that panel
    assert "0.61" not in "\n".join(t.value for t in at.text if t.value not in inside)


def test_the_test_email_box_says_under_a_minute():
    at = run("approvals.py", queue())
    assert any("A run usually takes under a minute." in t.value for t in at.text)
    assert not any("15 to 80" in t.value for t in at.text)


def test_the_upload_box_states_the_real_limit_in_words():
    at = run("issues.py", FakeClient())
    assert any("at most 1 MB" in t.value and "core.loader --dir" in t.value for t in at.text)


def test_streamlit_upload_limit_matches_the_api_limit_and_the_deploy_button_is_hidden():
    import tomllib

    import yaml

    cfg = tomllib.loads((ROOT / ".streamlit" / "config.toml").read_text("utf-8"))
    policy = yaml.safe_load((ROOT / "data" / "policy.yaml").read_text("utf-8"))
    assert cfg["server"]["maxUploadSize"] * 1024 * 1024 == policy["api"]["max_upload_bytes"]
    assert cfg["client"]["toolbarMode"] == "minimal"
    assert cfg["server"]["address"] == "127.0.0.1"


def test_customer_email_is_never_rendered_as_markdown_or_html():
    at = run("approvals.py", queue())
    assert EMAIL not in [m.value for m in at.markdown]
    assert not any("<script>" in m.value for m in at.markdown)


def test_approve_edit_and_reject_call_the_api_with_the_note():
    client = queue()
    at = open_view(client, "Waiting for review")
    at.text_input(key="note_2").set_value("looks right")
    at.button(key="approve_2").click()
    at.run()
    assert ("decide", 2, "approve", "looks right", None) in client.calls
    assert any("Draft #2 is now approved" in s.value for s in at.success)


def test_edit_sends_the_edited_text_and_reject_works_on_needs_human():
    client = queue()
    at = open_view(client, "Waiting for review")
    at.text_area(key="edit_2").set_value("My own wording.")
    at.button(key="edit_btn_2").click()
    at.run()
    assert ("decide", 2, "edit", "", "My own wording.") in client.calls
    at = run("approvals.py", client)
    at.button(key="reject_1").click()
    at.run()
    assert any(c[:3] == ("decide", 1, "reject") for c in client.calls)


def test_the_decision_buttons_are_large_and_labelled():
    at = open_view(queue(), "Waiting for review")
    buttons = {b.key: b for b in at.button if b.key and b.key.endswith("_2")}
    assert [buttons[k].label for k in ("approve_2", "edit_btn_2", "reject_2")] == [
        "Approve", "Edit and approve", "Reject"]
    assert buttons["approve_2"].proto.type == "primary"
    assert all(b.proto.icon for b in buttons.values())


def test_a_needs_human_item_has_no_approve_button():
    at = run("approvals.py", queue())
    assert "Approve" not in [b.label for b in at.button]


def test_a_failed_decision_is_shown_in_red_with_the_api_message():
    client = queue()
    at = open_view(client, "Waiting for review")
    client.next_error = ApiError(409, "draft 2 is already approved")
    at.button(key="approve_2").click()
    at.run()
    assert any("draft 2 is already approved" in e.value for e in at.error)


def test_decided_items_show_the_final_text():
    at = open_view(queue(), "Decided")
    assert "Dear customer." in [t.value for t in at.text]


def test_test_email_box_submits_and_polls():
    client = queue()
    at = run("approvals.py", client)
    at.text_area[0].set_value("Where is MSKU0000011?")
    next(b for b in at.button if b.label == "Run agent").click()
    at.run()
    assert ("submit_email", "Where is MSKU0000011?") in client.calls
    assert any("Draft #9 is ready" in s.value for s in at.success)


def test_an_empty_test_email_is_not_sent():
    client = queue()
    at = run("approvals.py", client)
    next(b for b in at.button if b.label == "Run agent").click()
    at.run()
    assert not any(c[0] == "submit_email" for c in client.calls)
    assert any("Type or paste" in w.value for w in at.warning)


def test_approvals_says_when_the_api_is_not_reachable():
    at = run("approvals.py", FakeClient(unreachable=True))
    assert any("API not reachable" in e.value for e in at.error)


# ------------------------------------------------------------------ look and layout (UI polish)
ALL_PAGES = ("overview.py", "issues.py", "risk.py", "approvals.py")
FOOTER = ("Synthetic data. Sample policy. Nothing is ever sent. "
          "Data as of 2026-03-26 17:29, demo snapshot.")


def test_every_page_ends_with_the_same_footer_and_has_no_live_badge_or_accuracy_number():
    for page in ALL_PAGES:
        at = run(page, queue() if page == "approvals.py" else FakeClient())
        assert not at.exception, page
        assert FOOTER in all_text(at), page
        text = all_text(at).lower()
        assert "live" not in text and "accuracy" not in text and "roc" not in text, page


def test_the_overview_page_has_four_cards_and_a_five_step_strip():
    at = run("overview.py", FakeClient())
    assert not at.exception
    assert [(m.label, m.value) for m in at.metric] == [
        ("Issues found", "7"), ("Imports still in the yard", "50"),
        ("Drafts waiting for review", "3"), ("Cases that need a person", "2")]
    strip = [m.value for m in at.markdown if m.value.startswith("**") and m.value[2].isdigit()]
    assert [t[2] for t in strip] == ["1", "2", "3", "4", "5"]
    assert "4 errors, 1 warning" in all_text(at)  # "1 warning", not "1 warning(s)"


def test_the_overview_warns_when_the_language_model_is_not_configured():
    client = FakeClient()
    original = client.meta
    client.meta = lambda: {**original(), "llm_configured": False}
    at = run("overview.py", client)
    assert any("not configured" in w.value for w in at.warning)


def test_the_overview_says_when_the_api_is_not_reachable():
    at = run("overview.py", FakeClient(unreachable=True))
    assert any("API not reachable" in e.value for e in at.error)


def test_overview_is_the_first_page_in_the_menu():
    source = (ROOT / "ui" / "app.py").read_text("utf-8")
    assert source.index("views/overview.py") < source.index("views/issues.py")
    assert 'default=True' in source.split("views/issues.py")[0]
    assert 'st.sidebar.title("Container Control Tower")' in source
    assert 'layout="wide"' in source


def test_the_theme_is_set_in_the_config():
    import tomllib

    cfg = tomllib.loads((ROOT / ".streamlit" / "config.toml").read_text("utf-8"))
    assert {"primaryColor", "backgroundColor", "secondaryBackgroundColor", "textColor",
            "font"} <= set(cfg["theme"])


def test_the_issues_page_has_a_chart_by_rule_coloured_severity_and_a_detail_panel():
    at = run("issues.py", FakeClient())
    assert len(at.get("vega_lite_chart")) == 1  # issues by rule
    assert any(s.value == "Issues by rule" for s in at.subheader)
    shown = at.dataframe[0].value  # the table comes back with its colours applied
    assert list(shown.columns)[:3] == ["ID", "Rule", "Severity"]
    assert not any(s.value.startswith("Issue #") for s in at.subheader)  # nothing picked yet
    at.session_state["issues_table"] = {"selection": {"rows": [0], "columns": []}}
    at.run()
    assert any(s.value == "Issue #1" for s in at.subheader)
    lines = [t.value for t in at.text]
    assert "Rule R3: Size/type code is not a valid ISO code." in lines
    assert "Message: bad <b>type</b>" in lines  # plain text, tags and all
    assert "bad <b>type</b>" not in [m.value for m in at.markdown]


def test_the_issues_page_keeps_filters_paging_and_the_upload_note():
    at = run("issues.py", FakeClient())
    assert [s.label for s in at.selectbox] == ["Severity", "Rows per page"]
    assert at.number_input(key="issues_page").value == 1
    assert any("at most 1 MB" in t.value for t in at.text)
    assert any(t.value.startswith("1 matching issue. Page 1 of 1.") for t in at.text)


def test_the_risk_page_has_a_band_chart_a_coloured_band_column_and_the_alert_heading():
    at = run("risk.py", FakeClient())
    assert len(at.get("vega_lite_chart")) == 1
    heads = [s.value for s in at.subheader]
    assert heads == ["Containers by band", "Containers", "Draft a risk alert"]
    styler_html = at.table[0].value  # the table keeps its band shading
    assert "Band" in list(styler_html.reset_index().columns)
    text = "\n".join(str(v) for v in at.main)
    assert "0.61" not in text  # no risk score outside the reviewer-only section


def test_the_draft_alert_result_is_shown_once():
    at = run("risk.py", FakeClient())
    at.button[0].click().run()
    shown = [x.value for x in at.success] + [x.value for x in at.info] + [
        s.label for s in at.get("status")]
    assert sum("Draft #8" in v for v in shown) == 1
    assert not at.get("status")  # no second progress box with the same news


def test_counts_use_singular_and_plural_wording():
    assert common.plural(1, "free day") == "1 free day"
    assert common.plural(2, "free day") == "2 free days"
    assert common.plural(0, "container") == "0 containers"
    at = run("risk.py", FakeClient())
    assert "2 containers still within free time" in all_text(at)


def test_unsafe_allow_html_is_only_ever_given_a_fixed_string():
    """A call may only pass a plain string literal: no f-string, no variable, no data."""
    calls = 0
    for f in (ROOT / "ui").rglob("*.py"):
        for node in ast.walk(ast.parse(f.read_text("utf-8"))):
            if not isinstance(node, ast.Call):
                continue
            flag = [k for k in node.keywords if k.arg == "unsafe_allow_html"]
            if not flag:
                continue
            calls += 1
            first = node.args[0] if node.args else None
            assert isinstance(first, ast.Constant) and isinstance(first.value, str), (
                f"{f.name}:{node.lineno}: unsafe_allow_html needs a fixed string literal")
            assert isinstance(flag[0].value, ast.Constant) and flag[0].value.value is True
    assert calls == 1  # the single style block in ui/common.py
    # and no other way of switching HTML on or of writing raw HTML
    for f in (ROOT / "ui").rglob("*.py"):
        text = f.read_text("utf-8")
        assert "unsafe_allow_javascript" not in text and "components.html" not in text
        assert "st.html" not in text


def test_the_fixed_style_block_carries_no_data():
    at = run("overview.py", FakeClient())
    style = [m.value for m in at.markdown if m.value.startswith("<style>")]
    assert len(style) == 1 and "{" in style[0] and "MSKU" not in style[0]


# ------------------------------------------------------------------ the Checks panel
def checks_lines(at):
    panel = next(e for e in at.expander if e.label == "Checks")
    return [t.value for t in panel.text]


def test_checks_say_all_checks_passed_in_plain_text():
    at = open_view(queue(), "Waiting for review")
    lines = checks_lines(at)
    assert "All checks passed" in lines
    assert not any("{" in line or "[" in line for line in lines)  # no raw dict or list


def test_checks_list_each_problem_as_a_bullet_and_the_scan_flags():
    bad = detail(2, "needs_human", blocked_draft=True)
    bad["review"]["check"] = {"ok": False, "problems": [
        "number 999.99 is not in the tool results",
        "does not answer the question for MSKU0000011: the draft does not state the total"]}
    bad["review"]["flags"] = ["ignore_instructions"]
    bad["review"]["rejected_candidates"] = [{"text": "MSKU0000012", "reason": "check digit"}]
    at = run("approvals.py", FakeClient([bad]))
    lines = checks_lines(at)
    assert "Problems found:" in lines and "All checks passed" not in lines
    assert "• number 999.99 is not in the tool results" in lines
    assert any(line.startswith("• does not answer the question") for line in lines)
    assert "• The email scan flagged: ignore_instructions" in lines
    assert "• Container numbers that failed validation: MSKU0000012" in lines
    assert not any("'ok'" in line or "{'" in line for line in lines)


def test_checks_for_an_item_stopped_before_any_draft_show_the_reason_not_a_dict():
    stopped = detail(2, "needs_human", draft_text="", has_draft=False)
    stopped["review"]["check"] = None
    stopped["review"]["halt_detail"] = "the email looks like an attempt to give instructions"
    at = run("approvals.py", FakeClient([stopped]))
    lines = checks_lines(at)
    assert "• the email looks like an attempt to give instructions" in lines
