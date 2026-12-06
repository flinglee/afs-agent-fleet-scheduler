-- P2-5：A2A 工单映射（messageId 幂等；A2A task id 当前等于 AFS task id）
CREATE TABLE IF NOT EXISTS a2a_tasks (
  a2a_task_id VARCHAR PRIMARY KEY,
  afs_task_id VARCHAR NOT NULL,
  context_id  VARCHAR,
  message_id  VARCHAR UNIQUE,
  created_at  TIMESTAMP NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_a2a_afs_task ON a2a_tasks(afs_task_id);

-- 应用角色 afs 需要读写（表由 postgres 创建）
GRANT ALL ON TABLE a2a_tasks TO afs;
