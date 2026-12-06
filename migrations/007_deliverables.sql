-- 交付物持久化：记录 agent 产出清单（归档在 Runner 本机 AFS_DELIVERABLES_ROOT）
ALTER TABLE task_results ADD COLUMN IF NOT EXISTS deliverables TEXT;
