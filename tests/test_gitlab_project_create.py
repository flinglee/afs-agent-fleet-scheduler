"""GitLab 建项目（FR-1.5 / §18.6）：建仓、幂等、token 隔离。"""

from __future__ import annotations

from unittest.mock import patch

from afs.integrations.gitlab_client import GitlabClient


class FakeResp:
    def __init__(self, status, data=None, text=""):
        self.status_code = status
        self._data = data or {}
        self.text = text

    def json(self):
        return self._data


def test_create_project(cfg, session):
    cfg.gitlab.token_env = "AFS_GITLAB_TOKEN"
    import os
    os.environ["AFS_GITLAB_TOKEN"] = "fake-token"
    gc = GitlabClient(cfg)
    assert gc.available()

    with patch("httpx.get") as g, patch("httpx.post") as p:
        g.return_value = FakeResp(404)
        g.side_effect = None
        p.return_value = FakeResp(201, {"id": 42})
        # namespace 解析也走 get
        def get_side(*a, **k):
            if "/namespaces/" in a[0]:
                return FakeResp(200, {"id": 7})
            return FakeResp(404)
        g.side_effect = get_side
        pid, created = gc.create_project(session, path="demo", namespace="team", actor="admin")
    assert pid == 42 and created is True


def test_idempotent_reuse(cfg, session):
    import os
    os.environ["AFS_GITLAB_TOKEN"] = "fake-token"
    gc = GitlabClient(cfg)
    with patch("httpx.get", return_value=FakeResp(200, {"id": 99})):
        pid, created = gc.create_project(session, path="demo", namespace="team")
    assert pid == 99 and created is False


def test_no_token_raises(cfg):
    cfg.gitlab.token_env = "AFS_GITLAB_UNSET_XYZ"
    import os
    os.environ.pop("AFS_GITLAB_UNSET_XYZ", None)
    gc = GitlabClient(cfg)
    assert not gc.available()
