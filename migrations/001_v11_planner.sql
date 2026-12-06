-- v1.1 FR-14 三级分工迁移（幂等）：plans 表 + tasks 7 列 + audit_log.plan_id
-- 在 .40 PG(afs 库) 执行；可重复运行。
CREATE TABLE IF NOT EXISTS plans (
    id VARCHAR PRIMARY KEY,
    title VARCHAR NOT NULL,
    description TEXT,
    source_system VARCHAR,
    source_wbs_id VARCHAR,
    state VARCHAR NOT NULL DEFAULT 'draft',
    priority VARCHAR NOT NULL DEFAULT 'normal',
    created_by VARCHAR,
    summary JSONB,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_plans_state ON plans(state);

ALTER TABLE tasks ADD COLUMN IF NOT EXISTS plan_id VARCHAR;
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS parent_task_id VARCHAR;
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS capability VARCHAR;
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS acceptance TEXT;
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS ai_review JSONB;
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS ai_review_count INTEGER NOT NULL DEFAULT 0;
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS created_by_planner INTEGER NOT NULL DEFAULT 0;
CREATE INDEX IF NOT EXISTS idx_tasks_plan ON tasks(plan_id);
CREATE INDEX IF NOT EXISTS idx_tasks_capability ON tasks(capability);

ALTER TABLE audit_log ADD COLUMN IF NOT EXISTS plan_id VARCHAR;
