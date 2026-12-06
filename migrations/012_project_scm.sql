-- P2-7.1：项目级 SCM 凭据（token 加密存储，仅回显末四位）
ALTER TABLE projects ADD COLUMN IF NOT EXISTS scm_provider VARCHAR;
ALTER TABLE projects ADD COLUMN IF NOT EXISTS scm_api_base TEXT;
ALTER TABLE projects ADD COLUMN IF NOT EXISTS scm_username VARCHAR;
ALTER TABLE projects ADD COLUMN IF NOT EXISTS scm_token_enc TEXT;
ALTER TABLE projects ADD COLUMN IF NOT EXISTS scm_token_hint VARCHAR;
