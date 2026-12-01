from __future__ import annotations

import mimetypes
import os
from pathlib import Path
import tempfile
from urllib.parse import urlsplit

import httpx

from .client import ApiError, QinghuiClient
from .settings import Settings


def _download_remote(url: str, settings: Settings) -> Path:
    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https"}:
        raise ApiError("WB_UPLOAD_INVALID", "附件地址只支持 HTTP/HTTPS")
    suffix = Path(parsed.path).suffix[:12]
    # tempfile.mkstemp 会同时返回一个已打开的底层文件描述符。Windows 不允许
    # 删除仍被该句柄占用的文件，因此必须立即关闭，再由 pathlib 按需打开。
    fd, temp_name = tempfile.mkstemp(prefix="qinghui-ref-", suffix=suffix)
    os.close(fd)
    target = Path(temp_name)
    total = 0
    try:
        with httpx.Client(
            follow_redirects=True,
            max_redirects=5,
            timeout=httpx.Timeout(300, connect=30),
            trust_env=False,
        ) as remote_client:
            with remote_client.stream("GET", url) as response:
                response.raise_for_status()
                with target.open("wb") as output:
                    for chunk in response.iter_bytes(1024 * 1024):
                        total += len(chunk)
                        if total > settings.remote_download_limit_bytes:
                            raise ApiError("WB_UPLOAD_INVALID", "远程附件超过大小限制")
                        output.write(chunk)
    except Exception:
        target.unlink(missing_ok=True)
        raise
    return target


def upload_attachment(client: QinghuiClient, source: str) -> dict:
    temporary: Path | None = None
    try:
        if source.startswith(("http://", "https://")):
            temporary = _download_remote(source, client.settings)
            path = temporary
            name = Path(urlsplit(source).path).name or path.name
        else:
            path = Path(source).expanduser().resolve()
            name = path.name
            if not path.is_file():
                raise ApiError("WB_UPLOAD_INVALID", f"附件不存在：{source}")
        mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
        with path.open("rb") as stream:
            return client.request(
                "POST",
                "workbuddy/uploads",
                files={"file": (name, stream, mime)},
            ).get("data") or {}
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
