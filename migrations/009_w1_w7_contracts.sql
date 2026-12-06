-- W1-W7 收口（竞品对比文档 W1~W7）：幂等，可在 .40 PG(afs 库) 重复执行。
-- tasks.acceptance_commands  W5：断言命令（JSON 数组，如 [["python","-m","pytest","-q"]]），Runner 完成后自动执行
-- tasks.outputs             W6：任务声明的产出文件清单（JSON 数组），派工前做文件级互斥校验
-- task_results.acceptance_result  W5：断言执行结果 [{cmd,exit_code,stdout_tail}]
-- task_results.cli_version  W7：执行该任务的 CLI 版本（环境漂移追溯）

ALTER TABLE tasks ADD COLUMN IF NOT EXISTS acceptance_commands JSONB;
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS outputs JSONB;

ALTER TABLE task_results ADD COLUMN IF NOT EXISTS acceptance_result JSONB;
ALTER TABLE task_results ADD COLUMN IF NOT EXISTS cli_version TEXT;
