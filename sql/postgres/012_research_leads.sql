CREATE TABLE IF NOT EXISTS research_leads (
    lead_id TEXT PRIMARY KEY,
    victim_name TEXT NOT NULL CHECK (btrim(victim_name) <> ''),
    state TEXT NOT NULL,
    county TEXT NOT NULL,
    year INTEGER NOT NULL CHECK (year BETWEEN 1800 AND 9999)
);
CREATE INDEX IF NOT EXISTS research_leads_location ON research_leads(state, year, county);
ALTER TABLE research_cases ADD COLUMN IF NOT EXISTS lead_id TEXT
    REFERENCES research_leads(lead_id);
CREATE UNIQUE INDEX IF NOT EXISTS research_cases_one_per_lead
    ON research_cases(lead_id) WHERE lead_id IS NOT NULL;

CREATE OR REPLACE VIEW research_lead_queue AS
SELECT l.*, c.id AS case_id, CASE
    WHEN c.id IS NULL THEN 'Not Started'
    WHEN p.case_id IS NULL THEN 'In Review'
    ELSE 'Completed' END AS status
FROM research_leads l
LEFT JOIN research_cases c ON c.lead_id = l.lead_id
LEFT JOIN research_case_publications p ON p.case_id = c.id AND p.revision = c.revision;
