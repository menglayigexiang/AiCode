"""仅使用模拟通道，验证请求边界和管道异常断开。"""
from pathlib import Path
from io import BytesIO
import sys
import threading
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mynet


class MyNetTests(unittest.TestCase):
    def test_lfs_download_keeps_authorization_at_github(self):
        pipe, transport = Mock(), Mock()
        oid = "f" * 64
        auth = {"href": "https://github.com/test/repo.git/info/lfs",
                "header": {"Authorization": "test-only"}}
        obj = {"oid": oid, "size": 5, "actions": {"download": {
            "href": "https://objects.githubusercontent.com/test/asset?test=1"}}}
        with patch.object(mynet.http.client, "HTTPSConnection") as factory:
            batch, storage = Mock(), Mock()
            factory.side_effect = [batch, storage]
            channel = Mock()
            session = unittest.mock.MagicMock()
            session.__enter__.return_value = channel
            transport.open_session.return_value = session
            channel.makefile.return_value = BytesIO(mynet.json.dumps(auth).encode())
            channel.recv_exit_status.return_value = 0
            batch.getresponse.return_value.status = 200
            batch.getresponse.return_value.read.return_value = mynet.json.dumps({"objects": [obj]}).encode()
            storage.getresponse.return_value.status = 200
            storage.getresponse.return_value.read.side_effect = [b"hello", b""]
            mynet.lfs_download(pipe, transport, f"lfs test/repo.git {oid} 5".encode())
            channel.exec_command.assert_called_once_with("git-lfs-authenticate test/repo.git download")
            self.assertEqual(batch.request.call_args.args[-1]["Authorization"], "test-only")
            storage.request.assert_called_once_with("GET", "/test/asset?test=1", headers={})
            pipe.send_bytes.assert_called_once_with(b"Ohello")

    def test_public_github_routes(self):
        for args, suffix in (
            ("repo 0 1 open", ""), ("pulls 52 1 open", "/pulls/52"),
            ("releases 0 2 open", "/releases?per_page=30&page=2"),
            ("latest 0 1 open", "/releases/latest"),
            ("runs 123 1 open", "/actions/runs/123"),
        ):
            self.assertEqual(mynet.public_path(("github test/repo " + args).encode()),
                             "/repos/test/repo" + suffix)
        for request in (b"github test/.. repo 0 1 all", b"github a/b arbitrary 0 1 all",
                        b"github a/b releases 0 1 open\n", b"github x/y pulls 1/merge 1 open"):
            with self.assertRaises(ValueError):
                mynet.public_path(request)

    def test_public_github_is_read_only(self):
        pipe = Mock()
        pipe.recv_bytes.return_value = b"github test/repo issues 0 1 open"
        with patch.object(mynet.http.client, "HTTPSConnection") as factory, \
             patch.object(mynet.paramiko, "SSHClient") as ssh:
            conn = factory.return_value
            result = conn.getresponse.return_value
            result.status = 200
            result.getheader.return_value = '<https://api.github.com/repos/test/repo/issues?page=2>; rel="next"'
            result.read.return_value = b'[{"number":2},{"number":1,"pull_request":{}}]'
            self.assertEqual(mynet.serve(pipe, None), 0)
            factory.assert_called_once_with("api.github.com", timeout=30)
            self.assertEqual(conn.request.call_args.args, ("GET", "/repos/test/repo/issues?per_page=30&page=1&state=open"))
            self.assertNotIn("Authorization", conn.request.call_args.kwargs["headers"])
            self.assertEqual(mynet.json.loads(pipe.send_bytes.call_args_list[0].args[0][1:]),
                             {"issues": [{"number":2}], "next_page": 2})
            pipe.recv_bytes.return_value = b"github test/repo issues 1 1 open"
            result.read.return_value = b'{"number":1,"pull_request":{}}'
            self.assertEqual(mynet.serve(pipe, None), 1)
            result.status = 403
            self.assertEqual(mynet.serve(pipe, None), 1)
            ssh.assert_not_called()

    def test_only_github_git_services(self):
        self.assertEqual(mynet.request_command(b"git-upload-pack user/a.git"),
                         "git-upload-pack 'user/a.git'")
        for req in [b"git-upload-pack user/../a.git", b"git-receive-pack user/...git",
                    b"git-shell user/a.git", b"git-receive-pack x/y.git;cmd",
                    b"git-upload-pack user/a.git\n", b"\xff"]:
            with self.subTest(req=req), self.assertRaises(ValueError):
                mynet.request_command(req)

    def test_untrusted_host(self):
        key = Mock()
        key.asbytes.return_value = b"wrong"
        with self.assertRaises(mynet.paramiko.SSHException):
            mynet.GitHubKey().missing_host_key(None, "ssh.github.com", key)

    def test_bridge_disconnect_closes_channel(self):
        pipe, channel = Mock(), Mock()
        pipe.recv_bytes.side_effect = EOFError()
        closed = threading.Event()
        channel.close.side_effect = closed.set
        channel.recv.side_effect = lambda _: b"" if closed.wait(2) else self.fail("未关闭 SSH")
        channel.recv_stderr.return_value = b""
        with self.assertRaises(OSError):
            mynet.transfer(pipe, channel)
        channel.close.assert_called()

    def test_stderr_and_exit_code(self):
        pipe, channel = Mock(), Mock()
        stop = threading.Event()
        pipe.recv_bytes.side_effect = lambda _: stop.wait(3) and b""
        channel.recv.side_effect = [b"\x00a", b""]
        channel.recv_stderr.side_effect = [b"denied", b""]
        channel.recv_exit_status.return_value = 7
        try:
            self.assertEqual(mynet.transfer(pipe, channel, command="git-upload-pack 'user/a.git'"), 7)
            channel.set_environment_variable.assert_called_once_with("GIT_PROTOCOL", "version=2")
            self.assertCountEqual([call.args[0] for call in pipe.send_bytes.call_args_list],
                                  [b"O\x00a", b"Edenied"])
        finally:
            stop.set()

    def test_stalled_channel_closes_without_upgrading_receive_pack(self):
        pipe, channel = Mock(), Mock()
        closed = threading.Event()
        channel.close.side_effect = closed.set
        channel.recv.side_effect = lambda _: b"" if closed.wait(2) else self.fail("超时未关闭")
        channel.recv_stderr.return_value = b""
        pipe.recv_bytes.side_effect = lambda _: closed.wait(2) and b""
        with self.assertRaises(TimeoutError):
            mynet.transfer(pipe, channel, command="git-receive-pack 'user/a.git'", idle_seconds=.05)
        channel.set_environment_variable.assert_not_called()


if __name__ == "__main__":
    unittest.main()
