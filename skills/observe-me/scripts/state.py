"""本机观察开关：仅接受固定位置的空普通文件，不访问观察数据库。"""

import argparse
import json
import os
import stat
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

sys.path.insert(0, str(Path(__file__).resolve().parent))
from database import check_path


def marker() -> Path:
    """固定在缓存目录之外，确保清理缓存不影响开关。"""
    return Path.home() / ".aicode" / "observe-me.enabled"


def is_enabled() -> bool:
    """只读检查。缺失即关闭；异常向调用者报错，不能当作开启或尝试修复。"""
    path = marker()
    if not check_path(path.parent, directory=True):
        return False
    # 只取一次元数据，避免并发关闭时先判定存在、再读取大小却找不到文件。
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    reparse = getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    if reparse or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size != 0:
        raise ValueError("标记必须是独立的空普通文件")
    return True


@contextmanager
def switch_lock(path: Path) -> Iterator[None]:
    """Windows 同一路径的多个删除句柄可能同时成功，仅在切换瞬间串行化。

    排他创建的临时锁由系统随句柄关闭删除，进程异常退出也不留下锁。
    POSIX 的排他创建和 unlink 本身能区分哪个进程完成了切换。
    """
    if os.name != "nt":
        yield
        return
    flags = os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_TEMPORARY
    deadline = time.monotonic() + 2
    while True:
        try:
            handle = os.open(path.with_suffix(".lock"), flags, 0o600)
            break
        except (FileExistsError, PermissionError):
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.01)
    try:
        yield
    finally:
        os.close(handle)


def set_enabled(enabled: bool) -> bool:
    """按用户指令切换并复核；返回本次是否实际创建或移除了标记。"""
    path = marker()
    if not check_path(path.parent, directory=True):
        if not enabled:
            return False
        path.parent.mkdir(mode=0o700, exist_ok=True)
        check_path(path.parent, directory=True)
    with switch_lock(path):
        if is_enabled() == enabled:
            return False
        changed = True
        try:
            if enabled:
                path.touch(mode=0o600, exist_ok=False)
            else:
                path.unlink()
        except (FileExistsError, FileNotFoundError):
            changed = False  # 另一进程可能已完成同一操作，以下复核结果。
        if is_enabled() != enabled:
            raise RuntimeError("开关状态已改变")
        return changed


def main() -> None:
    """status 不产生文件；enable 和 disable 只能由用户主动调用的控制技能使用。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("status", "enable", "disable"))
    command = parser.parse_args().command
    if command == "status":
        result = {"enabled": is_enabled()}
    else:
        enabled = command == "enable"
        result = {"enabled": enabled, "changed": set_enabled(enabled)}
    print(json.dumps(result))


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, ValueError):
        sys.exit("无法确认观察开关状态，请检查标记文件类型、路径及权限。")
