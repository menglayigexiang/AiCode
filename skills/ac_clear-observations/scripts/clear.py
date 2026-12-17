"""只检查或按确认的快照清理本机观察目录；不依赖采集技能，也不接受路径参数。"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import stat
import sys
from contextlib import closing
from pathlib import Path


DATABASE = "observations.db"
MARKER = ".clearing"


def checked_stat(path: Path) -> os.stat_result:
    """不跟随符号链接、Windows 联接或挂载点；拒绝特殊文件及硬链接。"""
    info = path.lstat()
    if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError("不能清理重解析点")
    if stat.S_ISDIR(info.st_mode):
        if os.path.ismount(path):
            raise ValueError("不能清理挂载点")
    elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("非普通文件或链接")
    return info


def target() -> Path | None:
    """逐层检查固定路径；不存在时不创建任何文件或目录。"""
    parent = Path.home() / ".aicode"
    root = parent / "observations"
    for path in (parent, root):
        try:
            info = checked_stat(path)
        except FileNotFoundError:
            return None
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError("缓存路径不是目录")
    return root


def inventory(root: Path, *, clearing: bool = False) -> tuple[dict, dict[Path, os.stat_result]]:
    """只列元数据。清单包含目录身份及所有子项，按子项优先的顺序返回。"""
    info = checked_stat(root)
    digest = hashlib.sha256(str((root, info.st_dev, info.st_ino)).encode())
    paths = {}
    summary = {"path": str(root), "bytes": 0, "files": 0, "legacy_json": 0}

    def visit(directory: Path) -> None:
        for path in sorted(directory.iterdir()):
            if path == root / MARKER:
                if clearing:
                    continue
                raise ValueError("有未结束的清理操作")
            node = checked_stat(path)
            relative = path.relative_to(root)
            identity = (str(relative), node.st_dev, node.st_ino, node.st_mode,
                        node.st_size, node.st_mtime_ns, node.st_ctime_ns)
            digest.update(repr(identity).encode())
            if stat.S_ISDIR(node.st_mode):
                visit(path)
            else:
                summary["files"] += 1
                summary["bytes"] += node.st_size
                if relative.parts[0] in ("pending", "reviewed") and path.suffix == ".json":
                    summary["legacy_json"] += 1
            paths[path] = node

    visit(root)
    summary["token"] = digest.hexdigest()
    return summary, paths


def count_records(root: Path) -> int | None:
    """只读统计，不生成 SQLite 辅助文件。损坏或存在未合并日志时不猜测数量。"""
    path = root / DATABASE
    if any((root / (DATABASE + ext)).exists() for ext in ("-wal", "-journal")):
        return None
    if not path.exists():
        return 0
    try:
        with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro&immutable=1", uri=True)) as db:
            db.execute("PRAGMA trusted_schema = OFF")
            return db.execute("SELECT count(*) FROM observations").fetchone()[0]
    except sqlite3.Error:
        return None


def inspect() -> dict:
    """返回供用户确认的范围和快照标识，不输出任何观察内容。"""
    root = target()
    if root is None:
        return {"exists": False}
    summary, _ = inventory(root)
    return {"exists": True, **summary, "count": count_records(root)}


def check_idle(path: Path) -> None:
    """从独立进程非阻塞探测数据库和辅助文件上的锁，不打开 SQLite 写事务。

    清理标记阻止技能发起新事务。探测覆盖 SQLite 主文件的锁区和 WAL 共享内存锁，
    即使数据库损坏也能检查；文件句柄须在 Windows 删除之前关闭。
    """
    with path.open("r+b") as stream:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 0x7fffffff)
            msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 0x7fffffff)
        else:
            import fcntl
            fcntl.lockf(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.lockf(stream, fcntl.LOCK_UN)


def clear(token: str) -> dict:
    """只删除用户看到的清单。确认后范围改变、正在使用或路径异常均停止。"""
    root = target()
    if root is None or inventory(root)[0]["token"] != token:
        raise ValueError("清理范围已改变")
    original = checked_stat(root)
    marker = root / MARKER
    marker.touch(exist_ok=False)
    marker_info = checked_stat(marker)

    def check_root() -> None:
        """防止清理期间目录被替换后继续删除同名文件。"""
        if target() != root or not os.path.samestat(original, checked_stat(root)):
            raise ValueError("清理目录已改变")

    try:
        check_root()
        summary, paths = inventory(root, clearing=True)
        if summary["token"] != token:
            raise ValueError("清理范围已改变")
        for path in paths:
            if path.parent == root and path.name.startswith(DATABASE):
                check_idle(path)
        if inventory(root, clearing=True)[0]["token"] != token:
            raise ValueError("清理范围已改变")
        # 不递归删除复核后新出现的文件；意外剩余项会阻止目录移除。
        for path, expected in paths.items():
            check_root()
            for parent in path.parents:
                if parent == root:
                    break
                if not os.path.samestat(paths[parent], checked_stat(parent)):
                    raise ValueError("子目录已改变")
            current = checked_stat(path)
            if not os.path.samestat(expected, current):
                raise ValueError("清单中的项目已被替换")
            if stat.S_ISDIR(current.st_mode):
                path.rmdir()
            else:
                if expected.st_size != current.st_size or expected.st_mtime_ns != current.st_mtime_ns:
                    raise ValueError("清单中的文件已改变")
                path.unlink()
    finally:
        check_root()
        if not os.path.samestat(marker_info, checked_stat(marker)):
            raise ValueError("清理标记已改变")
        marker.unlink()
    root.rmdir()
    if os.path.lexists(root):
        raise RuntimeError("目录仍存在")
    return {"removed": True, "files": summary["files"], "bytes": summary["bytes"]}


def main() -> None:
    """inspect 仅读取，clear 必须显式携带上次展示的确认标识。"""
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("inspect")
    commands.add_parser("clear").add_argument("--confirm", required=True)
    args = parser.parse_args()
    result = inspect() if args.command == "inspect" else clear(args.confirm)
    sys.stdout.buffer.write((json.dumps(result, ensure_ascii=False) + "\n").encode("utf-8"))


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, ValueError):
        sys.exit("操作未完成：请检查目录、文件占用和清理范围，重新检查并确认后再试。")
