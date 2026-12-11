from core import iso6346


def test_known_valid_number():
    # Classic example from the ISO 6346 description: CSQU3054383
    assert iso6346.check_digit("CSQU305438") == 3
    assert iso6346.is_valid("CSQU3054383")


def test_wrong_check_digit_is_invalid():
    for wrong in "012456789":
        assert not iso6346.is_valid(f"CSQU305438{wrong}")


def test_bad_shape_is_invalid():
    assert not iso6346.is_valid("CSQU305438")  # too short
    assert not iso6346.is_valid("CSQX3054383")  # category letter must be U, J or Z
    assert not iso6346.is_valid("csqu3054383")


def test_make_number_is_valid_and_zero_padded():
    no = iso6346.make_number("ZQAU", 42)
    assert no.startswith("ZQAU000042")
    assert iso6346.is_valid(no)


def test_letter_values_skip_multiples_of_eleven():
    # A=10, B=12 (11 skipped), K=21, L=23 (22 skipped), V=34 (33 skipped)
    from core.iso6346 import _LETTER_VALUES as v

    assert (v["A"], v["B"], v["K"], v["L"], v["V"], v["Z"]) == (10, 12, 21, 23, 34, 38)


def test_shape_check():
    assert iso6346.has_valid_shape("CSQU3054383")
    assert iso6346.has_valid_shape("ABCJ1234567") and iso6346.has_valid_shape("ABCZ1234567")
    for bad in ("CSQU305438", "CSQX3054383", "csqu3054383", "CSQU3054383\n", " CSQU3054383"):
        assert not iso6346.has_valid_shape(bad)


def test_type_codes():
    assert iso6346.is_valid_type_code("22G1")
    assert not iso6346.is_valid_type_code("99X9")


def test_type_codes_known_list_and_structure():
    for real in ("22P1", "45U1", "22T0", "L5G1", "2EG0", "4CG0", "20H0"):
        assert iso6346.is_valid_type_code(real), real
    for fake in ("99X9", "2Z11", "4Q00", "ZZZZ", "7G1X", "2G19", "22G", "22G11", "22g1", ""):
        assert not iso6346.is_valid_type_code(fake), fake
