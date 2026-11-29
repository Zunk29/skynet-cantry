BEGIN;

CREATE TABLE managers (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    external_id text UNIQUE,
    name text NOT NULL CHECK (btrim(name) <> ''),
    is_active boolean NOT NULL DEFAULT true
);

CREATE TABLE locations (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    settlement text NOT NULL CHECK (btrim(settlement) <> ''),
    district text
);

CREATE TABLE work_sessions (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    manager_id bigint NOT NULL REFERENCES managers(id),
    location_id bigint NOT NULL REFERENCES locations(id),
    mobile_office_id text NOT NULL CHECK (btrim(mobile_office_id) <> ''),
    started_at timestamptz NOT NULL,
    ended_at timestamptz,
    CHECK (ended_at IS NULL OR ended_at >= started_at)
);

CREATE TABLE dialogues (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    work_session_id bigint NOT NULL REFERENCES work_sessions(id),
    source_message_id text NOT NULL UNIQUE CHECK (btrim(source_message_id) <> ''),
    occurred_at timestamptz NOT NULL,
    received_at timestamptz NOT NULL DEFAULT now(),
    category text NOT NULL CHECK (category IN ('green', 'gray', 'red')),
    outcome text NOT NULL CHECK (outcome IN (
        'application_created', 'application_declined',
        'contract_terminated', 'other', 'undetermined'
    )),
    external_client_id text,
    external_application_id text,
    transcript text NOT NULL CHECK (btrim(transcript) <> ''),
    CHECK (
        (category = 'green' AND outcome = 'application_created') OR
        (category = 'gray' AND outcome = 'other') OR
        (category = 'red' AND outcome IN (
            'application_declined', 'contract_terminated', 'undetermined'
        ))
    )
);

CREATE TABLE dialogue_analyses (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    dialogue_id bigint NOT NULL UNIQUE REFERENCES dialogues(id),
    status text NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'processing', 'completed', 'failed')),
    checklist_completed_count integer CHECK (checklist_completed_count >= 0),
    report jsonb CHECK (jsonb_typeof(report) = 'object'),
    client_feedback_quote text,
    model_name text NOT NULL,
    prompt_version text NOT NULL,
    guideline_version text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    completed_at timestamptz,
    error_message text,
    -- The count is supplied by the LLM, independently of the number of findings.
    CHECK (status <> 'completed' OR (
        checklist_completed_count IS NOT NULL AND
        report IS NOT NULL AND completed_at IS NOT NULL
    )),
    CHECK (status <> 'failed' OR error_message IS NOT NULL)
);

CREATE TABLE analysis_findings (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    analysis_id bigint NOT NULL REFERENCES dialogue_analyses(id),
    kind text NOT NULL CHECK (kind IN ('manager_error', 'client_problem')),
    title text NOT NULL CHECK (btrim(title) <> ''),
    description text NOT NULL,
    recommendation text,
    guideline_item text,
    evidence_quote text,
    attribution text NOT NULL DEFAULT 'unknown'
        CHECK (attribution IN ('client', 'manager', 'unknown')),
    evidence_basis text NOT NULL CHECK (evidence_basis IN (
        'explicit_feedback', 'explicit_statement',
        'model_inference', 'absence_in_transcript'
    )),
    CHECK (evidence_basis NOT IN ('explicit_feedback', 'explicit_statement') OR
        (evidence_quote IS NOT NULL AND btrim(evidence_quote) <> '')),
    CHECK (evidence_basis <> 'absence_in_transcript' OR kind = 'manager_error')
);

CREATE TABLE summaries (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    type text NOT NULL CHECK (type IN ('manager_daily', 'location_weekly')),
    manager_id bigint REFERENCES managers(id),
    location_id bigint REFERENCES locations(id),
    period_start timestamptz NOT NULL,
    period_end timestamptz NOT NULL,
    status text NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'processing', 'completed', 'failed')),
    content jsonb CHECK (jsonb_typeof(content) = 'object'),
    model_name text NOT NULL,
    prompt_version text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    completed_at timestamptz,
    error_message text,
    CHECK (period_end > period_start),
    CHECK (
        (type = 'manager_daily' AND manager_id IS NOT NULL AND location_id IS NULL) OR
        (type = 'location_weekly' AND location_id IS NOT NULL AND manager_id IS NULL)
    ),
    CHECK (status <> 'completed' OR (content IS NOT NULL AND completed_at IS NOT NULL)),
    CHECK (status <> 'failed' OR error_message IS NOT NULL)
);

CREATE TABLE summary_sources (
    summary_id bigint NOT NULL REFERENCES summaries(id),
    analysis_id bigint NOT NULL REFERENCES dialogue_analyses(id),
    PRIMARY KEY (summary_id, analysis_id)
);

CREATE INDEX work_sessions_manager_idx ON work_sessions(manager_id);
CREATE INDEX work_sessions_location_idx ON work_sessions(location_id);
CREATE INDEX dialogues_session_time_idx ON dialogues(work_session_id, occurred_at DESC);
CREATE INDEX analysis_findings_analysis_idx ON analysis_findings(analysis_id);
CREATE INDEX summary_sources_analysis_idx ON summary_sources(analysis_id);

CREATE UNIQUE INDEX summaries_manager_period_idx
    ON summaries(manager_id, period_start, period_end) WHERE type = 'manager_daily';
CREATE UNIQUE INDEX summaries_location_period_idx
    ON summaries(location_id, period_start, period_end) WHERE type = 'location_weekly';

CREATE VIEW manager_dialogue_reports AS
SELECT s.manager_id, s.location_id, s.mobile_office_id,
       d.id AS dialogue_id, d.occurred_at, d.category, d.outcome,
       d.external_client_id, d.external_application_id, d.transcript,
       a.id AS analysis_id, a.status, a.checklist_completed_count,
       a.report, a.client_feedback_quote, a.completed_at
FROM dialogues d
JOIN work_sessions s ON s.id = d.work_session_id
JOIN dialogue_analyses a ON a.dialogue_id = d.id;

CREATE VIEW client_problems_by_location AS
SELECT s.location_id, s.mobile_office_id, s.manager_id,
       d.id AS dialogue_id, d.occurred_at, d.category, d.outcome,
       a.id AS analysis_id, f.id AS finding_id,
       f.title, f.description, f.evidence_quote, f.attribution, f.evidence_basis
FROM analysis_findings f
JOIN dialogue_analyses a ON a.id = f.analysis_id
JOIN dialogues d ON d.id = a.dialogue_id
JOIN work_sessions s ON s.id = d.work_session_id
WHERE f.kind = 'client_problem' AND a.status = 'completed';

COMMIT;
