from eval.eval_rules import format_report, score


def planted(rule, no, variant="v"):
    return {"rule_id": rule, "container_no": no, "variant": variant}


def test_score_counts_caught_missed_and_false_alarms_by_container_and_rule():
    pl = [planted("R1", "A"), planted("R1", "B"), planted("R3", "C")]
    flagged = {("R1", "A"), ("R1", "Z"), ("R3", "C"), ("R3", "A")}  # B missed; Z, A false
    result = score(pl, flagged, n_containers=1000, negative_controls={})
    r1, r3 = result["rules"]["R1"], result["rules"]["R3"]
    assert (r1["planted"], r1["caught"], r1["missed"], r1["false_alarms"]) == (2, 1, 1, 1)
    assert r1["catch_rate"] == 0.5 and r1["false_alarm_rate"] == 0.5
    assert (r3["caught"], r3["missed"], r3["false_alarms"]) == (1, 0, 1)  # A flagged by R3
    assert r1["missed_examples"] == ["B"] and r1["false_alarm_examples"] == ["Z"]


def test_false_alarms_per_1000_clean_containers():
    pl = [planted("R1", f"P{i}") for i in range(10)]
    flagged = {("R1", f"P{i}") for i in range(10)} | {("R1", "X1"), ("R1", "X2")}
    r1 = score(pl, flagged, 1010, {})["rules"]["R1"]
    # 2 false alarms among the 1010 - 10 = 1000 containers that were not planted for R1
    assert r1["false_alarms_per_1000_clean"] == 2.0


def test_rate_is_na_when_a_rule_raised_nothing_and_catch_is_na_when_nothing_planted():
    result = score([planted("R1", "A")], {("R1", "A")}, 100, {})
    assert result["rules"]["R2"]["false_alarm_rate"] is None  # raised zero issues
    assert result["rules"]["R2"]["catch_rate"] is None  # nothing planted
    assert result["rules"]["R2"]["false_alarms_per_1000_clean"] == 0
    text = format_report(result)
    assert "n/a" in text


def test_unseen_error_types_count_as_misses_not_crashes():
    # a planted error that no rule reports is simply a miss
    result = score([planted("R5", "A")], set(), 10, {})
    assert result["rules"]["R5"]["missed"] == 1 and result["rules"]["R5"]["catch_rate"] == 0.0


def test_negative_controls_and_unplanted_containers():
    pl = [planted("R1", "A")]
    flagged = {("R1", "A"), ("R5", "N1"), ("R2", "Q")}
    controls = {"c1": ["N1", "N2"], "c2": ["N3"]}
    result = score(pl, flagged, 50, controls, n_issue_rows_unplanted=2)
    assert result["negative_controls"] == {
        "c1": {"size": 2, "wrongly_flagged": 1}, "c2": {"size": 1, "wrongly_flagged": 0}}
    assert result["unplanted_containers_flagged"] == 2  # N1 and Q
    assert result["issue_rows_on_unplanted_containers"] == 2


def test_variants_are_reported_for_r2_and_r7():
    pl = [planted("R7", "A", "listed_not_loaded"), planted("R7", "B", "absent_from_coarri")]
    result = score(pl, {("R7", "A")}, 10, {})
    assert result["variants"]["R7 listed_not_loaded"] == {"planted": 1, "caught": 1, "missed": 0}
    assert result["variants"]["R7 absent_from_coarri"] == {"planted": 1, "caught": 0, "missed": 1}
