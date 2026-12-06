-- P0 可观测性与基线落地（改进方案 v2.1 W1）：幂等，可在 .40 PG(afs 库) 重复执行。
-- tasks.kind            biz|probe（探针不计入交付指标，跑完自动 cancelled）
-- tasks.failure_attribution  失败归因 {exit_class, stderr_tail, self_report}
-- tasks.warning         人工可见告警（merge 失败等）
-- tasks.merge_state     unknown|pending|merged|failed|skipped|not_required
--                        默认 unknown：历史 accepted 无 merge 记录，不能算「未落地」
-- task_results.stdout_tail/stderr_tail/elapsed_seconds  跨机可读的日志摘要（大文件留本地）

ALTER TABLE tasks ADD COLUMN IF NOT EXISTS kind VARCHAR NOT NULL DEFAULT 'biz';
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS failure_attribution JSONB;
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS warning TEXT;
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS merge_state VARCHAR NOT NULL DEFAULT 'unknown';
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS merge_detail TEXT;

ALTER TABLE task_results ADD COLUMN IF NOT EXISTS stdout_tail TEXT;
ALTER TABLE task_results ADD COLUMN IF NOT EXISTS stderr_tail TEXT;
ALTER TABLE task_results ADD COLUMN IF NOT EXISTS elapsed_seconds DOUBLE PRECISION;

CREATE INDEX IF NOT EXISTS idx_tasks_kind ON tasks(kind);
CREATE INDEX IF NOT EXISTS idx_tasks_merge_state ON tasks(merge_state);

-- 历史探针回填（v2.1 §2.0 探针口径：prompt 含 docs/probe / CHAIN- / 压测 / 探针）
UPDATE tasks SET kind='probe'
 WHERE kind='biz'
   AND (prompt ILIKE '%docs/probe%' OR prompt LIKE '%CHAIN-%'
        OR prompt ILIKE '%压测%' OR prompt ILIKE '%探针%');
