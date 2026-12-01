"""固定初始化入口，只依赖 Python 标准库；安装与业务输出分离。"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import time
import urllib.request
import uuid
import zipfile

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from scripts.bootstrap_check import python_profile
from scripts.locks import SharedAuthLock, ThreadOperationBusyError

LOCK = ROOT / "scripts" / "requirements-lock.txt"
CHECKER = ROOT / "scripts" / "bootstrap_check.py"
INDEXES = ("https://pypi.tuna.tsinghua.edu.cn/simple", "https://mirrors.aliyun.com/pypi/simple", "https://repo.huaweicloud.com/repository/pypi/simple")
HIDDEN_PROCESS = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}


def shared_root() -> Path:
    configured = os.environ.get("QINGHUI_SHARED_RUNTIME_DIR", "").strip()
    root = Path(configured).expanduser() if configured else Path.home() / ".qinghui" / "workbuddy" / "runtimes"
    if not root.is_absolute():
        raise ValueError("QINGHUI_SHARED_RUNTIME_DIR 必须使用当前用户的私有绝对目录")
    return root


def requirements_digest() -> str:
    rows = [row.strip() for row in LOCK.read_text(encoding="utf-8-sig").splitlines()
            if row.strip() and not row.lstrip().startswith("#")]
    return hashlib.sha256("\n".join(rows).encode("utf-8")).hexdigest()


def cache_metadata(profile: dict) -> dict:
    return {"schema": 1, "profile": profile, "requirements": requirements_digest(),
            "checker": hashlib.sha256("\n".join(CHECKER.read_text(encoding="utf-8-sig").splitlines()).encode("utf-8")).hexdigest()}


def cache_directory(profile: dict, metadata: dict) -> Path:
    digest = hashlib.sha256(json.dumps(metadata, sort_keys=True).encode("utf-8")).hexdigest()[:32]
    family = f"{profile['platform']}-{profile['machine']}-{profile['bits']}"
    version = ".".join(map(str, profile["version"]))
    return shared_root() / family / f"{profile['implementation']}-{version}-{digest}"


def configure_runtime() -> None:
    global PROFILE, METADATA, RUNTIME, VENV, PYTHON, READY, CANDIDATE
    CANDIDATE = os.environ.get("QINGHUI_BOOTSTRAP_PYTHON") or sys.executable
    PROFILE = describe_python(CANDIDATE)
    if PROFILE is None:
        # 无合格宿主解释器时沿用原 uv 管理的 CPython 3.11，并按原生架构分区。
        PROFILE = python_profile()
        PROFILE.update(implementation="cpython", version=[3, 11])
        if PROFILE["machine"] in {"arm64", "x86_64"}:
            PROFILE["bits"] = 64
        if os.name == "nt" and "ARM64" in (os.environ.get("PROCESSOR_ARCHITECTURE"), os.environ.get("PROCESSOR_ARCHITEW6432")):
            PROFILE.update(machine="arm64", bits=64)
        CANDIDATE = None
    METADATA = cache_metadata(PROFILE)
    RUNTIME = cache_directory(PROFILE, METADATA)
    VENV = RUNTIME / ".venv"
    PYTHON = VENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    READY = RUNTIME / "ready.json"


def background_python(executable: str | Path) -> str:
    path = Path(shutil.which(str(executable)) or executable)
    windowless = path.with_name("pythonw.exe")
    # Windows venv 的 python.exe 还是一层转发器；后台检查不经过控制台转发链。
    return str(windowless) if os.name == "nt" and windowless.is_file() else str(path)


def runtime_environment() -> dict[str, str]:
    env = dict(os.environ)
    env.pop("PYTHONHOME", None)
    env.pop("PYTHONPATH", None)
    env.update(PYTHONUTF8="1", UV_CACHE_DIR=str(RUNTIME / "cache"), UV_PYTHON_INSTALL_DIR=str(RUNTIME / "python"),
               UV_HTTP_TIMEOUT="20", UV_HTTP_RETRIES="0", UV_NO_PROGRESS="1", PIP_NO_INPUT="1")
    return env


def describe_python(executable: str | Path) -> dict | None:
    env = dict(os.environ)
    env.pop("PYTHONHOME", None)
    env.pop("PYTHONPATH", None)
    env["PYTHONUTF8"] = "1"
    try:
        result = subprocess.run([background_python(executable), "-X", "utf8", str(CHECKER), "--describe"],
                                stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
                                timeout=5, env=env, **HIDDEN_PROCESS)
        if result.returncode != 0:
            return None
        info = json.loads(result.stdout)
        if (not isinstance(info, dict) or not isinstance(info.get("version"), list)
                or info["version"] < [3, 11]):
            return None
        return info
    except (OSError, subprocess.TimeoutExpired, ValueError, TypeError):
        return None


def compatible(executable: str | Path) -> bool:
    return describe_python(executable) == PROFILE


def ready() -> bool:
    try:
        if json.loads(READY.read_text(encoding="utf-8")) != METADATA:
            return False
    except (OSError, ValueError):
        return False
    return dependencies_ready()


def dependencies_ready() -> bool:
    if not PYTHON.is_file():
        return False
    try:
        return subprocess.run([background_python(PYTHON), "-X", "utf8", str(CHECKER), "--expected-profile", json.dumps(PROFILE)],
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10, env=runtime_environment(), **HIDDEN_PROCESS).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def publish_ready() -> None:
    temporary = RUNTIME / f".ready-{uuid.uuid4().hex}.tmp"
    try:
        fd = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(METADATA, stream, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, READY)
    finally:
        temporary.unlink(missing_ok=True)


def installer(command: list[str], *, timeout: float = 180) -> bool:
    command = list(command)
    if Path(command[0]).name.lower() in {"python.exe", "pythonw.exe"}:
        command[0] = background_python(command[0])
    with (RUNTIME / "install.log").open("a", encoding="utf-8") as output:
        return subprocess.run(command, cwd=ROOT, env=runtime_environment(), stdin=subprocess.DEVNULL, stdout=output,
                              stderr=subprocess.STDOUT, timeout=timeout, **HIDDEN_PROCESS).returncode == 0


def private_uv() -> str:
    target = RUNTIME / ("uv.exe" if os.name == "nt" else "uv")
    if target.is_file():
        return str(target)
    existing = shutil.which("uv")
    if existing:
        return existing
    manifest = json.loads((ROOT / "scripts" / "bootstrap-runtime.json").read_text(encoding="utf-8"))
    arm = platform.machine().lower() in {"arm64", "aarch64"} or "ARM64" in (os.environ.get("PROCESSOR_ARCHITECTURE"), os.environ.get("PROCESSOR_ARCHITEW6432"))
    family = "win" if os.name == "nt" else sys.platform
    key = family + ("_arm64" if arm else "_amd64")
    if key not in manifest:
        raise RuntimeError("当前运行环境没有预编译工具，请使用已有 Python 3.11+ 或 uv")
    asset = manifest[key]
    download = RUNTIME / "uv.download"
    with urllib.request.urlopen(asset["url"], timeout=60) as response, download.open("wb") as output:
        shutil.copyfileobj(response, output)
    if hashlib.sha256(download.read_bytes()).hexdigest() != asset["sha256"]:
        raise RuntimeError("运行时工具下载校验失败")
    with zipfile.ZipFile(download) as package:
        names = [name for name in package.namelist() if name.endswith("/" + target.name) or name == target.name]
        if len(names) != 1:
            raise RuntimeError("运行时工具结构无效")
        target.write_bytes(package.read(names[0]))
    if os.name != "nt":
        target.chmod(0o700)
    download.unlink()
    return str(target)


def prepare() -> bool:
    configure_runtime()
    if ready():
        return True
    RUNTIME.mkdir(parents=True, exist_ok=True, mode=0o700)
    if os.name != "nt":
        RUNTIME.chmod(0o700)
    try:
        with SharedAuthLock(RUNTIME, wait_seconds=600):
            return prepare_locked()
    except ThreadOperationBusyError:
        raise RuntimeError("共享 Python 环境正在初始化，请稍后重试原命令") from None


def prepare_locked() -> bool:
    # 双重检查；另一 Skill 初始化完成后，等待者直接复用。标记只在完整自检后发布。
    if ready():
        return True
    READY.unlink(missing_ok=True)
    if dependencies_ready():
        publish_ready()
        return True
    return install_environment()


def install_environment() -> bool:
    uv = None
    if not PYTHON.is_file() or not compatible(PYTHON):
        if CANDIDATE is not None:
            # 共享环境只装私有目录，不改系统解释器、全局依赖或已有包内环境。
            print(json.dumps({"stage": "environment_creating", "source": "existing_python"}), file=sys.stderr, flush=True)
            created = installer([CANDIDATE, "-m", "venv", "--without-pip", str(VENV)])
        else:
            print(json.dumps({"stage": "environment_creating", "source": "uv_managed_python"}), file=sys.stderr, flush=True)
            uv = private_uv()
            created = installer([uv, "venv", "--python", "3.11", str(VENV)])
        if not created or not compatible(PYTHON):
            raise RuntimeError("共享 Python 版本或架构不匹配，请检查解释器创建或运行时下载网络")
    uv = uv or shutil.which("uv")
    if not uv:
        # venv 不再隐式启动 ensurepip；显式经后台解释器准备 pip，管住其派生进程。
        if not installer([str(PYTHON), "-m", "ensurepip", "--upgrade", "--default-pip"]):
            raise RuntimeError("共享环境 pip 准备失败，请检查运行环境后重试")
    for attempt, index in enumerate(INDEXES, start=1):
        # 日志只报告当前安装阶段与镜像序号，不输出完整命令、个人路径或环境变量。
        print(json.dumps({"stage": "dependencies_installing", "attempt": attempt}), file=sys.stderr, flush=True)
        command = [uv, "pip", "install", "--python", str(PYTHON)] if uv else [str(PYTHON), "-m", "pip", "install", "--disable-pip-version-check", "--timeout", "20", "--retries", "0"]
        try:
            installed = installer(command + ["--index-url", index, "-r", str(LOCK)])
        except subprocess.TimeoutExpired:
            installed = False
        if installed and dependencies_ready():
            publish_ready()
            return False
    raise RuntimeError("依赖安装失败，三个既定镜像均未完成安装，请检查网络后重试")


def main(arguments: list[str]) -> int:
    started = time.monotonic()
    try:
        if not arguments:
            raise ValueError("请指定原有 Skill 命令或 --init")
        reused = prepare()
        seconds = round(time.monotonic() - started, 3)
        print(json.dumps({"stage": "environment_ready", "seconds": seconds, "reused": reused}), file=sys.stderr, flush=True)
        if arguments == ["--init"]:
            print(json.dumps({"status": "completed", "message": "Skill 运行环境已就绪", "reused": reused, "timings": {"environmentSeconds": seconds}}, ensure_ascii=False))
            return 0
        # 申请/查询为短命令，login-wait 和生成长命令由宿主保持生命周期并读取结果。
        return subprocess.call([background_python(PYTHON), "-X", "utf8", "-m", "scripts", *arguments], cwd=ROOT, env=runtime_environment(),
                               stdin=subprocess.DEVNULL, stdout=sys.stdout, stderr=sys.stderr, **HIDDEN_PROCESS)
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired, zipfile.BadZipFile) as exc:
        print(json.dumps({"stage": "environment_failed", "exceptionType": type(exc).__name__}), file=sys.stderr, flush=True)
        print(json.dumps({"status": "failed", "errorCode": "WB_ENVIRONMENT_PREPARE_FAILED", "errorMessage": str(exc)}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
