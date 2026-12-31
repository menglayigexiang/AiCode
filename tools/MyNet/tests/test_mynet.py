"""仅使用模拟通道，验证请求边界和管道异常断开。"""
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mynet


class MyNetTests(unittest.TestCase):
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
