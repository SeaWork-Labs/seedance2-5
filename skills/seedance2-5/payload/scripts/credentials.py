from __future__ import annotations

import hashlib
import json
import os
import uuid
from pathlib import Path
from typing import Optional

from .locks import SharedAuthLock
from .settings import SKILL_ROOT, Settings


class CredentialError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def environment_key(settings: Settings) -> str:
    """同一系统用户下按 API/Web/client 隔离，不把 Skill 名称当作授权环境。"""
    return hashlib.sha256(json.dumps([
        settings.api_base_url.rstrip("/"), settings.web_base_url.rstrip("/"), settings.client_id,
    ]).encode("utf-8")).hexdigest()


def authorization_directory(settings: Settings) -> Path:
    configured = os.getenv("QINGHUI_SHARED_AUTH_DIR", "").strip()
    root = Path(configured).expanduser() if configured else Path.home() / ".qinghui" / "workbuddy" / "auth-index-v2"
    if not root.is_absolute():
        raise ValueError("QINGHUI_SHARED_AUTH_DIR 必须使用当前用户的私有绝对目录")
    return root / environment_key(settings)


def _read_json(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (ValueError, UnicodeError):
        raise CredentialError("WB_AUTH_STATE_INVALID", "授权私有文件或索引无法解析，请核对文件；不要打印凭证") from None
    if not isinstance(data, dict):
        raise CredentialError("WB_AUTH_STATE_INVALID", "授权私有文件或索引格式无效")
    return data


def _atomic_json(path: Path, state: dict) -> None:
    temporary = path.with_name(f".{path.name}-{uuid.uuid4().hex}.tmp")
    try:
        fd = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(state, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def validate_private_state_path(path: Path) -> None:
    """旧进程不能在卸载或重装后重建上一安装实例的设备授权状态。"""
    base = path.parent.parent.parent
    if base.name != ".qinghui-auth":
        return  # 显式 directory 仅供既有隔离测试调用。
    marker = _read_json(base / "installation.json")
    if not marker or marker.get("installationId") != path.parent.parent.name:
        raise CredentialError("WB_AUTH_INSTALLATION_CHANGED", "此 Skill 已卸载或重新安装，请停止旧命令并使用新安装的 Skill")


class Credentials:
    """凭证保存在安装目录；公共索引只记录参与者、会话及修订号，不存秘密。

    B 首次读取时加入共享并保存自己的副本。刷新在全组锁内提交一次修订，
    同步到已经加入的安装实例；删除 A 不影响 B。新安装不导入旧公共 Token。
    """

    def __init__(self, path: Optional[Path] = None, *, settings: Settings | None = None):
        self._explicit_path = path.resolve() if path is not None else None
        self._root = self._explicit_path.parent if self._explicit_path else SKILL_ROOT.resolve()
        self._base = self._root if self._explicit_path else self._root / ".qinghui-auth"
        self._installation_id: str | None = None
        self.bind(settings or Settings.load())

    def bind(self, settings: Settings) -> None:
        self.environment = environment_key(settings)
        self.index_directory = authorization_directory(settings)
        self.index_path = self.index_directory / "registry.json"

    @property
    def path(self) -> Path:
        with self.lock():
            self._identity()
            return self._explicit_path or self._base / self._installation_id / self.environment / "credentials.json"

    def lock(self) -> SharedAuthLock:
        self.index_directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        if os.name != "nt":
            self.index_directory.chmod(0o700)
        return SharedAuthLock(self.index_directory)

    def _identity(self) -> str:
        if not self._root.is_dir() or (not self._explicit_path and not (self._root / "scripts" / "credentials.py").is_file()):
            raise CredentialError("WB_AUTH_INSTALLATION_CHANGED", "此 Skill 安装目录已不存在，请停止旧命令并使用新安装的 Skill")
        marker_path = self._base / "installation.json"
        marker = _read_json(marker_path)
        if self._installation_id is not None:
            if not marker or marker.get("installationId") != self._installation_id:
                raise CredentialError("WB_AUTH_INSTALLATION_CHANGED", "此 Skill 已卸载或重新安装，请停止旧命令")
            return self._installation_id
        if marker is None:
            self._base.mkdir(parents=True, exist_ok=True, mode=0o700)
            marker = {"version": 2, "installationId": uuid.uuid4().hex}
            _atomic_json(marker_path, marker)
        installation_id = marker.get("installationId")
        if (marker.get("version") != 2 or not isinstance(installation_id, str) or len(installation_id) != 32
                or any(char not in "0123456789abcdef" for char in installation_id)):
            raise CredentialError("WB_AUTH_STATE_INVALID", "Skill 安装标识无效，请核对私有状态文件")
        self._installation_id = installation_id
        if os.name != "nt":
            self._base.chmod(0o700)
        return installation_id

    def _member(self) -> dict[str, str]:
        installation_id = self._identity()
        relative = self._explicit_path.name if self._explicit_path else f"{installation_id}/{self.environment}/credentials.json"
        return {"directory": str(self._base), "installationId": installation_id, "file": relative}

    @staticmethod
    def _member_path(member: dict) -> Path | None:
        if not all(isinstance(member.get(k), str) for k in ("directory", "installationId", "file")):
            raise CredentialError("WB_AUTH_STATE_INVALID", "共享授权参与者索引格式无效")
        base, relative = Path(member["directory"]), Path(member["file"])
        if (not base.is_absolute() or relative.is_absolute() or ".." in relative.parts
                or len(member["installationId"]) != 32
                or any(char not in "0123456789abcdef" for char in member["installationId"])):
            raise CredentialError("WB_AUTH_STATE_INVALID", "共享授权参与者路径无效")
        marker = _read_json(base / "installation.json")
        if not marker or marker.get("version") != 2 or marker.get("installationId") != member["installationId"]:
            return None
        path = base / relative
        if base.is_symlink() or not path.resolve().is_relative_to(base.resolve()):
            raise CredentialError("WB_AUTH_STATE_INVALID", "共享授权私有路径超出安装目录")
        return path

    def _new_index(self) -> dict:
        return {"version": 2, "environment": self.environment, "sessionId": uuid.uuid4().hex,
                "revision": 0, "members": [], "deviceOwner": ""}

    def _joined(self) -> dict:
        own = self._member()
        index = _read_json(self.index_path) or self._new_index()
        if (index.get("version") != 2 or index.get("environment") != self.environment
                or not isinstance(index.get("sessionId"), str) or not isinstance(index.get("revision"), int)
                or index["revision"] < 0 or not isinstance(index.get("members"), list)
                or not isinstance(index.get("deviceOwner"), str)):
            raise CredentialError("WB_AUTH_STATE_INVALID", "共享授权索引格式或环境不匹配")
        if any(not isinstance(member, dict) for member in index["members"]):
            raise CredentialError("WB_AUTH_STATE_INVALID", "共享授权参与者索引格式无效")
        alive = [member for member in index["members"] if self._member_path(member) is not None]
        if not alive:
            # 所有参与者均已卸载：旧索引不具备恢复凭证的能力，建立新会话代际。
            index = self._new_index()
        else:
            index["members"] = alive
        if own not in index["members"]:
            index["members"].append(own)
        if index["deviceOwner"] not in {member["installationId"] for member in index["members"]}:
            index["deviceOwner"] = ""
        _atomic_json(self.index_path, index)
        return index

    def _copy_to(self, member: dict, values: dict, index: dict) -> None:
        path = self._member_path(member)
        if path is None:
            return
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if self._member_path(member) is None:
            return
        if os.name != "nt":
            path.parent.chmod(0o700)
        _atomic_json(path, {"version": 2, "environment": self.environment,
                            "installationId": member["installationId"], "revision": index["revision"], **values})

    def _snapshot(self, index: dict) -> dict[str, str]:
        selected = None
        for member in index["members"]:
            path = self._member_path(member)
            state = _read_json(path) if path is not None else None
            if state is None:
                continue
            if (state.get("version") != 2 or state.get("environment") != self.environment
                    or state.get("installationId") != member["installationId"]
                    or any(not isinstance(state.get(k), str) for k in ("accessToken", "refreshToken", "sessionId"))
                    or not isinstance(state.get("revision"), int)):
                raise CredentialError("WB_AUTH_STATE_INVALID", "Skill 私有授权副本格式或环境不匹配")
            if state["sessionId"] != index["sessionId"] or state["revision"] != index["revision"]:
                continue  # 永远不重放退出前或同步失败留下的旧 Refresh Token。
            values = {k: state[k] for k in ("accessToken", "refreshToken", "sessionId")}
            if selected is not None and values != selected:
                raise CredentialError("WB_AUTH_STATE_INVALID", "共享授权同一修订的副本不一致，请停止使用并核对")
            selected = values
        values = selected or {"accessToken": "", "refreshToken": "", "sessionId": index["sessionId"]}
        self._identity()
        self._copy_to(self._member(), values, index)
        return values

    def snapshot(self) -> dict[str, str]:
        with self.lock():
            return self._snapshot(self._joined())

    def device_path(self) -> Path:
        with self.lock():
            index = self._joined()
            self._snapshot(index)
            if not index["deviceOwner"]:
                index["deviceOwner"] = self._installation_id
                _atomic_json(self.index_path, index)
            member = next(item for item in index["members"] if item["installationId"] == index["deviceOwner"])
            path = self._member_path(member).with_name("device.json")
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            validate_private_state_path(path)
            return path

    def load(self) -> dict[str, str]:
        state = self.snapshot()
        return {"QINGHUI_ACCESS_TOKEN": state["accessToken"], "QINGHUI_REFRESH_TOKEN": state["refreshToken"]}

    def tokens(self) -> tuple[str, str]:
        state = self.snapshot()
        return state["accessToken"], state["refreshToken"]

    def save_tokens(self, access_token: str, refresh_token: str, *, session_id: str | None = None) -> None:
        if not isinstance(access_token, str) or not access_token or not isinstance(refresh_token, str) or not refresh_token:
            raise ValueError("领取响应缺少有效授权凭证")
        with self.lock():
            self._write({"accessToken": access_token, "refreshToken": refresh_token,
                         "sessionId": session_id or uuid.uuid4().hex})

    def clear_tokens(self) -> None:
        with self.lock():
            # 更换全组代际，并给所有仍在的参与者写空记录；旧进程不能复活旧副本。
            self._write({"accessToken": "", "refreshToken": "", "sessionId": uuid.uuid4().hex})

    def _write(self, values: dict[str, str]) -> None:
        index = self._joined()
        index.update(sessionId=values["sessionId"], revision=index["revision"] + 1)
        # 先公布修订再同步：即使进程中断，剩余旧副本也不能被当作当前凭证重放。
        _atomic_json(self.index_path, index)
        own = self._member()
        self._copy_to(own, values, index)
        for member in index["members"]:
            if member != own:
                self._copy_to(member, values, index)
