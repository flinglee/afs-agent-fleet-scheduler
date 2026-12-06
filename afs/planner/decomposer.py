"""目标拆解（v1.1 FR-14.1）：经 llm-gateway 调强模型，把目标拆成 PlanTask[]。

网关不可用时降级为"单任务"兜底（目标原文直接成 1 条任务），保证功能不阻断。
拆的是外部被开发项目的任务（不自举，C-18）。
"""

from __future__ import annotations

import json
import shlex

import httpx

from ..common.config import AFSConfig
from ..common.enums import AgentType


class Decomposer:
    def __init__(self, cfg: AFSConfig) -> None:
        self.cfg = cfg

    def decompose(self, *, title: str, description: str = "",
                  source_wbs: str | None = None, project: str = "default",
                  repo_tree: list[str] | None = None,
                  key_files: list[dict] | None = None,
                  design_path: str | None = None,
                  design_files: list[str] | None = None) -> list[dict]:
        """返回 PlanTask dict 列表。

        字段：{title, prompt, capability, acceptance, agent_type, depends_on, outputs, inputs}
        design_path 非空表示「基于已批准的设计文档二次拆解」（P1-1）。
        """
        gw = self.cfg.llm_gateway
        if gw.enabled:
            # 网关偶发慢/502 时先重试 2 次再降级：实测单次失败会退化成 1 条任务，
            # 丢失并行度与按模块拆分（r7/r8 各轮出现）。重试成本远低于重跑整轮。
            last_exc: Exception | None = None
            for attempt in range(3):
                try:
                    return self._call_gateway(
                        title, description, source_wbs, project,
                        repo_tree=repo_tree, key_files=key_files,
                        design_path=design_path, design_files=design_files)
                except Exception as exc:  # noqa: BLE001
                    last_exc = exc
                    if attempt < 2:
                        import time
                        print(f"[decomposer] gateway attempt {attempt + 1} failed "
                              f"({type(exc).__name__}: {str(exc)[:120]}), retrying", flush=True)
                        time.sleep(3)
            import traceback
            print(f"[decomposer] gateway failed after 3 attempts, fallback to single task: "
                  f"{type(last_exc).__name__}: {str(last_exc)[:200]}\n"
                  f"{traceback.format_exc()[-800:]}", flush=True)
        # 降级：单任务兜底
        return [{
            "title": title, "prompt": (title + ("\n\n" + description if description else "")).strip(),
            "capability": "code", "acceptance": "完成目标并可产出 Diff/报告",
            "agent_type": AgentType.QODER.value, "depends_on": [], "outputs": [], "inputs": [],
            "acceptance_commands": [],
        }]

    def design_task(self, *, title: str, description: str, project: str,
                    plan_id: str, preferred_agent: str = "doubao_api",
                    repo_tree: list[str] | None = None,
                    key_files: list[dict] | None = None) -> dict:
        """P1-1：生成「设计冻结」任务——先出设计文档，人工批准后才拆编码。"""
        path = f"docs/design/{plan_id}.md"
        tree = "\n".join((repo_tree or [])[:200])[:1500]
        excerpts = ""
        for kf in (key_files or [])[:3]:
            excerpts += f"\n--- {kf.get('path')} ---\n{(kf.get('excerpt') or '')[:600]}\n"
        prompt = (
            f"目标：{title}\n项目：{project}\n"
            + (f"补充说明：{description[:1500]}\n" if description else "")
            + (f"\n现有仓库文件（基于它们设计，不要重复发明）：\n{tree}\n" if tree else "")
            + (f"\n关键文件摘录：{excerpts}\n" if excerpts else "")
            + f"""
请产出**设计文档** `{path}`，严格包含以下章节：
## 1. 数据模型
表/字段/关系（若涉及数据库）
## 2. API 契约
接口路径、方法、请求/响应字段
## 3. 文件清单
本次实现会新增/修改的文件（相对路径，逐行列出）
## 4. 任务依赖顺序
按实现顺序编号，标明每个任务依赖前面的哪个任务

另外，在 `progress.md` 的 `## implemented` 章节里**原样复述**「文件清单」和「任务依赖顺序」两节内容（控制面据此二次拆解）。
只写文档，不写业务代码。"""
        )
        return {
            "title": f"设计：{title}",
            "prompt": prompt.strip(),
            "capability": "doc",
            "acceptance": f"- [ ] 产出 {path} 且四章节齐全\n- [ ] progress.md implemented 含文件清单与依赖顺序",
            "agent_type": preferred_agent,
            "depends_on": [],
            "outputs": [path],
            "inputs": [],
        }

    def _call_gateway(self, title: str, description: str,
                      source_wbs: str | None, project: str,
                      repo_tree: list[str] | None = None,
                      key_files: list[dict] | None = None,
                      design_path: str | None = None,
                      design_files: list[str] | None = None) -> list[dict]:
        gw = self.cfg.llm_gateway
        system = (
            "你是技术总体，把目标拆成可派发任务。只输出 JSON 数组，每项含："
            "title, prompt, capability(code|test|doc|ops), acceptance, agent_type, "
            "depends_on(任务序号数组), outputs(该任务会创建/修改的文件路径数组), "
            "inputs(该任务依赖的、由前序任务产出的文件路径数组), "
            "acceptance_commands(数组的数组：完成本任务后应执行的校验命令 argv，"
            "如 [[\"pytest\",\"-q\"]]；只写仓库里真实存在、可独立执行的命令，不确定就 []）。"
            "agent_type 只能是 qoder / qwen_code / codebuddy / doubao_api 四者之一（这是 AFS 已实现的执行后端），不得编造其它值。"
            "最多 8 项，按依赖顺序排列。每项 prompt 控制在 200 字内，避免输出过长导致超时。不要输出其它文字。"
        )
        if design_path:
            system += (f"本计划已有**已批准的设计文档** `{design_path}`，必须按它拆解；"
                       f"每个任务的 prompt 要写明「先读 {design_path} 的对应章节再实现」。")
        # 长方案（用户上传 .md 常几万字）会让网关读超时→502→降级单任务。
        # 本地提取骨架（标题/列表/目标行）压到 ~2500 字符，保住关键信息不靠用户手动摘要。
        desc = description
        if len(desc) > 4000:
            keep = []
            for line in desc.splitlines():
                s = line.strip()
                if not s or len(s) > 300:
                    continue
                # 保留章节标题、列表项、目标/验收/分期行；丢掉大段正文与对标表格
                if (s.startswith("#") or s.startswith("- ") or s.startswith("* ")
                        or (len(s) > 2 and s[0].isdigit() and s[1] in ".、)")
                        or any(k in s for k in ("目标", "验收", "分期", "P0", "P1", "P2", "P3", "缺口", "约束", "边界"))):
                    keep.append(s)
                if sum(len(x) for x in keep) > 2500:
                    break
            compact = "\n".join(keep)[:2500]
            if compact:
                desc = compact + "\n（以上为方案骨架，据此拆解可派发任务）"
        user = f"项目：{project}\n目标：{title}\n描述：{desc}"
        if source_wbs:
            user += f"\nWBS：{source_wbs}"
        # W6：仓库感知——把现有文件清单（限 2KB）给模型，避免它重复发明已存在模块
        if repo_tree:
            tree = "\n".join(repo_tree[:300])[:2000]
            if tree:
                user += ("\n现有仓库文件（请基于它们扩展，outputs 只写真正新增/修改的文件）：\n"
                         + tree)
        # P1-3：关键文件内容摘录（比只有文件名更能避免重复实现）
        if key_files:
            user += "\n关键文件摘录（按现有风格与结构扩展）：\n"
            for kf in key_files[:5]:
                user += f"\n--- {kf.get('path')} ---\n{(kf.get('excerpt') or '')[:800]}\n"
        # P1-1：二次拆解时给出已批准设计文档与设计产出文件清单
        if design_path:
            user += f"\n已批准设计文档：{design_path}（每个任务 prompt 必须引用它的章节）"
        if design_files:
            user += "\n设计文档列出的产出文件：\n" + "\n".join(design_files[:40])
        headers = {"Content-Type": "application/json"}
        if gw.token:
            headers["Authorization"] = f"Bearer {gw.token}"
        resp = httpx.post(
            f"{gw.base_url.rstrip('/')}/v1/chat/completions",
            headers=headers,
            json={
                "model": gw.decompose_model,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                "temperature": 0.2,
            },
            timeout=gw.timeout_seconds,
        )
        resp.raise_for_status()
        content = resp.json()["choices"][0]["message"]["content"]
        items = json.loads(self._strip_fence(content))
        if not isinstance(items, list) or not items:
            raise ValueError("gateway 拆解结果为空")
        # LLM 可能编造 agent_type（如 doc-agent），必须归一化到已注册后端，否则 Runner 领到后崩溃。
        allowed = {AgentType.QODER.value, AgentType.QWEN_CODE.value,
                   AgentType.CODEBUDDY.value, AgentType.DOUBAO.value,
                   AgentType.HERMES.value}
        # 同类可替换组：LLM 倾向把同类任务全塞给一个 agent（如 5 条全 codebuddy），
        # 浪费并行。保留 LLM 第一次判断，同一 agent 第 2 次起换成本组里用得最少的，
        # 不依赖 prompt 求 LLM 自觉（实测它不听）。
        peers = {
            "code": [AgentType.QODER.value, AgentType.HERMES.value,
                     AgentType.CODEBUDDY.value],
            "test": [AgentType.CODEBUDDY.value, AgentType.QODER.value,
                     AgentType.HERMES.value],
            "doc": [AgentType.DOUBAO.value, AgentType.HERMES.value,
                    AgentType.QODER.value],
            "ops": [AgentType.DOUBAO.value, AgentType.HERMES.value,
                    AgentType.CODEBUDDY.value],
        }
        selected = items[:12]
        n = len(selected)
        # 先收集原始 depends_on，统一判断 0-based / 1-based 再归一化。
        # LLM 常填 1-based 任务序号或越界索引，直接传给 topological_order 会 409。
        raw_deps: list[list[int]] = []
        for it in selected:
            ds = []
            for x in (it.get("depends_on") or []):
                try:
                    ds.append(int(x))
                except (TypeError, ValueError):
                    pass
            raw_deps.append(ds)
        all_deps = [d for ds in raw_deps for d in ds]
        one_based = bool(all_deps) and min(all_deps) >= 1 and max(all_deps) <= n
        # 优先 agent 策略（额度变化不写死）：preferred_agent 承担 prefer_ratio 比例的任务，
        # 其余按 LLM 建议 + 同类打散，保留并行度。默认 doubao_api 60%。
        planner_cfg = getattr(self.cfg, "planner", None)
        pref = (getattr(planner_cfg, "preferred_agent", "doubao_api") or "doubao_api").strip().lower()
        if pref not in allowed:
            pref = AgentType.DOUBAO.value
        ratio = float(getattr(planner_cfg, "prefer_ratio", 0.6))
        ratio = max(0.0, min(1.0, ratio))
        target_pref = round(len(selected) * ratio)

        out = []
        used: dict[str, int] = {}
        for idx, it in enumerate(selected):
            at = str(it.get("agent_type", pref)).strip().lower()
            if at not in allowed:
                at = pref
            cap = str(it.get("capability", "code")).strip().lower()
            pref_used = used.get(pref, 0)
            # 1) 优先 agent 未达目标占比：把当前任务指派给它（豆包是通用 CLI，各类都能干）
            if pref_used < target_pref and at != pref:
                at = pref
            # 2) 已达目标占比：优先 agent 不再增加，其余按同类组打散避免扎堆
            elif pref_used >= target_pref and at == pref:
                group = [a for a in peers.get(cap, []) if a in allowed and a != pref]
                if group:
                    at = min(group, key=lambda a: (used.get(a, 0), group.index(a)))
            elif used.get(at, 0) >= 1:
                group = [a for a in peers.get(cap, []) if a in allowed and a != pref]
                if group:
                    alt = min(group, key=lambda a: (used.get(a, 0), group.index(a)))
                    if used.get(alt, 0) < used.get(at, 0):
                        at = alt
            used[at] = used.get(at, 0) + 1
            deps = []
            for d in raw_deps[idx]:
                j = d - 1 if one_based else d
                if 0 <= j < n and j != idx and j not in deps:
                    deps.append(j)
            out.append({
                "title": str(it.get("title", "未命名任务")),
                "prompt": str(it.get("prompt", it.get("title", ""))),
                "capability": str(it.get("capability", "code")),
                "acceptance": str(it.get("acceptance", "")),
                "agent_type": at,
                "depends_on": deps,
                # W6：产出文件清单（去重、去空、统一斜杠），派工时做文件级互斥校验
                "outputs": _normalize_outputs(it.get("outputs")),
                # P1-2：依赖的产物文件（dispatch 前校验 inputs ⊆ 前驱 outputs ∪ 仓库已有）
                "inputs": _normalize_outputs(it.get("inputs")),
                # W5：验收断言命令（argv 数组的数组），Runner 完成后自动执行
                "acceptance_commands": _normalize_commands(it.get("acceptance_commands")),
            })
        return out

    @staticmethod
    def _strip_fence(text: str) -> str:
        t = text.strip()
        if t.startswith("```"):
            t = t.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
        return t


def _normalize_commands(value) -> list[list[str]]:
    """LLM 的 acceptance_commands 归一为 argv 数组的数组；丢弃非法项。

    兼容三种写法：[[...], [...]]、["pytest -q"]、["pytest", "-q"]（后者歧义大，
    按单条命令处理会得到 [pytest, -q] 一条）。最多保留 3 条。
    """
    if not value:
        return []
    raw = [value] if isinstance(value, str) else (value if isinstance(value, list) else [])
    out: list[list[str]] = []
    for item in raw:
        if isinstance(item, str):
            try:
                argv = shlex.split(item)
            except ValueError:
                continue
        elif isinstance(item, list):
            argv = [str(x) for x in item]
        else:
            continue
        argv = [a.strip().strip("'\"") for a in argv if a and a.strip()]
        if not argv or len(argv) > 20 or argv in out:
            continue
        out.append(argv)
        if len(out) >= 3:
            break
    return out


def _normalize_outputs(value) -> list[str]:
    """LLM 的 outputs 可能是字符串/数组/含空格描述，统一为去重后的相对路径列表。"""
    if not value:
        return []
    raw = value if isinstance(value, list) else [value]
    out: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            continue
        p = item.strip().strip("`'\"").replace("\\", "/").lstrip("./")
        if not p or " " in p or p.startswith("/") or ".." in p:
            continue
        if p not in out:
            out.append(p)
    return out[:50]
