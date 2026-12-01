from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

import httpx

from .attachments import upload_attachment
from .client import ApiError, QinghuiClient
from .conversations import ensure_active_context
from .locks import ThreadOperationBusyError, ThreadOperationLock
from .repository import Repository
from .results import save_last_frame, save_result, save_result_artifacts
from .tasks import cancel_task, get_result, get_task, wait_for_task

GENERATION_PARAMETERS = frozenset({
    "size", "resolution", "quality", "pattern", "time", "vtime", "format",
    "loudness_rate", "pitch_rate", "sample_rate", "speech_rate", "speaker",
})
# 视频模型 Seedance-2.5，模板配置 id=2085724507459350529，type=spmx。
# 请求只传模型名，不传模板 id，也不传 skillsConfigId。
SEEDANCE_MODEL = "Seedance-2.5"
SEEDANCE_PROMPT_LIMIT = 3000
SEEDANCE_MAX_ATTACHMENTS = 43
SEEDANCE_MAX_IMAGES = 30
SEEDANCE_MAX_VIDEOS = 10
SEEDANCE_MAX_AUDIOS = 3
SEEDANCE_IMAGE_SUFFIXES = frozenset({".jpg", ".jpeg", ".png"})
SEEDANCE_VIDEO_SUFFIXES = frozenset({".mp4"})
# 配置扩展名 ogg_opus；上传接口把 .ogg / .opus 识别为同一音频格式。
SEEDANCE_AUDIO_SUFFIXES = frozenset({".wav", ".mp3", ".pcm", ".ogg", ".opus", ".ogg_opus"})
SEEDANCE_PARAMETERS = frozenset({"size", "resolution", "quality", "pattern", "time"})


def _progress(task_id: str, phase: str) -> None:
    # stderr 只报告安全阶段信息；stdout 仍保持单个最终 JSON。
    print(json.dumps({"event": "progress", "taskId": task_id, "phase": phase}), file=sys.stderr, flush=True)


def _deliver_result(client, repository, task_id, result, output_dir, timings, started):
    """生成已完成后只交付原成品；下载失败带回 taskId，不重新生成。"""
    delivery: dict[str, Any] = {}
    _progress(task_id, "generated_downloading")
    try:
        paths = save_result(result, output_dir, client=client, delivery=delivery)
        if not paths:
            raise ApiError("WB_RESULT_INVALID", "生成已完成但结果不可读取；请按原 taskId 恢复，不要再次生成")
    except (httpx.HTTPError, OSError, ApiError) as exc:
        repository.update(task_id, status="succeeded")
        data = {"taskId": task_id, "generationStatus": "succeeded", "archives": delivery.get("archives", [])}
        if isinstance(exc, ApiError):
            data.update(exc.data)
            raise ApiError(exc.code, str(exc), status_code=exc.status_code, data=data) from exc
        raise ApiError("WB_DOWNLOAD_FAILED", "生成已完成，下载失败；请按原 taskId 恢复，不要再次生成", data=data) from exc
    save_last_frame(result, output_dir, client=client, task_id=task_id, delivery=delivery)
    save_result_artifacts(result, output_dir, client=client, task_id=task_id,
                          delivery=delivery, primary_files=paths)
    repository.update(task_id, status="succeeded", result_paths=paths)
    timings.update(result.get("timings") or {})
    timings.update({key: value for key, value in delivery.items() if key.endswith("Seconds")})
    timings["localTotalSeconds"] = round(time.perf_counter() - started, 4)
    parameters = result.get("generationParameters") or {}
    local_task = repository.get(task_id) or {}
    submitted = json.loads(local_task.get("request_json") or "{}")
    submitted = {key: value for key, value in submitted.items()
                 if key in GENERATION_PARAMETERS | {"type", "model", "question"}}
    # 只比较提交值和后端参数快照，不探测本地成品，不把参数当成实测值。
    verification: dict[str, Any] = {"warnings": [], "checkedFields": 0}
    for key in ("model", "size", "time", "resolution", "question"):
        if key in submitted and submitted[key] not in (None, "") and key in parameters:
            verification["checkedFields"] += 1
            if submitted[key] != parameters[key]:
                verification["warnings"].append({"code": "WB_REQUEST_PARAMETER_MISMATCH", "field": key,
                                                  "submitted": submitted[key], "effective": parameters[key]})
    verification["status"] = ("mismatch" if verification["warnings"] else
                              "checked" if verification["checkedFields"] else "not_available")
    _progress(task_id, "delivery_completed")
    response = {"status": "completed", "taskId": task_id, "files": paths, "archives": delivery.get("archives", []),
            "generationParameters": parameters, "submittedParameters": submitted,
            "verification": verification,
            "timings": timings, "result": result}

    for key in ("lastFrameFile", "lastFrameDeliveryPolicy", "lastFrameError", "artifacts", "artifactErrors", "metadata", "metadataError"):
        if key in delivery:
            response[key] = delivery[key]
    policy = delivery.get("deliveryPolicy")
    if isinstance(policy, dict):
        response["deliveryPolicy"] = policy
        if (policy.get("hasActivePackage") is False and policy.get("watermarkApplied") is True
                and policy.get("mediaType") in {"image", "video"}):
            kind = "图片" if policy["mediaType"] == "image" else "视频"
            response["notices"] = [f"当前为非会员，生成{kind}将携带水印，开通清绘会员即可一键去水印。"]
    return response


def require_thread_id(value: str = "") -> str:
    thread_id = (value or os.getenv("CODEBUDDY_SESSION_ID", "")).strip()
    if not thread_id:
        raise ApiError(
            "WB_THREAD_NOT_FOUND",
            "当前环境缺少 CODEBUDDY_SESSION_ID，不能把结果关联到 WorkBuddy 会话",
        )
    return thread_id


def _attachment_suffix(source: str) -> str:
    path = urlsplit(source).path if source.startswith(("http://", "https://")) else source
    return Path(path).suffix.lower()


def _attachment_kind(source: str) -> str:
    suffix = _attachment_suffix(source)
    if suffix in SEEDANCE_IMAGE_SUFFIXES:
        return "image"
    if suffix in SEEDANCE_VIDEO_SUFFIXES:
        return "video"
    if suffix in SEEDANCE_AUDIO_SUFFIXES:
        return "audio"
    raise ApiError(
        "WB_INVALID_PARAMETER",
        "Seedance-2.5 附件只支持 jpg、jpeg、png、mp4、wav、mp3、pcm、ogg、opus",
    )


def _validate_seedance_request(
    generation_type: str,
    prompt: str,
    model: str,
    attachments: list[str] | None,
    parameters: dict[str, Any],
) -> str:
    """Seedance-2.5 只生成视频，并限制提示词与分类附件数量。"""
    if generation_type != "video":
        raise ApiError("WB_INVALID_PARAMETER", "Seedance-2.5 只生成视频，不能改成图片、音频或文本")
    chosen = (model or "").strip()
    if chosen and chosen != SEEDANCE_MODEL:
        raise ApiError("WB_INVALID_PARAMETER", "本技能只使用模型 Seedance-2.5")
    text = (prompt or "").strip()
    if not text:
        raise ApiError("WB_INVALID_PARAMETER", "Seedance-2.5 需要提示词；请写明本次要生成的视频内容")
    if len(text) > SEEDANCE_PROMPT_LIMIT:
        raise ApiError("WB_INVALID_PARAMETER", f"Seedance-2.5 提示词超过 {SEEDANCE_PROMPT_LIMIT} 字")
    sources = list(attachments or [])
    if len(sources) > SEEDANCE_MAX_ATTACHMENTS:
        raise ApiError("WB_INVALID_PARAMETER", "Seedance-2.5 最多上传 43 个附件")
    counts = {"image": 0, "video": 0, "audio": 0}
    for source in sources:
        counts[_attachment_kind(source)] += 1
    if counts["image"] > SEEDANCE_MAX_IMAGES:
        raise ApiError("WB_INVALID_PARAMETER", "Seedance-2.5 最多上传 30 张图片")
    if counts["video"] > SEEDANCE_MAX_VIDEOS:
        raise ApiError("WB_INVALID_PARAMETER", "Seedance-2.5 最多上传 10 个视频")
    if counts["audio"] > SEEDANCE_MAX_AUDIOS:
        raise ApiError("WB_INVALID_PARAMETER", "Seedance-2.5 最多上传 3 个音频")
    if set(parameters) - SEEDANCE_PARAMETERS:
        raise ApiError(
            "WB_INVALID_PARAMETER",
            "Seedance-2.5 只接受尺寸、分辨率、时长、质量和 pattern",
        )
    return text


def _apply_seedance_model(body: dict[str, Any]) -> dict[str, Any]:
    """模型名放在参数展开之后，避免 parameters-json 改掉模型或带上技能 id。"""
    body["model"] = SEEDANCE_MODEL
    body.pop("skillsConfigId", None)
    return body


def _attachment_fields(uploads: list[dict[str, Any]]) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "image": [],
        "video": [],
        "audio": [],
        "user_upload_file_ids": [],
    }
    for upload in uploads:
        file_id = str(upload.get("fileId") or "")
        url = str(upload.get("viewPath") or upload.get("url") or "")
        media_type = str(upload.get("mediaType") or "")
        if file_id:
            fields["user_upload_file_ids"].append(file_id)
        if url and media_type in {"image", "video", "audio"}:
            fields[media_type].append(url)
    return fields


def _generate_once(
    client: QinghuiClient,
    repository: Repository,
    *,
    thread_id: str,
    generation_type: str,
    prompt: str,
    model: str = "",
    attachments: list[str] | None = None,
    parameters: dict[str, Any] | None = None,
    output_dir: Path,
) -> dict[str, Any]:
    parameters = dict(parameters or {})
    prompt = _validate_seedance_request(generation_type, prompt, model, attachments, parameters)
    if "time" in parameters and (isinstance(parameters["time"], bool) or
                                  not isinstance(parameters["time"], int) or parameters["time"] <= 0):
        raise ApiError("WB_INVALID_PARAMETER", "生成时长必须是正整数秒数；未指定时请省略")
    started = time.perf_counter()
    context = ensure_active_context(client, thread_id)
    context_done = time.perf_counter()
    uploads = [upload_attachment(client, source) for source in attachments or []]
    timings = {"contextSeconds": round(context_done - started, 4),
               "uploadSeconds": round(time.perf_counter() - context_done, 4)}
    task_id = str(uuid4())
    body: dict[str, Any] = {
        "clientRequestId": task_id,
        "workbuddyConversationId": context["id"],
        "conversationId": context.get("conversationId") or context.get("conversation_id") or "",
        "hbProjectId": context.get("hbProjectId") or context.get("hb_project_id") or "",
        "type": generation_type,
        "question": prompt,
        **_attachment_fields(uploads),
        **(parameters or {}),
    }
    _apply_seedance_model(body)
    repository.save_task(
        task_id=task_id,
        thread_id=thread_id,
        generation_type=generation_type,
        status="accepted",
        request=body,
    )
    _progress(task_id, "generating")
    request_started = time.perf_counter()
    try:
        response = client.generate_stream(body)
    except KeyboardInterrupt:
        from .tasks import cancel_task

        try:
            cancel_task(client, task_id)
            repository.update(task_id, status="canceled")
        finally:
            raise
    except (httpx.HTTPError, ApiError):
        # 请求结果不确定时只查询同一 taskId；绝不静默提交第二笔生成。
        task = get_task(client, task_id)
        task_status = str(task.get("status") or "")
        if task_status in {"accepted", "generating", "cancel_requested"}:
            result = wait_for_task(client, task_id)
        elif task_status == "succeeded":
            result = get_result(client, task_id)
        else:
            if task_status in {"failed", "canceled"}:
                repository.update(task_id, status=task_status)
            raise
    else:
        data = response.get("data") or {}
        if response.get("status_code") == 202 or str(data.get("status") or "") in {
            "accepted", "generating", "cancel_requested"
        }:
            result = wait_for_task(client, task_id)
        else:
            # 同步生成完成后仍从任务结果接口取一次，媒体响应会被替换为受控下载入口。
            result = get_result(client, task_id)
    timings["generationAndResultSeconds"] = round(time.perf_counter() - request_started, 4)
    return _deliver_result(client, repository, task_id, result, output_dir, timings, started)


def generate(
    client: QinghuiClient,
    repository: Repository,
    *,
    thread_id: str,
    generation_type: str,
    prompt: str,
    model: str = "",
    attachments: list[str] | None = None,
    parameters: dict[str, Any] | None = None,
    output_dir: Path,
) -> dict[str, Any]:
    try:
        with ThreadOperationLock(
            output_dir / ".locks",
            thread_id,
            wait_seconds=5,
            stale_seconds=client.settings.request_timeout_seconds + 300,
        ):
            return _generate_once(
                client,
                repository,
                thread_id=thread_id,
                generation_type=generation_type,
                prompt=prompt,
                model=model,
                attachments=attachments,
                parameters=parameters,
                output_dir=output_dir,
            )
    except ThreadOperationBusyError as exc:
        raise ApiError("WB_TASK_IN_PROGRESS", str(exc)) from exc


def resume(client: QinghuiClient, repository: Repository, task_id: str, output_dir: Path) -> dict[str, Any]:
    started = time.perf_counter()
    task = get_task(client, task_id)
    status = str(task.get("status") or "")
    if status in {"failed", "canceled"}:
        repository.update(task_id, status=status)
        raise ApiError(
            str(task.get("errorCode") or "WB_TASK_ALREADY_TERMINAL"),
            str(task.get("errorMessage") or f"任务终态：{status}"),
        )
    try:
        result = get_result(client, task_id) if status == "succeeded" else wait_for_task(client, task_id)
    except ApiError:
        # 轮询期间进入失败/取消终态时，同步清理本地“不完整任务”状态；
        # 服务端仍是最终真相，不创建第二笔生成。
        latest = get_task(client, task_id)
        latest_status = str(latest.get("status") or "")
        if latest_status in {"failed", "canceled"}:
            repository.update(task_id, status=latest_status)
        raise
    timings = {"queryAndWaitSeconds": round(time.perf_counter() - started, 4)}
    return _deliver_result(client, repository, task_id, result, output_dir, timings, started)


def cancel(client: QinghuiClient, repository: Repository, task_id: str) -> dict[str, Any]:
    result = cancel_task(client, task_id)
    status = str(result.get("status") or "cancel_requested")
    if repository.get(task_id) is not None:
        repository.update(task_id, status=status)
    return result
