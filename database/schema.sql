BEGIN;

CREATE TABLE locations (
	id BIGSERIAL NOT NULL,
	settlement TEXT NOT NULL,
	district TEXT,
	PRIMARY KEY (id),
	CONSTRAINT settlement_nonempty CHECK (trim(settlement) <> '')
)

;
CREATE UNIQUE INDEX location_name_unique ON locations (settlement, coalesce(district, ''));

CREATE TABLE managers (
	id BIGSERIAL NOT NULL,
	external_id VARCHAR,
	name TEXT NOT NULL,
	is_active BOOLEAN DEFAULT 'true' NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT manager_name_nonempty CHECK (trim(name) <> ''),
	UNIQUE (external_id)
)

;

CREATE TABLE signal_state (
	key VARCHAR NOT NULL,
	payload JSONB NOT NULL,
	PRIMARY KEY (key)
)

;

CREATE TABLE summaries (
	id BIGSERIAL NOT NULL,
	type VARCHAR NOT NULL,
	manager_id BIGINT,
	location_id BIGINT,
	period_start TIMESTAMP WITH TIME ZONE NOT NULL,
	period_end TIMESTAMP WITH TIME ZONE NOT NULL,
	status VARCHAR NOT NULL,
	content JSONB,
	model_name TEXT NOT NULL,
	prompt_version TEXT NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	completed_at TIMESTAMP WITH TIME ZONE,
	error_message TEXT,
	PRIMARY KEY (id),
	CONSTRAINT summary_type CHECK (type IN ('manager_daily','location_weekly')),
	CONSTRAINT summary_status CHECK (status IN ('pending','processing','completed','failed')),
	CONSTRAINT summary_interval CHECK (period_end > period_start),
	CONSTRAINT summary_target CHECK ((type='manager_daily' AND manager_id IS NOT NULL AND location_id IS NULL) OR (type='location_weekly' AND location_id IS NOT NULL AND manager_id IS NULL)),
	CONSTRAINT summary_completion CHECK (status <> 'completed' OR (content IS NOT NULL AND completed_at IS NOT NULL)),
	CONSTRAINT summary_error CHECK (status <> 'failed' OR error_message IS NOT NULL),
	CONSTRAINT manager_summary_period UNIQUE (type, manager_id, period_start, period_end),
	CONSTRAINT location_summary_period UNIQUE (type, location_id, period_start, period_end),
	FOREIGN KEY(manager_id) REFERENCES managers (id),
	FOREIGN KEY(location_id) REFERENCES locations (id),
	CONSTRAINT summaries_content_type CHECK (jsonb_typeof(content) = 'object')
)

;

CREATE TABLE work_sessions (
	id BIGSERIAL NOT NULL,
	manager_id BIGINT NOT NULL,
	location_id BIGINT NOT NULL,
	mobile_office_id TEXT NOT NULL,
	started_at TIMESTAMP WITH TIME ZONE NOT NULL,
	ended_at TIMESTAMP WITH TIME ZONE,
	PRIMARY KEY (id),
	CONSTRAINT office_nonempty CHECK (trim(mobile_office_id) <> ''),
	CONSTRAINT session_interval CHECK (ended_at IS NULL OR ended_at >= started_at),
	FOREIGN KEY(manager_id) REFERENCES managers (id),
	FOREIGN KEY(location_id) REFERENCES locations (id)
)

;
CREATE INDEX ix_work_sessions_location_id ON work_sessions (location_id);
CREATE INDEX ix_work_sessions_manager_id ON work_sessions (manager_id);

CREATE TABLE dialogues (
	id BIGSERIAL NOT NULL,
	work_session_id BIGINT NOT NULL,
	source_message_id TEXT NOT NULL,
	occurred_at TIMESTAMP WITH TIME ZONE NOT NULL,
	received_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	category VARCHAR,
	outcome VARCHAR NOT NULL,
	external_client_id TEXT,
	external_application_id TEXT,
	transcript TEXT NOT NULL,
	replies JSONB NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT dialogue_nonempty CHECK (trim(source_message_id) <> '' AND trim(transcript) <> ''),
	CONSTRAINT dialogue_category CHECK (category IS NULL OR category IN ('green','gray','red')),
	CONSTRAINT dialogue_outcome CHECK (outcome IN ('application_created','application_declined','contract_termination','other','undetermined')),
	CONSTRAINT category_outcome_match CHECK (outcome = 'undetermined' OR (category IS NOT NULL AND ((category = 'green' AND outcome = 'application_created') OR (category = 'gray' AND outcome = 'other') OR (category = 'red' AND outcome IN ('application_declined','contract_termination'))))),
	FOREIGN KEY(work_session_id) REFERENCES work_sessions (id),
	UNIQUE (source_message_id),
	CONSTRAINT dialogues_replies_type CHECK (jsonb_typeof(replies) = 'array')
)

;
CREATE INDEX dialogues_session_time ON dialogues (work_session_id, occurred_at);
CREATE INDEX ix_dialogues_work_session_id ON dialogues (work_session_id);

CREATE TABLE dialogue_analyses (
	id BIGSERIAL NOT NULL,
	dialogue_id BIGINT NOT NULL,
	status VARCHAR NOT NULL,
	checklist_completed_count INTEGER,
	report JSONB NOT NULL,
	client_feedback JSONB,
	model_name TEXT NOT NULL,
	prompt_version TEXT NOT NULL,
	guideline_snapshot JSONB NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT analysis_status CHECK (status IN ('completed','needs_review')),
	CONSTRAINT checklist_count_nonnegative CHECK (checklist_completed_count IS NULL OR checklist_completed_count >= 0),
	CONSTRAINT completed_has_count CHECK (status <> 'completed' OR checklist_completed_count IS NOT NULL),
	UNIQUE (dialogue_id),
	FOREIGN KEY(dialogue_id) REFERENCES dialogues (id),
	CONSTRAINT dialogue_analyses_report_type CHECK (jsonb_typeof(report) = 'object'),
	CONSTRAINT dialogue_analyses_client_feedback_type CHECK (jsonb_typeof(client_feedback) = 'object'),
	CONSTRAINT dialogue_analyses_guideline_snapshot_type CHECK (jsonb_typeof(guideline_snapshot) = 'object')
)

;

CREATE TABLE analysis_findings (
	id BIGSERIAL NOT NULL,
	analysis_id BIGINT NOT NULL,
	kind VARCHAR NOT NULL,
	title TEXT NOT NULL,
	description TEXT NOT NULL,
	recommendation TEXT,
	guideline_item TEXT,
	evidence_ids JSONB NOT NULL,
	evidence_quotes JSONB NOT NULL,
	evidence_basis VARCHAR NOT NULL,
	verification_state VARCHAR NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT finding_kind CHECK (kind IN ('manager_error','client_problem')),
	CONSTRAINT finding_title_nonempty CHECK (trim(title) <> ''),
	CONSTRAINT finding_basis CHECK (evidence_basis IN ('explicit_feedback','explicit_statement','absence_in_transcript')),
	CONSTRAINT finding_verification CHECK (verification_state IN ('unverified','reported')),
	FOREIGN KEY(analysis_id) REFERENCES dialogue_analyses (id),
	CONSTRAINT analysis_findings_evidence_ids_type CHECK (jsonb_typeof(evidence_ids) = 'array'),
	CONSTRAINT analysis_findings_evidence_quotes_type CHECK (jsonb_typeof(evidence_quotes) = 'array')
)

;
CREATE INDEX ix_analysis_findings_analysis_id ON analysis_findings (analysis_id);

CREATE TABLE summary_sources (
	summary_id BIGINT NOT NULL,
	analysis_id BIGINT NOT NULL,
	PRIMARY KEY (summary_id, analysis_id),
	FOREIGN KEY(summary_id) REFERENCES summaries (id),
	FOREIGN KEY(analysis_id) REFERENCES dialogue_analyses (id)
)

;
CREATE INDEX ix_summary_sources_analysis_id ON summary_sources (analysis_id);
COMMIT;
