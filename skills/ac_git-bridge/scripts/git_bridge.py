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


def relay(service, repo, write=None):
    """第一条消息传递服务与仓库。空消息只结束上行，下行继续读到退出状态。"""
    stream = service in ("git-upload-pack", "git-receive-pack")
    if stream:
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

        if stream:
            threading.Thread(target=upload, daemon=True).start()
        while True:
            frame = pipe.recv_bytes(65536)
            if frame[:1] == b"X" and len(frame) == 2:
                return frame[1]
            if frame[:1] not in (b"O", b"E"):
                raise ValueError("MyNet 返回未知消息")
            if write is not None and frame[:1] == b"O":
                write(frame[1:])
                continue
            target = sys.stdout.buffer if frame[0] == ord("O") else sys.stderr.buffer
            target.write(frame[1:])
            target.flush()


def repository(value):
    if not re.fullmatch(REPO, value) or value.split("/")[1].removesuffix(".git") in ("", ".", ".."):
        raise argparse.ArgumentTypeError("需要 GitHub OWNER/REPO")
    return value


def git(*args):
    # 本地预检不能触发部分克隆的隐式联网，缺少对象时由调用方显式 fetch。
    return subprocess.check_output(["git", "--no-lazy-fetch", *args], text=True, encoding="utf-8").strip()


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
        rf"(?ai:git@github\.com:|ssh://git@github\.com(?::22)?/|"
        rf"ssh://git@ssh\.github\.com:443/|https://github\.com(?::443)?/)({REPO})/?",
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
        # 保证后续默认远端与子模块校验一致，不受 clone.defaultRemoteName 影响。
        return invoke(url, "clone", "--origin=origin", *flags, "--", url, args.directory).returncode

    if args.unshallow:
        flags.append("--unshallow")
    if args.deepen:
        flags.append(f"--deepen={args.deepen}")
    if args.tags:
        flags.append("--tags")
    if args.prune:
        flags.append("--prune")
    if args.refetch:
        flags.extend(["--refetch", "--no-filter"])
    specs = []
    if args.branch:
        check_branch(args.branch)
        specs.append(f"+refs/heads/{args.branch}:refs/remotes/{args.remote}/{args.branch}")
    if args.tag:
        check_tag(args.tag)
        specs.append(f"refs/tags/{args.tag}:refs/tags/{args.tag}")
    if args.pr:
        # PR 的头提交不覆盖本地分支，也不合并到工作区。
        specs.append(f"+refs/pull/{args.pr}/head:refs/github/{args.remote}/pull/{args.pr}/head")
    if (args.refetch and (args.unshallow or args.deepen or args.depth)
            and git("rev-parse", "--is-shallow-repository") == "true"):
        # 加深时服务端可能把原浅边界当作已有对象，先补齐该边界内选定历史的内容。
        # 指定单一来源时先只写对象。否则沿用具名远端的完整映射（可能含通配和排除规则）。
        sources = (["--refmap=", url, specs[0].lstrip("+").split(":", 1)[0]]
                   if specs else [args.remote])
        first = invoke(url, "fetch", "--refetch", "--no-filter", "--no-tags", "--no-prune",
                       "--no-write-fetch-head", "--no-recurse-submodules", *sources)
        if first.returncode:
            return first.returncode
    return invoke(url, "fetch", *flags, args.remote, *specs).returncode


def update_submodules(root, recursive, ancestors=frozenset()):
    """逐层解析 .gitmodules，只通过当前模块已核实的 GitHub URL 更新固定提交。"""
    root = root.resolve()
    manifest = root / ".gitmodules"
    if not manifest.exists():
        return
    if manifest.is_symlink() or not manifest.is_file():
        raise ValueError("无效的 .gitmodules")
    raw = subprocess.run(
        ["git", "-C", str(root), "config", "--no-includes", "-z", "--file", ".gitmodules",
         "--get-regexp", r"^submodule\..*\.path$"], stdout=subprocess.PIPE,
    )
    if raw.returncode == 1 and not raw.stdout:
        return
    raw.check_returncode()
    for record in raw.stdout.decode("utf-8").split("\0"):
        if not record:
            continue
        field, path = record.split("\n", 1)
        dest = (root / path).resolve()
        if not path or Path(path).anchor or ".." in Path(path).parts or root not in dest.parents:
            raise ValueError("子模块路径必须在当前工作区内")
        args = ["-C", str(root), "--literal-pathspecs"]
        # init 只登记本地子模块配置，由原生 Git 处理相对地址。
        git(*args, "submodule", "init", "--", path)
        key = field.removesuffix(".path") + ".url"
        url = git("-C", str(root), "config", "--local", "--get", key)
        repo = github_repo(url)
        if (dest / ".git").exists():
            actual = git("-C", str(dest), "remote", "get-url", "--all", "origin")
            if actual != url:
                raise ValueError("已检出的子模块与登记地址不一致，请核对子模块的 origin")
        entry = git(*args, "ls-files", "--stage", "--", path)
        match = re.match(r"160000 ([0-9a-f]{40}) 0\t", entry)
        if not match:
            raise ValueError(f"找不到唯一的子模块固定提交 {path}")
        marker = (repo.lower(), match[1])
        if marker in ancestors:
            raise ValueError("检测到循环子模块")
        result = invoke(url, *args, "submodule", "update", "--init", "--checkout", "--", path)
        result.check_returncode()
        if git("-C", str(dest), "rev-parse", "--verify", "HEAD") != match[1]:
            raise RuntimeError(f"子模块提交校验失败 {path}")
        if recursive:
            update_submodules(dest, recursive, ancestors | {marker})


def read_refs(url, refs):
    """ls-remote 的模式也匹配路径后缀，只有完整引用名一致才算命中。"""
    result = invoke(url, "ls-remote", "--refs", url, *refs, capture=True)
    if result.returncode:
        raise RuntimeError("无法核实远端 SHA")
    found = dict.fromkeys(refs, "missing")
    requested = {ref.encode("utf-8"): ref for ref in refs}
    for line in result.stdout.splitlines():
        oid, sep, name = line.partition(b"\t")
        if not sep or not re.fullmatch(rb"[0-9a-f]{40}", oid):
            raise RuntimeError("远端引用格式异常")
        if name in requested:
            ref = requested[name]
            if found[ref] != "missing":
                raise RuntimeError("远端返回重复引用")
            found[ref] = oid.decode("ascii")
    return found


def read_sha(url, ref):
    return read_refs(url, [ref])[ref]


def guard_update(lines, *fields):
    """核对 Git 实际收到的全部更新，禁止遗漏、多发、重复和预检后变化。"""
    expected = []
    zero = "0" * 40
    for ref, sha, before in zip(*[iter(fields)] * 3, strict=True):
        expected.append((zero if sha == "missing" else sha, ref, zero if before == "missing" else before))
    changes = [tuple(line.decode("utf-8").rstrip("\r\n").split(" ")[1:]) for line in lines]
    if not expected or sorted(changes) != sorted(expected):
        raise ValueError("实际推送引用或 SHA 与确认值不符，已停止")


def push_guard(updates):
    """附加单次检查，保留仓库已有的钩子。"""
    name = "aicode-check-" + secrets.token_hex(8)
    fields = [value for update in updates for value in update]
    command = shlex.join([Path(sys.executable).as_posix(), "-I", "-B",
                          HERE.as_posix(), "check-update", *fields, "--"])
    options = ["-c", f"hook.{name}.event=pre-push", "-c", f"hook.{name}.command={command}"]
    if name not in git(*options, "hook", "list", "pre-push").splitlines():
        raise RuntimeError("需要支持并启用配置式 pre-push 钩子的 Git")
    return options


def confirmed_update(kind, name, sha, old):
    """返回完整引用、本地确认值和远端确认值。标签使用标签对象本身的 SHA。"""
    if kind == "tag":
        check_tag(name)
        ref = "refs/tags/" + name
    else:
        check_branch(name)
        ref = "refs/heads/" + name
    if old != "missing" and not re.fullmatch("[0-9a-f]{40}", old):
        raise ValueError("远端 SHA 必须是完整的小写 SHA 或 missing")
    if not re.fullmatch("[0-9a-f]{40}", sha) or git("rev-parse", "--verify", ref) != sha:
        raise ValueError("本地引用与确认 SHA 不一致")
    return ref, sha, old


def verified_push(url, name, updates):
    """多目标只执行一次原子推送。失败后只核实状态，不自动重发。"""
    if url != remote(name, push=True) or url != remote(name):
        raise ValueError("读取、推送地址或确认地址不一致")
    if len({ref for ref, _, _ in updates}) != len(updates):
        raise ValueError("不能重复指定同一目标")
    refs = [ref for ref, _, _ in updates]
    current = read_refs(url, refs)
    pending = []
    for ref, sha, old in updates:
        before = current[ref]
        if before == sha:
            continue
        if before != old:
            raise ValueError(f"{ref} 已变化，请重新确认")
        if sha != "missing" and old != "missing":
            if ref.startswith("refs/tags/"):
                raise ValueError("禁止覆盖已发布的标签")
            subprocess.run(["git", "--no-lazy-fetch", "merge-base", "--is-ancestor", old, sha], check=True)
        pending.append((ref, sha, old))
    if pending:
        if len(pending) != len(updates):
            raise ValueError("部分目标已同步，请重新确认剩余目标")
        for ref, sha, _ in pending:
            if sha != "missing" and git("rev-parse", "--verify", ref) != sha:
                raise ValueError("预检期间本地引用发生变化，请重新确认")
        if remote(name, push=True) != url or remote(name) != url:
            raise ValueError("预检期间远端地址已变化")
        specs = [("" if sha == "missing" else sha) + ":" + ref for ref, sha, _ in pending]
        atomic = ["--atomic"] if len(specs) > 1 else []
        # 使用具名远端，让 Git 按其 fetch 映射维护远端跟踪分支。
        result = invoke(url, *push_guard(pending), "-c", "push.followTags=false",
                        "-c", f"remote.{name}.mirror=false", "push", *atomic,
                        "--recurse-submodules=no", name, *specs)
        observed = read_refs(url, refs)
        if any(observed[ref] != sha for ref, sha, _ in pending):
            raise RuntimeError(f"推送未通过回读校验，请勿自动重试。远端实际值 {observed}")
        if result.returncode:
            print("推送命令异常，但目标 SHA 已回读一致", file=sys.stderr)
    for ref, sha, _ in updates:
        print("DELETE_VERIFIED" if sha == "missing" else "PUSH_VERIFIED", ref, sha)


def push(args):
    kind = "tag" if args.action == "push-tag" else "branch"
    updates = [confirmed_update(kind, args.branch, args.confirm_sha, args.expected_remote)]
    for extra_kind, values in (("branch", args.also_branch), ("tag", args.also_tag)):
        updates.extend(confirmed_update(extra_kind, *item) for item in values)
    verified_push(args.confirm_url, args.remote, updates)
    if args.set_upstream:
        tracking = f"refs/remotes/{args.remote}/{args.branch}"
        if git("rev-parse", "--verify", tracking) != args.confirm_sha:
            raise RuntimeError("推送已验证，但跟踪引用未同步，请先 fetch，勿重推")
        subprocess.run(["git", "branch", "--set-upstream-to=" + tracking, args.branch], check=True)
    return 0


def delete_ref(args):
    """单独授权的删除只针对已核实的旧值，分支还需已合并到远端默认分支。"""
    ref, old = args.confirm_delete, args.expected_remote
    if not re.fullmatch("[0-9a-f]{40}", old):
        raise ValueError("删除前需确认完整的远端 SHA")
    if args.confirm_url != remote(args.remote, push=True) or args.confirm_url != remote(args.remote):
        raise ValueError("读取、推送地址或确认地址不一致")
    if ref.startswith("refs/heads/"):
        check_branch(ref.removeprefix("refs/heads/"))
        result = invoke(args.confirm_url, "ls-remote", "--symref", args.confirm_url, "HEAD", capture=True)
        result.check_returncode()
        heads = [line[5:-5] for line in result.stdout.decode().splitlines()
                 if line.startswith("ref: refs/heads/") and line.endswith("\tHEAD")]
        if len(heads) != 1 or ref in (heads[0], "refs/heads/main", "refs/heads/master"):
            raise ValueError("禁止删除主分支或无法确定默认分支")
        base = read_sha(args.confirm_url, heads[0])
        if base == "missing":
            raise ValueError("远端默认分支不存在")
        subprocess.run(["git", "--no-lazy-fetch", "merge-base", "--is-ancestor", old, base], check=True)
    elif ref.startswith("refs/tags/"):
        check_tag(ref.removeprefix("refs/tags/"))
    else:
        raise ValueError("请明确指定 refs/heads/ 或 refs/tags/ 下的单一完整引用")
    verified_push(args.confirm_url, args.remote, [(ref, "missing", old)])
    return 0


def main():
    if sys.argv[1:2] == ["check-update"]:
        # Git 会追加远端名和实际传输地址，它们不属于引用三元组。
        if len(sys.argv) < 8 or sys.argv[-3] != "--":
            raise ValueError("缺少推送检查参数")
        guard_update(sys.stdin.buffer, *sys.argv[2:-3])
        return 0
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    bridge = commands.add_parser("relay")
    bridge.add_argument("service", choices=["git-upload-pack", "git-receive-pack"])
    bridge.add_argument("repo", type=repository)
    named = argparse.ArgumentParser(add_help=False)
    named.add_argument("--remote", default="origin", help="已配置的 GitHub 远端名")
    api = commands.add_parser("github", parents=[named], help="只读查询 GitHub 公开资源")
    api.add_argument("resource", choices=("repo", "pulls", "issues", "releases", "latest", "runs"))
    api.add_argument("--repo", type=repository)
    api.add_argument("--number", type=positive)
    api.add_argument("--page", type=positive)
    api.add_argument("--state", choices=("open", "closed", "all"))
    lfs = commands.add_parser("lfs", parents=[named], help="检查 HEAD 的 LFS 指针和本地缓存")
    lfs.add_argument("mode", choices=("list", "verify", "fetch"))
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
    clone.add_argument("--recurse-submodules", action="store_true")
    modules = commands.add_parser("submodule", help="按索引固定提交初始化或更新 GitHub 子模块")
    modules.add_argument("--recursive", action="store_true")
    for flag in ("no-tags", "single-branch", "bare", "no-checkout"):
        clone.add_argument("--" + flag, action="store_true")
    fetch = commands.add_parser("fetch", parents=[named])
    fetch.add_argument("--prune", action="store_true")
    fetch.add_argument("--refetch", action="store_true", help="重新获取所选历史，补齐部分克隆遗漏的对象")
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
    writing = argparse.ArgumentParser(add_help=False, parents=[named])
    writing.add_argument("--confirm-url", required=True)
    writing.add_argument("--expected-remote", required=True)
    for verb in ("push", "push-tag"):
        publish = commands.add_parser(verb, parents=[writing])
        publish.add_argument("branch", metavar="NAME")
        publish.add_argument("--confirm-sha", required=True)
        publish.set_defaults(set_upstream=False)
        if verb == "push":
            publish.add_argument("-u", "--set-upstream", action="store_true")
        for kind in ("branch", "tag"):
            publish.add_argument(f"--also-{kind}", action="append", nargs=3, default=[],
                                 metavar=("NAME", "LOCAL_SHA", "REMOTE_SHA"))
    delete = commands.add_parser("delete-ref", parents=[writing])
    delete.add_argument("--confirm-delete", required=True)
    args = parser.parse_args()
    if args.action == "relay":
        return relay(args.service, args.repo)
    if args.action == "lfs":
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import lfs_objects

        def receive(oid, size, write):
            repo = github_repo(remote(args.remote))
            if relay("lfs", f"{repo} {oid} {size}", write):
                raise RuntimeError(f"LFS 下载失败 {oid}")

        return lfs_objects.inspect_head(args.mode, receive)
    if args.action == "github":
        if args.repo and args.remote != "origin":
            parser.error("仓库和 --remote 只能指定一项")
        if args.resource in ("repo", "latest") and (args.page or args.number):
            parser.error("此查询不支持分页或编号")
        if args.number and (args.page or args.state):
            parser.error("查询详情时不能附加列表参数")
        if args.state and args.resource not in ("pulls", "issues"):
            parser.error("--state 仅用于 PR 或 Issue 列表")
        repo = (args.repo or github_repo(remote(args.remote))).removesuffix(".git")
        return relay("github", f"{repo} {args.resource} {args.number or 0} "
                     f"{args.page or 1} {args.state or 'open'}")
    if args.action == "delete-ref":
        return delete_ref(args)
    if args.action == "submodule":
        update_submodules(Path(git("rev-parse", "--show-toplevel")), args.recursive)
        return 0
    if args.action == "clone" and args.recurse_submodules:
        if args.bare or args.no_checkout or args.filter:
            parser.error("递归子模块需要完整检出的工作区")
        status = read_command(args)
        if status == 0:
            update_submodules(Path(args.directory), True)
        return status
    if args.action in ("push", "push-tag"):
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
