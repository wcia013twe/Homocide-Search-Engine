-- Research policy belongs to the investigation, not the worker process.
ALTER TABLE investigation_tasks ADD COLUMN IF NOT EXISTS research_mode TEXT NOT NULL DEFAULT 'standard'
 CHECK (research_mode IN ('standard', 'comprehensive'));
