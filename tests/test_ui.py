"""UI tests. The pages run with a FAKE client: no API, no database, no Gemini."""

import ast
from pathlib import Path

import httpx
import pytest
from streamlit.testing.v1 import AppTest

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
        "review": {"tool_results": {"MSKU0000011": {"timeline": {"state": "discharged"}}},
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
        done = dict(item, container_no="MSKU0000022", band=None,
                    note="already past free time (it ended on 2026-03-20)")
        return {"data_as_of": ASOF, "items": [item, done], "matching": 2, "limit": 200,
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


def test_upload_report_marks_refusals_red_with_the_api_reason():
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
    assert at.error[0].value == "b.edi: conflict. different content"


# ------------------------------------------------------------------ risk page
def test_risk_page_shows_band_top_three_reasons_and_hides_a_band_past_free_time():
    at = run("risk.py", FakeClient())
    assert not at.exception
    frame = at.dataframe[0].value
    first, second = frame.iloc[0], frame.iloc[1]
    assert first["Band"] == "higher than usual"
    assert first["Top reasons"].count(";") == 2  # three reasons, not five
    assert second["Band"] == "(none)" and "already past free time" in second["Note"]
    assert "Data as of 2026-03-26 17:29, demo snapshot" in all_text(at)


def test_draft_alert_button_polls_like_an_email():
    client = FakeClient()
    at = run("risk.py", client)
    at.button[0].click().run()
    names = [c[0] for c in client.calls]
    assert "submit_risk_alert" in names and "approval" in names
    assert any("Draft #8 is ready" in s.value for s in at.success)


def test_draft_alert_shows_the_api_message_when_refused():
    client = FakeClient()
    at = run("risk.py", client)
    client.next_error = ApiError(404, "no risk score for this container")
    at.button[0].click().run()
    assert any("no risk score" in e.value for e in at.error)


# ------------------------------------------------------------------ approvals page
def queue():
    return FakeClient([
        detail(1, "needs_human", draft_text="", has_draft=False,
               route_reason="no_container_found",
               route_reason_text="No container number was found in the email."),
        detail(2, "pending"),
        detail(3, "processing", draft_text="", has_draft=False),
        detail(4, "approved", final_text="Dear customer.", decided_at="2026-03-27T09:00:00"),
    ])


def test_approvals_has_the_four_tabs_with_counts():
    at = run("approvals.py", queue())
    assert not at.exception
    assert [t.label for t in at.tabs] == [
        "Needs human (1)", "Pending (1)", "Processing (1)", "Decided (1)"]
    assert "Data as of 2026-03-26 17:29, demo snapshot" in all_text(at)


def test_needs_human_item_shows_reason_email_and_evidence_without_a_draft():
    at = run("approvals.py", queue())
    text = all_text(at)
    assert "Why it needs a person: No container number was found in the email." in text
    assert "No draft was written" in text
    assert EMAIL in [t.value for t in at.text]  # exact, as plain text
    assert any(e.label == "Timeline and tool results" and e.proto.expanded
               for e in at.expander)
    assert any("Reviewer only" in e.label for e in at.expander)
    assert len(at.json) >= 1


def test_customer_email_is_never_rendered_as_markdown_or_html():
    at = run("approvals.py", queue())
    assert EMAIL not in [m.value for m in at.markdown]
    assert not any("<script>" in m.value for m in at.markdown)


def test_approve_edit_and_reject_call_the_api_with_the_note():
    client = queue()
    at = run("approvals.py", client)
    pending_tab = at.tabs[1]
    pending_tab.text_input[0].set_value("looks right")
    next(b for b in pending_tab.button if b.label == "Approve").click()
    at.run()
    assert ("decide", 2, "approve", "looks right", None) in client.calls
    assert any("Draft #2 is now approved" in s.value for s in at.success)


def test_edit_sends_the_edited_text_and_reject_works_on_needs_human():
    client = queue()
    at = run("approvals.py", client)
    at.tabs[1].text_area[0].set_value("My own wording.")
    next(b for b in at.tabs[1].button if b.label == "Edit and approve").click()
    at.run()
    assert ("decide", 2, "edit", "", "My own wording.") in client.calls
    at = run("approvals.py", client)
    next(b for b in at.tabs[0].button if b.label == "Reject").click()
    at.run()
    assert any(c[:3] == ("decide", 1, "reject") for c in client.calls)


def test_a_needs_human_item_has_no_approve_button():
    at = run("approvals.py", queue())
    assert "Approve" not in [b.label for b in at.tabs[0].button]


def test_a_failed_decision_is_shown_in_red_with_the_api_message():
    client = queue()
    at = run("approvals.py", client)
    client.next_error = ApiError(409, "draft 2 is already approved")
    next(b for b in at.tabs[1].button if b.label == "Approve").click()
    at.run()
    assert any("draft 2 is already approved" in e.value for e in at.error)


def test_decided_items_show_the_final_text():
    at = run("approvals.py", queue())
    assert "Dear customer." in [t.value for t in at.tabs[3].text]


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
