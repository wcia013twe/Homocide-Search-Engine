-- Preserve investigation snapshots while excluding them from the active workspace.
ALTER TABLE research_case_investigations ADD COLUMN IF NOT EXISTS archived_at TIMESTAMPTZ;
