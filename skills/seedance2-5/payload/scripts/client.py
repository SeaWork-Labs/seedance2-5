from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Optional

import httpx

from .credentials import Credentials
from .settings import Settings


class ApiError(RuntimeError):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        status_code: int = 0,
        data: Optional[dict[str, Any]] = None,
    ):
        super().__init__(message)
        self.code = code
        self.status_code = status_code
        self.data = data or {}


class QinghuiClient:
    def __init__(
        self,
        settings: Settings,
        credentials: Credentials,
        *,
        transport: Optional[httpx.BaseTransport] = None,
    ):
        self.settings = settings
        self.credentials = credentials
        self.credentials.bind(settings)
        self._bound_session: str | None = None
        self.http = httpx.Client(
            timeout=httpx.Timeout(settings.request_timeout_seconds, connect=30),
            follow_redirects=False,
            trust_env=False,
            transport=transport,
        )

    def close(self) -> None:
        self.http.close()

    def _tokens(self) -> tuple[str, str]:
        state = self._credential_snapshot()
        access, refresh = state["accessToken"], state["refreshToken"]
        if not access:
            raise ApiError("WB_AUTH_REQUIRED", "请先运行 --login 登录清绘账号")
        return access, refresh

    def _credential_snapshot(self) -> dict[str, str]:
        state = self.credentials.snapshot()
        session = state["sessionId"]
        if self._bound_session is not None and session != self._bound_session:
            raise ApiError("WB_AUTH_CHANGED", "共享清绘账号已退出或切换，请确认账号后重新执行当前操作")
        if session:
            self._bound_session = session
        return state

    def _refresh(self, refresh_token: str) -> None:
        # 锁内重读：其它 Skill 可能已完成轮换，不能再次提交它使用过的旧 Refresh Token。
        with self.credentials.lock():
            state = self._credential_snapshot()
            current_refresh = state["refreshToken"]
            if not current_refresh or not refresh_token:
                raise ApiError("WB_AUTH_REQUIRED", "清绘授权已失效，请重新运行 --login")
            if current_refresh != refresh_token and state["accessToken"]:
                return
            response = self.http.post(
                self.settings.api_url("workbuddy/oauth/token"),
                json={"grantType": "refresh_token", "clientId": self.settings.client_id,
                      "refreshToken": current_refresh},
                timeout=httpx.Timeout(10, connect=5),
            )
            payload = self._json(response)
            if response.status_code >= 400 or not payload.get("success"):
                raise self._error(response, payload, "清绘授权已失效，请重新登录")
            data = payload.get("data") or {}
            if (not isinstance(data, dict) or not isinstance(data.get("accessToken"), str) or not data["accessToken"]
                    or not isinstance(data.get("refreshToken"), str) or not data["refreshToken"]):
                raise ApiError("WB_INVALID_RESPONSE", "刷新响应缺少有效凭证，保留当前共享授权")
            self.credentials.save_tokens(data["accessToken"], data["refreshToken"],
                                         session_id=state["sessionId"])

    def request(
        self,
        method: str,
        path: str,
        *,
        json_body: Any = None,
        files: Any = None,
        retry_auth: bool = True,
    ) -> dict[str, Any]:
        access, refresh = self._tokens()
        response = self.http.request(
            method,
            self.settings.api_url(path),
            headers={"Authorization": f"Bearer {access}"},
            json=json_body,
            files=files,
        )
        if response.status_code == 401 and retry_auth:
            self._refresh(refresh)
            return self.request(
                method,
                path,
                json_body=json_body,
                files=files,
                retry_auth=False,
            )
        payload = self._json(response)
        if response.status_code >= 400 or payload.get("success") is False:
            raise self._error(response, payload, "清绘请求失败")
        return payload

    def generate_stream(self, body: dict[str, Any], *, retry_auth: bool = True) -> dict[str, Any]:
        """消费文案与资源双步 SSE；只有受控 result 才代表生成完成。"""
        access, refresh = self._tokens()
        with self.http.stream(
            "POST", self.settings.api_url("chat/stream/new/sse"),
            headers={"Authorization": f"Bearer {access}", "Accept": "text/event-stream"},
            json=body,
        ) as response:
            if response.status_code == 401 and retry_auth:
                response.read()
                self._refresh(refresh)
                return self.generate_stream(body, retry_auth=False)
            # Agent 幂等重放可返回原有 JSON/202；鉴权、参数错误也可能是 JSON。
            if response.status_code >= 400 or "text/event-stream" not in response.headers.get("Content-Type", ""):
                response.read()
                payload = self._json(response)
                if response.status_code >= 400 or payload.get("success") is False:
                    raise self._error(response, payload, "清绘生成失败")
                return {**payload, "status_code": response.status_code}
            event, data_lines, result = "", [], None
            for line in response.iter_lines():
                if line:
                    if line.startswith("event:"):
                        event = line[6:].strip()
                    elif line.startswith("data:"):
                        data_lines.append(line[5:].removeprefix(" "))
                    continue
                if event == "done":
                    break
                if event in {"result", "error"}:
                    try:
                        payload = json.loads("\n".join(data_lines))
                    except ValueError as exc:
                        raise ApiError("WB_INVALID_RESPONSE", "清绘 SSE 终态无法解析") from exc
                    if not isinstance(payload, dict):
                        raise ApiError("WB_INVALID_RESPONSE", "清绘 SSE 终态格式不正确")
                    if event == "error" or payload.get("success") is False:
                        raise self._error(response, payload, "清绘生成失败")
                    if payload.get("success") is not True or not isinstance(payload.get("data"), dict):
                        raise ApiError("WB_INVALID_RESPONSE", "清绘 SSE 缺少有效任务结果")
                    result = payload
                # completed 只代表某一步完成；start/ping/delta 不当作最终结果。
                event, data_lines = "", []
            if result is None:
                raise ApiError("WB_RESULT_NOT_READY", "生成连接已结束但未取得最终结果，请按原 taskId 恢复")
            return result

    def download_to(
        self,
        path: str,
        destination: Path,
        *,
        retry_auth: bool = True,
    ) -> dict[str, Any]:
        """通过 WorkBuddy Access Token 流式下载受控结果，避免大文件进入内存。"""
        access, refresh = self._tokens()
        with self.http.stream(
            "GET",
            self.settings.api_url(path),
            headers={"Authorization": f"Bearer {access}"},
            follow_redirects=True,
        ) as response:
            if response.status_code == 401 and retry_auth:
                response.read()
                self._refresh(refresh)
                return self.download_to(path, destination, retry_auth=False)
            if response.status_code >= 400:
                response.read()
                payload = self._json(response)
                raise self._error(response, payload, "清绘结果下载失败")
            partial = destination.with_name(f"{destination.name}.part")
            try:
                with partial.open("wb") as output:
                    for chunk in response.iter_bytes(1024 * 1024):
                        output.write(chunk)
                partial.replace(destination)
            except Exception:
                partial.unlink(missing_ok=True)
                raise
            delivery: dict[str, Any] = {
                f"server{name.title()}Seconds": round(float(milliseconds) / 1000, 4)
                for name, milliseconds in re.findall(
                    r"(manifest|prepare|pack);dur=([0-9.]+)",
                    response.headers.get("Server-Timing", ""),
                )
            }

            media_type = response.headers.get("X-Qinghui-Media-Type", "")
            member = response.headers.get("X-Qinghui-Has-Active-Package", "")
            watermark = response.headers.get("X-Qinghui-Watermark-Applied", "")
            # 老服务或不完整状态不推断会员身份；只接收服务端明确的 0/1。
            if media_type in {"image", "video"} and member in {"0", "1"} and watermark in {"0", "1"}:
                delivery["deliveryPolicy"] = {
                    "mediaType": media_type, "hasActivePackage": member == "1", "watermarkApplied": watermark == "1",
                }
            elif media_type == "audio" and watermark == "0":
                delivery["deliveryPolicy"] = {"mediaType": "audio", "watermarkApplied": False}
            return delivery

    @staticmethod
    def _json(response: httpx.Response) -> dict[str, Any]:
        try:
            payload = response.json()
        except ValueError as exc:
            raise ApiError("WB_INVALID_RESPONSE", "清绘返回了无法解析的响应", status_code=response.status_code) from exc
        if not isinstance(payload, dict):
            raise ApiError("WB_INVALID_RESPONSE", "清绘返回格式不正确", status_code=response.status_code)
        return payload

    @staticmethod
    def _error(response: httpx.Response, payload: dict[str, Any], fallback: str) -> ApiError:
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        detail = payload.get("detail") if isinstance(payload.get("detail"), dict) else {}
        code = str(data.get("errorCode") or detail.get("errorCode") or "WB_REQUEST_FAILED")
        message = str(payload.get("message") or detail.get("message") or fallback)
        return ApiError(code, message, status_code=response.status_code, data=data or detail)

    def me(self) -> dict[str, Any]:
        return self.request("GET", "workbuddy/me").get("data") or {}

    def capabilities(self) -> dict[str, Any]:
        return self.request("GET", "workbuddy/capabilities").get("data") or {}

    def revoke(self) -> None:
        with self.credentials.lock():
            if any(self.credentials.tokens()):
                try:
                    self.request("POST", "workbuddy/oauth/revoke")
                except ApiError as exc:
                    if exc.code not in {"WB_AUTH_REQUIRED", "WB_AUTH_EXPIRED", "WB_AUTH_REVOKED"}:
                        raise
            self.credentials.clear_tokens()
