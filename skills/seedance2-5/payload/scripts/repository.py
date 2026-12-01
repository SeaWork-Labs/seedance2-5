from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Optional


class Repository:
    """只保存非敏感任务恢复信息；服务端状态始终是最终真相。"""

    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.execute(
            """
            CREATE TABLE IF NOT EXISTS tasks (
              task_id TEXT PRIMARY KEY,
              thread_id TEXT NOT NULL,
              generation_type TEXT NOT NULL,
              status TEXT NOT NULL,
              request_json TEXT NOT NULL,
              result_paths_json TEXT,
              updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        self.db.commit()

    def save_task(
        self,
        *,
        task_id: str,
        thread_id: str,
        generation_type: str,
        status: str,
        request: dict[str, Any],
    ) -> None:
        self.db.execute(
            """
            INSERT INTO tasks(task_id, thread_id, generation_type, status, request_json, updated_at)
            VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(task_id) DO UPDATE SET
              status=excluded.status, request_json=excluded.request_json,
              updated_at=CURRENT_TIMESTAMP
            """,
            (task_id, thread_id, generation_type, status, json.dumps(request, ensure_ascii=False)),
        )
        self.db.commit()

    def update(self, task_id: str, *, status: str, result_paths: Optional[list[str]] = None) -> None:
        self.db.execute(
            """
            UPDATE tasks SET status=?, result_paths_json=COALESCE(?, result_paths_json),
              updated_at=CURRENT_TIMESTAMP WHERE task_id=?
            """,
            (status, json.dumps(result_paths, ensure_ascii=False) if result_paths is not None else None, task_id),
        )
        self.db.commit()

    def get(self, task_id: str) -> Optional[dict[str, Any]]:
        row = self.db.execute("SELECT * FROM tasks WHERE task_id=?", (task_id,)).fetchone()
        return dict(row) if row else None

    def incomplete(self) -> list[dict[str, Any]]:
        rows = self.db.execute(
            "SELECT * FROM tasks WHERE status IN ('accepted','generating','cancel_requested') ORDER BY updated_at"
        ).fetchall()
        return [dict(row) for row in rows]

    def close(self) -> None:
        self.db.close()
