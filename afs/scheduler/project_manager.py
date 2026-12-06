"""项目管理（详设 §7 / FR-1 / FR-1.5）。

init_project 可选 create_gitlab_repo：调 GitLabClient 建仓后登记；
root 路径走路径校验；目标 repo 的 origin 视角色决定是否可写（C-2）。
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from ..common.config import AFSConfig
from ..common.errors import ConflictError, NotFoundError, ValidationError
from ..common.models import Project
from ..integrations.gitlab_client import GitlabClient
from .audit import audit


class ProjectManager:
    def __init__(self, cfg: AFSConfig) -> None:
        self.cfg = cfg
        self.gitlab = GitlabClient(cfg)

    def init_project(
        self,
        db: Session,
        *,
        name: str,
        root: str,
        git_url: str | None,
        branch: str | None,
        actor: str | None = None,
        create_gitlab_repo: bool = False,
        namespace: str | None = None,
    ) -> Project:
        if db.get(Project, name):
            raise ConflictError(f"project {name} already exists")
        gitlab_id = None
        final_git_url = git_url

        if create_gitlab_repo:
            pid, _ = self.gitlab.create_project(db, path=name, namespace=namespace, actor=actor)
            gitlab_id = pid
            ns = namespace or self.cfg.gitlab.default_namespace
            final_git_url = git_url or f"{self.cfg.git_default_host}/{ns}/{name}.git"

        if not final_git_url:
            raise ValidationError("git_url is required when create_gitlab_repo is false")

        proj = Project(
            name=name, root_path=root, git_url=final_git_url,
            branch=branch or self.cfg.default_branch, gitlab_project_id=gitlab_id,
        )
        db.add(proj)
        db.commit()
        db.refresh(proj)
        audit(db, "project.created", actor=actor, target=name,
              detail=f"gitlab_project_id={gitlab_id}" if gitlab_id else None)
        return proj

    def list_projects(self, db: Session, prefix: str | None = None) -> list[Project]:
        q = db.query(Project)
        if prefix:
            q = q.filter(Project.name.startswith(prefix))
        return q.order_by(Project.name).all()

    def get(self, db: Session, name: str) -> Project:
        proj = db.get(Project, name)
        if not proj:
            raise NotFoundError(f"project {name} not found")
        return proj

    def update(self, db: Session, name: str, *, label: str | None = None,
               root_path: str | None = None, branch: str | None = None,
               actor: str | None = None) -> Project:
        """项目改名/编辑（name 是主键，改名需同步引用，暂只支持 label/显示名与路径/分支编辑）。"""
        proj = self.get(db, name)
        if label is not None:
            proj.label = label
        if root_path is not None:
            proj.root_path = root_path
        if branch is not None:
            proj.branch = branch
        db.commit()
        audit(db, "project.updated", actor=actor, target=name,
              detail=f"label={label}" if label else None)
        return proj

    def delete(self, db: Session, name: str, actor: str | None = None) -> dict:
        from ..common.models import Task
        proj = self.get(db, name)
        active = db.query(Task).filter(Task.project == name,
                                       Task.state.in_(["queued", "running", "review", "review_ai", "review_human"])).count()
        if active:
            raise ConflictError(f"project {name} has {active} active task(s)")
        db.delete(proj)
        db.commit()
        audit(db, "project.deleted", actor=actor, target=name)
        return {"name": name, "deleted": True}
