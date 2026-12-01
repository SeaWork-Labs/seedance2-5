"""设备码授权短操作与有界监控。生成、上传、SSE 与下载仍走原有 CLI。"""
from __future__ import annotations

from pathlib import Path

import httpx

from . import auth
from .client import ApiError, QinghuiClient
from .credentials import Credentials
from .locks import ThreadOperationBusyError
from .settings import Settings, SKILL_ROOT


def _failed(code: str, message: str) -> dict:
    return {"status": "failed", "errorCode": code, "message": message, "errorMessage": message}


def execute(
    action: str,
    *,
    retry: bool = False,
    state_root: Path | None = None,
    transport: httpx.BaseTransport | None = None,
    settings: Settings | None = None,
    timeout_seconds: float = 600,
    request_id: str = "",
) -> dict:
    """运行授权操作；login-wait 在有界窗口内监控，stdout 由 CLI 统一打印。"""
    root = state_root or SKILL_ROOT
    directory = root / ".auth" if state_root is not None else None
    try:
        settings = settings or Settings.load()
        credentials = Credentials(directory / "credentials.json", settings=settings) if directory is not None else Credentials(settings=settings)
        if retry and action != "login":
            raise ValueError("--login-retry 必须与 --login 一起使用")
        if action == "login":
            return auth.start_login(settings, credentials, directory=directory, retry=retry, transport=transport)
        if action == "login-status":
            return auth.login_status(settings, credentials=credentials, directory=directory, transport=transport)
        if action == "login-wait":
            return auth.wait_for_login(settings, credentials=credentials, directory=directory,
                                       timeout_seconds=timeout_seconds, request_id=request_id,
                                       transport=transport)
        if action == "login-open":
            return auth.reopen_login(settings, directory=directory)
        if action == "login-cancel":
            return auth.cancel_login(settings, directory=directory, transport=transport)

        client = QinghuiClient(settings, credentials, transport=transport)
        try:
            if action == "auth-status":
                return auth.authorization_status(client)
            if action == "logout":
                return auth.logout(settings, credentials, directory=directory, transport=transport)
            raise ValueError("未知授权操作")
        finally:
            client.close()
    except (auth.AuthError, ApiError) as exc:
        return _failed(exc.code, "清绘授权操作未完成，请按错误码处理；保留原请求，勿自动重建授权")
    except ThreadOperationBusyError:
        return _failed("WB_AUTH_BUSY", "同一私有目录已有授权操作，请稍后查询原请求")
    except httpx.HTTPError:
        return _failed("WB_DEVICE_NETWORK_ERROR", "网络暂不可用，保留已有凭证和原授权请求，稍后查询")
    except OSError:
        return _failed("WB_AUTH_LOCAL_IO_ERROR", "私有目录读写失败，请检查权限；不要重新申请授权")
    except (ValueError, TypeError, KeyError):
        return _failed("WB_INVALID_PARAMETER", "授权参数或私有状态无效，请核对当前环境，不打印私有文件")
