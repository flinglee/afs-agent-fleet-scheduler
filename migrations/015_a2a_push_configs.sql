-- P2-5 三期：A2A push notification 回调配置
CREATE TABLE IF NOT EXISTS a2a_push_configs (
  config_id   VARCHAR PRIMARY KEY,
  a2a_task_id VARCHAR NOT NULL,
  url         TEXT NOT NULL,
  token       TEXT,
  last_state  VARCHAR,
  created_at  TIMESTAMP NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_a2a_push_task ON a2a_push_configs(a2a_task_id);
CREATE UNIQUE INDEX IF NOT EXISTS uq_a2a_push_task_url ON a2a_push_configs(a2a_task_id, url);

-- 应用角色 afs 需要读写（表由 postgres 创建）
GRANT ALL ON TABLE a2a_push_configs TO afs;
