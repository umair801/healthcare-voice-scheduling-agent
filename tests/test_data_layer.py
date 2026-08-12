"""
Phase 1 tests: field-level access rules and the speakable-fields filter.

These tests run against the pure-Python filtering logic in core/database.py
and do NOT require a live Supabase connection (no network calls). The
idempotent-write and audit-write paths are exercised separately in
integration tests once Supabase is provisioned, since they need a real
`id` returned from the upsert.
"""
from datetime import date

from core.database import get_speakable_fields, assert_no_write_only_leak
from core.models import Patient, InsuranceRecord, Appointment


def test_speakable_fields_drops_write_only_and_masked():
    patient = Patient(
        first_name="Maria",
        last_name="Lopez",
        date_of_birth=date(1990, 4, 12),
        phone_number="+15125550100",
        address_line="123 Elm St",
        city="Austin",
        state="TX",
        zip_code="78701",
    )
    record = patient.model_dump(mode="json")
    speakable = get_speakable_fields("patients", record)

    assert "first_name" in speakable
    assert "last_name" in speakable
    assert "address_line" not in speakable
    assert "city" not in speakable
    assert "zip_code" not in speakable
    assert "phone_number" not in speakable
    # date_of_birth is READ_MASKED, used for internal match logic only
    assert "date_of_birth" not in speakable


def test_speakable_fields_insurance_never_leaks():
    insurance = InsuranceRecord(
        patient_id="patient-123",
        payer_name="Blue Cross Blue Shield",
        policy_number="XJ-88291",
        group_number="GRP-4471",
    )
    record = insurance.model_dump(mode="json")
    speakable = get_speakable_fields("insurance_records", record)

    assert "payer_name" not in speakable
    assert "policy_number" not in speakable
    assert "group_number" not in speakable
    # verification_status is fine to reference ("insurance on file: verified")
    assert "verification_status" in speakable


def test_assert_no_write_only_leak_raises_on_accidental_inclusion():
    insurance_record = {
        "payer_name": "Blue Cross Blue Shield",
        "policy_number": "XJ-88291",
    }
    bad_text = "Your plan with Blue Cross Blue Shield is on file."

    try:
        assert_no_write_only_leak("insurance_records", bad_text, insurance_record)
        raised = False
    except ValueError:
        raised = True

    assert raised, "Expected ValueError when a write-only field appears in spoken text"


def test_assert_no_write_only_leak_passes_clean_text():
    insurance_record = {
        "payer_name": "Blue Cross Blue Shield",
        "policy_number": "XJ-88291",
    }
    clean_text = "We have insurance on file for you."

    # Should not raise
    assert_no_write_only_leak("insurance_records", clean_text, insurance_record)


def test_appointment_speakable_confirmation_contains_only_new_fact():
    from datetime import datetime

    appt = Appointment(
        patient_id="patient-123",
        provider_id="provider-456",
        start_time=datetime(2026, 8, 18, 14, 0),
        end_time=datetime(2026, 8, 18, 14, 30),
    )
    confirmation = appt.speakable_confirmation("Dr. Ahmed")

    assert "Dr. Ahmed" in confirmation
    assert "Tuesday" in confirmation or "August" in confirmation
    assert "?" in confirmation
    # Confirms this is a single-fact playback, not a full record recitation
    assert len(confirmation) < 200
