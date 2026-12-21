from listing_review.schema import quote_in_text, validate_review

TEXT = "Hermoso apartamento. Área construida 85 m², terraza de 60 m2. Cerca a la UTP."


def test_quote_match_ignores_case_accents_whitespace():
    assert quote_in_text("area  construida 85 m2", TEXT)
    assert not quote_in_text("area construida 145 m2", TEXT)


def test_exclude_with_verified_quote_is_kept():
    r = validate_review(
        {"verdict": "exclude", "reason": "area_includes_terrace",
         "evidence": "Área construida 85 m², terraza de 60 m2", "evidence_source": "listing_text",
         "explanation": "x", "suggested_changes": {"area_built_m2": 85}},
        TEXT, {},
    )
    assert r.verdict == "exclude" and r.suggested_changes == {"area_built_m2": 85.0}
    assert not r.validation_notes


def test_invented_quote_downgrades_exclude_to_suspect():
    r = validate_review(
        {"verdict": "exclude", "reason": "price_error", "evidence": "precio negociable 45 millones",
         "evidence_source": "listing_text", "explanation": "x"},
        TEXT, {"extreme_low_price": False},
    )
    assert r.verdict == "suspect"
    assert any("not found" in n for n in r.validation_notes)


def test_matching_signal_supports_exclude_without_quote():
    r = validate_review(
        {"verdict": "exclude", "reason": "wrong_location", "evidence": "12 km from barrio",
         "evidence_source": "signals", "explanation": "x"},
        TEXT, {"location_far_from_barrio": True},
    )
    assert r.verdict == "exclude"


def test_unrelated_signal_does_not_support_exclude():
    r = validate_review(
        {"verdict": "exclude", "reason": "wrong_location", "evidence": "cheap",
         "evidence_source": "signals", "explanation": "x"},
        TEXT, {"extreme_low_price": True},
    )
    assert r.verdict == "suspect"


def test_corrections_only_for_area_reasons_and_sane_values():
    r = validate_review(
        {"verdict": "suspect", "reason": "price_error", "evidence": "", "evidence_source": "tool",
         "explanation": "x", "suggested_changes": {"area_m2": 80}},
        TEXT, {},
    )
    assert r.suggested_changes == {}
    r = validate_review(
        {"verdict": "suspect", "reason": "area_error", "evidence": "", "evidence_source": "tool",
         "explanation": "x", "suggested_changes": {"area_m2": 2, "price_cop": 1, "area_private_m2": 70}},
        TEXT, {},
    )
    assert r.suggested_changes == {"area_private_m2": 70.0}


def test_garbage_enums_are_contained():
    r = validate_review({"verdict": "delete", "reason": "hacked", "evidence_source": "x"}, TEXT, {})
    assert r.verdict == "suspect" and r.reason == "other"


def test_ok_is_normalised():
    r = validate_review({"verdict": "ok", "reason": "price_error", "evidence": "x",
                         "evidence_source": "listing_text", "explanation": "fine"}, TEXT, {})
    assert (r.verdict, r.reason, r.evidence) == ("ok", "none", "")
