-- v1.1 S5：动态工位注册表（Web 面板 CRUD）
CREATE TABLE IF NOT EXISTS slots (
    slot_id VARCHAR PRIMARY KEY,
    runner_host VARCHAR NOT NULL DEFAULT 'unassigned',
    caps JSONB,
    "group" VARCHAR NOT NULL DEFAULT 'default',
    agent_type VARCHAR,
    label VARCHAR,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_slots_host ON slots(runner_host);
