"""从标准输入接收一条脱敏观察，发布为不可覆盖的待审核 JSON 文件。"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path


TYPES = {"new", "support", "supplement", "conflict", "negation"}
REQUIRED = {"agent", "category", "type", "context", "observation", "hypothesis", "source"}
OPTIONAL = {"alternative", "related_rule"}


def observation_dir() -> Path:
    """创建或复用当前用户的缓存目录；不同进程可以同时初始化。"""
    root = Path.home() / ".aicode" / "observations"
    for name in ("pending", "reviewed"):
        (root / name).mkdir(mode=0o700, parents=True, exist_ok=True)
    return root


def validate(data: dict) -> None:
    """检查单条观察的字段和摘要长度；语义脱敏由采集者在传入前完成。"""
    if not isinstance(data, dict) or not REQUIRED <= data.keys() <= REQUIRED | OPTIONAL:
        raise ValueError("观察字段不完整或包含额外字段")
    categories = data["category"]
    if not isinstance(categories, list) or not categories:
        raise ValueError("观察维度必须为非空列表")
    texts = [data[key] for key in REQUIRED - {"category"}]
    texts.extend(data[key] for key in OPTIONAL if data.get(key) is not None)
    for text in [*categories, *texts]:
        if not isinstance(text, str) or not text.strip() or len(text) > 500 or "\n" in text or "\r" in text:
            raise ValueError("只接收非空的单行短摘要")
    if data["type"] not in TYPES:
        raise ValueError("未知观察类型")


def publish(path: Path, data: dict) -> None:
    """在目标目录完整写入 data 后，原子创建 path；同名时失败，绝不替换原文件。"""
    stream = tempfile.NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False)
    temporary = Path(stream.name)
    try:
        with stream:
            stream.write((json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
        # 硬链接不会像 POSIX rename 那样覆盖已有目标，审核者之间也不必共享锁。
        os.link(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def record(data: dict) -> Path:
    """验证一条已脱敏的观察，补充 UTC 时间并返回新记录的路径。"""
    validate(data)
    now = datetime.now(timezone.utc)
    path = observation_dir() / "pending" / f"{now:%Y%m%d-%H%M%S}-{uuid.uuid4().hex}.json"
    publish(path, {"timestamp": now.isoformat(), **data})
    return path


if __name__ == "__main__":
    try:
        record(json.loads(sys.stdin.buffer.read().decode("utf-8")))
    except (OSError, RuntimeError, ValueError, TypeError):
        # 不在错误日志中回显输入、用户名或其他个人信息。
        sys.exit("Observation not saved: check input and local storage.")
