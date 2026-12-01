from __future__ import annotations

import hashlib
import errno
import os
import threading
import time
from pathlib import Path


class ThreadOperationBusyError(RuntimeError):
    pass


class ThreadOperationLock:
    """按 WorkBuddy 会话串行化真实生成，避免并发覆盖活跃会话映射。

    锁文件使用原子 ``O_EXCL`` 创建，可在多个 Skill 进程之间生效。正常退出会删除；
    异常遗留且超过上游长请求超时时间的锁会被视为过期，不永久阻塞后续任务。
    """

    def __init__(
        self,
        directory: Path,
        thread_id: str,
        *,
        wait_seconds: float,
        stale_seconds: float,
    ):
        digest = hashlib.sha256(thread_id.encode("utf-8")).hexdigest()
        self.path = directory / f"{digest}.lock"
        self.wait_seconds = max(float(wait_seconds), 1.0)
        self.stale_seconds = max(float(stale_seconds), 60.0)
        self._owned = False

    @staticmethod
    def _process_is_running(pid: int) -> bool:
        if pid <= 0:
            return False
        if os.name == "nt":
            # Windows 的 os.kill(pid, 0) 并不是 POSIX 式存活探测，可能调用
            # TerminateProcess，因此使用只读进程句柄检查，绝不向目标发信号。
            import ctypes

            process_query_limited_information = 0x1000
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            handle = kernel32.OpenProcess(
                process_query_limited_information,
                False,
                pid,
            )
            if handle:
                kernel32.CloseHandle(handle)
                return True
            # ERROR_ACCESS_DENIED 表示进程存在但无查询权限，也应视为存活。
            return ctypes.get_last_error() == 5
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True

    def _owner_process_is_running(self) -> bool:
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()
            pid_line = next(line for line in lines if line.startswith("pid="))
            return self._process_is_running(int(pid_line.split("=", 1)[1]))
        except (FileNotFoundError, StopIteration, TypeError, ValueError, OSError):
            # 无法确认持有者时保守等待超时，避免误删仍在使用的锁。
            return True

    def __enter__(self) -> "ThreadOperationLock":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        deadline = time.monotonic() + self.wait_seconds
        while True:
            try:
                descriptor = os.open(
                    self.path,
                    os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                )
                with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                    stream.write(f"pid={os.getpid()}\ncreatedAt={time.time()}\n")
                self._owned = True
                return self
            except FileExistsError:
                try:
                    age = time.time() - self.path.stat().st_mtime
                    if not self._owner_process_is_running() or age > self.stale_seconds:
                        self.path.unlink(missing_ok=True)
                        continue
                except FileNotFoundError:
                    continue
                if time.monotonic() >= deadline:
                    raise ThreadOperationBusyError(
                        "同一 WorkBuddy 会话已有清绘生成任务正在执行"
                    )
                time.sleep(0.2)

    def __exit__(self, _exc_type, _exc, _traceback) -> None:
        if self._owned:
            self.path.unlink(missing_ok=True)
            self._owned = False


class SharedAuthLock:
    """用户私有授权的进程锁；内核在进程退出时释放，活跃锁不会因超时被删除。"""

    _guard = threading.Lock()
    _threads: dict[str, threading.RLock] = {}
    _held = threading.local()

    def __init__(self, directory: Path, wait_seconds: float = 25):
        self.path = directory / "session.lock"
        self.key = os.path.normcase(str(self.path.resolve()))
        self.wait_seconds = wait_seconds
        self.fd = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with self._guard:
            self.thread_lock = self._threads.setdefault(self.key, threading.RLock())
        if not self.thread_lock.acquire(timeout=self.wait_seconds):
            raise ThreadOperationBusyError("共享授权正在处理，请稍后查询原请求")
        held = getattr(self._held, "counts", None)
        if held is None:
            held = self._held.counts = {}
        if held.get(self.key, 0):
            held[self.key] += 1
            return self
        try:
            self.fd = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600)
            if os.fstat(self.fd).st_size == 0:
                os.write(self.fd, b"0")
            deadline = time.monotonic() + self.wait_seconds
            while True:
                try:
                    os.lseek(self.fd, 0, os.SEEK_SET)
                    if os.name == "nt":
                        import msvcrt
                        msvcrt.locking(self.fd, msvcrt.LK_NBLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError as exc:
                    if exc.errno not in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
                        raise
                    if time.monotonic() >= deadline:
                        raise ThreadOperationBusyError("共享授权正在处理，请稍后查询原请求") from None
                    time.sleep(0.05)
            held[self.key] = 1
            return self
        except BaseException:
            if self.fd is not None:
                os.close(self.fd)
                self.fd = None
            self.thread_lock.release()
            raise

    def __exit__(self, _exc_type, _exc, _traceback):
        held = self._held.counts
        held[self.key] -= 1
        try:
            if not held[self.key]:
                del held[self.key]
                try:
                    os.lseek(self.fd, 0, os.SEEK_SET)
                    if os.name == "nt":
                        import msvcrt
                        msvcrt.locking(self.fd, msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(self.fd, fcntl.LOCK_UN)
                finally:
                    os.close(self.fd)
                    self.fd = None
        finally:
            self.thread_lock.release()
