ALTER TABLE research_usage_calls ADD COLUMN IF NOT EXISTS reserved_tokens BIGINT;
ALTER TABLE research_usage_calls ADD COLUMN IF NOT EXISTS reserved_cost_usd NUMERIC;
ALTER TABLE research_usage_calls ADD COLUMN IF NOT EXISTS pricing_snapshot JSONB;
