"""被开发项目的 worktree 管理（详设 §5.4 / C-2）。

- 从项目 repo 建 worktree（base_commit 固定，避免多轮 diff 累积）；
- 工人 worktree 移除/禁用可写 origin（从凭证层阻断 push）；
- 导出 git diff（--binary，base 为派发时记录的 commit）；
- 解析 git root 供 C-17 身份判定。
"""

from __future__ import annotations

import subprocess
from pathlib import Path


def _git(args: list[str], cwd: Path) -> subprocess.CompletedProcess:
    # Windows 默认 gbk 解码 git 的 UTF-8 输出会崩（中文路径/提交信息），强制 utf-8+replace。
    # safe.directory=* 仅对本次调用生效（不改全局配置）：nssm 服务以 SYSTEM 运行时，
    # 访问用户创建的 repo 会触发 git 的 dubious ownership 保护，导致任务卡 running。
    return subprocess.run(["git", "-c", "safe.directory=*", *args], cwd=str(cwd),
                          capture_output=True, text=True, encoding="utf-8", errors="replace")


def git_root(path: str | Path) -> Path:
    r = _git(["rev-parse", "--show-toplevel"], Path(path))
    if r.returncode != 0:
        raise RuntimeError(f"not a git repo: {path}: {r.stderr.strip()}")
    return Path(r.stdout.strip())


def base_commit(repo_root: str | Path, branch: str) -> str:
    r = _git(["rev-parse", branch], Path(repo_root))
    if r.returncode != 0:
        raise RuntimeError(f"cannot resolve {branch}: {r.stderr.strip()}")
    return r.stdout.strip()


def create_worktree(repo_root: str | Path, worktree_path: str | Path, branch_point: str,
                    *, worker: bool = True) -> Path:
    repo = Path(repo_root)
    wt = Path(worktree_path)
    wt.parent.mkdir(parents=True, exist_ok=True)
    branch = f"afs-{Path(worktree_path).name}"

    # 自愈：任务重试/requeue 会留下同名分支或 worktree，Runner 自己清理，不依赖人工干预。
    _git(["worktree", "prune"], repo)
    if wt.exists():
        r = _git(["worktree", "remove", "--force", str(wt)], repo)
        # 目录存在但已不是有效 worktree（如被 prune 过的孤儿目录）时，
        # git worktree remove 会失败，需强制删目录，否则 worktree add 因目录非空失败。
        if r.returncode != 0 and wt.exists():
            import shutil
            shutil.rmtree(wt, ignore_errors=True)
    # 分支已存在且无活跃 worktree → 删除旧分支（测试/重试残留的临时分支，非业务分支）
    listed = _git(["worktree", "list", "--porcelain"], repo)
    active_branches = set()
    for line in listed.stdout.splitlines():
        if line.startswith("branch "):
            active_branches.add(line[len("branch "):].strip().removeprefix("refs/heads/"))
    if branch not in active_branches:
        exists = _git(["show-ref", "--verify", "--quiet", f"refs/heads/{branch}"], repo)
        if exists.returncode == 0:
            _git(["branch", "-D", branch], repo)

    r = _git(["worktree", "add", "-b", branch, str(wt), branch_point], repo)
    if r.returncode != 0:
        raise RuntimeError(f"git worktree add failed: {r.stderr.strip()}")
    if worker:
        # 工人 worktree 禁用 origin，阻断 push（C-2）
        _git(["remote", "remove", "origin"], wt)
    return wt


def remove_worktree(repo_root: str | Path, worktree_path: str | Path) -> None:
    _git(["worktree", "remove", "--force", str(worktree_path)], Path(repo_root))


def export_diff(worktree_path: str | Path, base: str, out_path: str | Path) -> Path:
    wt = Path(worktree_path)
    r = _git(["diff", "--binary", base], wt)
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(r.stdout, encoding="utf-8")
    return out


def archive_deliverables(worktree_path: str | Path, base: str, archive_root: str | Path,
                         task_id: str) -> dict:
    """把 agent 的产出归档到持久目录（worktree 随后会被删）。

    归档内容：① git diff（--binary）② 变更文件原件（新增/修改的，按 diff --name-only）
    ③ progress.md 报告。返回清单 JSON（供评审页展示）。
    """
    import json
    import shutil

    wt = Path(worktree_path)
    root = Path(archive_root) / task_id
    root.mkdir(parents=True, exist_ok=True)

    # 1) 先收集 untracked 文件列表（agent 新建的，往往是主要产出）
    untracked = _git(["ls-files", "--others", "--exclude-standard"], wt).stdout.splitlines()

    # 2) diff：intent-to-add 让新文件也出现在 diff 里（否则只有已跟踪文件的改动）
    _git(["add", "-N", "."], wt)
    r = _git(["diff", "--binary", base], wt)
    (root / f"{task_id}.diff").write_text(r.stdout, encoding="utf-8")

    # 3) 变更文件 = diff 中已跟踪改动 + untracked 新文件（去重保序）
    names = list(dict.fromkeys(
        _git(["diff", "--name-only", base], wt).stdout.splitlines() + untracked))
    saved = []
    for rel in names:
        rel = rel.strip()
        if not rel or ".." in rel or rel.startswith("/"):
            continue
        src = wt / rel
        if not src.is_file():
            continue
        dst = root / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        try:
            shutil.copy2(src, dst)
            saved.append(rel)
        except Exception:
            pass

    # 3) progress.md 报告
    for report in (wt / "progress.md", wt / ".afs-logs" / "progress.md"):
        if report.is_file():
            try:
                shutil.copy2(report, root / "progress.md")
                break
            except Exception:
                pass

    manifest = {"task_id": task_id, "base": base, "files": saved,
                "diff": f"{task_id}.diff", "count": len(saved)}
    (root / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest
