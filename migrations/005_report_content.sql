-- AI 初审需要报告内容而非 Runner 本机路径（控制面读不到本机文件）
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS report_content TEXT;
ALTER TABLE task_results ADD COLUMN IF NOT EXISTS report_content TEXT;
