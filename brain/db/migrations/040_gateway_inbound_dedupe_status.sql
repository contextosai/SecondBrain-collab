-- Add durable pending/completed state for two-phase inbound idempotency.

ALTER TABLE gateway_inbound_dedupe
ADD COLUMN status TEXT NOT NULL DEFAULT 'completed';
