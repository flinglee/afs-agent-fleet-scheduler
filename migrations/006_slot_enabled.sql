-- 派单开关：禁用没额度的 slot（slot 轮转时跳过）
ALTER TABLE slots ADD COLUMN IF NOT EXISTS enabled BOOLEAN NOT NULL DEFAULT TRUE;
