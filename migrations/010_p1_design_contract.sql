-- P1 剩余项（改进方案 v2.1）：幂等，可在 .40 PG(afs 库) 重复执行。
-- tasks.phase   code|design             P1-1：设计冻结（design 任务产物批准后才拆编码）
-- tasks.inputs  JSONB（依赖的产物文件） P1-2：I/O 契约（dispatch 前校验 inputs ⊆ 前驱 outputs ∪ 仓库已有）
-- plans.design_task_id / design_approved P1-1：计划级设计闸门

ALTER TABLE tasks ADD COLUMN IF NOT EXISTS phase VARCHAR NOT NULL DEFAULT 'code';
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS inputs JSONB;

ALTER TABLE plans ADD COLUMN IF NOT EXISTS design_task_id VARCHAR;
ALTER TABLE plans ADD COLUMN IF NOT EXISTS design_approved INTEGER NOT NULL DEFAULT 0;

CREATE INDEX IF NOT EXISTS idx_tasks_phase ON tasks(phase);
