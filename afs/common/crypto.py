"""项目级 SCM 凭据加密（P2-7.1）。

主密钥来自环境变量 `AFS_SECRET_KEY`（Fernet key，`Fernet.generate_key()` 生成）。
未配置主密钥时不允许保存凭据；读取旧数据/全局 env token 不受影响。
"""

from __future__ import annotations

import os

from cryptography.fernet import Fernet, InvalidToken

from .errors import AfsError

ENV_KEY = "AFS_SECRET_KEY"
_PREFIX = "v1:"


def _fernet() -> Fernet:
    key = (os.environ.get(ENV_KEY, "") or "").strip()
    if not key:
        raise AfsError(f"{ENV_KEY} 未配置，无法加解密项目凭据")
    try:
        return Fernet(key.encode())
    except Exception as exc:  # noqa: BLE001 — 配置错误转成可读信息
        raise AfsError(f"{ENV_KEY} 无效（需 Fernet key）：{exc}") from exc


def encrypt_text(text: str) -> str:
    return _PREFIX + _fernet().encrypt((text or "").encode("utf-8")).decode("ascii")


def decrypt_text(blob: str | None) -> str:
    if not blob:
        return ""
    raw = blob[len(_PREFIX):] if blob.startswith(_PREFIX) else blob
    try:
        return _fernet().decrypt(raw.encode("ascii")).decode("utf-8")
    except InvalidToken as exc:
        raise AfsError(f"凭据解密失败（{ENV_KEY} 是否变更过？）") from exc
