"""配置加载（详设 §4.1）。

配置 Yaml 只含非敏感项；密码/token 只存环境变量名，load 时读环境变量。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml


@dataclass
class DatabaseConfig:
    host: str = "127.0.0.1"
    port: int = 5432
    database: str = "afs"
    user: str = "afs"
    password_env: str = "AFS_PG_PASSWORD"
    pool_size: int = 10
    echo_sql: bool = False
    url_override: str | None = None

    @property
    def password(self) -> str:
        return os.environ.get(self.password_env, "")

    @property
    def url(self) -> str:
        if self.url_override:
            return self.url_override
        from urllib.parse import quote_plus

        return (
            f"postgresql+psycopg://{quote_plus(self.user)}:{quote_plus(self.password)}"
            f"@{self.host}:{self.port}/{self.database}"
        )


@dataclass
class SlotConfig:
    slot_id: str
    runner_host: str
    caps: list[str] = field(default_factory=list)  # v1.1 FR-14.2：code|test|doc|ops
    group: str = "default"                         # v1.1 FR-14.2：业务组（8/16/20 席扩展）
    agent_url: str | None = None                   # 机器登录台地址，如 http://10.0.0.11:8050
    label: str | None = None                       # 卡片显示名（机器名/IP），如 "PC-A · 10.0.0.11"
    agent_type: str | None = None                  # 该工位绑定的 CLI（qoder/qwen_code/codebuddy/doubao_api）
    enabled: bool = True                           # 派单开关：False 时派单跳过该 slot（额度耗尽等）


@dataclass
class WebConfig:
    tls: bool = True
    host: str = "0.0.0.0"
    port: int = 8041
    static_mode: str = "fastapi"
    token_ttl_hours: int = 8
    cors_origins: list[str] = field(default_factory=list)


@dataclass
class RunnerConfig:
    lease_ttl_minutes: int = 10
    renew_ratio: int = 3
    poll_interval_seconds: int = 3
    token_ttl_minutes: int = 10
    token_signing_key_env: str = "AFS_RUNNER_TOKEN_KEY"
    # P0-1：本机 CLI 登录态探测缓存周期（秒）；探测在后台线程跑，不阻塞 claim 循环
    agent_probe_interval_seconds: int = 60
    # P0-1：Runner 状态上报周期（秒）；上报刷新 last_seen，杀 Runner 后 45s 内显离线
    status_interval_seconds: int = 30

    @property
    def token_signing_key(self) -> str:
        return os.environ.get(self.token_signing_key_env, "")


@dataclass
class GitlabConfig:
    api_base: str = "http://127.0.0.1/api/v4"
    token_env: str = "AFS_GITLAB_TOKEN"
    default_namespace: str = "team"
    # P2-7.3：MR merged webhook 校验（GitLab 项目 Webhook 的 Secret Token）
    webhook_secret_env: str = "AFS_GITLAB_WEBHOOK_SECRET"

    @property
    def token(self) -> str:
        return os.environ.get(self.token_env, "")

    @property
    def webhook_secret(self) -> str:
        return os.environ.get(self.webhook_secret_env, "")


@dataclass
class MemorixConfig:
    enabled: bool = False
    endpoint: str = "http://127.0.0.1:3211/mcp"
    health_url: str = "http://127.0.0.1:3211/health"
    auth_token_env: str = "MEMORIX_HTTP_AUTH_TOKEN"
    timeout_seconds: int = 5
    retry_max: int = 2
    circuit_breaker_threshold: int = 5
    lock_ttl_minutes: int = 15
    project_root_in_container: str = "/workspace"

    @property
    def auth_token(self) -> str:
        return os.environ.get(self.auth_token_env, "")


@dataclass
class OpenProjectConfig:
    """OpenProject 任务来源（详设 §15，P2）。token 只存环境变量名。"""

    enabled: bool = False
    base_url: str = "http://127.0.0.1:8080"
    token_env: str = "AFS_OPENPROJECT_TOKEN"
    project_map: dict[str, str] = field(default_factory=dict)  # op project id -> AFS project name
    poll_interval_minutes: int = 5
    # 审批闸门：只有该状态的 Epic 才允许拆解/同步（AI 草稿不得直接开干）
    approved_status: str = "已批准"
    project_ids: list[str] = field(default_factory=list)  # 只同步这些 OP 项目 id；空=project_map 的键
    writeback: bool = True                                 # 任务流转回写 OP 看板
    auth_mode: str = "basic"                               # basic=apikey:token；bearer=OAuth
    comment_prefix: str = "[AFS]"

    @property
    def token(self) -> str:
        return os.environ.get(self.token_env, "")


@dataclass
class LLMGatewayConfig:
    """v1.1 FR-14：强模型统一走 llm-gateway，AFS 不配各家 API key。"""

    enabled: bool = False
    base_url: str = "http://127.0.0.1:8021"
    token_env: str = "AFS_LLM_GATEWAY_TOKEN"
    decompose_model: str = "bailian-dcp"
    review_model: str = "deepseek"
    timeout_seconds: int = 60
    allow_paid: bool = False

    @property
    def token(self) -> str:
        return os.environ.get(self.token_env, "")


@dataclass
class CommandPolicyConfig:
    """测试命令白名单：只允许 agent 跑明确放行的测试命令（权限门禁）。"""

    enabled: bool = True
    # 允许的命令前缀（按 argv 逐项匹配，避免 shell 注入）；命中任一前缀即放行
    allow: list[list[str]] = field(default_factory=lambda: [
        ["npm", "test"], ["npm", "run", "test"], ["pytest"],
        ["python", "-m", "pytest"], ["python3", "-m", "pytest"],
        ["dotnet", "test"], ["go", "test"], ["cargo", "test"],
    ])
    timeout_seconds: int = 600


@dataclass
class PlannerConfig:
    """拆解任务的 agent 分配策略（额度是变化的，不写死在代码里）。"""

    preferred_agent: str = "doubao_api"  # 优先分配的 agent（额度最多的那个）
    prefer_ratio: float = 0.6            # 优先 agent 承担的任务占比（0=不优先，1=全给它）
    epic_agent_exclude: list[str] = field(default_factory=lambda: ["qoder"])  # EPIC 并行派工时排除的 agent（额度少）
    # planner 依赖链的执行机：同一 plan 固定一台 Runner，验收后合入的基线才能被下游看到。
    # 留空则按 config.slots 顺序取第一个在线 host（可能选到非主仓所在机器，慎用）。
    # P0-7：它同时是「单一事实仓」所在机器——业务任务未显式指定 runner 时绑定到它。
    exec_host: str = ""
    # P1-1：设计冻结——每轮先产 docs/design/*.md，人工批准后才拆编码任务（v2.1 最大杠杆）
    design_first: bool = True
    # P1-5：禁止平铺提交（批量任务必须走 plan.dispatch）；默认 false 以免破坏手工运维
    require_plan_dispatch: bool = False
    # P1-3：拆解时注入关键文件摘录（除文件树外）
    repo_excerpt_files: int = 5


@dataclass
class ReviewConfig:
    """评审与验收闸门（改进方案 v2.1 P0-4/P0-6/P0-7）。"""

    # P0-6：AI pass 直接采纳（默认关闭）。只对 auto_accept_capabilities 生效，
    # 且要求任务有验收标准、AI 非降级（stub/fallback）——网关挂时绝不能自动放行。
    auto_accept_on_ai_pass: bool = False
    auto_accept_capabilities: list[str] = field(default_factory=lambda: ["doc", "test"])
    # P0-6 前置②：AI 驳回重排上限，超限转人工
    max_requeue: int = 3
    # P0-6 前置①：业务任务必须有 AI verdict 才能 accepted（null verdict 不得进 accepted）
    require_ai_verdict: bool = True
    # P0-7：采纳即把归档 diff 合入执行机主仓并 commit（accepted 不等于落地）
    merge_on_accept: bool = True
    # P0-4：探针任务跑完自动 cancelled，不进评审
    probe_auto_cancel: bool = True
    # P1-6：AI 结构化 verdict 的风险分级策略
    high_risk_force_human: bool = True   # 高风险一律不直通、强制人审
    low_risk_sample_ratio: float = 0.0   # 低风险仍送人工抽样的比例（0=不抽样，全直通）
    # P2-7：PR 工作流——采纳后推分支 + 开 MR，不直接合入主仓（默认关，按项目启用）
    pr_workflow: bool = False
    pr_branch_prefix: str = "afs/"
    pr_target_branch: str = ""           # 空 → 用 project.branch
    pr_ssh_key: str = ""                 # 私有仓 SSH 部署密钥路径（空=用系统默认凭据）
    pr_timeout_seconds: int = 120        # clone/apply/push 单步超时


@dataclass
class NotifyConfig:
    """P2-1 异常上浮：可插拔通知通道（无 webhook 配置时全 no-op）。

    channel：feishu | dingtalk | wecom | generic（通用 JSON webhook）。
    webhook_env 留空时按 channel 取默认环境变量；feishu 兼容旧的 AFS_FEISHU_WEBHOOK。
    """

    enabled: bool = True
    channel: str = "feishu"
    webhook_env: str = ""
    notify_failed: bool = True        # 任务 failed 时推送
    notify_high_risk: bool = True     # AI 判高风险待人工时推送
    timeout_seconds: int = 5

    @property
    def webhook(self) -> str:
        env = self.webhook_env or (
            "AFS_FEISHU_WEBHOOK" if (self.channel or "feishu").lower() == "feishu"
            else "AFS_NOTIFY_WEBHOOK")
        return os.environ.get(env, "")


@dataclass
class AcpConfig:
    """P2-5：ACP（Agent Client Protocol）接入。

    任何实现 ACP 的 agent 只需在这里配置启动命令，Runner 用标准协议驱动，
    不需要为它写新的 CLI 适配器。
    """

    enabled: bool = False
    agent_command: list[str] = field(default_factory=list)  # 如 ["npx","-y","some-acp-agent"]
    protocol_version: int = 1
    auto_approve: bool = True   # 工具权限请求自动选 allow（无人值守）
    cancel_grace_seconds: int = 5


@dataclass
class A2aConfig:
    """P2-5：A2A 服务端（外部 agent 把整件事委托给 AFS）。"""

    enabled: bool = False
    public_base_url: str = ""     # 卡片里的 url 前缀；空=按请求 base_url
    streaming: bool = False       # 二期
    push_notifications: bool = False  # 三期


@dataclass
class DoctorConfig:
    """afsctl doctor 的判定阈值（P0-7：识别空壳 checkout；W7：环境漂移）。"""

    min_tracked_files: int = 50
    # 这些路径必须存在于 runner 的 repo 根，否则判为不完整 checkout（空壳 checkout 靠这条抓出）
    required_paths: list[str] = field(default_factory=lambda: ["backend", "frontend"])
    # W7：期望的 CLI 版本（agent_type -> 版本子串，如 {"codebuddy": "2.189"}）；空=只展示不比对
    expected_cli_versions: dict[str, str] = field(default_factory=dict)


@dataclass
class AFSConfig:
    version: str = "1.1"
    database: DatabaseConfig = field(default_factory=DatabaseConfig)
    supervisors: list[str] = field(default_factory=list)
    workers: list[str] = field(default_factory=list)
    slots: list[SlotConfig] = field(default_factory=list)
    max_slot_per_runner: int = 4
    nas_prefix: str = "Z:\\agent-projects"
    nas_mount_in_container: str = "/mnt/nas/agent-projects"
    git_default_host: str = "http://127.0.0.1"
    default_branch: str = "main"
    lock_timeout_minutes: int = 30
    task_timeout_seconds: int = 1800
    max_concurrent_per_runner: int = 2
    memory_mb_per_agent: int = 4096
    web: WebConfig = field(default_factory=WebConfig)
    runner: RunnerConfig = field(default_factory=RunnerConfig)
    gitlab: GitlabConfig = field(default_factory=GitlabConfig)
    memorix: MemorixConfig = field(default_factory=MemorixConfig)
    openproject: OpenProjectConfig = field(default_factory=OpenProjectConfig)
    llm_gateway: LLMGatewayConfig = field(default_factory=LLMGatewayConfig)  # v1.1 FR-14
    planner: PlannerConfig = field(default_factory=PlannerConfig)  # 拆解 agent 分配策略
    command_policy: CommandPolicyConfig = field(default_factory=CommandPolicyConfig)  # 测试命令白名单
    review: ReviewConfig = field(default_factory=ReviewConfig)  # 评审闸门（P0-4/P0-6/P0-7）
    doctor: DoctorConfig = field(default_factory=DoctorConfig)  # doctor 判定阈值（P0-7）
    notify: NotifyConfig = field(default_factory=NotifyConfig)  # P2-1 异常上浮
    acp: AcpConfig = field(default_factory=AcpConfig)  # P2-5 ACP 接入
    a2a: A2aConfig = field(default_factory=A2aConfig)  # P2-5 A2A 服务端

    def validate(self) -> None:
        """配置断言：协作锁 TTL 必须 <= 主锁 TTL（详设 §5.1.1 铁律 3）。"""
        if self.memorix.enabled and self.memorix.lock_ttl_minutes > self.lock_timeout_minutes:
            raise ValueError(
                "memorix.lock_ttl_minutes must be <= lock_timeout_minutes"
            )

    def roles_of(self, user: str) -> set[str]:
        roles: set[str] = set()
        if user in self.supervisors:
            roles.add("supervisor")
        if user in self.workers:
            roles.add("worker")
        return roles

    def is_supervisor(self, user: str) -> bool:
        return user in self.supervisors

    def slot_host(self, slot_id: str) -> str | None:
        for s in self.slots:
            if s.slot_id == slot_id:
                return s.runner_host
        return None


def load_config(path: str | Path | None = None) -> AFSConfig:
    """从 yaml 加载配置；文件不存在时返回默认配置（便于单测）。"""
    p = Path(path) if path else Path("config.yaml")
    if not p.exists():
        cfg = AFSConfig()
        cfg.validate()
        return cfg

    raw = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    # 注意：dataclass 带 default_factory 的字段没有类属性，hasattr 会漏掉，必须查 __dataclass_fields__
    from dataclasses import fields as _fields

    def _seg(cls, key):
        return cls(**{k: v for k, v in (raw.get(key) or {}).items()
                      if k in cls.__dataclass_fields__})

    db = DatabaseConfig(**{k: v for k, v in (raw.get("database") or {}).items() if hasattr(DatabaseConfig, k)})
    web = WebConfig(**{k: v for k, v in (raw.get("web") or {}).items() if hasattr(WebConfig, k)})
    runner = RunnerConfig(**{k: v for k, v in (raw.get("runner") or {}).items() if hasattr(RunnerConfig, k)})
    gitlab = GitlabConfig(**{k: v for k, v in (raw.get("gitlab") or {}).items() if hasattr(GitlabConfig, k)})
    memorix = MemorixConfig(**{k: v for k, v in (raw.get("memorix") or {}).items() if hasattr(MemorixConfig, k)})
    openproject = _seg(OpenProjectConfig, "openproject")
    llm_gateway = LLMGatewayConfig(**{k: v for k, v in (raw.get("llm_gateway") or {}).items() if hasattr(LLMGatewayConfig, k)})
    # planner 曾用 hasattr 过滤：epic_agent_exclude 是 default_factory 字段，配了会被静默丢弃
    planner = _seg(PlannerConfig, "planner")
    command_policy = _seg(CommandPolicyConfig, "command_policy")
    review = _seg(ReviewConfig, "review")
    doctor = _seg(DoctorConfig, "doctor")
    notify = _seg(NotifyConfig, "notify")
    acp = _seg(AcpConfig, "acp")
    a2a = _seg(A2aConfig, "a2a")
    _slot_keys = {f.name for f in _fields(SlotConfig)}
    slots = [SlotConfig(**{k: v for k, v in s.items() if k in _slot_keys}) for s in raw.get("slots", [])]
    roles = raw.get("roles") or {}
    limits = raw.get("limits") or {}
    cfg = AFSConfig(
        version=str(raw.get("version", "1.1")),
        database=db,
        supervisors=[r["user"] for r in roles.get("supervisors", [])],
        workers=[r["user"] for r in roles.get("workers", [])],
        slots=slots,
        max_slot_per_runner=raw.get("max_slot_per_runner", 4),
        nas_prefix=raw.get("nas_prefix", "Z:\\agent-projects"),
        nas_mount_in_container=raw.get("nas_mount_in_container", "/mnt/nas/agent-projects"),
        git_default_host=raw.get("git_default_host", "http://127.0.0.1"),
        default_branch=raw.get("default_branch", "main"),
        lock_timeout_minutes=raw.get("lock_timeout_minutes", 30),
        task_timeout_seconds=raw.get("task_timeout_seconds", 1800),
        max_concurrent_per_runner=limits.get("max_concurrent_per_runner", 2),
        memory_mb_per_agent=limits.get("memory_mb_per_agent", 4096),
        web=web,
        runner=runner,
        gitlab=gitlab,
        memorix=memorix,
        openproject=openproject,
        llm_gateway=llm_gateway,
        planner=planner,
        command_policy=command_policy,
        review=review,
        doctor=doctor,
        notify=notify,
        acp=acp,
        a2a=a2a,
    )
    cfg.validate()
    return cfg
