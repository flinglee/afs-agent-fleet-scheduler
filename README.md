# AFS — Agent Fleet Scheduler

把已批准的开发任务拆成可派发的工单，分给多台机器上的多个 AI 编码 CLI 并行执行；人在页面上按验收标准审查、采纳。

**价值命题**：不是取代人，是让 10 个人的活 2 个人干——人从"亲手干"变成"指挥 AI 干"。AI 能消灭任务，消灭不了角色（签字、担责、持续上下文、关系信任）。AFS 是**指挥权**的工具。

## 它是什么

一套**调度与治理层**，不是另一个 Agent 框架。具体负责四件事：

- **派**：把任务分给哪台机器、哪个 CLI、哪个模型，按能力标签和额度策略轮转；
- **隔**：每个任务在自己的 git worktree 里跑，同文件并行冲突在派工前就被拦掉；
- **验**：任务自带验收命令，跑不过或没跑一律判失败，不接受"看起来做完了"；
- **留痕**：谁领的、跑了几次、失败归因、diff 和报告在哪，全部落库，评审页可查可重跑。

## 它不是什么

- 不是看板，也不是需求池。需求侧（做什么、为什么、验收标准）留给既有工具，AFS 只管执行层；
- 不产生 AI 能力。它调度的是**你机器上已经装好、已经登录的 CLI**，本身不含模型；
- 不做账号池，不代理凭据。CLI 的登录态归那台机器，AFS 不存不读不代刷。

## 架构

```
        ┌──────────── 控制面（一台服务器）────────────┐
        │  FastAPI + PostgreSQL + SSE                │
        │  工位管理 / 派工 / 评审 / 审计 / 看板       │
        └───────┬───────────────────────┬────────────┘
                │  Runner 主动轮询领任务  │
     ┌──────────▼──────────┐   ┌────────▼───────────┐
     │ Runner（Windows）   │   │ Runner（Linux）    │
     │ 本机 CLI 登录态     │   │ 本机 CLI 登录态    │
     │ worktree 执行       │   │ worktree 执行      │
     └─────────────────────┘   └────────────────────┘
```

- **控制面**：只调度不执行，机器上不需要装任何 AI CLI；
- **执行面**：Runner 是无头服务（nssm / systemd），主动拉任务，在自己那台机器的登录态下跑；
- **外部依赖**：代码托管（GitLab 或兼容 API）、可选的任务来源（OpenProject）、可选的统一模型网关。三者都可通过配置关闭。

## 工作流

```
方案 / 需求
  ↓ AI 起草任务（业务语言 + 验收标准），状态=待审
  ↓ 人审 5 分钟（目标对吗？验收能测吗？）→ 批准
已批准任务
  ↓ 派给不同工位 → 多台机器并行执行（worktree 隔离）→ 写 progress.md
  ↓
评审页：AGENT REPORT + 验收逐条打勾 → 采纳 / 驳回
```

**人在两端（定目标 + 验收），AI 在中间（拆 + 干）。** 审那一遍是最划算的控制点——目标错了，后面跑得再快也白干。

## 主要能力

- **任务契约**：可声明 `acceptance_commands`（argv 白名单内自动执行，失败即 failed）与 `outputs`（文件清单，派工前做文件级互斥校验）。
- **状态一致性**：工位卡状态从任务表实时派生；Runner 离线后其 running 任务由后台 sweeper 自动 requeue；跨机日志不可读时回退到 Runner 回传的摘要。
- **泄漏回收**：租约 + fencing token，抢锁失败立即 requeue，不必等 TTL 到期。
- **评审闸门**：业务任务成功一律进 AI 初审，无 verdict 不得采纳；采纳即把归档 diff 合入执行机主仓并 commit，合入结果落库，失败可重试。
- **失败归因**：`timeout / killed / auth / cli_crash / merge_skipped / assertion_failed / assertion_missing`，带 stderr 尾与 agent 自述。
- **可观测**：Runner 在线状态、各 CLI 登录态、CLI 版本漂移检测、审计流；探针任务与业务任务分账，不计入交付指标。
- **中途干预**：排队任务追加指令；运行中任务先杀进程树，再带补充指令重跑（保留依赖与验收契约）。
- **对外两种接口**：MCP（stdio 或 HTTP）暴露派单/查询/评审工具；A2A 服务端发布 Agent Card，支持 `message/send`、`tasks/get`、`tasks/cancel`。外部的强模型可以反过来把 AFS 当执行后端。
- **多角色视图**：`supervisor` 可写，`boss/manager/pm/architect/dev/ops` 只读镜头，`worker` 只看自己领的；导航与数据范围都按角色裁剪。
- **PR 工作流（默认关）**：采纳可改为推分支 + 开 MR，按项目开关，仓库凭据加密入库、只回显末四位。

## 快速开始

**前提**

- Python 3.11+
- PostgreSQL 15+（**必需**：领取任务依赖 `FOR UPDATE SKIP LOCKED`，SQLite 下会退化成普通锁，多 Runner 并发会撞车）
- Node 20+（仅构建前端时需要）

```bash
# 1) 后端依赖
python -m pip install -r requirements.txt

# 2) 配置（密码/token 一律走环境变量，不写明文）
cp config.yaml.example config.yaml
#    按注释改：数据库、工位、代码托管、任务来源、模型网关

# 3) 建表 + 管理员
python -m afs.cli.afsctl init-db
python -m afs.cli.afsctl create-user --user admin --role supervisor --password '<你的密码>'
#    已存在的库升级列，需手工执行 migrations/ 下的 SQL

# 4) 起控制面
python -m uvicorn afs.main:app --host 0.0.0.0 --port 8041

# 5) 起 Runner（在执行机上，不是控制面机器）
python -m afs.runner.local_service

# 6) 前端（开发模式；生产用 npm run build，产物由后端托管）
cd web-dashboard && npm install && npm run dev
```

起来之后会看到**一屏空工位**——这是正常的，见下一节。

## 支持的 CLI 与前提

AFS 通过适配器驱动 CLI，调用方式是一次性 prompt、无 TTY、无交互（`stdin` 关闭）：Qoder、Qwen Code、CodeBuddy、豆包 CLI、Hermes，以及任何实现 ACP 的客户端（配 `acp.agent_command` 即可，不必写适配器）。`trae` 只在类型枚举里保留，尚未接适配器。

**这几件事必须自己准备，否则 AFS 跑不出一个任务：**

| 需要 | 说明 |
|---|---|
| 各家 CLI | 装在执行机上，版本不限但要能跑 `-p/--print` 这类非交互模式 |
| CLI 登录态 | 各自在本机登录（AFS 不代登录）；登录失效会归因为 `auth` |
| 一个 git 项目 | 任务在项目的 worktree 里执行，需要有 main 分支 |
| 代码托管 token | 只在用 MR 工作流时需要；不配则走本地合入 |

**只纳管可非交互驱动的客户端，纯桌面 GUI 不纳管**——没有会话托管和屏幕中继通道，那类工具只能人点。

## 环境自检

```bash
python -m afs.cli.afsctl doctor
```

一条命令排查「派工没进度 / CLI 找不到 / 网关挂了 / 仓库不完整」，只读不改数据，输出 `PASS/WARN/FAIL`，有 FAIL 时退出码为 1，可直接接巡检脚本。

控制面机器上 CLI 显示 WARN 是正常的，只有执行机才应该是 PASS。

## 测试

```bash
python -m pytest
```

## 安全

- AFS 用户账号存 PG；AI CLI 登录态留在各自机器，**AFS 不存不读不代理**；git 凭据走系统凭据管理器。
- 凭据不进仓库：`config.yaml`、`.env`、`.runner_env`、`*.db`、运行日志均在 `.gitignore`。
- Runner 用短期签名 token，scope 隔离；控制面不对外暴露执行入口。
- 生产建议控制面只在内网或 VPN 内可达。
- 漏洞报告方式见 [SECURITY.md](SECURITY.md)。

## 已知边界

以下几条是明确没做的，不是遗漏：

- **跨任务上下文传递**：记忆层接口预留，默认 stub；任务之间不共享上下文，靠任务描述携带。
- **额度感知**：不做额度探测与限流，额度耗尽会表现为 `cli_crash`，靠人工看工位卡禁用工位。
- **扇出择优**：支持同一 prompt 派多个 agent 并排比较，但不会自动选优。
- **环境漂移**：能检测各机 CLI 版本不一致并告警，不做自动收敛。

## 文章与截图

设计取舍与实测复盘：`docs/公众号-AFS多机AI舰队.md`，控制台截图在 `docs/images/`。

## 许可

MIT，见 [LICENSE](LICENSE)。

许可证只覆盖本项目代码。被调度的各家 CLI 及其账号、订阅各自归属，本项目不转售、不代理任何模型服务。

## 目录

```
afs/common        配置、模型、枚举、鉴权、路径隔离
afs/scheduler     工位/锁/任务队列（claim + lease/fencing）/结果回收/评审/SSE
afs/planner       目标拆解与 agent 分配策略
afs/api           FastAPI 路由与依赖注入
afs/runner        执行面、CLI 适配器、report_writer、process_monitor
afs/integrations  代码托管、任务来源、记忆层适配器
web-dashboard     Vue 3 + Element Plus 控制台
migrations        SQL 迁移（手工执行，幂等）
```