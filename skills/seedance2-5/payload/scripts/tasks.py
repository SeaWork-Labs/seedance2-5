from __future__ import annotations

import time
from typing import Any

from .client import ApiError, QinghuiClient


TERMINAL = {"succeeded", "failed", "canceled"}


def get_task(client: QinghuiClient, task_id: str) -> dict[str, Any]:
    return client.request("GET", f"workbuddy/tasks/{task_id}").get("data") or {}


def get_result(client: QinghuiClient, task_id: str) -> dict[str, Any]:
    return client.request("GET", f"workbuddy/tasks/{task_id}/result").get("data") or {}


def wait_for_task(client: QinghuiClient, task_id: str) -> dict[str, Any]:
    while True:
        task = get_task(client, task_id)
        status = str(task.get("status") or "")
        if status in TERMINAL:
            if status == "succeeded":
                return get_result(client, task_id)
            raise ApiError(
                str(task.get("errorCode") or "WB_GENERATION_FAILED"),
                str(task.get("errorMessage") or f"任务终态：{status}"),
            )
        time.sleep(client.settings.poll_interval_seconds)


def cancel_task(client: QinghuiClient, task_id: str) -> dict[str, Any]:
    return client.request("POST", f"workbuddy/tasks/{task_id}/cancel").get("data") or {}
