# 安全说明

## 仓库里不会有这些

- 数据库口令、API key、CLI 登录态、git 访问令牌
- 真实内网地址、主机名、客户项目名
- 运行时产物：`config.yaml`、`.env`、`.runner_env`、`*.db`、任务日志、交付物归档

以上均在 `.gitignore`，配置一律通过环境变量注入，`config.yaml.example` 里只有占位值。

## 部署时请注意

- `config.yaml` 从模板复制后自己保管，**不要提交**；
- 口令与 token 用环境变量（`AFS_PG_PASSWORD`、`AFS_GITLAB_TOKEN`、`AFS_LLM_GATEWAY_TOKEN` 等），不要写进文件；
- 控制面只在内网或 VPN 内可达；Runner 的 8050 端口不要暴露到公网（它同时是登录台和命令执行入口）；
- `command_policy.allow` 白名单是最后一道闸，别为了省事把它放开成任意命令。

## 报告问题

发现安全问题请勿开公开 issue，直接联系仓库作者（GitHub: [@flinglee](https://github.com/flinglee)），说明复现步骤与影响范围。

## 支持范围

本项目按现状提供，无 SLA。仅对最新 `main` 上的问题做修复。