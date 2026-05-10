-- Canonical owner linkage fields for local task stores.

ALTER TABLE agent_tasks ADD COLUMN owner TEXT NOT NULL DEFAULT '';
ALTER TABLE agent_tasks ADD COLUMN owner_person_id TEXT;

CREATE INDEX IF NOT EXISTS idx_agent_tasks_owner_person ON agent_tasks(owner_person_id);
CREATE INDEX IF NOT EXISTS idx_agent_tasks_owner_text ON agent_tasks(owner);

ALTER TABLE scheduled_tasks ADD COLUMN owner TEXT NOT NULL DEFAULT '';
ALTER TABLE scheduled_tasks ADD COLUMN owner_person_id TEXT;

CREATE INDEX IF NOT EXISTS idx_scheduled_tasks_owner_person ON scheduled_tasks(owner_person_id);
CREATE INDEX IF NOT EXISTS idx_scheduled_tasks_owner_text ON scheduled_tasks(owner);
