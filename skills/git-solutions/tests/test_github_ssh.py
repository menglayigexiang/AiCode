"""git-solutions 离线测试：只使用临时仓库和模拟远程，不读取 SSH 私钥。"""

from __future__ import annotations

import importlib.util
import io
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "github_ssh.py"
spec = importlib.util.spec_from_file_location("github_ssh", SCRIPT)
ssh = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ssh)

git = ssh.git
REMOTE = "example/project.git"
BRANCH = b"refs/heads/topic"
URL = (ssh.ORIGIN + REMOTE).encode()


def make_commit(repo, body: bytes, parent: bytes | None = None) -> bytes:
    """向临时 repo 写入单文件提交，body 是文件内容，parent 为空时创建根提交。"""
    blob = git.objects.Blob.from_string(body)
    tree = git.objects.Tree()
    tree.add(b"document.md", 0o100644, blob.id)
    commit = git.objects.Commit()
    commit.tree = tree.id
    commit.parents = [parent] if parent else []
    commit.author = commit.committer = b"Offline Test <offline@example.invalid>"
    commit.author_time = commit.commit_time = 100 + len(commit.parents)
    commit.author_timezone = commit.commit_timezone = 0
    commit.message = b"offline test\n"
    for obj in (blob, tree, commit):
        repo.object_store.add_object(obj)
    return commit.id


class OfflineRemote:
    """模拟 GitHub 远程引用；发送时实际消费 Dulwich 数据流，但不打开网络连接。"""

    def __init__(self, previous: bytes | None):
        """previous 是远程分支的初始 SHA，None 表示分支不存在。"""
        self.refs = {BRANCH: previous} if previous else {}
        self.reads = 0
        self.sends = 0
        self.objects = []

    def get_refs(self, remote):
        """返回 remote 的独立快照，记录复查次数。"""
        self.reads += 1
        return SimpleNamespace(refs=self.refs.copy())

    def send_pack(self, path, update_refs, generate_pack_data):
        """模拟 path 的接收端：调用更新回调、消费打包迭代器，最后更新引用。"""
        self.sends += 1
        updates = update_refs(self.refs.copy())
        count, records = generate_pack_data(set(self.refs.values()), set(updates.values()))
        self.objects = [record.sha().hex() for record in records]
        if count != len(self.objects):
            raise AssertionError("打包对象数量不一致")
        self.refs.update(updates)
        return SimpleNamespace(ref_status={})


class PushTests(unittest.TestCase):
    """验证确认范围、预检顺序以及中断后的只读复查。"""

    def setUp(self):
        """为每个用例创建独立仓库，远程比本地落后一个提交。"""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        with git.repo.Repo.init(self.path) as repo:
            config = repo.get_config()
            config.set((b"remote", b"origin"), b"url", URL)
            config.write_to_path()
            self.base = make_commit(repo, b"old")
            self.head = make_commit(repo, b"new", self.base)
            repo.refs[BRANCH] = self.head
        self.args = SimpleNamespace(
            worktree=self.path, branch=BRANCH, confirm_sha=self.head.decode(), isolated=False, in_memory=False,
        )
        self.client = OfflineRemote(self.base)
        self.output = io.StringIO()

    def push(self):
        """调用实际推送流程，并捕获成功标记供断言。"""
        with redirect_stdout(self.output):
            ssh.push(self.client, REMOTE, self.args)

    def test_fast_forward(self):
        self.push()
        self.assertEqual(self.client.refs[BRANCH], self.head)
        self.assertEqual((self.client.sends, self.client.reads), (1, 2))
        self.assertEqual(len(self.client.objects), 3)
        self.assertIn(f"PUSH_VERIFIED {BRANCH.decode()} {self.head.decode()}", self.output.getvalue())

    @unittest.skipUnless(shutil.which("git"), "需要本机 Git 才能测试内存导入")
    def test_memory_pack_round_trip(self):
        """用真实的本地接收端验证内存打包后的完整历史。"""
        self.args.in_memory = True
        self.check_pack_round_trip()

    def test_real_pack_round_trip_between_local_repositories(self):
        self.check_pack_round_trip()

    def check_pack_round_trip(self):
        """用本地传输实际打包并解包，检查接收端的父提交和文件内容。"""
        target = self.path / "destination.git"
        with git.repo.Repo.init_bare(target, mkdir=True):
            pass
        client = git.client.LocalGitClient()
        # 仅替换传输目的地，源仓库仍按 GitHub 的 origin 做完整确认。
        self.client = SimpleNamespace(
            get_refs=lambda remote: client.get_refs(str(target)),
            send_pack=lambda remote, update, generate: client.send_pack(
                str(target).encode(), update, generate,
            ),
        )
        self.push()
        with git.repo.Repo(str(target)) as repo:
            self.assertEqual(repo.refs[BRANCH], self.head)
            self.assertEqual(repo[self.head].parents, [self.base])
            tree = repo[repo[self.head].tree]
            self.assertEqual(repo[tree[b"document.md"][1]].data, b"new")

    def test_corrupt_object_checksum_prevents_send(self):
        """模拟对象路径正确但实际内容被替换的磁盘错误。"""
        with git.repo.Repo(str(self.path)) as repo:
            blob = repo[repo[self.head].tree][b"document.md"][1].decode()
        path = self.path / ".git" / "objects" / blob[:2] / blob[2:]
        path.chmod(0o600)
        path.write_bytes(git.objects.Blob.from_string(b"tampered").as_legacy_object())
        with self.assertRaisesRegex(SystemExit, "对象校验失败|SHA 校验失败"):
            self.push()
        self.assertEqual(self.client.sends, 0)

    def test_create_branch(self):
        self.client = OfflineRemote(None)
        self.push()
        self.assertEqual(self.client.refs, {BRANCH: self.head})
        self.assertEqual(len(self.client.objects), 6)

    def test_already_pushed_does_not_write(self):
        self.client = OfflineRemote(self.head)
        self.push()
        self.assertEqual((self.client.sends, self.client.reads), (0, 1))
        self.assertIn("PUSH_VERIFIED", self.output.getvalue())

    def test_wrong_repository_or_multiple_destinations(self):
        for urls in ([], [b"git@github.com:example/other.git"], [URL, URL]):
            with self.subTest(urls=urls), self.assertRaisesRegex(SystemExit, "origin"):
                ssh.check_origin(urls, REMOTE)

    def test_changed_local_branch(self):
        self.args.confirm_sha = self.base.decode()
        with self.assertRaisesRegex(SystemExit, "本地分支"):
            self.push()
        self.assertEqual((self.client.sends, self.client.reads), (0, 0))

    def test_non_fast_forward(self):
        with git.repo.Repo(str(self.path)) as repo:
            self.client.refs[BRANCH] = make_commit(repo, b"diverged", self.base)
        with self.assertRaisesRegex(SystemExit, "快进"):
            self.push()
        self.assertEqual(self.client.sends, 0)

    def test_remote_changed_after_preflight(self):
        # 模拟刚完成预检便被其他人删除的远端分支，不得静默重建。
        def changed(path, update_refs, generate_pack_data):
            update_refs({})

        self.client.send_pack = changed
        with self.assertRaisesRegex(SystemExit, "远程分支在预检后"):
            self.push()
        self.assertNotIn("PUSH_VERIFIED", self.output.getvalue())

    def test_lazy_pack_error_prevents_send(self):
        def broken_stream():
            raise git.errors.ObjectFormatException("Not a known type 7")
            yield  # 错误只在迭代时发生，不能只检查返回的数量。

        with patch.object(git.repo.Repo, "generate_pack_data", return_value=(1, broken_stream())):
            with self.assertRaisesRegex(SystemExit, "对象校验失败"):
                self.push()
        self.assertEqual(self.client.sends, 0)

    def test_pack_count_mismatch_prevents_send(self):
        with patch.object(git.repo.Repo, "generate_pack_data", return_value=(1, iter(()))):
            with self.assertRaisesRegex(SystemExit, "对象数量"):
                self.push()
        self.assertEqual(self.client.sends, 0)

    def test_interrupted_after_acceptance(self):
        original = self.client.send_pack

        def disconnect(*args):
            original(*args)
            raise ConnectionResetError()

        self.client.send_pack = disconnect
        self.push()
        self.assertEqual((self.client.sends, self.client.reads), (1, 2))
        self.assertIn("PUSH_VERIFIED", self.output.getvalue())

    def test_interrupted_without_acceptance(self):
        self.client.send_pack = Mock(side_effect=ConnectionResetError())
        with self.assertRaisesRegex(SystemExit, "远程 SHA 未达到目标"):
            self.push()
        self.client.send_pack.assert_called_once()
        self.assertEqual(self.client.reads, 2)
        self.assertNotIn("PUSH_VERIFIED", self.output.getvalue())

    def test_interrupted_and_verify_unavailable(self):
        self.client.get_refs = Mock(side_effect=[self.client.get_refs(REMOTE), TimeoutError()])
        self.client.send_pack = Mock(side_effect=EOFError())
        with self.assertRaisesRegex(SystemExit, "推送结果未知"):
            self.push()
        self.client.send_pack.assert_called_once()
        self.assertEqual(self.client.get_refs.call_count, 2)

    def test_success_response_with_wrong_remote_sha(self):
        self.client.send_pack = Mock(return_value=SimpleNamespace(ref_status={}))
        with self.assertRaisesRegex(SystemExit, "未通过验证"):
            self.push()
        self.client.send_pack.assert_called_once()

    def test_rejection_is_not_success(self):
        self.client.send_pack = Mock(return_value=SimpleNamespace(ref_status={BRANCH: b"denied"}))
        with self.assertRaisesRegex(SystemExit, "远程拒绝"):
            self.push()
        self.client.send_pack.assert_called_once()
        self.assertNotIn("PUSH_VERIFIED", self.output.getvalue())

    def test_identity_failure_is_not_retried(self):
        for error in (ssh.HostKeyMismatch, ssh.paramiko.AuthenticationException):
            with self.subTest(error=error):
                self.client.get_refs = Mock(side_effect=error("stop"))
                with self.assertRaises(error):
                    self.push()
                self.client.get_refs.assert_called_once()
                self.assertEqual(self.client.sends, 0)

    def test_temporary_repository_cleaned_after_import_error(self):
        self.args.isolated = True
        paths = []

        def fail_import(repo, worktree, approved):
            paths.append(Path(repo.path))
            raise git.errors.ObjectFormatException("unreadable object")

        with patch.object(ssh, "check_source"), patch.object(ssh, "import_history", fail_import):
            with self.assertRaisesRegex(SystemExit, "对象校验失败"):
                self.push()
        self.assertEqual(len(paths), 1)
        self.assertFalse(paths[0].exists())
        self.assertEqual(self.client.sends, 0)

    @unittest.skipUnless(shutil.which("git"), "需要本机 Git 才能测试隔离导入")
    def test_isolated_push_preserves_history_and_ignores_uncommitted_files(self):
        # 两种 Git 实现可以有不同的磁盘格式，因此用原生 Git 独立创建源仓库。
        source = self.path / "source"
        source.mkdir()

        def native(*args):
            """在临时源仓库运行 Git，禁止依赖用户身份和提交签名设置。"""
            return subprocess.check_output([
                "git", "-C", str(source), "-c", "user.name=Offline Test", "-c",
                "user.email=offline@example.invalid", "-c", "commit.gpgSign=false",
                "-c", "core.hooksPath=disabled-hooks", *args,
            ]).strip()

        native("init", "-q", "-b", "topic", "--object-format=sha1")
        native("remote", "add", "origin", URL.decode())
        document = source / "file.txt"
        document.write_bytes(b"first")
        native("add", "file.txt")
        native("commit", "-qm", "first")
        base = native("rev-parse", "HEAD")
        document.write_bytes(b"second")
        native("commit", "-qam", "second")
        head = native("rev-parse", "HEAD")
        document.write_bytes(b"uncommitted")
        native("add", "file.txt")
        (source / "extra.txt").write_bytes(b"untracked")
        before = native("status", "--porcelain")
        self.args.worktree = source
        self.args.confirm_sha = head.decode()
        for memory, previous in [(False, base), (True, base), (True, None)]:
            with self.subTest(memory=memory, previous=previous):
                self.args.isolated = not memory
                self.args.in_memory = memory
                self.client = OfflineRemote(previous)
                self.push()
                self.assertEqual(self.client.refs[BRANCH], head)
                revision = "HEAD~1..HEAD" if previous else "HEAD"
                expected = native("rev-list", "--objects", "--no-object-names", revision)
                self.assertCountEqual(self.client.objects, expected.decode().splitlines())
                self.assertEqual(native("status", "--porcelain"), before)

        # 即使目标对象在内存中，仍须复核真实源分支。
        self.args.confirm_sha = base.decode()
        self.client = OfflineRemote(None)
        with self.assertRaisesRegex(SystemExit, "本地分支"):
            self.push()
        self.assertEqual(self.client.sends, 0)


if __name__ == "__main__":
    unittest.main()
