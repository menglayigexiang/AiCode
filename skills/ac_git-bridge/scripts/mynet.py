"""一次命名管道会话对应一个 GitHub SSH exec 通道。"""
import argparse
import base64
import hashlib
import http.client
import json
from multiprocessing.connection import PipeClient
import re
import sys
import threading
import time
from urllib.parse import urlsplit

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


def public_path(request):
    """公开 REST 查询只接受固定资源名，客户端不能指定主机、请求头或 HTTP 方法。"""
    match = re.fullmatch(
        r"github ([A-Za-z0-9-]+)/([A-Za-z0-9_.-]+) (repo|pulls|issues|releases|latest|runs) "
        r"([0-9]{1,18}) ([1-9][0-9]{0,6}) (open|closed|all)", request.decode("ascii")
    )
    if not match or match[2] in (".", ".."):
        raise ValueError("无效的 GitHub 公开查询")
    owner, repo, resource, number, page, state = match.groups()
    base = f"/repos/{owner}/{repo}"
    if resource in ("repo", "latest"):
        if number != "0":
            raise ValueError("该资源不支持编号")
        return base if resource == "repo" else base + "/releases/latest"
    endpoint = base + "/" + ("actions/runs" if resource == "runs" else resource)
    if number != "0":
        return endpoint + "/" + number
    query = f"?per_page=30&page={page}"
    if resource in ("issues", "pulls"):
        query += "&state=" + state
    return endpoint + query


def public_query(pipe, request):
    path = public_path(request)
    connection = http.client.HTTPSConnection("api.github.com", timeout=30)
    try:
        connection.request("GET", path, headers={
            "Accept": "application/vnd.github+json", "User-Agent": "AiCode-GitBridge",
        })
        response = connection.getresponse()
        if response.status != 200:
            raise OSError(f"GitHub 公开 API 返回 HTTP {response.status}，请检查可见性、编号或限流")
        limit = 8 * 1024 * 1024
        body = response.read(limit + 1)
        if len(body) > limit:
            raise ValueError("GitHub 响应超过 8 MiB")
        value = json.loads(body)
        if "/issues?" in path:
            # GitHub 在同一个分页序列中返回 Issue 和 PR。过滤后空页也可能还有下一页。
            more = 'rel="next"' in (response.getheader("Link") or "")
            page = int(re.search(r"[&?]page=(\d+)", path)[1])
            value = {"issues": [item for item in value if "pull_request" not in item],
                     "next_page": page + 1 if more else None}
        elif "/issues/" in path and "pull_request" in value:
            raise ValueError("该编号是 PR，请使用 github pulls --number 查询")
        data = (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        for offset in range(0, len(data), 32768):
            pipe.send_bytes(b"O" + data[offset:offset+32768])
    finally:
        connection.close()


def lfs_json(stream):
    """LFS 认证和批量响应只在 MyNet 内使用，禁止返回认证头或签名链接。"""
    raw = stream.read(65537)
    if len(raw) > 65536:
        raise ValueError("LFS 响应过大")
    return json.loads(raw)


def lfs_download(pipe, transport, request):
    """通过 GitHub SSH 取得本次下载授权，按 LFS Batch / Basic 规范取单个对象。"""
    match = re.fullmatch(r"lfs ([A-Za-z0-9-]+)/([A-Za-z0-9_.-]+)\.git ([0-9a-f]{64}) ([0-9]{1,18})",
                         request.decode("ascii"))
    if not match or match[2] in (".", ".."):
        raise ValueError("无效的 LFS 请求")
    repo = f"{match[1]}/{match[2]}.git"
    oid, size = match[3], int(match[4])
    with transport.open_session(timeout=20) as channel:
        channel.settimeout(30)
        channel.exec_command(f"git-lfs-authenticate {repo} download")
        with channel.makefile("rb") as reply:
            auth = lfs_json(reply)
        if not channel.status_event.wait(30) or channel.recv_exit_status():
            raise OSError("LFS 认证失败")
    endpoint = f"/{repo}/info/lfs"
    if auth.get("href", "").rstrip("/").lower() != ("https://github.com" + endpoint).lower():
        raise ValueError("不支持此 LFS 服务地址")
    mime = "application/vnd.git-lfs+json"
    headers = {"Accept": mime, "Content-Type": mime, "User-Agent": "AiCode-GitBridge",
               "Authorization": auth["header"]["Authorization"]}
    body = json.dumps({"operation": "download", "transfers": ["basic"],
                       "objects": [{"oid": oid, "size": size}]})
    conn = http.client.HTTPSConnection("github.com", timeout=30)
    try:
        conn.request("POST", endpoint + "/objects/batch", body, headers)
        response = conn.getresponse()
        if response.status != 200:
            raise OSError("LFS 批量查询失败")
        obj, = lfs_json(response)["objects"]
    finally:
        conn.close()
    if obj["oid"] != oid or obj["size"] != size or "error" in obj:
        raise ValueError("LFS 对象不可用")
    action = obj["actions"]["download"]
    url = urlsplit(action["href"])
    if (url.scheme != "https" or url.port not in (None, 443) or url.username is not None
            or not re.fullmatch(r"github\.com|[a-z0-9.-]+\.githubusercontent\.com|"
                                r"github-cloud\.s3(?:[.-][a-z0-9-]+)?\.amazonaws\.com", url.hostname or "")):
        raise ValueError("不支持此 LFS 对象存储地址")
    # 绝不将批量接口的授权头带到对象存储。
    conn = http.client.HTTPSConnection(url.hostname, timeout=60)
    try:
        conn.request("GET", url.path + ("?" + url.query if url.query else ""),
                     headers=action.get("header", {}))
        response = conn.getresponse()
        if response.status != 200:
            raise OSError("LFS 对象下载失败")
        while data := response.read(32768):
            pipe.send_bytes(b"O" + data)
    finally:
        conn.close()


def serve(pipe, key):
    try:
        if not pipe.poll(15):
            raise TimeoutError("等待 Git 服务请求超时")
        request = pipe.recv_bytes(512)
        if request.startswith(b"github "):
            public_query(pipe, request)
            pipe.send_bytes(b"X\x00")
            return 0
        lfs = request.startswith(b"lfs ")
        command = None if lfs else request_command(request)
        with paramiko.SSHClient() as client:
            client.set_missing_host_key_policy(GitHubKey())
            client.connect(
                "ssh.github.com", port=443, username="git", key_filename=key,
                allow_agent=False, look_for_keys=False, timeout=20,
                banner_timeout=20, auth_timeout=20,
            )
            transport = client.get_transport()
            transport.set_keepalive(30)
            if lfs:
                try:
                    lfs_download(pipe, transport, request)
                except (ValueError, TypeError, KeyError, AttributeError, OSError,
                        http.client.HTTPException, paramiko.SSHException):
                    raise OSError("GitHub LFS 下载失败，请检查读权限、对象及存储服务") from None
                status = 0
            else:
                with transport.open_session(timeout=20) as channel:
                    status = transfer(pipe, channel, command=command)
    except (ValueError, EOFError, OSError, http.client.HTTPException, paramiko.SSHException) as exc:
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
