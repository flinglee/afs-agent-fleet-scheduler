-- P2-3 fan-out 并排对比：同一任务派 2-3 个 agent，按 group 聚合后评审择优
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS fanout_group VARCHAR;
CREATE INDEX IF NOT EXISTS idx_tasks_fanout ON tasks(fanout_group);
