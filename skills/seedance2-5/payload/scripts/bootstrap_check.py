"""初始化自检仅用标准库；不导入可能尚未安装的业务模块。"""
from __future__ import annotations

import importlib.metadata
import json
from pathlib import Path
import platform
import struct
import sys


def python_profile() -> dict:
    machine = platform.machine().lower()
    machine = {"amd64": "x86_64", "aarch64": "arm64"}.get(machine, machine)
    return {"platform": sys.platform, "machine": machine, "bits": struct.calcsize("P") * 8,
            "implementation": sys.implementation.name, "version": list(sys.version_info[:2])}


def ready(expected_profile: dict | None = None) -> bool:
    if sys.version_info < (3, 11):
        return False
    if expected_profile is not None and python_profile() != expected_profile:
        return False
    rows = (Path(__file__).parent / "requirements-lock.txt").read_text(encoding="utf-8").splitlines()
    try:
        for row in rows:
            if row.strip() and not row.startswith("#"):
                name, version = row.strip().split("==")
                if importlib.metadata.version(name) != version:
                    return False
        import httpx
        import pydantic
    except (ImportError, importlib.metadata.PackageNotFoundError):
        return False
    return True


if __name__ == "__main__":
    if sys.argv[1:] == ["--describe"]:
        print(json.dumps(python_profile()))
    elif len(sys.argv) == 3 and sys.argv[1] == "--expected-profile":
        raise SystemExit(0 if ready(json.loads(sys.argv[2])) else 1)
    elif len(sys.argv) == 1:
        raise SystemExit(0 if ready() else 1)
    else:
        raise SystemExit(1)
