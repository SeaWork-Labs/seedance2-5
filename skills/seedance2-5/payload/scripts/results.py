from __future__ import annotations

import re
import shutil
import time
import zipfile
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from .client import ApiError, QinghuiClient


def _safe_name(value: str, fallback: str) -> str:
    name = re.sub(r'[\x00-\x1f<>:"/\\|?*]+', "_", value).strip(" .")
    return name[:160] or fallback


def _unique_path(directory: Path, name: str) -> Path:
    candidate = directory / name
    stem, suffix = candidate.stem, candidate.suffix
    index = 2
    while candidate.exists():
        candidate = directory / f"{stem} ({index}){suffix}"
        index += 1
    return candidate


def _find_result(value: Any) -> tuple[str, str, str]:
    """返回 kind, content/url, suggested name。"""
    if isinstance(value, dict):
        download_path = str(value.get("downloadPath") or "").strip()
        if download_path:
            return "download", download_path, "清绘生成结果.zip"
        media_type = str(value.get("mediaType") or "")
        result_type = value.get("type")
        url = str(value.get("url") or value.get("viewPath") or "")
        if result_type == 3 or media_type == "text" or ("text" in value and not url):
            return "text", str(value.get("text") or value.get("url") or ""), "清绘文本.md"
        if url:
            suffix = Path(urlsplit(url).path).suffix
            fallback = {
                "image": ".png",
                "video": ".mp4",
                "audio": ".mp3",
            }.get(media_type, suffix or ".bin")
            return media_type or "file", url, f"清绘生成{suffix or fallback}"
        for key in ("data", "result", "list", "items"):
            if key in value:
                found = _find_result(value[key])
                if found[1]:
                    return found
    if isinstance(value, list):
        for item in value:
            found = _find_result(item)
            if found[1]:
                return found
    if isinstance(value, str):
        return "text", value, "清绘文本.md"
    return "", "", ""


def save_result(
    result_payload: dict[str, Any],
    output_dir: Path,
    *,
    client: QinghuiClient | None = None,
    delivery: dict[str, Any] | None = None,
) -> list[str]:
    output_dir.mkdir(parents=True, exist_ok=True)
    kind, content, suggested = _find_result(result_payload.get("result", result_payload))
    if not content:
        return []
    if kind == "text":
        path = _unique_path(output_dir, _safe_name(suggested, "清绘文本.md"))
        path.write_text(content, encoding="utf-8")
        return [str(path.resolve())]
    if kind == "download":
        if client is None:
            raise ValueError("受控结果下载需要已登录的清绘客户端")
        path = _unique_path(output_dir, _safe_name(suggested, "清绘生成结果.zip"))
        delivery = delivery if delivery is not None else {}
        started = time.perf_counter()
        download_metadata = client.download_to(content, path)
        delivery["downloadSeconds"] = round(time.perf_counter() - started, 4)
        delivery.update(download_metadata or {})
        delivery["archives"] = [str(path.resolve())]
        started = time.perf_counter()
        files = _extract_media_archive(path, output_dir, client.settings.result_extract_limit_bytes)
        delivery["extractSeconds"] = round(time.perf_counter() - started, 4)
        return files
    suffix = Path(urlsplit(content).path).suffix
    name = _safe_name(suggested, f"清绘生成{suffix or '.bin'}")
    path = _unique_path(output_dir, name)
    with httpx.stream(
        "GET", content, follow_redirects=True, timeout=httpx.Timeout(600, connect=30)
    ) as response:
        response.raise_for_status()
        with path.open("wb") as output:
            for chunk in response.iter_bytes(1024 * 1024):
                output.write(chunk)
    return [str(path.resolve())]


def save_last_frame(result_payload, output_dir, *, client, task_id, delivery):
    """仅领取服务端归档尾帧；附属下载失败保留主视频和原任务，不重新生成。"""
    result = result_payload.get("result") or {}
    if not isinstance(result, dict) or result.get("mediaType") != "video":
        return
    if result.get("lastFrameError") == "WB_LAST_FRAME_UNAVAILABLE":
        delivery["lastFrameError"] = {"errorCode": "WB_LAST_FRAME_UNAVAILABLE",
                                      "message": "视频已完成，但服务端尾帧归档不可用"}
        return
    frame_path = result.get("last_frame_url")
    if not frame_path:
        return
    try:
        # 下载携带本人 Token，只接受该任务的受控路径，不把凭证发往上游存储站点。
        expected = f"workbuddy/tasks/{task_id}/download?artifact=last_frame"
        if frame_path != expected:
            raise ApiError("WB_RESULT_INVALID", "尾帧地址不是当前任务的受控下载入口")
        path = _unique_path(output_dir, "qinghui_last_frame.png")
        started = time.perf_counter()
        metadata = client.download_to(frame_path, path) or {}
        # 防止网关返回登录 HTML，或旧节点忽略 artifact 后误下主视频 ZIP。
        with path.open("rb") as downloaded:
            valid_png = downloaded.read(8) == b"\x89PNG\r\n\x1a\n"
        if not valid_png:
            path.unlink(missing_ok=True)
            raise ApiError("WB_RESULT_INVALID", "尾帧响应不是 PNG 图片")
        delivery["lastFrameDownloadSeconds"] = round(time.perf_counter() - started, 4)
        delivery["lastFrameFile"] = str(path.resolve())
        if isinstance(metadata.get("deliveryPolicy"), dict):
            delivery["lastFrameDeliveryPolicy"] = metadata["deliveryPolicy"]
    except (httpx.HTTPError, OSError, ApiError) as exc:
        delivery["lastFrameError"] = {
            "errorCode": exc.code if isinstance(exc, ApiError) else "WB_DOWNLOAD_FAILED",
            "message": "视频已交付，尾帧下载未完成；可按原 taskId 恢复，禁止重新生成",
        }


def save_result_artifacts(result_payload, output_dir, *, client, task_id, delivery, primary_files):
    """按清单下载当前任务的受控资源；主成品、旧尾帧不重复下载。"""
    result = result_payload.get("result") or {}
    if not isinstance(result, dict):
        return
    for key in ("metadata", "metadataError"):
        if key in result:
            delivery[key] = result[key]
    errors = []
    source_errors = result.get("artifactErrors")
    for error in source_errors if isinstance(source_errors, list) else []:
        if isinstance(error, dict):
            errors.append({"id": str(error.get("id") or "manifest"),
                           "errorCode": str(error.get("errorCode") or "WB_RESULT_ARTIFACT_UNAVAILABLE")})
    manifest = result.get("artifacts")
    if manifest is None:
        if errors:
            delivery["artifactErrors"] = errors
        return
    if not isinstance(manifest, list) or len(manifest) > 22:
        delivery["artifactErrors"] = errors + [{"id": "manifest", "errorCode": "WB_RESULT_ARTIFACTS_INVALID"}]
        return
    completed, seen = [], set()
    started = time.perf_counter()
    for item in manifest:
        artifact_id = "manifest"
        partial = {}
        try:
            if not isinstance(item, dict):
                raise ApiError("WB_RESULT_INVALID", "资源清单格式无效")
            artifact_id = item.get("id")
            if (not isinstance(artifact_id, str) or not re.fullmatch(r"primary|last_frame|resource_[1-9][0-9]*", artifact_id)
                    or artifact_id in seen):
                artifact_id = "manifest"
                raise ApiError("WB_RESULT_INVALID", "资源标识无效或重复")
            seen.add(artifact_id)
            kind, role = item.get("mediaType"), item.get("role")
            if (not isinstance(kind, str) or kind not in {"image", "video", "audio"} or not isinstance(role, str)
                    or not re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", role)):
                raise ApiError("WB_RESULT_INVALID", "资源类型无效")
            expected = f"workbuddy/tasks/{task_id}/download"
            if artifact_id != "primary":
                expected += f"?artifact={artifact_id}"
            if item.get("downloadPath") != expected:
                raise ApiError("WB_RESULT_INVALID", "资源地址不是当前任务的受控入口")
            saved = {"id": artifact_id, "role": role, "mediaType": kind}
            if artifact_id == "primary":
                saved.update(files=primary_files, archives=delivery.get("archives", []))
                if isinstance(delivery.get("deliveryPolicy"), dict):
                    saved["deliveryPolicy"] = delivery["deliveryPolicy"]
            elif artifact_id == "last_frame":
                if kind != "image" or result.get("mediaType") != "video":
                    raise ApiError("WB_RESULT_INVALID", "尾帧类型无效")
                if not delivery.get("lastFrameFile") and not delivery.get("lastFrameError"):
                    save_last_frame({"result": {"mediaType": "video", "last_frame_url": expected}},
                                    output_dir, client=client, task_id=task_id, delivery=delivery)
                if delivery.get("lastFrameError"):
                    errors.append({"id": artifact_id, **delivery["lastFrameError"]})
                    continue
                saved["files"] = [delivery["lastFrameFile"]]
                if isinstance(delivery.get("lastFrameDeliveryPolicy"), dict):
                    saved["deliveryPolicy"] = delivery["lastFrameDeliveryPolicy"]
            else:
                saved["files"] = save_result({"result": {"downloadPath": expected}}, output_dir,
                                             client=client, delivery=partial)
                saved["archives"] = partial.get("archives", [])
                if isinstance(partial.get("deliveryPolicy"), dict):
                    saved["deliveryPolicy"] = partial["deliveryPolicy"]
            completed.append(saved)
        except (httpx.HTTPError, OSError, ApiError) as exc:
            error = {"id": artifact_id, "errorCode": exc.code if isinstance(exc, ApiError) else "WB_DOWNLOAD_FAILED",
                     "message": "主成品已交付，附属资源未完成；按原 taskId 恢复，禁止重新生成"}
            if partial.get("archives"):
                error["archives"] = partial["archives"]
            errors.append(error)
    delivery["artifacts"] = completed
    delivery["artifactDownloadSeconds"] = round(time.perf_counter() - started, 4)
    if errors:
        delivery["artifactErrors"] = errors


def _extract_media_archive(path: Path, output_dir: Path, limit_bytes: int) -> list[str]:
    """直接交付可预览的媒体，省去 Agent 再次解包；只展平媒体名，不信任 ZIP 路径。"""
    extensions = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".avif", ".bmp",
                  ".mp4", ".mov", ".webm", ".mkv", ".mp3", ".wav", ".ogg", ".opus", ".m4a", ".flac", ".aac"}
    files = []
    try:
        with zipfile.ZipFile(path) as archive:
            entries = [entry for entry in archive.infolist() if not entry.is_dir()]
            if sum(entry.file_size for entry in entries) > limit_bytes:
                raise ApiError("WB_RESULT_INVALID", "结果解压大小超限；保留 ZIP，请勿重新生成")
            for entry in entries:
                name = _safe_name(entry.filename.replace("\\", "/").rsplit("/", 1)[-1], "media.bin")
                if Path(name).suffix.lower() not in extensions:
                    continue
                target = _unique_path(output_dir, name)
                partial = target.with_name(f"{target.name}.part")
                try:
                    with archive.open(entry) as source, partial.open("wb") as output:
                        shutil.copyfileobj(source, output, length=1024 * 1024)
                    partial.replace(target)
                finally:
                    partial.unlink(missing_ok=True)
                files.append(str(target.resolve()))
    except (zipfile.BadZipFile, RuntimeError) as exc:
        if isinstance(exc, ApiError):
            raise
        raise ApiError("WB_RESULT_INVALID", "结果 ZIP 无效；请按原 taskId 恢复下载，不要重新生成") from exc
    if not files:
        raise ApiError("WB_RESULT_INVALID", "结果 ZIP 不含可识别媒体；请按原 taskId 恢复下载")
    return files
