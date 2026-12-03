ALTER TABLE research_case_investigations
    ADD COLUMN IF NOT EXISTS investigation_number INTEGER;

WITH numbered AS (
    SELECT investigation_id,
           row_number() OVER (PARTITION BY case_id ORDER BY linked_at, investigation_id) AS number
    FROM research_case_investigations
)
UPDATE research_case_investigations AS link
SET investigation_number = numbered.number
FROM numbered
WHERE link.investigation_id = numbered.investigation_id
  AND link.investigation_number IS NULL;

ALTER TABLE research_case_investigations
    ALTER COLUMN investigation_number SET NOT NULL;

CREATE UNIQUE INDEX IF NOT EXISTS research_case_investigations_case_number_uidx
    ON research_case_investigations (case_id, investigation_number);

CREATE OR REPLACE FUNCTION assign_case_investigation_number()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    -- Serialize assignment per case and reserve numbers on archived links.
    PERFORM 1 FROM research_cases WHERE id = NEW.case_id FOR UPDATE;
    SELECT coalesce(max(investigation_number), 0) + 1
    INTO NEW.investigation_number
    FROM research_case_investigations
    WHERE case_id = NEW.case_id;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS set_case_investigation_number ON research_case_investigations;
CREATE TRIGGER set_case_investigation_number
    BEFORE INSERT ON research_case_investigations
    FOR EACH ROW EXECUTE FUNCTION assign_case_investigation_number();
