"""Git remote-ext 的本地适配器。只使用 Windows 本机命名管道。"""
import _winapi
import argparse
import hashlib
import msvcrt
import os
from pathlib import Path
import re
import secrets
import shlex
import subprocess
import sys
import threading
from multiprocessing.connection import PipeConnection

import ntsecuritycon
import pywintypes
import win32api
import win32com.client
import win32pipe
import win32security


HERE = Path(__file__).resolve()
SID = win32security.GetTokenInformation(
    win32security.OpenProcessToken(win32api.GetCurrentProcess(), 8), 1
)[0]
INSTALL_ID = hashlib.sha256(
    (str(HERE).lower() + win32security.ConvertSidToStringSid(SID)).encode()
).hexdigest()[:16]
TASK = "AiCode-GitBridge-" + INSTALL_ID
OWNER = "AiCode/ac_git-bridge/" + INSTALL_ID
REPO = r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+"
START_TIMEOUT_MS = 30000


def scheduler():
    service = win32com.client.Dispatch("Schedule.Service")
    service.Connect()
    return service, service.GetFolder("\\")


def create_pipe(session):
    """仅允许当前用户打开一个本地双工管道实例，不接收远程客户端。"""
    acl = win32security.ACL()
    rights = ntsecuritycon.FILE_GENERIC_READ | ntsecuritycon.FILE_GENERIC_WRITE
    acl.AddAccessAllowedAce(win32security.ACL_REVISION, rights, SID)
    security = pywintypes.SECURITY_ATTRIBUTES()
    security.SECURITY_DESCRIPTOR.SetSecurityDescriptorDacl(True, acl, False)
    handle = win32pipe.CreateNamedPipe(
        r"\\.\pipe\AiCode-GitBridge-" + session,
        win32pipe.PIPE_ACCESS_DUPLEX | _winapi.FILE_FLAG_OVERLAPPED
        | _winapi.FILE_FLAG_FIRST_PIPE_INSTANCE,
        win32pipe.PIPE_TYPE_MESSAGE | win32pipe.PIPE_READMODE_MESSAGE
        | win32pipe.PIPE_REJECT_REMOTE_CLIENTS,
        1, 65536, 65536, 0, security,
    )
    return PipeConnection(handle.Detach())


def connect_worker(pipe, session, launch, timeout=START_TIMEOUT_MS):
    """先监听再启动，避免并发操作串线。启动失败不回退到其他传输。"""
    pending = _winapi.ConnectNamedPipe(pipe.fileno(), overlapped=True)
    try:
        launch(session)
        if _winapi.WaitForSingleObject(pending.event, timeout) != 0:
            raise TimeoutError("MyNet 未连接，请检查任务状态、解释器和依赖")
    except BaseException:
        pending.cancel()
        raise
    finally:
        _, err = pending.GetOverlappedResult(True)
    if err:
        raise OSError(err, "连接 MyNet 失败")


def launch_task(session):
    _, folder = scheduler()
    try:
        task = folder.GetTask(TASK)
    except pywintypes.com_error as exc:
        raise RuntimeError("无法读取 MyNet 任务，请先用 setup.py 检查注册状态") from exc
    if (task.Definition.RegistrationInfo.Source != OWNER or not task.Enabled
            or not task.Definition.Settings.AllowDemandStart):
        raise RuntimeError("任务不匹配或已停用，请检查 setup.py status")
    task.Run(session)


def relay(service, repo):
    """第一条消息传递服务与仓库。空消息只结束上行，下行继续读到退出状态。"""
    for fd in (0, 1):
        msvcrt.setmode(fd, os.O_BINARY)
    session = secrets.token_hex(16)
    with create_pipe(session) as pipe:
        connect_worker(pipe, session, launch_task)
        pipe.send_bytes(f"{service} {repo}".encode("ascii"))

        def upload():
            try:
                while True:
                    chunk = os.read(0, 32768)
                    pipe.send_bytes(chunk)
                    if not chunk:
                        return
            except (OSError, EOFError):
                pipe.close()

        threading.Thread(target=upload, daemon=True).start()
        while True:
            frame = pipe.recv_bytes(65536)
            if frame[:1] == b"X" and len(frame) == 2:
                return frame[1]
            if frame[:1] not in (b"O", b"E"):
                raise ValueError("MyNet 返回未知消息")
            target = sys.stdout.buffer if frame[0] == ord("O") else sys.stderr.buffer
            target.write(frame[1:])
            target.flush()


def repository(value):
    if not re.fullmatch(REPO, value) or value.split("/")[1].removesuffix(".git") in ("", ".", ".."):
        raise argparse.ArgumentTypeError("需要 GitHub OWNER/REPO")
    return value


def git(*args):
    return subprocess.check_output(["git", *args], text=True, encoding="utf-8").strip()


def remote(name="origin", push=False):
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", name):
        raise ValueError("需要具名 Git 远端")
    args = ["remote", "get-url", "--all"]
    urls = git(*args, *(["--push"] if push else []), name).splitlines()
    if len(urls) != 1:
        raise ValueError(f"请先确认唯一的 {name} 地址")
    return urls[0]


def github_repo(url):
    match = re.fullmatch(
        rf"(?:git@github\.com:|ssh://git@github\.com/|ssh://git@ssh\.github\.com:443/|https://github\.com/)({REPO})",
        url,
    )
    if not match:
        raise ValueError("只支持不含凭据的 GitHub 仓库地址")
    return repository(match[1]).removesuffix(".git") + ".git"


def transport(url):
    """仅在本次 Git 命令中改写 URL，clone 保存原 GitHub 地址。"""
    repo = github_repo(url)

    def ext_path(path):
        return Path(path).as_posix().replace("%", "%%").replace(" ", "% ")

    ext = f"ext::{ext_path(sys.executable)} -I -B {ext_path(HERE)} relay %S {repo}"
    return ["git", "-c", f"url.{ext}.insteadOf={url}", "-c", "submodule.recurse=false"]


def invoke(url, *args, capture=False):
    # 仅此次子进程允许 ext，映射不匹配时禁止 Git 改走 ssh/https。
    env = dict(os.environ, GIT_ALLOW_PROTOCOL="ext", GIT_TERMINAL_PROMPT="0",
               GIT_LFS_SKIP_SMUDGE="1")
    return subprocess.run(
        [*transport(url), *args], env=env,
        stdout=subprocess.PIPE if capture else None,
    )


def check_branch(branch):
    if branch.startswith("-") or git("check-ref-format", "--branch", branch) != branch:
        raise ValueError("分支名无效")


def check_tag(tag):
    if tag.startswith("-") or git("check-ref-format", "--normalize", "refs/tags/" + tag) != "refs/tags/" + tag:
        raise ValueError("标签名无效")


def positive(value):
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("需要正整数")
    return number


def read_command(args):
    """由原生 Git 处理选定的读操作，不接受可替换传输程序的任意参数。"""
    repo = getattr(args, "repo", None)
    url = "git@github.com:" + repo.removesuffix(".git") + ".git" if repo else remote(args.remote)
    if args.action == "ls-remote":
        flags = [flag for flag, enabled in (
            ("--heads", args.heads), ("--tags", args.tags), ("--refs", args.refs),
            ("--symref", args.symref)) if enabled]
        return invoke(url, "ls-remote", *flags, "--", url, *args.pattern).returncode
    if args.action == "pull":
        check_branch(args.branch)
        if git("branch", "--show-current") != args.branch:
            raise ValueError("请先切换至同名本地分支")
        mode = ["--ff-only"] if args.mode == "ff-only" else (
            ["--rebase"] if args.mode == "rebase" else ["--no-rebase", "--ff", "--no-edit"])
        return invoke(url, "pull", *mode, "--no-recurse-submodules",
                      args.remote, "refs/heads/" + args.branch).returncode
    flags = ["--no-recurse-submodules"]
    if args.depth:
        flags.append(f"--depth={args.depth}")
    if args.no_tags:
        flags.append("--no-tags")
    if args.action == "clone":
        if args.branch:
            check_branch(args.branch)
            flags.append("--branch=" + args.branch)
        if args.single_branch:
            flags.append("--single-branch")
        if args.no_checkout:
            flags.append("--no-checkout")
        if args.bare:
            flags.append("--bare")
        if args.filter:
            flags.append("--filter=" + args.filter)
        return invoke(url, "clone", *flags, "--", url, args.directory).returncode

    if args.unshallow:
        flags.append("--unshallow")
    if args.deepen:
        flags.append(f"--deepen={args.deepen}")
    if args.tags:
        flags.append("--tags")
    if args.prune:
        flags.append("--prune")
    specs = []
    if args.branch:
        check_branch(args.branch)
        specs.append("refs/heads/" + args.branch)
    if args.tag:
        check_tag(args.tag)
        specs.append(f"refs/tags/{args.tag}:refs/tags/{args.tag}")
    if args.pr:
        # PR 的头提交不覆盖本地分支，也不合并到工作区。
        specs.append(f"+refs/pull/{args.pr}/head:refs/github/{args.remote}/pull/{args.pr}/head")
    return invoke(url, "fetch", *flags, args.remote, *specs).returncode


def read_sha(url, ref):
    """ls-remote 的模式也匹配路径后缀，只有完整引用名一致才算命中。"""
    result = invoke(url, "ls-remote", "--refs", url, ref, capture=True)
    if result.returncode:
        raise RuntimeError("无法核实远端 SHA")
    found = None
    for line in result.stdout.splitlines():
        oid, sep, name = line.partition(b"\t")
        if not sep or not re.fullmatch(rb"[0-9a-f]{40}", oid):
            raise RuntimeError("远端引用格式异常")
        if name == ref.encode("utf-8"):
            if found is not None:
                raise RuntimeError("远端返回重复引用")
            found = oid.decode("ascii")
    return found or "missing"


def guard_update(lines, ref, sha, before):
    """用 Git 本次实际接收的旧值校验更新，保留原有 pre-push 钩子。"""
    expected = "0" * 40 if before == "missing" else before
    changes = [line.decode("utf-8").split() for line in lines]
    if len(changes) != 1 or changes[0][1:] != [sha, ref, expected]:
        raise ValueError("实际推送分支或 SHA 与确认值不符，已停止")


def push_guard(ref, sha, before):
    name = "aicode-check-" + secrets.token_hex(8)
    command = shlex.join([Path(sys.executable).as_posix(), "-I", "-B",
                          HERE.as_posix(), "check-update", ref, sha, before])
    options = ["-c", f"hook.{name}.event=pre-push", "-c", f"hook.{name}.command={command}"]
    if name not in git(*options, "hook", "list", "pre-push").splitlines():
        raise RuntimeError("需要支持并启用配置式 pre-push 钩子的 Git")
    return options


def push(args):
    check_branch(args.branch)
    url = remote(push=True)
    ref = "refs/heads/" + args.branch
    sha = args.confirm_sha
    if not re.fullmatch("[0-9a-f]{40}", sha) or git("rev-parse", "--verify", ref) != sha:
        raise ValueError("本地分支与确认 SHA 不一致")
    if url != args.confirm_url or url != remote():
        raise ValueError("读取、推送地址或确认地址不一致")
    before = read_sha(url, ref)
    if before == sha:
        print("PUSH_VERIFIED", ref, sha)
        return 0
    if before != args.expected_remote:
        raise ValueError("远端已变化，请重新确认")
    if before != "missing":
        subprocess.run(["git", "merge-base", "--is-ancestor", before, sha], check=True)
    if git("rev-parse", "--verify", ref) != sha:
        raise ValueError("预检期间本地分支发生变化，请重新确认")
    # 使用具名远端，让 Git 按其 fetch 映射维护远端跟踪分支。
    result = invoke(url, *push_guard(ref, sha, before), "-c", "push.followTags=false",
                    "-c", "remote.origin.mirror=false",
                    "push", "--recurse-submodules=no", "origin", f"{sha}:{ref}")
    if read_sha(url, ref) != sha:
        raise RuntimeError("推送未通过回读校验，请勿自动重试")
    print("PUSH_VERIFIED", ref, sha)
    if result.returncode:
        print("推送命令异常，但目标 SHA 已回读一致", file=sys.stderr)
    return 0


def main():
    if sys.argv[1:2] == ["check-update"]:
        guard_update(sys.stdin.buffer, *sys.argv[2:5])
        return 0
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    bridge = commands.add_parser("relay")
    bridge.add_argument("service", choices=["git-upload-pack", "git-receive-pack"])
    bridge.add_argument("repo", type=repository)
    named = argparse.ArgumentParser(add_help=False)
    named.add_argument("--remote", default="origin", help="已配置的 GitHub 远端名")
    ls = commands.add_parser("ls-remote", parents=[named])
    ls.add_argument("repo", nargs="?", type=repository)
    for flag in ("heads", "tags", "refs", "symref"):
        ls.add_argument("--" + flag, action="store_true")
    ls.add_argument("--pattern", action="append", default=[])
    clone = commands.add_parser("clone")
    clone.add_argument("repo", type=repository)
    clone.add_argument("directory")
    clone.add_argument("-b", "--branch")
    clone.add_argument("--depth", type=positive)
    clone.add_argument("--filter", choices=("blob:none", "tree:0"))
    for flag in ("no-tags", "single-branch", "bare", "no-checkout"):
        clone.add_argument("--" + flag, action="store_true")
    fetch = commands.add_parser("fetch", parents=[named])
    fetch.add_argument("--prune", action="store_true")
    depth = fetch.add_mutually_exclusive_group()
    depth.add_argument("--depth", type=positive)
    depth.add_argument("--deepen", type=positive)
    depth.add_argument("--unshallow", action="store_true")
    tags = fetch.add_mutually_exclusive_group()
    tags.add_argument("--tags", action="store_true")
    tags.add_argument("--no-tags", action="store_true")
    selection = fetch.add_mutually_exclusive_group()
    selection.add_argument("--branch")
    selection.add_argument("--tag")
    selection.add_argument("--pr", type=positive)
    pull = commands.add_parser("pull", parents=[named])
    pull.add_argument("branch")
    pull.add_argument("--mode", choices=("ff-only", "merge", "rebase"), default="ff-only")
    publish = commands.add_parser("push")
    publish.add_argument("branch")
    for option in ("confirm-url", "confirm-sha", "expected-remote"):
        publish.add_argument("--" + option, required=True)
    args = parser.parse_args()
    if args.action == "relay":
        return relay(args.service, args.repo)
    if args.action == "push":
        return push(args)
    if args.action == "ls-remote" and args.repo and args.remote != "origin":
        parser.error("仓库和 --remote 只能指定一项")
    return read_command(args)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, RuntimeError, ValueError, EOFError, argparse.ArgumentTypeError, subprocess.SubprocessError,
            pywintypes.error, pywintypes.com_error) as exc:
        print(f"GitBridge: {exc or type(exc).__name__}", file=sys.stderr)
        sys.exit(1)
