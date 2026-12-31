"""离线测试。通过本机管道把真实 Git 服务接到 MyNet 的通道接口。"""
import argparse
from contextlib import chdir, contextmanager
import hashlib
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(TOOLS / "GitBridge"), str(TOOLS / "MyNet")]
import git_bridge as bridge
import lfs_objects
import mynet


class LocalChannel:
    def __init__(self, service):
        self.proc = subprocess.Popen(
            ["git", service.removeprefix("git-"), os.environ["TEST_BARE"]],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            bufsize=0,
        )
        self.recv = self.proc.stdout.read
        self.recv_stderr = self.proc.stderr.read
        self.status_event = threading.Event()
        self.status_event.set()

    def sendall(self, data):
        while data:
            data = data[self.proc.stdin.write(data):]

    def shutdown_write(self):
        self.proc.stdin.close()

    def close(self):
        self.proc.stdin.close()
        if self.proc.poll() is None:
            self.proc.terminate()

    def recv_exit_status(self):
        return self.proc.wait(timeout=10)


def local_worker(session):
    with mynet.PipeClient(r"\\.\pipe\AiCode-GitBridge-" + session) as pipe:
        command = mynet.request_command(pipe.recv_bytes(512))
        channel = LocalChannel(command.split()[0])
        with channel.proc:
            status = mynet.transfer(pipe, channel)
            pipe.send_bytes(b"X" + bytes([status]))


def git(*args):
    return subprocess.check_output(["git", *args], timeout=45).strip().decode()


def cli(*args):
    with patch.object(sys, "argv", ["bridge", *args]):
        return bridge.main()


@contextmanager
def sandbox():
    """Git 拒绝引用后，其 Windows 子进程可能稍后才释放工作目录。"""
    temp = tempfile.TemporaryDirectory(prefix="git bridge ")
    try:
        yield temp.name
    finally:
        for attempt in range(31):
            try:
                temp.cleanup()
                break
            except PermissionError:
                if attempt == 30:
                    raise
                time.sleep(0.2)


class BridgeTests(unittest.TestCase):
    def test_lfs_verifies_before_cache_write(self):
        with sandbox() as root, chdir(root):
            git("init", "-q", "-b", "main")
            data = os.urandom(80000)
            oid = hashlib.sha256(data).hexdigest()
            pointer = (f"version https://git-lfs.github.com/spec/v1\noid sha256:{oid}\n"
                       f"size {len(data)}\n").encode()
            path = Path("example.bin")
            path.write_bytes(pointer)
            git("add", "example.bin")
            git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                "-c", "commit.gpgSign=false", "commit", "-qm", "pointer")
            self.assertEqual(list(lfs_objects.pointers()), [(path.name, oid, len(data))])
            self.assertEqual(cli("lfs", "verify"), 1)
            target = lfs_objects.cache_root() / oid[:2] / oid[2:4] / oid
            with self.assertRaises(ValueError):
                lfs_objects.inspect_head("fetch", lambda oid, size, write: write(data[::-1]))
            self.assertFalse(target.exists())
            self.assertEqual(list(target.parent.iterdir()), [])

            def receive(oid, size, write):
                write(data[:32768])
                write(data[32768:])

            self.assertEqual(lfs_objects.inspect_head("fetch", receive), 0)
            self.assertEqual(cli("lfs", "verify"), 0)
            self.assertEqual(path.read_bytes(), pointer)
            target.write_bytes(b"corrupt")
            self.assertEqual(lfs_objects.inspect_head("fetch", receive), 1)
            self.assertEqual(target.read_bytes(), b"corrupt")
            conflicting = [("a", oid, 7), ("b", oid, 9)]
            with patch.object(lfs_objects, "pointers", return_value=conflicting), self.assertRaises(ValueError):
                lfs_objects.inspect_head("verify")

    def test_submodule_pinned_commit(self):
        with sandbox() as root, chdir(root), patch.object(bridge, "HERE", Path(__file__).resolve()):
            sub = Path(root, "child")
            git("init", "-q", "-b", "main", sub)
            git("-C", sub, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                "-c", "commit.gpgSign=false", "commit", "-qm", "child", "--allow-empty")
            oid = git("-C", sub, "rev-parse", "HEAD")
            git("init", "-q", "-b", "main", "parent")
            with chdir("parent"), patch.dict(os.environ, {"TEST_BARE": str(sub)}):
                git("remote", "add", "origin", "git@github.com:test/parent.git")
                git("config", "--file", ".gitmodules", "submodule.lib.path", "my lib")
                git("config", "--file", ".gitmodules", "submodule.lib.url", "../child.git")
                git("add", ".gitmodules")
                git("update-index", "--add", "--cacheinfo", f"160000,{oid},my lib")
                self.assertEqual(cli("submodule", "--recursive"), 0)
                self.assertEqual(git("-C", "my lib", "rev-parse", "HEAD"), oid)
                self.assertEqual(git("-C", "my lib", "remote", "get-url", "origin"),
                                 "git@github.com:test/child.git")
                git("config", "submodule.lib.url", "https://example.invalid/test/repo.git")
                with self.assertRaises(ValueError):
                    cli("submodule")

    def test_atomic_publish_and_confirmed_cleanup(self):
        with sandbox() as root, chdir(root), patch.object(bridge, "HERE", Path(__file__).resolve()):
            bare = Path(root, "remote.git")
            git("init", "-q", "--bare", "-b", "main", bare)
            git("init", "-q", "-b", "main", "client")
            with chdir("client"), patch.dict(os.environ, {"TEST_BARE": str(bare)}):
                url = "git@github.com:test/repo.git"
                git("remote", "add", "github", url)
                git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                    "-c", "commit.gpgSign=false", "commit", "-qm", "one", "--allow-empty")
                git("branch", "feature")
                git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                    "-c", "tag.gpgSign=false", "tag", "-a", "v1", "-m", "first")
                tip = git("rev-parse", "HEAD")
                tag = git("rev-parse", "refs/tags/v1")
                common = ["--remote", "github", "--confirm-url", url]
                self.assertEqual(cli("push", "main", *common, "--confirm-sha", tip,
                                     "--expected-remote", "missing", "--also-branch", "feature",
                                     tip, "missing", "--also-tag", "v1", tag, "missing"), 0)
                self.assertEqual(git("-C", bare, "rev-parse", "refs/tags/v1"), tag)
                for ref, old in [("refs/tags/v1", tag), ("refs/heads/feature", tip)]:
                    self.assertEqual(cli("delete-ref", *common, "--confirm-delete", ref,
                                         "--expected-remote", old), 0)
                    self.assertEqual(git("-C", bare, "for-each-ref", ref), "")
                with self.assertRaises(ValueError):
                    cli("delete-ref", *common, "--confirm-delete", "refs/heads/main",
                        "--expected-remote", tip)
                self.assertEqual(git("-C", bare, "rev-parse", "refs/heads/main"), tip)

    def test_github_read_options(self):
        with sandbox() as root, chdir(root), patch.object(bridge, "HERE", Path(__file__).resolve()):
            source = Path(root, "repo")
            git("init", "-q", "-b", "main", source)
            for label in ("first", "second"):
                git("-C", source, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                    "-c", "commit.gpgSign=false", "commit", "-qm", label, "--allow-empty")
            git("-C", source, "tag", "release", "HEAD~1")
            git("-C", source, "branch", "work")
            git("-C", source, "update-ref", "refs/pull/7/head", "HEAD")
            with patch.dict(os.environ, {"TEST_BARE": str(source), "GIT_CONFIG_COUNT": "1",
                                         "GIT_CONFIG_KEY_0": "clone.defaultRemoteName",
                                         "GIT_CONFIG_VALUE_0": "upstream"}):
                self.assertEqual(cli("clone", "test/repo", "client", "--depth", "1",
                                     "--branch", "main", "--single-branch", "--no-tags"), 0)
                with chdir("client"):
                    self.assertEqual(git("remote"), "origin")
                    self.assertEqual(git("rev-list", "--count", "HEAD"), "1")
                    self.assertEqual(git("tag"), "")
                    self.assertEqual(cli("fetch", "--deepen", "1"), 0)
                    self.assertEqual(git("rev-list", "--count", "HEAD"), "2")
                    self.assertEqual(cli("fetch", "--branch", "work", "--refetch"), 0)
                    self.assertEqual(git("rev-parse", "refs/remotes/origin/work"), git("rev-parse", "HEAD"))
                    git("remote", "add", "other", "https://github.com/test/repo.git")
                    git("update-ref", "refs/remotes/other/removed", "HEAD")
                    self.assertEqual(cli("fetch", "--remote", "other", "--prune", "--unshallow", "--tags"), 0)
                    self.assertEqual(git("for-each-ref", "refs/remotes/other/removed"), "")
                    self.assertEqual(git("tag"), "release")
                    self.assertEqual(git("rev-parse", "--is-shallow-repository"), "false")
                    self.assertEqual(cli("fetch", "--pr", "7"), 0)
                    self.assertEqual(git("rev-parse", "refs/github/origin/pull/7/head"),
                                     git("rev-parse", "HEAD"))
                self.assertEqual(cli("clone", "test/repo", "bare", "--bare"), 0)
                self.assertEqual(git("-C", "bare", "rev-parse", "--is-bare-repository"), "true")
                self.assertEqual(git("-C", "bare", "rev-parse", "HEAD"), git("-C", source, "rev-parse", "HEAD"))

    def test_refetch_shallow_partial_clone_over_second_remote(self):
        with sandbox() as root, chdir(root), patch.object(bridge, "HERE", Path(__file__).resolve()), \
             patch.dict(os.environ, {"TEST_BARE": str(Path(root, "source"))}):
            git("init", "-q", "-b", "main", "source")
            git("-C", "source", "config", "uploadpack.allowFilter", "true")
            git("-C", "source", "config", "uploadpack.allowAnySHA1InWant", "true")
            for rev in ("first", "second"):
                Path("source", rev).write_bytes(os.urandom(4096))
                git("-C", "source", "add", rev)
                git("-C", "source", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                    "-c", "commit.gpgSign=false", "commit", "-qm", rev)
            self.assertEqual(cli("clone", "test/repo", "client", "--filter", "blob:none",
                                 "--no-checkout", "--depth", "1"), 0)
            with chdir("client"):
                def missing():
                    return git("--no-lazy-fetch", "rev-list", "--objects", "--all", "--missing=print").count("?")

                self.assertEqual(missing(), 2)
                git("remote", "add", "web", "https://GitHub.com/test/repo.git/")
                self.assertEqual(cli("fetch", "--remote", "web", "--branch", "main", "--refetch",
                                     "--unshallow"), 0)
                self.assertEqual(missing(), 0)
                self.assertEqual(git("rev-list", "--count", "HEAD"), "2")
                git("--no-lazy-fetch", "fsck", "--strict")

    def test_pull_modes(self):
        identity = {"GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.invalid",
                    "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.invalid"}
        with sandbox() as root, chdir(root), patch.object(bridge, "HERE", Path(__file__).resolve()), \
             patch.dict(os.environ, {**identity, "TEST_BARE": str(Path(root, "source"))}):
            git("init", "-q", "-b", "main", "source")

            def commit(where, message):
                git("-C", where, "-c", "commit.gpgSign=false", "commit", "-qm", message, "--allow-empty")
                return git("-C", where, "rev-parse", "HEAD")

            commit("source", "base")
            self.assertEqual(cli("clone", "test/repo", "client"), 0)
            with chdir("client"):
                git("config", "commit.gpgSign", "false")
                tip = commit("../source", "advance")
                self.assertEqual(cli("pull", "main"), 0)
                self.assertEqual(git("rev-parse", "HEAD"), tip)
                local = commit(".", "local")
                upstream = commit("../source", "parallel")
                self.assertNotEqual(cli("pull", "main"), 0)
                self.assertEqual(git("rev-parse", "HEAD"), local)
                self.assertEqual(cli("pull", "main", "--mode", "merge"), 0)
                self.assertEqual(git("log", "-1", "--format=%P"), f"{local} {upstream}")
                git("switch", "-q", "-c", "work", local)
                git("-C", "../source", "branch", "work")
                self.assertEqual(cli("pull", "work", "--mode", "rebase"), 0)
                self.assertEqual(git("rev-parse", "HEAD^"), upstream)
                self.assertEqual(git("log", "-1", "--format=%s"), "local")

    def test_github_urls(self):
        for url in ("git@GitHub.com:Team/Project", "ssh://git@github.com:22/Team/Project",
                    "https://github.com:443/Team/Project.git/", "https://GitHub.com/Team/Project/",
                    "ssh://git@ssh.github.com:443/Team/Project.git"):
            with self.subTest(url=url):
                self.assertEqual(bridge.github_repo(url), "Team/Project.git")

    def test_exact_remote_ref(self):
        ref = "refs/heads/main"
        suffix = b"a" * 40 + b"\trefs/heads/archive/refs/heads/main\n"
        exact = b"b" * 40 + b"\trefs/heads/main\n"
        with patch.object(bridge, "invoke") as run:
            run.return_value.returncode = 0
            run.return_value.stdout = suffix
            self.assertEqual(bridge.read_sha("url", ref), "missing")
            run.return_value.stdout = suffix + exact
            self.assertEqual(bridge.read_sha("url", ref), "b"*40)
            for bad in (exact + exact, b"bad response"):
                run.return_value.stdout = bad
                with self.assertRaises(RuntimeError):
                    bridge.read_sha("url", ref)

    def test_pre_push_rejects_intervening_fast_forward(self):
        ref, sha, old = "refs/heads/main", "1"*40, "2"*40
        line = f"HEAD {sha} {ref} {old}\n".encode()
        bridge.guard_update([line], ref, sha, old)
        for lines in ([line, line], [line.replace(old.encode(), b"3"*40)], []):
            with self.assertRaises(ValueError):
                bridge.guard_update(lines, ref, sha, old)

    def test_pipe_acl_is_current_user_only(self):
        w = bridge.win32security
        with bridge.create_pipe(secrets.token_hex(16)) as pipe:
            info = w.GetSecurityInfo(pipe.fileno(), w.SE_KERNEL_OBJECT, w.DACL_SECURITY_INFORMATION)
            acl = info.GetSecurityDescriptorDacl()
            self.assertEqual(acl.GetAceCount(), 1)
            self.assertEqual(acl.GetAce(0)[2], bridge.SID)

    def test_missing_worker_times_out(self):
        session = secrets.token_hex(16)
        with bridge.create_pipe(session) as pipe, self.assertRaises(TimeoutError):
            bridge.connect_worker(pipe, session, lambda _: None, 30)

    def test_untrusted_destination(self):
        for url in ("git@example.org:user/repo", "ext::cmd", "git@github.com:user/repo x",
                    "https://token@github.com/user/repo", "git@github.com:../repo"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                bridge.transport(url)

    def test_push_rejects_changed_tip_and_mismatch(self):
        args = argparse.Namespace(action="push", remote="origin", also_branch=[], also_tag=[],
                                  branch="main", confirm_sha="1" * 40,
                                  confirm_url="git@github.com:user/repo", expected_remote="missing")
        with patch.object(bridge, "check_branch"), patch.object(bridge, "git", return_value="1"*40), \
             patch.object(bridge, "remote", return_value=args.confirm_url), \
             patch.object(bridge, "read_refs", return_value={"refs/heads/main": "2"*40}), \
             patch.object(bridge, "invoke") as run:
            with self.assertRaises(ValueError):
                bridge.push(args)
            args.confirm_sha = "3"*40
            with self.assertRaises(ValueError):
                bridge.push(args)
            run.assert_not_called()

    def test_pack_round_trip(self):
        with sandbox() as root:
            bare = Path(root, "server.git")
            source = Path(root, "source")
            target = Path(root, "target")
            git("init", "-q", "--bare", "-b", "main", bare)
            git("init", "-q", "-b", "main", source)
            content = os.urandom(1024 * 1024) + b"\x00\r\n\x1a\xff"
            (source / "data.bin").write_bytes(content)
            git("-C", source, "add", "data.bin")
            git("-C", source, "-c", "user.name=BridgeTest", "-c", "user.email=test@example.invalid",
                "-c", "commit.gpgSign=false", "commit", "-qm", "binary")
            url = "git@github.com:test/repo.git"
            git("-C", source, "remote", "add", "origin", url)
            tip = git("-C", source, "rev-parse", "HEAD")
            args = argparse.Namespace(action="push", remote="origin", also_branch=[], also_tag=[],
                                      set_upstream=True, branch="main", confirm_sha=tip, confirm_url=url,
                                      expected_remote="missing")
            with patch.dict(os.environ, {"TEST_BARE": str(bare), "GIT_ALLOW_PROTOCOL": "ext"}), \
                 patch.object(bridge, "HERE", Path(__file__).resolve()):
                with chdir(source):
                    self.assertEqual(bridge.push(args), 0)
                    self.assertEqual(git("rev-parse", "--abbrev-ref", "@{upstream}"), "origin/main")
                    git("-c", "user.name=BridgeTest", "-c", "user.email=test@example.invalid",
                        "-c", "commit.gpgSign=false", "commit", "--allow-empty", "-qm", "advance")
                    args.confirm_sha = git("rev-parse", "HEAD")
                    # 模拟预检后有人已创建目标分支。即使符合快进关系，也不发送。
                    states = [{"refs/heads/main": value} for value in ("missing", tip)]
                    with patch.object(bridge, "read_refs", side_effect=states):
                        with self.assertRaisesRegex(RuntimeError, "回读"):
                            bridge.push(args)
                    self.assertEqual(git("-C", bare, "rev-parse", "HEAD"), tip)
                    args.expected_remote = tip
                    self.assertEqual(bridge.push(args), 0)
                    self.assertEqual(git("rev-parse", "refs/remotes/origin/main"), args.confirm_sha)
                subprocess.run([*bridge.transport(url), "clone", url, target],
                               cwd=root, check=True, timeout=60)
                self.assertEqual(git("-C", target, "remote", "get-url", "origin"), url)
                self.assertEqual((target / "data.bin").read_bytes(), content)
                self.assertEqual(git("-C", source, "rev-parse", "HEAD"), git("-C", bare, "rev-parse", "HEAD"))
                git("-C", target, "fsck", "--strict")
                # 服务端只保留同名标签，不能把客户端快进到该标签。
                git("-C", bare, "tag", "main", args.confirm_sha)
                git("-C", bare, "update-ref", "-d", "refs/heads/main")
                git("-C", target, "update-ref", "refs/heads/main", tip)
                with chdir(target), patch.object(sys, "argv", ["bridge", "pull", "main"]):
                    self.assertNotEqual(bridge.main(), 0)
                    self.assertEqual(git("rev-parse", "HEAD"), tip)


if __name__ == "__main__":
    if sys.argv[1:2] == ["check-update"]:
        try:
            sys.exit(bridge.main())
        except ValueError as exc:
            sys.exit(f"pre-push: {exc}")
    if sys.argv[1:2] == ["relay"]:
        bridge.launch_task = lambda session: threading.Thread(
            target=local_worker, args=(session,), daemon=True
        ).start()
        sys.exit(bridge.main())
    unittest.main()
