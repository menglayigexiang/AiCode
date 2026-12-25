"""观察缓存的固定路径、SQLite 版本与事务。仅采集操作可以首次建库。"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import stat
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator


VERSION = 2
# 旧摘要的新增列均为 NULL。只在首次采集写事务中扩展，查询、清理不触发升级。
CHAT_COLUMNS = {
    "role": "TEXT CHECK (role IN ('user', 'assistant'))",
    "prompt_id": "TEXT",
    "turn_id": "TEXT",
    "message_id": "TEXT",
    "batch_index": "INTEGER",
    "final": "INTEGER CHECK (final IN (0, 1))",
}
SCHEMA = (
    """CREATE TABLE observations (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        agent       TEXT NOT NULL CHECK (length(trim(agent)) > 0),
        session_id  TEXT,
        turn        INTEGER CHECK (turn > 0),
        observed_at TEXT,
        created_at  TEXT NOT NULL,
        content     TEXT NOT NULL CHECK (length(trim(content)) > 0)
    )""",
    "CREATE INDEX by_time ON observations (coalesce(observed_at, created_at), id)",
    "CREATE INDEX by_session ON observations (agent, session_id, turn)",
)
ERRORS = (OSError, RuntimeError, ValueError, TypeError, OverflowError, sqlite3.Error)


def cache_dir() -> Path:
    """返回本机固定目录；拒绝路径重定向和清理过程中新的访问。"""
    parent = Path.home() / ".aicode"
    root = parent / "observations"
    for path in (parent, root):
        check_path(path, directory=True)
    if os.path.lexists(root / ".clearing"):
        raise RuntimeError("缓存正在清理")
    return root


def check_path(path: Path, *, directory: bool = False) -> bool:
    """不存在返回 False；拒绝链接、Windows 联接及类型不符的现有路径。"""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    reparse = getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    expected = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode) and info.st_nlink == 1
    if reparse or not expected:
        raise ValueError("缓存路径异常")
    return True


def utc(value: str) -> str:
    """将带时区的 ISO 8601 时间统一为 UTC，确保文本排序与时间顺序一致。"""
    if not isinstance(value, str):
        raise ValueError("时间必须是字符串")
    if value.endswith("Z"):  # Python 3.9 的 fromisoformat 需要显式偏移量。
        value = value[:-1] + "+00:00"
    moment = datetime.fromisoformat(value)
    if moment.tzinfo is None:
        raise ValueError("缺少时区")
    return moment.astimezone(timezone.utc).isoformat(timespec="microseconds")


def fingerprint(row: sqlite3.Row) -> str:
    """标记本次展示的整条证据；重建缓存后仅凭自增编号无法识别原件。"""
    fields = dict(row)
    if fields.get("role") is None:
        # 升级不能使已经展示给用户的旧摘要校验值失效。
        for key in CHAT_COLUMNS:
            fields.pop(key, None)
    canonical = json.dumps(fields, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


@contextmanager
def connection(*, write: bool = False, create: bool = False) -> Iterator[sqlite3.Connection | None]:
    """一次调用一个事务。空缓存查询返回 None；写入竞争最多等待 5 秒。"""
    root = cache_dir()
    if create:
        if not write:
            raise ValueError("只读访问不能初始化数据库")
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = root / "observations.db"
    exists = check_path(path)
    for suffix in ("-journal", "-wal", "-shm"):
        if check_path(root / (path.name + suffix)) and not exists:
            raise ValueError("缺少主数据库")
    if not exists and not create:
        yield None
        return

    mode = "rwc" if create else "rw" if write else "ro"
    db = sqlite3.connect(f"{path.as_uri()}?mode={mode}", uri=True, isolation_level=None, timeout=5)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA trusted_schema = OFF")
        if write:
            # 删除已审观察时同时清空 SQLite 页中释放的内容，不依赖编译时默认值。
            db.execute("PRAGMA secure_delete = ON")
        # 先取得写锁再判断版本，避免多个 Agent 同时首次建库。
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        version = db.execute("PRAGMA user_version").fetchone()[0]
        cache_dir()  # 等待锁期间可能已经开始清理。
        if version == 0 and create and not db.execute("SELECT 1 FROM sqlite_master").fetchone():
            for statement in SCHEMA:
                db.execute(statement)
            version = 1
        if version == 1 and create:
            for name, definition in CHAT_COLUMNS.items():
                db.execute(f"ALTER TABLE observations ADD COLUMN {name} {definition}")
            db.execute("""CREATE UNIQUE INDEX user_prompt ON observations(agent, session_id, prompt_id)
                          WHERE role = 'user' AND prompt_id IS NOT NULL""")
            db.execute("""CREATE UNIQUE INDEX assistant_message ON observations(agent, session_id, message_id)
                          WHERE role = 'assistant' AND message_id IS NOT NULL""")
            db.execute(f"PRAGMA user_version = {VERSION}")
        elif version not in (1, VERSION):
            raise ValueError("数据库版本不兼容")
        yield db
        db.commit()
    finally:
        # 包括校验中断和提交失败；关闭连接会回滚尚未提交的事务。
        db.close()
