-- Persist degraded reply metadata in durable inbound idempotency rows.

ALTER TABLE gateway_inbound_dedupe
ADD COLUMN degraded INTEGER NOT NULL DEFAULT 0;

ALTER TABLE gateway_inbound_dedupe
ADD COLUMN degradation_reason TEXT;

ALTER TABLE gateway_inbound_dedupe
ADD COLUMN provider_failures_json TEXT NOT NULL DEFAULT '[]';
