"""在 AiCode 仓库中列出观察或按文件名归档一条已授权的审核结果。"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

# 审核只在正式仓库中执行，直接复用同一版本的存储约定；采集技能可独立安装。
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "observe-me" / "scripts"))
from record import observation_dir, publish, validate


FILENAME = re.compile(r"[0-9]{8}-[0-9]{6}-[0-9a-f]{32}\.json")
DECISIONS = ("accepted", "rejected")


def read_entry(path: Path, reviewed: bool = False) -> dict:
    """只读取本技能格式的普通文件；reviewed 为真时同时验证审核结果。"""
    if path.is_symlink() or not path.is_file():
        raise ValueError("记录不是普通文件")
    entry = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(entry, dict):
        raise ValueError("记录不是对象")
    fields = entry.copy()
    datetime.fromisoformat(fields.pop("timestamp", ""))
    if reviewed:
        if fields.pop("decision", None) not in DECISIONS:
            raise ValueError("未知审核结果")
        datetime.fromisoformat(fields.pop("reviewed_at", ""))
    validate(fields)
    return entry


def entries(state: str):
    """枚举本次快照中的 pending 或 reviewed 记录，跳过临时文件和损坏记录。"""
    root = observation_dir()
    for path in sorted((root / state).glob("*.json")):
        if not FILENAME.fullmatch(path.name):
            continue
        try:
            entry = read_entry(path, state == "reviewed")
        except FileNotFoundError:
            continue  # 其他审核进程已归档。
        except (OSError, ValueError, TypeError):
            print(f"Skipped unreadable observation: {path.name}", file=sys.stderr)
            continue
        archived = root / "reviewed" / path.name
        if state == "pending" and archived.exists():
            # 归档发布后若移除待审副本时中断，只排除已完整归档的同一份证据。
            try:
                history = read_entry(archived, reviewed=True)
                del history["decision"], history["reviewed_at"]
                if history == entry:
                    continue
            except (OSError, ValueError, TypeError):
                pass
            print(f"Conflicting archive: {path.name}", file=sys.stderr)
        yield {"file": path.name, **entry}


def archive(filename: str, decision: str) -> None:
    """按已确认的文件名和结果归档；继续观察不调用此函数。"""
    if not FILENAME.fullmatch(filename) or decision not in DECISIONS:
        raise ValueError("无效的记录名或审核结果")
    root = observation_dir()
    source = root / "pending" / filename
    target = root / "reviewed" / filename
    entry = read_entry(source)
    result = {**entry, "decision": decision, "reviewed_at": datetime.now(timezone.utc).isoformat()}
    # 只有成功发布的进程才移除待审副本；失败或并发冲突均不覆盖历史。
    publish(target, result)
    source.unlink()


def main() -> None:
    """列表输出为 UTF-8 JSON Lines；归档命令每次只接受一个文件名。"""
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("pending")
    commands.add_parser("reviewed")
    save = commands.add_parser("archive")
    save.add_argument("filename")
    save.add_argument("decision", choices=DECISIONS)
    args = parser.parse_args()
    if args.command == "archive":
        archive(args.filename, args.decision)
    else:
        for entry in entries(args.command):
            sys.stdout.buffer.write((json.dumps(entry, ensure_ascii=False) + "\n").encode("utf-8"))


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, ValueError, TypeError):
        sys.exit("Review operation incomplete: check pending and reviewed before retrying.")
