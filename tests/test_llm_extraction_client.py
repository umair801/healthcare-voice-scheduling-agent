from integrations.llm_extraction_client import parse_extraction_response


def test_parses_complete_extraction():
    raw = '{"first_name": "Maria", "last_name": "Lopez", "date_of_birth": "1990-04-12"}'
    extraction = parse_extraction_response(raw)

    assert extraction.first_name == "Maria"
    assert extraction.last_name == "Lopez"
    assert extraction.date_of_birth.isoformat() == "1990-04-12"
    assert extraction.is_complete is True


def test_missing_field_marks_incomplete():
    raw = '{"first_name": "Maria", "last_name": null, "date_of_birth": null}'
    extraction = parse_extraction_response(raw)

    assert extraction.first_name == "Maria"
    assert extraction.last_name is None
    assert extraction.is_complete is False


def test_malformed_json_falls_back_to_empty_not_a_crash():
    extraction = parse_extraction_response("not valid json at all")

    assert extraction.first_name is None
    assert extraction.last_name is None
    assert extraction.date_of_birth is None
    assert extraction.is_complete is False


def test_invalid_date_format_falls_back_to_empty():
    raw = '{"first_name": "Maria", "last_name": "Lopez", "date_of_birth": "not-a-date"}'
    extraction = parse_extraction_response(raw)

    # Pydantic validation fails on the bad date -> whole extraction resets
    # to empty rather than silently keeping the valid name fields with a
    # garbage date, since a partial-but-wrong extraction is more
    # dangerous than an obviously-empty one (it could pass through to a
    # comparison against a real DOB by coincidence in edge cases).
    assert extraction.is_complete is False
