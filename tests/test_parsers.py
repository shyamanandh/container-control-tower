"""Parser tests. No database needed."""

import json

import pytest

from core.models import Event, ParsedFile, ParseFailure
from parsers import parse_file, parse_text

GOOD_ROW = [
    "EQD+CN+CSQU3054383+22G1:102:5++5",
    "RFF+VON:V001",
    "MEA+AAE+G+KGM:10000",
    "DTM+7:202601051030:203",
]


def make_edi(
    message_type, bgm, rows, header=(), *, unt_count=None, with_unz=True, doc="202601051200"
):
    """Build a small valid EDI text (UNT count is computed unless you override it)."""
    body = [
        f"UNH+1+{message_type}:D:95B:UN",
        f"BGM+{bgm}+DOC1+9",
        f"DTM+137:{doc}:203",
        *header,
        "LOC+165+XXCCT:139:6",
        *rows,
    ]
    lines = ["UNB+UNOA:2+A+B+260105:1200+00000001", *body, f"UNT+{unt_count or len(body) + 1}+1"]
    if with_unz:
        lines.append("UNZ+1+00000001")
    return "'\n".join(lines) + "'\n"


# ------------------------------------------------------------------ the Event model
def test_event_model_has_exactly_the_agreed_fields():
    assert set(Event.model_fields) == {
        "container_no", "event_type", "timestamp", "vessel_id", "location",
        "weight", "iso_type", "source_file",
    }


# ------------------------------------------------------------------ BGM decides, not the name
def test_codeco_gate_in_vs_out_comes_from_bgm_not_filename():
    gate_in = parse_text(make_edi("CODECO", "34", GOOD_ROW), "20260105_CODECO_gate_out_0001.edi")
    gate_out = parse_text(make_edi("CODECO", "36", GOOD_ROW), "20260105_CODECO_gate_in_0002.edi")
    assert isinstance(gate_in, ParsedFile) and isinstance(gate_out, ParsedFile)
    assert gate_in.events[0].event_type == "gate_in"
    assert gate_out.events[0].event_type == "gate_out"
    assert gate_in.containers[0].direction == "export"
    assert gate_out.containers[0].direction == "import"


def test_event_fields_are_filled_from_the_edi():
    parsed = parse_text(make_edi("CODECO", "34", GOOD_ROW), "f.edi")
    e = parsed.events[0]
    assert (e.container_no, e.vessel_id, e.location, e.weight, e.iso_type) == (
        "CSQU3054383", "V001", "XXCCT", 10000, "22G1")
    assert e.timestamp.isoformat() == "2026-01-05T10:30:00"
    assert e.source_file == "f.edi"


def test_unknown_segments_are_ignored():
    plain = parse_text(make_edi("CODECO", "34", GOOD_ROW), "f.edi")
    noisy_rows = [GOOD_ROW[0], "ZZZ+whatever:1:2", *GOOD_ROW[1:], "XYZ+9"]
    noisy = parse_text(make_edi("CODECO", "34", noisy_rows, header=["QQQ+1"]), "f.edi")
    assert isinstance(noisy, ParsedFile)
    assert noisy.events == plain.events


def test_coprar_reads_vessel_dates_customer_and_uses_message_time():
    header = [
        "TDT+20+081E+1++LINEOP+++V002:::MV Pegasus",
        "DTM+132:202601081117:203",
        "DTM+180:202601092317:203",
        "DTM+133:202601131711:203",
    ]
    rows = [
        "EQD+CN+CSQU3054383+22G1:102:5++5", "RFF+VON:V002",
        "NAD+CN+C04::ZZ++Lumen Electronics", "MEA+AAE+G+KGM:19970",
    ]
    parsed = parse_text(make_edi("COPRAR", "45", rows, header), "c.edi")
    assert isinstance(parsed, ParsedFile)
    v = parsed.vessel
    assert (v.id, v.name, v.voyage) == ("V002", "MV Pegasus", "081E")
    assert v.arrival_time.isoformat() == "2026-01-08T11:17:00"
    assert v.export_cutoff.isoformat() == "2026-01-09T23:17:00"
    assert v.departure_time.isoformat() == "2026-01-13T17:11:00"
    assert parsed.containers[0].customer == "Lumen Electronics"
    assert parsed.events[0].event_type == "load_listed"
    assert parsed.events[0].timestamp.isoformat() == "2026-01-05T12:00:00"  # DTM 137


def test_coarri_discharge_and_load_confirmation():
    header = ["TDT+20+016E+1++LINEOP+++V003:::MV Tern", "DTM+132:202601101246:203",
              "DTM+133:202601151541:203"]
    discharge = parse_text(make_edi("COARRI", "98", [
        "EQD+CN+CSQU3054383+22G1:102:5++5", "RFF+VON:V003", "NAD+CN+C01::ZZ++Northwind Foods",
        "DTM+7:202601101300:203"], header), "d.edi")
    assert discharge.events[0].event_type == "discharged"
    assert discharge.containers[0].direction == "import"
    assert discharge.vessel.export_cutoff is None  # a COARRI has no cutoff

    load = parse_text(make_edi("COARRI", "46", [
        "EQD+CN+CSQU3054383+22G1:102:5++5", "RFF+VON:V003", "DTM+7:202601122216:203",
        "EQD+CN+KRTU8783933+42G1:102:5++5", "RFF+VON:V003", "FTX+AAI+++NOT LOADED",
    ], header, doc="202601151838"), "l.edi")
    loaded, not_loaded = load.events
    assert loaded.event_type == "loaded" and loaded.timestamp.isoformat() == "2026-01-12T22:16:00"
    assert not_loaded.event_type == "not_loaded"
    assert not_loaded.timestamp.isoformat() == "2026-01-15T18:38:00"  # message date
    assert load.containers[0].direction == "export"


# ------------------------------------------------------------------ parsers do NOT judge data
def test_dirty_data_is_kept_for_the_validation_engine():
    # bad check digit (R1), no weight (R2), invalid type code (R3)
    dirty = ["EQD+CN+CSQU3054380+99X9:102:5++5", "RFF+VON:V001", "DTM+7:202601051030:203"]
    # the same container twice in one message (R4)
    parsed = parse_text(make_edi("CODECO", "34", dirty + GOOD_ROW + GOOD_ROW), "f.edi")
    assert isinstance(parsed, ParsedFile)
    first, dup_a, dup_b = parsed.events
    assert first.container_no == "CSQU3054380" and first.weight is None
    assert first.iso_type == "99X9"
    assert dup_a.container_no == dup_b.container_no == "CSQU3054383"
    assert len(parsed.events) == 3  # nothing was dropped or merged


# ------------------------------------------------------------------ bad files never crash
BAD_FILES = {
    "empty": "",
    "garbage": "hello world, this is not EDI",
    "truncated": make_edi("CODECO", "34", GOOD_ROW)[:90],
    "missing UNZ": make_edi("CODECO", "34", GOOD_ROW, with_unz=False),
    "wrong UNT count": make_edi("CODECO", "34", GOOD_ROW, unt_count=99),
    "unknown BGM code": make_edi("CODECO", "99", GOOD_ROW),
    "unknown message type": make_edi("COPARN", "34", GOOD_ROW),
    "bad timestamp": make_edi("CODECO", "34", [*GOOD_ROW[:3], "DTM+7:2026-01-05:203"]),
    "bad weight": make_edi("CODECO", "34", [GOOD_ROW[0], "MEA+AAE+G+KGM:heavy", GOOD_ROW[3]]),
    "no container number": make_edi("CODECO", "34", ["EQD+CN++22G1:102:5++5", GOOD_ROW[3]]),
    "gate row without time": make_edi("CODECO", "34", GOOD_ROW[:3]),
    "no document date": make_edi("CODECO", "34", GOOD_ROW).replace(
        "DTM+137:202601051200:203'\n", ""
    ),
}


@pytest.mark.parametrize("name", sorted(BAD_FILES))
def test_bad_file_becomes_a_failure_not_an_exception(name):
    result = parse_text(BAD_FILES[name], "bad.edi")
    assert isinstance(result, ParseFailure), name
    assert result.source_file == "bad.edi" and result.message


def test_missing_file_is_a_failure(tmp_path):
    result = parse_file(tmp_path / "nope.edi")
    assert isinstance(result, ParseFailure) and "cannot read" in result.message


def test_binary_file_is_a_failure(tmp_path):
    path = tmp_path / "bin.edi"
    path.write_bytes(b"\xff\xfe\x00\x01garbage")
    assert isinstance(parse_file(path), ParseFailure)


# ------------------------------------------------------------------ the whole simulated dataset
def test_every_simulated_file_parses_and_event_counts_match(small_dataset):
    out, _ = small_dataset
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    expected_type = {
        "load_list": {"load_listed"}, "gate_in": {"gate_in"}, "gate_out": {"gate_out"},
        "discharge": {"discharged"}, "load_confirmation": {"loaded", "not_loaded"},
    }
    total = 0
    for entry in manifest:
        path = out / "edi" / entry["filename"]
        result = parse_file(path)
        assert isinstance(result, ParsedFile), (entry["filename"], result)
        assert result.message_type == entry["message_type"]
        assert len(result.events) == path.read_text(encoding="utf-8").count("\nEQD+")
        assert {e.event_type for e in result.events} <= expected_type[entry["purpose"]]
        assert all(e.source_file == entry["filename"] for e in result.events)
        total += len(result.events)
    assert total > 100


def test_a_una_line_before_unb_is_accepted_and_odd_separators_are_not(small_dataset):
    from parsers import parse_text

    f = sorted((small_dataset[0] / "edi").glob("*.edi"))[0]
    text = f.read_text("utf-8")
    plain = parse_text(text, f.name)
    with_una = parse_text("UNA:+.? '\n" + text, f.name)
    assert len(with_una.events) == len(plain.events) > 0
    odd = parse_text("UNA;*,! \n" + text, f.name)
    assert "UNA" in odd.message


# ------------------------------------------------------------------ container number normalising
def _file_of(small_dataset, kind):
    files = sorted((small_dataset[0] / "edi").glob("*.edi"))
    return next(p for p in files if f"_{kind}_" in p.name)


@pytest.mark.parametrize("kind", ["COPRAR", "CODECO", "COARRI"])
@pytest.mark.parametrize("style", ["lowercase", "padded", "both"])
def test_every_parser_reads_a_lowercase_or_padded_number_as_the_same_container(
        small_dataset, kind, style):
    path = _file_of(small_dataset, kind)
    text = path.read_text("utf-8")
    reference = parse_text(text, path.name)
    first = reference.events[0].container_no
    old = f"EQD+CN+{first}+"
    assert old in text
    new = {"lowercase": f"EQD+CN+{first.lower()}+", "padded": f"EQD+CN+  {first}  +",
           "both": f"EQD+CN+ {first.lower()} +"}[style]
    changed = parse_text(text.replace(old, new), path.name)
    assert not isinstance(changed, ParseFailure)
    assert [e.container_no for e in changed.events] == [e.container_no for e in reference.events]
    assert [c.container_no for c in changed.containers] == [
        c.container_no for c in reference.containers]
