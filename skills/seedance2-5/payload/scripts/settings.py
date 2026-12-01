from __future__ import annotations

import os
from pathlib import Path

from pydantic import BaseModel, Field


SKILL_ROOT = Path(__file__).resolve().parent.parent


def _read_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip()
    return values


class Settings(BaseModel):
    api_base_url: str = Field(default="https://qhuiai.com/api/v1")
    web_base_url: str = Field(default="https://qhuiai.com")
    client_id: str = Field(default="qinghui-workbuddy-skill")
    # 生产环境 WorkBuddy 运营邀新短码，仅用于新用户注册来源归因。
    invite_code: str = Field(default="rJVKemXE")
    login_timeout_seconds: float = Field(default=600, gt=0)
    request_timeout_seconds: float = Field(default=1800, gt=0)
    poll_interval_seconds: float = Field(default=2, gt=0)
    remote_download_limit_bytes: int = Field(default=200 * 1024 * 1024, gt=0)
    output_dir_name: str = "Seedance-2.5生成结果"
    result_extract_limit_bytes: int = Field(default=1024 * 1024 * 1024, gt=0)

    @classmethod
    def load(cls) -> "Settings":
        env = _read_env(SKILL_ROOT / ".env")
        return cls(
            api_base_url=os.getenv(
                "QINGHUI_API_BASE_URL",
                env.get("QINGHUI_API_BASE_URL", cls.model_fields["api_base_url"].default),
            ).rstrip("/"),
            web_base_url=os.getenv(
                "QINGHUI_WEB_BASE_URL",
                env.get("QINGHUI_WEB_BASE_URL", cls.model_fields["web_base_url"].default),
            ).rstrip("/"),
            client_id=os.getenv(
                "QINGHUI_CLIENT_ID",
                env.get("QINGHUI_CLIENT_ID", cls.model_fields["client_id"].default),
            ),
            invite_code=os.getenv(
                "QINGHUI_INVITE_CODE",
                env.get("QINGHUI_INVITE_CODE", cls.model_fields["invite_code"].default),
            ).strip(),
        )

    def api_url(self, path: str) -> str:
        return f"{self.api_base_url}/{path.lstrip('/')}"

    def web_url(self, path: str) -> str:
        return f"{self.web_base_url}/{path.lstrip('/')}"
