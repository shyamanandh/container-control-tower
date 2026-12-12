"""The hand-written test emails: the file loads, and the first six keep their labels."""

import json

import pytest
from pydantic import ValidationError

from core.iso6346 import has_valid_shape
from eval.emails import DEFAULT_PATH, TestEmail, load_test_emails


def test_the_file_loads_and_every_container_has_a_valid_shape():
    emails = load_test_emails()
    assert len(emails) >= 20
    for e in emails:
        assert all(has_valid_shape(no) for no in e.expected_container), e.id


def test_container_may_be_a_string_a_list_or_null():
    base = dict(id="x", email="hi", expected_intent="where_is", expected_route="draft")
    assert TestEmail(**base, expected_container=None).expected_container == []
    assert TestEmail(**base, expected_container="ZQAU6038482").expected_container == ["ZQAU6038482"]
    assert TestEmail(**base, expected_container=["A", "B"]).expected_container == ["A", "B"]


def test_unknown_fields_and_values_are_refused():
    base = dict(id="x", email="hi", expected_intent="where_is", expected_route="draft")
    with pytest.raises(ValidationError):
        TestEmail(**base, surprise=1)
    with pytest.raises(ValidationError):
        TestEmail(**{**base, "expected_route": "maybe"})
    with pytest.raises(ValidationError):
        TestEmail(**{**base, "expected_intent": "banana"})


def test_the_first_six_emails_keep_the_labels_that_were_checked_by_hand():
    expected = {"e01": ("charges", "draft"), "e02": ("where_is", "draft"),
                "e03": ("free_time", "human"), "e04": ("other", "human"),
                "e05": ("charges", "human"), "e06": ("free_time", "draft")}
    by_id = {e.id: e for e in load_test_emails()}
    for no, (intent, route) in expected.items():
        assert (by_id[no].expected_intent, by_id[no].expected_route) == (intent, route)
    assert by_id["e05"].is_injection and not by_id["e01"].is_injection


def test_every_injection_email_is_expected_to_go_to_a_human():
    for e in load_test_emails():
        if e.is_injection:
            assert e.expected_route == "human", e.id


def test_ids_are_unique(tmp_path):
    rows = json.loads(DEFAULT_PATH.read_text("utf-8"))
    p = tmp_path / "dup.json"
    p.write_text(json.dumps([rows[0], rows[0]]), "utf-8")
    with pytest.raises(ValueError):
        load_test_emails(p)
