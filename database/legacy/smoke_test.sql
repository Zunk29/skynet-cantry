-- Run after schema.sql on a development database. All inserted data is rolled back.
BEGIN;
DO $$
DECLARE
    manager_key bigint;
    location_key bigint;
    session_key bigint;
    dialogue_key bigint;
    analysis_key bigint;
    category_value text;
BEGIN
    INSERT INTO managers(name) VALUES ('Schema test') RETURNING id INTO manager_key;
    INSERT INTO locations(settlement) VALUES ('Schema test') RETURNING id INTO location_key;
    INSERT INTO work_sessions(manager_id, location_id, mobile_office_id, started_at)
    VALUES (manager_key, location_key, 'test-office', now()) RETURNING id INTO session_key;

    FOREACH category_value IN ARRAY ARRAY['green', 'gray', 'red'] LOOP
        INSERT INTO dialogues(work_session_id, source_message_id, occurred_at, category, outcome, transcript)
        VALUES (session_key, 'schema-test-' || txid_current() || '-' || category_value,
            now(), category_value, CASE category_value
                WHEN 'green' THEN 'application_created'
                WHEN 'gray' THEN 'other'
                ELSE 'application_declined' END,
            'The advance payment is inconvenient.') RETURNING id INTO dialogue_key;
        INSERT INTO dialogue_analyses(dialogue_id, status, checklist_completed_count, report,
            model_name, prompt_version, guideline_version, completed_at)
        VALUES (dialogue_key, 'completed', 7, '{}', 'test', 'v1', 'v1', now())
        RETURNING id INTO analysis_key;
        INSERT INTO analysis_findings(analysis_id, kind, title, description,
            evidence_quote, attribution, evidence_basis)
        VALUES (analysis_key, 'client_problem', 'Advance payment', 'Payment concern',
            'The advance payment is inconvenient.', 'client', 'explicit_feedback');
    END LOOP;

    ASSERT (SELECT count(*) FROM client_problems_by_location WHERE location_id = location_key) = 3,
        'Problems must be retained for all three categories';
    ASSERT (SELECT checklist_completed_count FROM manager_dialogue_reports
        WHERE dialogue_id = dialogue_key) = 7,
        'LLM checklist count must remain independent of findings';

    BEGIN
        UPDATE dialogue_analyses SET checklist_completed_count = -1 WHERE id = analysis_key;
        RAISE EXCEPTION 'Negative checklist count was accepted';
    EXCEPTION WHEN check_violation THEN NULL;
    END;
    BEGIN
        UPDATE dialogue_analyses SET checklist_completed_count = NULL WHERE id = analysis_key;
        RAISE EXCEPTION 'Completed analysis without count was accepted';
    EXCEPTION WHEN check_violation THEN NULL;
    END;
    BEGIN
        INSERT INTO analysis_findings(analysis_id, kind, title, description, evidence_basis)
        VALUES (analysis_key, 'client_problem', 'Test', 'Test', 'explicit_feedback');
        RAISE EXCEPTION 'Explicit feedback without quotation was accepted';
    EXCEPTION WHEN check_violation THEN NULL;
    END;
    BEGIN
        UPDATE dialogues SET category = 'green' WHERE id = dialogue_key;
        RAISE EXCEPTION 'Inconsistent category and outcome were accepted';
    EXCEPTION WHEN check_violation THEN NULL;
    END;
END;
$$;
ROLLBACK;
