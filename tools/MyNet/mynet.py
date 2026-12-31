"""一次命名管道会话对应一个 GitHub SSH exec 通道。"""
import argparse
import base64
import hashlib
from multiprocessing.connection import PipeClient
import re
import sys
import threading
import time

import paramiko


# https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/githubs-ssh-key-fingerprints
GITHUB_ED25519 = "SHA256:+DiY3wvvV6TuJJhbpZisF/zLDA0zPMSvHdkr4UvCOqU"


class GitHubKey(paramiko.MissingHostKeyPolicy):
    def missing_host_key(self, client, hostname, key):
        digest = base64.b64encode(hashlib.sha256(key.asbytes()).digest()).decode().rstrip("=")
        if "SHA256:" + digest != GITHUB_ED25519:
            raise paramiko.SSHException("GitHub 主机指纹不匹配，连接已终止")


def request_command(request):
    """只接受两个服务及无 shell 元字符的 GitHub 仓库路径。"""
    match = re.fullmatch(
        r"(git-upload-pack|git-receive-pack) ([A-Za-z0-9-]+)/([A-Za-z0-9_.-]+)\.git",
        request.decode("ascii"),
    )
    if not match or match[3] in (".", ".."):
        raise ValueError("不支持的 GitHub 请求")
    return f"{match[1]} '{match[2]}/{match[3]}.git'"


def transfer(pipe, channel, *, command=None, idle_seconds=300):
    """分开读写 SSH，持续排空 stderr，最后才读取远端退出码。"""
    lock = threading.Lock()
    failure = threading.Event()
    finished = threading.Event()
    expired = threading.Event()
    last_io = time.monotonic()

    def watchdog():
        # 只限制双方均无进展的时间。SSH keepalive 不代表 Git 有数据进出。
        while not finished.is_set():
            remaining = idle_seconds - (time.monotonic() - last_io)
            if remaining <= 0:
                expired.set()
                channel.close()
                return
            finished.wait(remaining)

    def upload():
        nonlocal last_io
        try:
            while True:
                data = pipe.recv_bytes(32768)
                if not data:
                    channel.shutdown_write()
                    # 即使 Git 已关闭 stdin，仍监视桥接端异常断开。
                    pipe.recv_bytes(1)
                    raise OSError("上行结束后收到额外消息")
                channel.sendall(data)
                last_io = time.monotonic()
        except (EOFError, OSError, paramiko.SSHException):
            failure.set()
            channel.close()

    def download(reader, kind):
        nonlocal last_io
        try:
            while data := reader(32768):
                last_io = time.monotonic()
                with lock:
                    pipe.send_bytes(kind + data)
        except (OSError, EOFError, paramiko.SSHException):
            failure.set()
            channel.close()

    threading.Thread(target=watchdog, daemon=True).start()
    try:
        if command:
            if command.startswith("git-upload-pack "):
                channel.set_environment_variable("GIT_PROTOCOL", "version=2")
            channel.exec_command(command)
        threading.Thread(target=upload, daemon=True).start()
        errors = threading.Thread(target=download, args=(channel.recv_stderr, b"E"), daemon=True)
        errors.start()
        download(channel.recv, b"O")
        errors.join()
        if failure.is_set() or not channel.status_event.wait(30):
            raise OSError("传输中断或未收到 SSH 退出状态")
        status = channel.recv_exit_status()
        return status if 0 <= status <= 255 else 1
    finally:
        finished.set()
        if expired.is_set():
            raise TimeoutError(f"Git 通道连续 {idle_seconds} 秒无数据，已关闭")


def serve(pipe, key):
    try:
        if not pipe.poll(15):
            raise TimeoutError("等待 Git 服务请求超时")
        command = request_command(pipe.recv_bytes(512))
        with paramiko.SSHClient() as client:
            client.set_missing_host_key_policy(GitHubKey())
            client.connect(
                "ssh.github.com", port=443, username="git", key_filename=key,
                allow_agent=False, look_for_keys=False, timeout=20,
                banner_timeout=20, auth_timeout=20,
            )
            transport = client.get_transport()
            transport.set_keepalive(30)
            with transport.open_session(timeout=20) as channel:
                status = transfer(pipe, channel, command=command)
    except (ValueError, EOFError, OSError, paramiko.SSHException) as exc:
        pipe.send_bytes(f"E MyNet: {type(exc).__name__}: {exc}\n".encode("utf-8"))
        status = 1
    pipe.send_bytes(bytes((ord("X"), status)))
    return status


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--key", required=True)
    parser.add_argument("session")
    args = parser.parse_args()
    if not re.fullmatch("[0-9a-f]{32}", args.session):
        parser.error("无效的本地会话标识")
    with PipeClient(r"\\.\pipe\AiCode-GitBridge-" + args.session) as pipe:
        return serve(pipe, args.key)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (EOFError, OSError):
        sys.exit(1)
