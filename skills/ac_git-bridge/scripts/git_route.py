"""只读判断本次 Git 操作的目标。仅依赖 Python 标准库和原生 Git。"""
import argparse
import re
import subprocess
import sys
from urllib.parse import urlsplit


REPO = r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+"
GITHUB = {"github.com", "ssh.github.com", "api.github.com", "www.github.com"}


def repository(value):
    if not re.fullmatch(REPO, value) or value.split("/")[1].removesuffix(".git") in ("", ".", ".."):
        raise argparse.ArgumentTypeError("需要 GitHub OWNER/REPO")
    return value


def github_repo(url):
    match = re.fullmatch(
        rf"(?ai:git@github\.com:|ssh://git@github\.com(?::22)?/|"
        rf"ssh://git@ssh\.github\.com:443/|https://github\.com(?::443)?/)({REPO})/?",
        url,
    )
    if not match:
        raise ValueError("只支持不含凭据的 GitHub 仓库地址")
    return repository(match[1]).removesuffix(".git") + ".git"


def unique_url(*args):
    # 即使 Git 报错，也不把可能含凭据的 URL 传到控制台。
    result = subprocess.run(["git", *args], capture_output=True, encoding="utf-8")
    values = result.stdout.splitlines()
    if result.returncode or len(values) != 1 or not values[0].strip():
        raise ValueError("无法确认唯一的 Git 目标地址")
    return values[0]


def remote(name="origin", push=False):
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", name):
        raise ValueError("需要具名 Git 远端")
    return unique_url("remote", "get-url", "--all", *(["--push"] if push else []), "--", name)


def classify(url):
    """精确匹配主机。GitHub 地址不受支持时停止，不能据此切换到原生传输。"""
    if not url or url != url.strip() or any(c in url for c in "\r\n\0"):
        raise ValueError("地址为空或含有无效字符")
    if re.match(r"^[A-Za-z]:[\\/]", url) or url.startswith(("/", "\\")):
        return "native"
    if "://" in url:
        parts = urlsplit(url)
        if parts.scheme == "file":
            return "native"
        if parts.scheme not in ("https", "http", "ssh", "git") or not parts.hostname:
            raise ValueError("无法判定远端协议")
        host = parts.hostname
    else:
        # SCP 形式的 SSH 地址，普通相对路径交给本地 Git。
        if re.match(r"^[^/:]+::", url):
            raise ValueError("请先确认自定义传输程序的实际目标")
        match = re.match(r"^(?:[^/@:]+@)?([^/\\:]+):", url)
        if not match:
            return "native"
        host = match[1]
    if host.lower().rstrip(".") in GITHUB:
        return "github " + github_repo(url).removesuffix(".git")
    return "native"


def route(name="origin", push=False, url=None):
    if url is not None:
        # --get-url 仅展开本地 insteadOf，不建立连接。
        return classify(unique_url("ls-remote", "--get-url", "--", url))
    target = remote(name, push=push)
    selected = classify(target)
    if push and selected != "native" and remote(name) != target:
        raise ValueError("GitHub 读取和推送地址不一致，请先核对目标")
    return selected


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--remote", default="origin")
    group.add_argument("--url")
    parser.add_argument("--push", action="store_true")
    args = parser.parse_args()
    if args.push and args.url is not None:
        parser.error("推送需通过具名远端核对实际地址")
    print(route(args.remote, args.push, args.url))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, argparse.ArgumentTypeError) as exc:
        sys.exit(f"Git route: {exc}")
