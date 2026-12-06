-- P2-7.2：PR 工作流按项目开关（NULL=跟随全局 review.pr_workflow）
ALTER TABLE projects ADD COLUMN IF NOT EXISTS pr_workflow BOOLEAN;
