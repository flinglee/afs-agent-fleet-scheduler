"""项目路由。"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from ..common.auth import UserSession
from ..common.crypto import encrypt_text
from ..common.errors import ConflictError, NotFoundError
from ..database import get_db
from ..integrations import scm
from ..scheduler.audit import audit
from .deps import current_user, get_state, require_supervisor
from .schemas import ProjectIn, ProjectVO

router = APIRouter(prefix="/api/project", tags=["project"])


def _to_vo(p) -> ProjectVO:
    return ProjectVO(
        name=p.name, root_path=p.root_path, git_url=p.git_url,
        branch=p.branch, gitlab_project_id=p.gitlab_project_id,
        scm_provider=getattr(p, "scm_provider", None),
        scm_api_base=getattr(p, "scm_api_base", None),
        scm_username=getattr(p, "scm_username", None),
        scm_token_set=bool(getattr(p, "scm_token_enc", None)),
        scm_token_hint=getattr(p, "scm_token_hint", None),
        pr_workflow=getattr(p, "pr_workflow", None),
    )


@router.post("/init", response_model=ProjectVO)
def init_project(body: ProjectIn, db: Session = Depends(get_db),
                 user: UserSession = Depends(require_supervisor)) -> ProjectVO:
    pm = get_state().project_manager
    proj = pm.init_project(
        db, name=body.name, root=body.root, git_url=body.git_url, branch=body.branch,
        actor=user.user, create_gitlab_repo=body.create_gitlab_repo, namespace=body.namespace,
    )
    return _to_vo(proj)


@router.get("/list", response_model=list[ProjectVO])
def list_projects(prefix: str | None = None, db: Session = Depends(get_db),
                  user: UserSession = Depends(current_user)) -> list[ProjectVO]:
    return [_to_vo(p) for p in get_state().project_manager.list_projects(db, prefix)]


@router.put("/{name}")
def update_project(name: str, body: dict, db: Session = Depends(get_db),
                   user: UserSession = Depends(require_supervisor)) -> dict:
    p = get_state().project_manager.update(
        db, name, label=body.get("label"), root_path=body.get("root_path"),
        branch=body.get("branch"), actor=user.user)
    return {"name": p.name, "label": p.label, "root_path": p.root_path, "branch": p.branch}


@router.delete("/{name}")
def delete_project(name: str, db: Session = Depends(get_db),
                   user: UserSession = Depends(require_supervisor)) -> dict:
    return get_state().project_manager.delete(db, name, actor=user.user)


@router.put("/{name}/scm", response_model=ProjectVO)
def update_project_scm(name: str, body: dict, db: Session = Depends(get_db),
                       user: UserSession = Depends(require_supervisor)) -> ProjectVO:
    """P2-7.1：保存项目级 SCM 凭据；token 加密入库，只回显末四位。"""
    from ..common.models import Project

    project = db.get(Project, name)
    if not project:
        raise NotFoundError(f"project {name} not found")
    if "provider" in body:
        provider = str(body.get("provider") or "").strip().lower()
        if provider and provider not in scm.ALL_PROVIDERS:
            raise ConflictError(f"未知 SCM 平台：{provider}（可选：{', '.join(scm.ALL_PROVIDERS)}）")
        if provider and provider not in scm.SUPPORTED_PROVIDERS:
            raise ConflictError(f"{provider} 暂未支持（当前支持：{', '.join(scm.SUPPORTED_PROVIDERS)}）")
        project.scm_provider = provider or None
    if "api_base" in body:
        project.scm_api_base = str(body.get("api_base") or "").strip() or None
    if "username" in body:
        project.scm_username = str(body.get("username") or "").strip() or None
    if "pr_workflow" in body:
        raw = body.get("pr_workflow")
        project.pr_workflow = None if raw is None else bool(raw)
    if body.get("clear_token"):
        project.scm_token_enc = None
        project.scm_token_hint = None
    token = str(body.get("token") or "").strip()
    if token:
        project.scm_token_enc = encrypt_text(token)
        project.scm_token_hint = token[-4:]
    db.commit()
    audit(db, "project.scm_updated", actor=user.user, target=name,
          detail=f"provider={project.scm_provider or '-'} token_set={bool(project.scm_token_enc)}")
    return _to_vo(project)


@router.post("/{name}/scm/test")
def test_project_scm(name: str, db: Session = Depends(get_db),
                     user: UserSession = Depends(require_supervisor)) -> dict:
    """测试项目 SCM 凭据：平台 API 可达且仓库可见（不推送）。"""
    from ..common.models import Project

    project = db.get(Project, name)
    if not project:
        raise NotFoundError(f"project {name} not found")
    cred = scm.resolve_credential(get_state().cfg, project)
    if cred is None:
        return {"ok": False, "detail": "未配置 SCM 凭据（项目级或全局 GitLab token）"}
    try:
        out = scm.test_connection(cred, project.git_url or "")
    except Exception as exc:  # noqa: BLE001 — 测试结果回显给页面，不抛 500
        return {"ok": False, "detail": f"{type(exc).__name__}: {str(exc)[:300]}"}
    return {"project": name, **out}
