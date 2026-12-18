#!/usr/bin/env python3
"""GitHub SSH probe, clone and verified push, with optional native Git object import."""

from __future__ import annotations

import argparse
import base64
import hashlib
import re
import subprocess
import tempfile
import zlib
from contextlib import contextmanager
from pathlib import Path

try:
    import dulwich as git
    import paramiko

    # Load the submodules used through the git package alias.
    import dulwich.client
    import dulwich.errors
    import dulwich.graph
    import dulwich.objects
    import dulwich.refs
    import dulwich.repo
except ImportError as exc:
    raise SystemExit(
        "Missing dependency. Install dulwich and paramiko into an isolated directory "
        "and add it to PYTHONPATH."
    ) from exc


GITHUB_HOST = "ssh.github.com"
GITHUB_PORT = 443
GITHUB_ED25519_FINGERPRINT = (
    "SHA256:+DiY3wvvV6TuJJhbpZisF/zLDA0zPMSvHdkr4UvCOqU"
)


class HostKeyMismatch(paramiko.SSHException):
    """主机身份校验失败，必须停止，不可作为普通断线重试。"""


class GitHubHostKeyPolicy(paramiko.MissingHostKeyPolicy):
    """只接受已固定的 GitHub SSH 主机指纹。"""

    def missing_host_key(self, client, hostname, key):
        """校验 client 连接 hostname 时收到的主机公钥 key。"""
        actual = "SHA256:" + base64.b64encode(
            hashlib.sha256(key.asbytes()).digest()
        ).decode().rstrip("=")
        if actual != GITHUB_ED25519_FINGERPRINT:
            raise HostKeyMismatch(
                "GitHub 主机指纹不匹配，已停止连接："
                f"expected {GITHUB_ED25519_FINGERPRINT}, got {actual}"
            )


class ParamikoConnection:
    """将 SSH 通道适配为 Dulwich 连接，负责关闭关联资源。"""

    def __init__(self, client, channel):
        """接管已认证的 client 及执行 Git 命令的 channel。"""
        self.client = client
        self.channel = channel
        self.stderr = channel.makefile_stderr("rb")
        self.write = channel.sendall

    def read(self, size):
        """从通道读取至多 size 字节；连接关闭时返回已收到的部分。"""
        chunks = bytearray()
        while len(chunks) < size:
            chunk = self.channel.recv(size - len(chunks))
            if not chunk:
                break
            chunks.extend(chunk)
        return bytes(chunks)

    def can_read(self):
        """判断接收缓冲区是否有可立即读取的数据。"""
        return self.channel.recv_ready()

    def close(self):
        """释放通道文件和连接，即使通道清理失败也要关闭 SSH 客户端。"""
        try:
            self.stderr.close()
            self.channel.close()
        finally:
            self.client.close()


class ParamikoVendor(git.client.SSHVendor):
    """Provide the Git library with SSH connections opened by Paramiko."""

    def __init__(self, key_path: Path):
        """key_path 为用户已配置的 SSH 身份文件路径。"""
        self.key_path = key_path

    def run_command(
        self,
        host,
        command,
        username=None,
        port=None,
        password=None,
        key_filename=None,
        ssh_command=None,
        protocol_version=None,
    ):
        """按 Dulwich 接口执行 command；连接目标及认证方式始终使用技能的固定配置。"""
        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(GitHubHostKeyPolicy())
        try:
            client.connect(
                GITHUB_HOST,
                port=GITHUB_PORT,
                username=username or "git",
                key_filename=str(self.key_path),
                look_for_keys=False,
                allow_agent=False,
                timeout=20,
                auth_timeout=20,
                banner_timeout=20,
            )
            transport = client.get_transport()
            if transport is None:
                raise paramiko.SSHException("SSH transport was not created")
            channel = transport.open_session(timeout=20)
            channel.exec_command(command.decode("utf-8") if isinstance(command, bytes) else command)
            return ParamikoConnection(client, channel)
        except BaseException:
            # 返回适配器前，连接的清理责任尚未转交给 Dulwich。
            client.close()
            raise


ORIGIN = "git@github.com:"


def repository(value):
    if not re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+", value) or value.split("/")[1] in {".", ".."}:
        raise argparse.ArgumentTypeError("expected GitHub OWNER/REPO")
    return value.removesuffix(".git")


def branch_ref(value):
    ref = f"refs/heads/{value}".encode()
    if not value or not git.refs.check_ref_format(ref):
        raise argparse.ArgumentTypeError("invalid branch")
    return ref


def describe(result, ref=None):
    if ref is not None:
        oid = result.refs.get(ref)
        print(f"{ref.decode()} {oid.decode() if oid else 'MISSING'}")
        return
    if b"HEAD" in result.symrefs:
        print("DEFAULT", result.symrefs[b"HEAD"].decode())
    for name, oid in sorted(result.refs.items()):
        print(name.decode(), oid.decode())
    if not result.refs:
        print("REMOTE_REFS=EMPTY")


def clone(client, remote, args):
    target = args.target.resolve()
    if target.exists():
        raise SystemExit("Clone target already exists")
    refs = client.get_refs(remote)
    origin = ORIGIN + remote
    if refs.refs:
        branch = None
        if b"HEAD" not in refs.refs and b"HEAD" not in refs.symrefs:
            if b"refs/heads/main" in refs.refs:
                branch = "main"
            else:
                raise SystemExit("Remote has refs but no resolvable default branch")
        with client.clone(remote, str(target), origin_url=origin, branch=branch) as repo:
            print("CLONE", target, repo.head().decode())
        return
    target.mkdir()
    with git.repo.Repo.init(target) as repo:
        repo.refs.set_symbolic_ref(b"HEAD", refs.symrefs.get(b"HEAD", b"refs/heads/main"))
        config = repo.get_config()
        config.set((b"remote", b"origin"), b"url", origin.encode())
        config.set((b"remote", b"origin"), b"fetch", b"+refs/heads/*:refs/remotes/origin/*")
        config.write_to_path()
    print("CLONE_EMPTY", target)


def check_origin(urls: list[bytes], remote: str) -> None:
    """要求 urls 中唯一的推送地址指向已确认的 GitHub 仓库 remote（含 .git）。"""
    accepted = {prefix + remote for prefix in (
        ORIGIN, "git@ssh.github.com:", "ssh://git@github.com/",
        "ssh://git@ssh.github.com:443/", "https://github.com/",
    )}
    accepted |= {url.removesuffix(".git") for url in accepted}
    if len(urls) != 1 or urls[0].lower() not in {url.lower().encode() for url in accepted}:
        raise SystemExit("origin 推送地址不唯一或与已确认的仓库不符，已停止。")


def native_git(worktree: Path, *arguments: str) -> list[str]:
    """构造只读本地 Git 命令；worktree 为源仓库，arguments 不经 shell 解析。"""
    return ["git", "--no-replace-objects", "--no-lazy-fetch", "-C", str(worktree), *arguments]


def check_source(repo, remote: str, args, approved: bytes) -> None:
    """核对原仓库的 origin 与 args.branch，不能用临时仓库代替对源分支的检查。"""
    if args.isolated or args.in_memory:
        def read_git(*arguments):
            """只读取命令结果，不将可能含有凭据的地址或错误输出写入日志。"""
            return subprocess.check_output(
                native_git(args.worktree, *arguments), stderr=subprocess.DEVNULL
            ).splitlines()

        urls = read_git("remote", "get-url", "--push", "--all", "origin")
        check_origin(urls, remote)
        matches = read_git("show-ref", "--verify", "--hash", args.branch.decode()) == [approved]
    else:
        config = repo.get_config_stack()
        section = (b"remote", b"origin")
        urls = list(config.get_multivar(section, b"pushurl")) or list(config.get_multivar(section, b"url"))
        check_origin(urls, remote)
        matches = args.branch in repo.refs and repo.refs[args.branch] == approved
    if not matches:
        raise SystemExit("本地分支不存在或已偏离确认的 SHA，请重新确认。")


def import_history(repo, worktree: Path, approved: bytes) -> None:
    """只将 worktree 中 approved 可达的已提交对象导入临时 repo，逐个核对原始对象 ID。"""
    ids = subprocess.check_output(
        native_git(worktree, "rev-list", "--objects", "--no-object-names", approved.decode()),
        stderr=subprocess.DEVNULL,
    )
    # 每次只读一个对象，不复制工作区、索引、凭据或源仓库配置。
    with subprocess.Popen(
        native_git(worktree, "cat-file", "--batch"),
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
    ) as reader:
        for oid in ids.splitlines():
            reader.stdin.write(oid + b"\n")
            reader.stdin.flush()
            header = reader.stdout.readline().split()
            if len(header) != 3 or header[0] != oid or not header[2].isdigit():
                raise SystemExit("Git 返回了缺失或无效的对象，已停止。")
            kind = git.objects.object_class(header[1])
            size = int(header[2])
            raw = reader.stdout.read(size)
            if kind is None or len(raw) != size or reader.stdout.read(1) != b"\n":
                raise SystemExit("Git 对象类型错误或内容不完整，已停止。")
            obj = git.objects.ShaFile.from_raw_string(kind.type_num, raw)
            if obj.id != oid:
                raise SystemExit("导入对象的 SHA 与原始对象不符，已停止。")
            repo.object_store.add_object(obj)
        reader.stdin.close()
        if reader.wait() != 0:
            raise SystemExit("本地 Git 读取对象失败，已停止。")


@contextmanager
def push_repository(remote: str, args, approved: bytes):
    """按用户选择从源仓库、内存或临时目录打包，所有模式都核对源分支。"""
    if not (args.isolated or args.in_memory):
        with git.repo.Repo(str(args.worktree.resolve())) as repo:
            check_source(repo, remote, args, approved)
            yield repo
        return

    check_source(None, remote, args, approved)
    # 小仓库可直接用内存保存已校验的历史，避免再次从磁盘读取松散对象。
    if args.in_memory:
        repo = git.repo.MemoryRepo()
        import_history(repo, args.worktree, approved)
        yield repo
        return

    temporary = tempfile.TemporaryDirectory(prefix="git-solutions-")
    try:
        with git.repo.Repo.init_bare(temporary.name) as repo:
            import_history(repo, args.worktree, approved)
            yield repo
    finally:
        try:
            temporary.cleanup()
        except OSError as exc:
            raise SystemExit(
                f"临时仓库清理失败，残留路径：{temporary.name}。请复查远程 SHA，勿直接重推。"
            ) from exc


def preflight(repo, previous: bytes | None, approved: bytes) -> None:
    """检查 previous 到 approved 的快进关系及待发对象；新分支的 previous 为 None。"""
    if previous is not None and (
        previous not in repo or not git.graph.can_fast_forward(repo, previous, approved)
    ):
        raise SystemExit("无法确认快进关系，请先获取远程变更并检查分支历史。")

    # generate_pack_data 返回惰性迭代器；只有消耗完整数据流，才能在写入前发现损坏的对象。
    count, records = repo.generate_pack_data({previous} if previous else set(), {approved})
    seen = 0
    for record in records:
        oid = record.sha().hex().encode("ascii")
        obj = repo[oid]
        obj.check()
        if obj.id != oid:
            raise SystemExit("待发送对象的 SHA 校验失败，已停止。")
        seen += 1
    if seen != count:
        raise SystemExit("打包预检返回的对象数量不符，已停止。")


TRANSPORT_ERRORS = (OSError, EOFError, paramiko.SSHException, git.errors.GitProtocolError)


def remote_sha(client, remote: str, branch: bytes, *, after_send: bool = False) -> bytes | None:
    """读取 remote 上的完整 branch 引用；写入后查询失败必须报告结果未知。"""
    try:
        return client.get_refs(remote).refs.get(branch)
    except (HostKeyMismatch, paramiko.AuthenticationException):
        raise
    except TRANSPORT_ERRORS as exc:
        if after_send:
            raise SystemExit("推送结果未知：无法复查远程 SHA。请先执行 verify，切勿直接重推。") from exc
        raise SystemExit("无法读取远程分支，请检查网络连接及仓库读取权限。") from exc


def send_once(client, remote: str, args, repo, previous: bytes | None, approved: bytes) -> None:
    """只尝试一次写入。连接中断时只复查远端，不重复发送或更换目标。"""
    branch = args.branch

    def update_refs(remote_refs):
        """在发送引用更新前复核接收端公布的远程快照和源分支。"""
        if remote_refs.get(branch) != previous:
            raise SystemExit("远程分支在预检后发生变化，请重新核对并确认。")
        check_source(repo, remote, args, approved)
        return {branch: approved}

    try:
        result = client.send_pack(remote.encode(), update_refs, repo.generate_pack_data)
    except (HostKeyMismatch, paramiko.AuthenticationException):
        raise
    except git.errors.SendPackError as exc:
        raise SystemExit("远程拒绝推送，请检查仓库写权限、分支保护规则及提交限制。") from exc
    except TRANSPORT_ERRORS:
        # GitHub 可能已经完成更新，只是响应没有送达。
        if remote_sha(client, remote, branch, after_send=True) != approved:
            raise SystemExit("推送中断，复查发现远程 SHA 未达到目标。请检查连接及写权限，不自动重推。") from None
    else:
        if result.ref_status and result.ref_status.get(branch):
            raise SystemExit("远程拒绝更新目标分支，请检查写权限及分支保护规则。")
        if remote_sha(client, remote, branch, after_send=True) != approved:
            raise SystemExit("推送未通过验证：远程 SHA 与已确认的提交不符。")


def push(client, remote, args):
    """使用 client 将 args 指定的已确认提交快进到 remote；只有远端 SHA 一致才报告成功。"""
    approved = args.confirm_sha.lower().encode("ascii")
    try:
        with push_repository(remote, args, approved) as repo:
            if not isinstance(repo[approved], git.objects.Commit):
                raise SystemExit("确认的 SHA 不是提交对象。")
            previous = remote_sha(client, remote, args.branch)
            if previous != approved:
                preflight(repo, previous, approved)
                send_once(client, remote, args, repo, previous, approved)
    except (git.errors.NotGitRepository, git.errors.FileFormatException, git.errors.ChecksumMismatch,
            git.errors.ObjectMissing, KeyError, ValueError, zlib.error) as exc:
        raise SystemExit(
            f"本地仓库或对象校验失败（{type(exc).__name__}）。请检查 Git 对象完整性和读取权限。"
        ) from exc
    except (OSError, subprocess.CalledProcessError) as exc:
        raise SystemExit("本地读写或 Git 命令失败，请检查 Git 版本、仓库路径、权限和临时目录。") from exc
    print("PUSH_VERIFIED", args.branch.decode(), approved.decode())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--key", type=Path, required=True)
    parser.add_argument("--repo", type=repository, required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("probe")
    commands.add_parser("clone").add_argument("--target", type=Path, required=True)
    commands.add_parser("verify").add_argument("--branch", type=branch_ref, required=True)
    push_parser = commands.add_parser("push")
    push_parser.add_argument("--worktree", type=Path, required=True)
    push_parser.add_argument("--branch", type=branch_ref, required=True)
    push_parser.add_argument("--confirm-sha", required=True)
    storage = push_parser.add_mutually_exclusive_group()
    storage.add_argument(
        "--isolated", action="store_true",
        help="使用本机 Git 只读导入已确认提交及其历史到临时仓库，保留原始 SHA。",
    )
    storage.add_argument(
        "--in-memory", action="store_true",
        help="用本机 Git 将已确认提交的可达历史导入内存后打包，仅适合小仓库。",
    )
    args = parser.parse_args()
    if args.command == "push" and not re.fullmatch(r"[a-fA-F0-9]{40}", args.confirm_sha):
        parser.error("--confirm-sha requires the full approved commit SHA")
    key = args.key.expanduser().resolve()
    if not key.is_file():
        parser.error("SSH private key file is unavailable")
    client = git.client.SSHGitClient(
        GITHUB_HOST, port=GITHUB_PORT, username="git", vendor=ParamikoVendor(key)
    )
    remote = args.repo + ".git"
    try:
        if args.command in ("probe", "verify"):
            describe(client.get_refs(remote), getattr(args, "branch", None))
        elif args.command == "clone":
            clone(client, remote, args)
        else:
            push(client, remote, args)
    except HostKeyMismatch as exc:
        raise SystemExit(str(exc)) from exc
    except paramiko.AuthenticationException as exc:
        raise SystemExit("SSH 认证失败，请核对所选身份及 GitHub 账号的公钥登记。") from exc
    except (paramiko.SSHException, git.errors.GitProtocolError, EOFError, ConnectionError, TimeoutError) as exc:
        raise SystemExit("SSH 连接或 Git 通信失败，请检查网络和仓库访问权限。") from exc


if __name__ == "__main__":
    main()
