-- ============================================================
-- Healthcare Voice Scheduling Agent
-- EHR-pattern Supabase Schema
--
-- Design notes:
-- - Every table is prefixed healthscheduler_ -- this Supabase project
--   ("agai_portfolio") is shared across multiple portfolio deployments,
--   not dedicated to this one, so table names are namespaced per-project
--   to avoid colliding with another project's "patients" or
--   "appointments" table in the same database. See
--   core/database.py TABLE_PREFIX / prefixed_table() for the single
--   place application code applies this prefix; everywhere else in the
--   codebase refers to these tables by their unprefixed logical name.
-- - Field-level access rules (read_write / write_only / read_masked) are
--   enforced in application code (core/database.py FIELD_ACCESS_RULES),
--   not in SQL. This schema stores everything; the access layer decides
--   what a voice agent is ever allowed to turn into speech.
-- - idempotency_key on appointments and referrals means a retried Twilio
--   webhook or a repeated turn-processing retry cannot double-book or
--   double-file the same action.
-- - audit_log is append-only (no update/delete grants in production
--   Supabase policies; enforced by role, not just by convention).
-- ============================================================

create extension if not exists "pgcrypto";


-- ============================================================
-- healthscheduler_providers
-- ============================================================
create table if not exists healthscheduler_providers (
    id uuid primary key default gen_random_uuid(),
    name text not null,
    specialty text not null,
    accepts_new_patients boolean not null default true,
    created_at timestamptz not null default now()
);


-- ============================================================
-- healthscheduler_patients
-- ============================================================
create table if not exists healthscheduler_patients (
    id uuid primary key default gen_random_uuid(),
    first_name text not null,
    last_name text not null,
    date_of_birth date not null,
    phone_number text not null,
    email text,
    language text not null default 'en',
    -- write-only fields (see FIELD_ACCESS_RULES): stored, never read back verbatim
    address_line text,
    city text,
    state text,
    zip_code text,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now()
);

create index if not exists healthscheduler_patients_phone_idx on healthscheduler_patients (phone_number);
create index if not exists healthscheduler_patients_name_dob_idx on healthscheduler_patients (last_name, date_of_birth);


-- ============================================================
-- healthscheduler_insurance_records (1:1 with patients, kept separate
-- so it can be access-controlled and audited independently of the
-- patient record)
-- ============================================================
create table if not exists healthscheduler_insurance_records (
    id uuid primary key default gen_random_uuid(),
    patient_id uuid not null references healthscheduler_patients (id),
    payer_name text,
    policy_number text,
    group_number text,
    verification_status text not null default 'not_verified',
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now()
);

create index if not exists healthscheduler_insurance_patient_idx on healthscheduler_insurance_records (patient_id);
create unique index if not exists healthscheduler_insurance_one_per_patient_idx on healthscheduler_insurance_records (patient_id);


-- ============================================================
-- healthscheduler_referrals
-- ============================================================
create table if not exists healthscheduler_referrals (
    id uuid primary key default gen_random_uuid(),
    patient_id uuid not null references healthscheduler_patients (id),
    referring_provider_name text,
    referral_reason text,
    status text not null default 'received',
    appointment_id uuid,
    idempotency_key text unique,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now()
);

create index if not exists healthscheduler_referrals_patient_idx on healthscheduler_referrals (patient_id);
create index if not exists healthscheduler_referrals_status_idx on healthscheduler_referrals (status);


-- ============================================================
-- healthscheduler_appointments
-- ============================================================
create table if not exists healthscheduler_appointments (
    id uuid primary key default gen_random_uuid(),
    patient_id uuid not null references healthscheduler_patients (id),
    provider_id uuid not null references healthscheduler_providers (id),
    start_time timestamptz not null,
    end_time timestamptz not null,
    status text not null default 'pending_confirmation',
    referral_id uuid references healthscheduler_referrals (id),
    call_session_id uuid,
    idempotency_key text not null unique,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now()
);

create index if not exists healthscheduler_appointments_patient_idx on healthscheduler_appointments (patient_id);
create index if not exists healthscheduler_appointments_provider_idx on healthscheduler_appointments (provider_id);
create index if not exists healthscheduler_appointments_status_idx on healthscheduler_appointments (status);
create index if not exists healthscheduler_appointments_start_time_idx on healthscheduler_appointments (start_time);

alter table healthscheduler_referrals
    add constraint healthscheduler_referrals_appointment_fk
    foreign key (appointment_id) references healthscheduler_appointments (id);


-- ============================================================
-- healthscheduler_call_sessions
-- ============================================================
create table if not exists healthscheduler_call_sessions (
    id uuid primary key default gen_random_uuid(),
    call_sid text not null unique,
    phone_number text not null,
    patient_id uuid references healthscheduler_patients (id),
    caller_type text not null default 'unknown',
    direction text not null default 'inbound',
    language text not null default 'en',
    status text not null default 'initiated',
    escalation_reason text,
    transcript text,
    call_summary text,
    started_at timestamptz not null default now(),
    ended_at timestamptz,
    duration_seconds integer
);

create index if not exists healthscheduler_call_sessions_sid_idx on healthscheduler_call_sessions (call_sid);
create index if not exists healthscheduler_call_sessions_patient_idx on healthscheduler_call_sessions (patient_id);
create index if not exists healthscheduler_call_sessions_status_idx on healthscheduler_call_sessions (status);
create index if not exists healthscheduler_call_sessions_started_at_idx on healthscheduler_call_sessions (started_at);

alter table healthscheduler_appointments
    add constraint healthscheduler_appointments_call_session_fk
    foreign key (call_session_id) references healthscheduler_call_sessions (id);


-- ============================================================
-- healthscheduler_audit_log (append-only)
--
-- Every write_with_audit() call in core/database.py produces exactly
-- one row here. after_state is pre-redacted by the application layer
-- before insert (write-only fields replaced with "***redacted***"),
-- so this table is itself PHI-safe to query or export. entity_table
-- stores the unprefixed LOGICAL table name (e.g. "patients", not
-- "healthscheduler_patients") for readability -- see core/database.py.
-- ============================================================
create table if not exists healthscheduler_audit_log (
    id uuid primary key default gen_random_uuid(),
    entity_table text not null,
    entity_id uuid not null,
    action text not null,               -- create | update | read_sensitive | delete
    agent_action text not null,         -- e.g. 'appointment_setter_agent.book'
    call_session_id uuid references healthscheduler_call_sessions (id),
    before_state jsonb,
    after_state jsonb,
    created_at timestamptz not null default now()
);

create index if not exists healthscheduler_audit_log_entity_idx on healthscheduler_audit_log (entity_table, entity_id);
create index if not exists healthscheduler_audit_log_session_idx on healthscheduler_audit_log (call_session_id);
create index if not exists healthscheduler_audit_log_created_at_idx on healthscheduler_audit_log (created_at);


-- ============================================================
-- healthscheduler_call_logs (append-only raw event stream, distinct
-- from audit_log: this captures every state-machine transition and turn
-- event for debugging barge-in/turn-taking behavior, see Phase 2)
-- ============================================================
create table if not exists healthscheduler_call_logs (
    id uuid primary key default gen_random_uuid(),
    call_session_id uuid references healthscheduler_call_sessions (id),
    event_type text not null,
    event_data jsonb,
    created_at timestamptz not null default now()
);

create index if not exists healthscheduler_call_logs_session_idx on healthscheduler_call_logs (call_session_id);
create index if not exists healthscheduler_call_logs_event_type_idx on healthscheduler_call_logs (event_type);
create index if not exists healthscheduler_call_logs_created_at_idx on healthscheduler_call_logs (created_at);


-- ============================================================
-- healthscheduler_metrics_snapshots (for a future /metrics endpoint)
-- ============================================================
create table if not exists healthscheduler_metrics_snapshots (
    id uuid primary key default gen_random_uuid(),
    snapshot_date date not null default current_date,
    calls_received integer not null default 0,
    appointments_booked integer not null default 0,
    escalations integer not null default 0,
    identity_verification_failures integer not null default 0,
    wrong_number_calls integer not null default 0,
    created_at timestamptz not null default now()
);

create unique index if not exists healthscheduler_metrics_date_idx on healthscheduler_metrics_snapshots (snapshot_date);
