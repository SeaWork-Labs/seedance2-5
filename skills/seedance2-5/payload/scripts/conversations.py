from __future__ import annotations

from typing import Any

from .client import ApiError, QinghuiClient


def list_conversations(client: QinghuiClient, thread_id: str) -> dict[str, Any]:
    return client.request(
        "GET", f"workbuddy/threads/{thread_id}/conversations"
    ).get("data") or {}


def create_conversation(
    client: QinghuiClient, thread_id: str, alias: str = "", *, activate: bool = True
) -> dict[str, Any]:
    return client.request(
        "POST",
        f"workbuddy/threads/{thread_id}/conversations",
        json_body={"alias": alias, "activate": activate},
    ).get("data") or {}


def switch_conversation(client: QinghuiClient, thread_id: str, mapping_id: str) -> dict[str, Any]:
    return client.request(
        "PUT",
        f"workbuddy/threads/{thread_id}/active-conversation",
        json_body={"conversationMappingId": mapping_id},
    ).get("data") or {}


def _project_exists(client: QinghuiClient, project_id: str) -> bool:
    try:
        payload = client.request(
            "POST", "get/hb/project/detail", json_body={"projectId": project_id}
        )
        return bool(payload.get("success"))
    except ApiError:
        return False


def ensure_active_context(client: QinghuiClient, thread_id: str) -> dict[str, Any]:
    state = list_conversations(client, thread_id)
    items = state.get("items") or []
    active_id = str(state.get("activeConversationId") or "")
    active = next((item for item in items if str(item.get("id")) == active_id), None)
    if active is None:
        active = create_conversation(client, thread_id, activate=True)

    project_id = str(active.get("hb_project_id") or active.get("hbProjectId") or "")
    if project_id and _project_exists(client, project_id):
        return active

    project_payload = client.request(
        "POST",
        "insert/hb/project",
        json_body={"title": f"WorkBuddy · {active.get('alias') or '清绘会话'}", "appState": {}},
    )
    project_id = str(project_payload.get("data") or "")
    if not project_id:
        raise ApiError("WB_PROJECT_RECREATED", "清绘未返回新画板项目 ID")
    active = client.request(
        "PATCH",
        f"workbuddy/conversations/{active['id']}",
        json_body={"version": int(active.get("version") or 0), "hbProjectId": project_id},
    ).get("data") or {}
    return active
