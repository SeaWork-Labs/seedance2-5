"""统一设备码授权：短命令申请与取消，有界监控领取；不监听 localhost。"""
from __future__ import annotations

import hashlib
from functools import wraps
import json
import math
import os
from pathlib import Path
import re
import sys
import time
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx

from .client import ApiError, QinghuiClient
from .credentials import Credentials, authorization_directory, environment_key, validate_private_state_path
from .locks import ThreadOperationLock
from .settings import Settings


ACTIVE = {"awaiting_authorization"}
TERMINAL = {"failed", "expired", "canceled", "denied"}
DEVICE_GRANT_TYPE = "urn:ietf:params:oauth:grant-type:device_code"


class AuthError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _request_id(state: dict) -> str:
    """与后端 grant_id 相同的非凭证摘要，仅用于跨端定位，不暴露私有设备码。"""
    code = state.get("deviceCode")
    return hashlib.sha256(code.encode("utf-8")).hexdigest()[:40] if code else state.get("requestId", "")


def _diagnostic(event: str, *, status: str = "", request_id: str = "",
                error_code: str = "", exception_type: str = "") -> None:
    """stderr 只写白名单诊断字段；stdout 仍保留单个业务 JSON。

    不接受完整状态/异常对象，防止后续把 Token、短码、授权链接或 HTTP 请求体带入日志。
    """
    entry = {"stage": "device_authorization", "event": event}
    if status:
        entry["status"] = status
    if re.fullmatch(r"[0-9a-f]{40}", request_id):
        entry["requestId"] = request_id
    if error_code:
        entry["errorCode"] = error_code if re.fullmatch(r"WB_[A-Z0-9_]{1,80}", error_code) else "WB_REQUEST_FAILED"
    if exception_type:
        entry["exceptionType"] = exception_type
    print(json.dumps(entry, ensure_ascii=False), file=sys.stderr, flush=True)


def _path(settings: Settings, directory: Path | None = None) -> Path:
    return directory / "device.json" if directory is not None else Credentials(settings=settings).device_path()


def _operation_directory(settings: Settings, directory: Path | None = None) -> Path:
    # 锁不含凭证，放公共索引目录；避免安装实例/环境目录叠加哈希锁名超过 Windows 路径限制。
    return directory if directory is not None else authorization_directory(settings)


def _serialized_auth(operation):
    """短授权操作与刷新/退出共用一把锁，长时间等待不占用它。"""
    @wraps(operation)
    def run(settings, *args, **kwargs):
        credentials = kwargs.get("credentials")
        if args and operation.__name__ in {"start_login", "logout"}:
            credentials = args[0]
        directory = kwargs.get("directory")
        credentials = credentials or Credentials(
            directory / "credentials.json" if directory is not None else None, settings=settings)
        credentials.bind(settings)
        if operation.__name__ == "login_status":
            kwargs["credentials"] = credentials
        with credentials.lock():
            return operation(settings, *args, **kwargs)
    return run


def _save(path: Path, state: dict) -> None:
    # 临时文件完成后再原子替换；POSIX 上目录/文件分别限为 700/600，避免半写入和旁读。
    validate_private_state_path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        path.parent.chmod(0o700)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    if os.name != "nt":
        temporary.chmod(0o600)
    for attempt in range(5):
        try:
            os.replace(temporary, path)
            return
        except PermissionError:
            if attempt == 4:
                raise
            time.sleep(0.02)


def _read(path: Path) -> dict | None:
    validate_private_state_path(path)
    for attempt in range(5):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except PermissionError:
            if attempt == 4:
                raise
            time.sleep(0.02)
        except (ValueError, TypeError):
            raise AuthError("WB_AUTH_STATE_INVALID", "私有授权状态无法读取，请联系维护人员核对") from None


def _environment(settings: Settings) -> str:
    return environment_key(settings)


def _checked(settings: Settings, path: Path, expected_request_id: str = "") -> dict | None:
    state = _read(path)
    if state and state.get("environment") != _environment(settings):
        raise AuthError("WB_AUTH_ENVIRONMENT_MISMATCH", "授权环境已改变，请恢复原配置并结束旧授权后再切换")
    # 监控固定跟踪展示给用户的那一次授权；旧请求终止后不能悄悄领取另一请求。
    # 为旧版仍有效的设备状态补齐非凭证标识，后续保存/取消时一并保留。
    if state and state.get("deviceCode"):
        state["requestId"] = _request_id(state)
    if expected_request_id and _request_id(state or {}) != expected_request_id:
        raise AuthError("WB_AUTH_REQUEST_CHANGED", "授权请求已变更，请停止旧监控并按用户当前意图处理")
    if state and state["status"] in ACTIVE and time.time() >= state["expiresAt"]:
        request_id = _request_id(state)
        state.update(status="expired", errorCode="WB_DEVICE_EXPIRED", message="设备授权已过期，请明确重试")
        state.pop("deviceCode", None)
        _save(path, state)
        _diagnostic("expired", status="expired", request_id=request_id, error_code="WB_DEVICE_EXPIRED")
    return state


def _public(state: dict | None) -> dict:
    # 展示链接和 userCode 属于当前用户交互；deviceCode 与环境指纹永远不在 stdout 返回。
    if state is None:
        return {"status": "login_required", "message": "尚未开始设备码授权"}
    result = {key: state[key] for key in ("status", "requestId", "userCode", "startedAt", "expiresAt", "interval", "message", "errorCode") if key in state}
    if state["status"] in ACTIVE:
        result["retryAfterSeconds"] = max(0, math.ceil(state.get("nextPollAt", 0) - time.time()))
        result["action"] = {"type": "open_url", "url": state["authorizeUrl"], "statusCommand": "--login-status"}
        request_id = _request_id(state)
        result["action"]["waitCommand"] = f"--login-wait --login-request-id {request_id}"
        result["message"] = state.get("message") or "请打开清绘链接，核对短码并由本人登录确认；当前任务将监控授权，无需回复完成"
    if state["status"] in TERMINAL:
        result["recovery"] = {"requiresUserRetry": True, "command": "--login --login-retry", "oldLinkValid": False}
        if result.get("message"):
            result["errorMessage"] = result["message"]
    return result


def authorization_status(client) -> dict:
    """先验证/刷新已有授权；网络错误不能被当成账号失效，从而自动申请另一笔授权。"""
    access, refresh = client.credentials.tokens()
    if not access and not refresh:
        return {"status": "login_required", "message": "需要首次登录授权"}
    previous_timeout = client.http.timeout
    client.http.timeout = httpx.Timeout(10, connect=5)
    try:
        if not access:
            client._refresh(refresh)
        client.request("GET", "workbuddy/me")
    except ApiError as exc:
        if exc.code in {"WB_AUTH_REQUIRED", "WB_AUTH_EXPIRED", "WB_AUTH_REVOKED"}:
            return {"status": "login_required", "message": "Skill 授权需要重新登录"}
        raise
    except httpx.HTTPError:
        raise AuthError("WB_DEVICE_NETWORK_ERROR", "清绘暂时连接失败，请稍后检查已有授权，不要重新发起登录") from None
    finally:
        client.http.timeout = previous_timeout
    return {"status": "authorized", "message": "已有共享清绘授权可用，无需重新连接"}


def _request(settings: Settings, path: str, body: dict, transport=None) -> dict:
    # 授权操作使用短超时且不跟随重定向；真实生成继续使用 QinghuiClient 原有长请求策略。
    try:
        with httpx.Client(timeout=httpx.Timeout(10, connect=5), follow_redirects=False,
                          trust_env=False, transport=transport) as client:
            response = client.post(settings.api_url(path), json=body)
    except httpx.HTTPError:
        raise AuthError("WB_DEVICE_NETWORK_ERROR", "设备授权网络暂不可用，请稍后查询原请求") from None
    if response.status_code in {404, 405}:
        raise AuthError("WB_DEVICE_NOT_SUPPORTED", "当前清绘服务尚未支持设备码授权，请先部署配套后端与网页")
    payload = QinghuiClient._json(response)
    if response.status_code >= 400 or payload.get("success") is not True:
        raise QinghuiClient._error(response, payload, "设备授权请求失败")
    data = payload.get("data")
    if not isinstance(data, dict):
        raise AuthError("WB_INVALID_RESPONSE", "设备授权响应格式无效")
    return data


@_serialized_auth
def start_login(settings: Settings, credentials: Credentials, *, directory: Path | None = None,
                retry: bool = False, transport=None) -> dict:
    """先复用凭证，再以进程间文件锁保护短期请求，普通重复调用不会新建授权。"""
    client = QinghuiClient(settings, credentials, transport=transport)
    try:
        existing = authorization_status(client)
        if existing["status"] == "authorized":
            _diagnostic("credentials_reused", status="authorized")
            return existing
    finally:
        client.close()
    path = _path(settings, directory)
    with ThreadOperationLock(_operation_directory(settings, directory), "device-authorization", wait_seconds=2, stale_seconds=60):
        state = _checked(settings, path)
        if state and (state["status"] in ACTIVE or (state["status"] in TERMINAL and not retry)):
            _diagnostic("request_reused", status=state["status"], request_id=_request_id(state))
            return _public(state)
        def failed_start(code, message):
            failed = {"status": "failed", "environment": _environment(settings), "startedAt": time.time(),
                      "errorCode": code, "message": message}
            _save(path, failed)
            _diagnostic("start_failed", status="failed", error_code=code)
            return _public(failed)
        try:
            data = _request(settings, "workbuddy/oauth/device/code", {"clientId": settings.client_id}, transport)
        except (ApiError, AuthError) as exc:
            return failed_start(exc.code, str(exc))
        try:
            private_code, user_code = data["deviceCode"], data["userCode"]
            expires_in, interval = int(data["expiresIn"]), int(data["interval"])
            url = urlsplit(data["verificationUriComplete"])
            expected = urlsplit(settings.web_base_url)
            # 链接必须属于当前配置的清绘 Web 根域，防止把用户引到非预期站点登录。
            if (not isinstance(private_code, str) or not 32 <= len(private_code) <= 128
                    or not isinstance(user_code, str) or not user_code or expires_in <= 0 or interval <= 0
                    or (url.scheme, url.netloc) != (expected.scheme, expected.netloc)
                    or url.path != "/workbuddy/device" or url.fragment):
                raise ValueError()
        except (KeyError, TypeError, ValueError):
            return failed_start("WB_INVALID_RESPONSE", "设备授权链接或有效期无效，请联系维护人员核对环境")
        query = dict(parse_qsl(url.query, keep_blank_values=True))
        if query.get("user_code") != user_code:
            return failed_start("WB_INVALID_RESPONSE", "授权链接与短码不一致")
        if settings.invite_code:
            # 运营来源仅进入网页 URL，不混入设备授权身份或 Token 请求。
            query["invite_ucode"] = settings.invite_code
        now = time.time()
        state = {"status": "awaiting_authorization", "environment": _environment(settings),
                 "deviceCode": private_code, "userCode": user_code,
                 "authorizeUrl": urlunsplit((url.scheme, url.netloc, url.path, urlencode(query), "")),
                 "startedAt": now, "expiresAt": now + expires_in, "interval": interval,
                 "nextPollAt": now + interval}
        state["requestId"] = _request_id(state)
        _save(path, state)
        _diagnostic("request_started", status=state["status"], request_id=_request_id(state))
        return _public(state)


@_serialized_auth
def login_status(settings: Settings, *, credentials: Credentials | None = None,
                 directory: Path | None = None, transport=None,
                 expected_request_id: str = "") -> dict:
    """每次至多查询一次；间隔内直接返回，领取后的保存失败仍保留同一码恢复能力。"""
    credentials = credentials or Credentials(settings=settings)
    path = _path(settings, directory)
    with ThreadOperationLock(_operation_directory(settings, directory), "device-authorization", wait_seconds=2, stale_seconds=60):
        state = _checked(settings, path, expected_request_id)
        if state and state["status"] == "authorized" and not any(credentials.tokens()):
            return {"status": "login_required", "message": "当前环境的凭证未保留，请重新连接清绘"}
        if not state or state["status"] not in ACTIVE:
            return _public(state)
        if time.time() < state["nextPollAt"]:
            return _public(state)
        # 先保存下一次查询时间，进程中断后也不会形成紧密轮询。
        state["nextPollAt"] = time.time() + state["interval"]
        _save(path, state)
        request_id = _request_id(state)
        try:
            data = _request(settings, "workbuddy/oauth/token",
                            {"grantType": DEVICE_GRANT_TYPE, "clientId": settings.client_id,
                             "deviceCode": state["deviceCode"]}, transport)
        except (ApiError, AuthError) as exc:
            code = exc.code
            details = getattr(exc, "data", {})
            if code in {"WB_DEVICE_PENDING", "WB_DEVICE_SLOW_DOWN"}:
                state["interval"] = max(state["interval"], int(details.get("interval") or state["interval"]))
                state["nextPollAt"] = time.time() + state["interval"]
                state.pop("errorCode", None)
                state["message"] = "等待用户本人在清绘页面确认"
                if code == "WB_DEVICE_SLOW_DOWN":
                    _diagnostic("poll_slow_down", status=state["status"], request_id=request_id, error_code=code)
            elif code == "WB_DEVICE_NETWORK_ERROR" or getattr(exc, "status_code", 0) in {429, 500, 502, 503, 504}:
                state.update(errorCode=code, message="授权查询暂不可用，请稍后查询原请求，不重新申请")
                _diagnostic("poll_retryable_error", status=state["status"], request_id=request_id, error_code=code)
            else:
                terminal = {"WB_DEVICE_DENIED": "denied", "WB_DEVICE_CANCELED": "canceled", "WB_DEVICE_EXPIRED": "expired"}
                state.update(status=terminal.get(code, "failed"), errorCode=code, message=str(exc))
                state.pop("deviceCode", None)
            _save(path, state)
            if state["status"] in TERMINAL:
                _diagnostic("request_finished", status=state["status"], request_id=request_id, error_code=code)
            return _public(state)
        access, refresh = data.get("accessToken"), data.get("refreshToken")
        if not isinstance(access, str) or not access or not isinstance(refresh, str) or not refresh:
            raise AuthError("WB_INVALID_RESPONSE", "领取响应缺少有效凭证，请稍后查询原授权")
        # 必须先成功保存凭证。写入失败仍保留私有设备码，后续可从同一请求恢复。
        try:
            credentials.save_tokens(access, refresh)
        except OSError as exc:
            _diagnostic("credential_save_failed", status=state["status"], request_id=request_id,
                        error_code="WB_AUTH_CREDENTIAL_SAVE_FAILED", exception_type=type(exc).__name__)
            raise AuthError("WB_AUTH_CREDENTIAL_SAVE_FAILED", "凭证保存失败，原授权仍可恢复；请检查私有目录写入权限后查询原请求，不要重新申请") from None
        state.update(status="authorized", message="清绘账号连接成功")
        state.pop("errorCode", None)
        state.pop("deviceCode", None)
        _save(path, state)
        _diagnostic("credentials_saved", status="authorized", request_id=request_id)
        return _public(state)


def wait_for_login(settings: Settings, *, credentials: Credentials | None = None,
                   directory: Path | None = None, timeout_seconds: float = 600,
                   request_id: str = "", transport=None) -> dict:
    """在宿主可跟踪的长命令中领取原授权，不创建请求、开浏览器或执行生成。

    复用单次查询的节流、恢复及私有保存机制。等待时不持有查询/取消锁，用户可以
    在另一个短命令中取消；最多每秒重读一次本地状态，HTTP 查询仍遵守服务端间隔。
    此进程本身不能唤醒已经结束的模型轮次，宿主必须继续等待并读取它的最终 JSON。
    """
    duration = float(timeout_seconds)
    if not math.isfinite(duration) or not 1 <= duration <= 600:
        raise AuthError("WB_INVALID_PARAMETER", "授权监控时长必须在 1 到 600 秒之间")
    if request_id and not re.fullmatch(r"[0-9a-f]{40}", request_id):
        raise AuthError("WB_INVALID_PARAMETER", "授权监控标识格式无效")
    credentials = credentials or Credentials(settings=settings)
    credentials.bind(settings)
    path = _path(settings, directory)
    started = time.monotonic()
    deadline = started + duration

    def finished(result: dict) -> dict:
        result = {**result, "waitedSeconds": round(time.monotonic() - started, 3)}
        _diagnostic("wait_finished", status=result["status"], request_id=request_id,
                    error_code=result.get("errorCode", ""))
        return result

    # 与单次领取/取消使用不同的锁；只防止同一私有目录重复启动监控。
    with ThreadOperationLock(_operation_directory(settings, directory), "device-authorization-monitor",
                             wait_seconds=1, stale_seconds=duration + 30):
        with credentials.lock(), ThreadOperationLock(_operation_directory(settings, directory), "device-authorization", wait_seconds=2, stale_seconds=60):
            initial = _checked(settings, path, request_id)
            request_id = request_id or _request_id(initial or {})
        _diagnostic("wait_started", status=(initial or {}).get("status", "login_required"), request_id=request_id)
        while True:
            if time.monotonic() >= deadline:
                # 窗口耗尽只读本地状态，不再发 HTTP；原请求不取消、不续期、不换码。
                with credentials.lock(), ThreadOperationLock(_operation_directory(settings, directory), "device-authorization", wait_seconds=2, stale_seconds=60):
                    current = _checked(settings, path, request_id)
                    result = _public(current)
                    if result["status"] == "authorized" and not any(credentials.tokens()):
                        result = {"status": "login_required", "message": "当前环境的凭证未保留，请重新连接清绘"}
                if result["status"] in ACTIVE:
                    result.update(waitTimedOut=True, message="本次监控窗口结束，原授权仍按原有效期保留；任务应继续监控同一请求")
                return finished(result)
            result = login_status(settings, credentials=credentials, directory=directory,
                                  transport=transport, expected_request_id=request_id)
            if result["status"] not in ACTIVE:
                return finished(result)
            remaining = deadline - time.monotonic()
            if remaining > 0:
                # 本地一秒检查保证取消及时被发现；不绕过 login_status 的 nextPollAt。
                delay = max(0.1, float(result.get("retryAfterSeconds") or result.get("interval") or 1))
                time.sleep(min(1.0, delay, remaining))


@_serialized_auth
def reopen_login(settings: Settings, *, directory: Path | None = None) -> dict:
    # 仅重新展示仍有效的同一码，不自动打开浏览器或重新申请。
    state = _checked(settings, _path(settings, directory))
    if not state or state["status"] not in ACTIVE:
        raise AuthError("WB_AUTH_NOT_WAITING", "没有可继续的设备授权，请先查询状态")
    return _public(state)


@_serialized_auth
def cancel_login(settings: Settings, *, directory: Path | None = None, transport=None) -> dict:
    """先确认服务端取消成功，再清本地私有设备码；取消与 revoke 现有登录是两件事。"""
    path = _path(settings, directory)
    with ThreadOperationLock(_operation_directory(settings, directory), "device-authorization", wait_seconds=2, stale_seconds=60):
        state = _checked(settings, path)
        if not state or state["status"] not in ACTIVE:
            return _public(state)
        request_id = _request_id(state)
        try:
            data = _request(settings, "workbuddy/oauth/device/cancel",
                            {"clientId": settings.client_id, "deviceCode": state["deviceCode"]}, transport)
        except (ApiError, AuthError) as exc:
            _diagnostic("cancel_failed", status=state["status"], request_id=request_id, error_code=exc.code)
            raise
        if data.get("status") == "consumed":
            return {**_public(state), "message": "凭证已签发，请查询原请求领取，再决定是否退出登录"}
        if data.get("status") not in {"canceled", "denied"}:
            raise AuthError("WB_INVALID_RESPONSE", "取消结果不明确，请查询原请求")
        state.update(status=data["status"], message="已结束本次设备授权等待；已有登录凭证未撤销")
        state.pop("deviceCode", None)
        _save(path, state)
        _diagnostic("request_finished", status=state["status"], request_id=request_id)
        return _public(state)


@_serialized_auth
def logout(settings: Settings, credentials: Credentials, *, directory: Path | None = None,
           transport=None) -> dict:
    """取消未完成授权并撤销共享登录；其它 Skill 随即读取到退出状态。"""
    pending = cancel_login(settings, directory=directory, transport=transport)
    if pending.get("status") == "awaiting_authorization":
        return pending
    client = QinghuiClient(settings, credentials, transport=transport)
    try:
        client.http.timeout = httpx.Timeout(10, connect=5)
        client.revoke()
    finally:
        client.close()
    state = {"status": "logged_out", "environment": _environment(settings),
             "message": "已退出当前环境所有支持共享授权的清绘 WorkBuddy Skill"}
    _save(_path(settings, directory), state)
    return _public(state)


if __name__ == "__main__":
    print(json.dumps({"status": "failed", "errorCode": "WB_AUTH_INTERNAL_COMMAND",
                      "errorMessage": "请使用公开的 --login / --login-status 命令，不直接运行内部授权模块"}, ensure_ascii=False))
    raise SystemExit(1)
