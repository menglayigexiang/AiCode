"""为当前登录用户注册按需启动的 MyNet 任务，无触发器或提权。"""
import argparse
from pathlib import Path
import subprocess
import sys

import pywintypes
import win32security

from git_bridge import OWNER, SID, TASK, scheduler


def lookup(folder):
    try:
        task = folder.GetTask(TASK)
    except pywintypes.com_error as exc:
        if exc.hresult == -2147024894 or (exc.excepinfo and exc.excepinfo[5] == -2147024894):
            return None
        raise
    if task.Definition.RegistrationInfo.Source != OWNER:
        raise RuntimeError("同名任务不属于当前安装，已停止")
    return task


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("install", "status", "uninstall"))
    parser.add_argument("--key", type=Path)
    args = parser.parse_args()
    service, folder = scheduler()
    task = lookup(folder)
    if args.action == "status":
        print(TASK, "未注册" if task is None else
              f"enabled={task.Enabled} running={task.GetInstances(0).Count} last={task.LastTaskResult}")
        return int(task is None or not task.Enabled)
    if args.action == "uninstall":
        if task:
            if task.GetInstances(0).Count:
                raise RuntimeError("仍有传输正在运行")
            folder.DeleteTask(TASK, 0)
        print(TASK, "已移除")
        return 0

    import paramiko  # 在注册前验证运行依赖可用
    worker = Path(__file__).resolve().with_name("mynet.py")
    if not worker.is_file():
        raise RuntimeError("请从已同步的 Skill 目录运行 setup.py")
    if not args.key or not args.key.is_file() or args.key.suffix.lower() == ".pub":
        parser.error("请使用 --key 指定现有的 GitHub SSH 私钥文件")
    key = args.key.resolve()
    if any(str(p).startswith("\\\\") or "%" in str(p) or "$(" in str(p)
           for p in (worker, key, sys.executable)):
        parser.error("请使用本地路径，避免任务计划程序的变量替换")
    command = subprocess.list2cmdline(["-I", "-B", str(worker), "--key", str(key), "$(Arg0)"])
    if task:
        action = task.Definition.Actions.Item(1)
        if action.Path != sys.executable or action.Arguments != command or not task.Enabled:
            raise RuntimeError("已有任务配置不同，请检查并卸载旧任务后再注册")
        print(TASK, "已注册")
        return 0
    definition = service.NewTask(0)
    definition.RegistrationInfo.Source = OWNER
    definition.RegistrationInfo.Description = "AiCode GitBridge 按需启动 GitHub SSH 数据传输"
    settings = definition.Settings
    settings.AllowDemandStart = True
    settings.MultipleInstances = 0  # TASK_INSTANCES_PARALLEL
    settings.DisallowStartIfOnBatteries = False
    settings.StopIfGoingOnBatteries = False
    settings.ExecutionTimeLimit = "PT0S"
    name, domain, _ = win32security.LookupAccountSid(None, SID)
    user = f"{domain}\\{name}"
    definition.Principal.UserId = user
    definition.Principal.LogonType = 3  # TASK_LOGON_INTERACTIVE_TOKEN
    definition.Principal.RunLevel = 0
    action = definition.Actions.Create(0)
    action.Path = sys.executable
    action.Arguments = command
    folder.RegisterTaskDefinition(TASK, definition, 2, user, None, 3)  # TASK_CREATE
    print(TASK, "已注册")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (RuntimeError, OSError, pywintypes.com_error) as exc:
        sys.exit(f"GitBridge setup: {exc}")
