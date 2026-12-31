"""通过原生 Git 查找 HEAD 的 LFS 指针。只写入验证过的缺失缓存，不改工作区。"""
import hashlib
import os
from pathlib import Path
import re
import subprocess
import tempfile


def pointers():
    """Git LFS 指针小于 1024 字节。一次 cat-file 进程按需读取小文件。"""
    cmd = ["git", "--no-lazy-fetch"]
    tree = subprocess.check_output([*cmd, "ls-tree", "-rlz", "--full-tree", "HEAD"])
    with subprocess.Popen([*cmd, "cat-file", "--batch"], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE) as proc:
        try:
            for record in tree.split(b"\0"):
                if not record:
                    continue
                info, path = record.split(b"\t", 1)
                mode, _, blob, size = info.split()
                if not mode.startswith(b"100"):
                    continue
                if not size.isdigit():
                    raise ValueError("文件内容缺失，无法完整检查 LFS 指针")
                if not 100 <= int(size) < 1024:
                    continue
                proc.stdin.write(blob + b"\n")
                proc.stdin.flush()
                if proc.stdout.readline().split() != [blob, b"blob", size]:
                    raise ValueError("Git 对象读取失败")
                data = proc.stdout.read(int(size))
                if proc.stdout.read(1) != b"\n":
                    raise ValueError("Git 对象读取不完整")
                if not data.startswith(b"version https://git-lfs.github.com/spec/v1\n"):
                    continue
                match = re.fullmatch(
                    rb"version https://git-lfs.github.com/spec/v1\noid sha256:([a-f0-9]{64})\nsize ([0-9]+)\n?",
                    data,
                )
                if not match:
                    raise ValueError("遇到扩展或无效的 LFS 指针，无法验证")
                yield path.decode("utf-8"), match[1].decode("ascii"), int(match[2])
        finally:
            proc.stdin.close()
        if proc.wait():
            raise OSError("git cat-file 失败")


def cache_root():
    base = Path(subprocess.check_output(
        ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], encoding="utf-8"
    ).strip())
    storage = subprocess.run(["git", "config", "--path", "--get", "lfs.storage"],
                             capture_output=True, encoding="utf-8")
    if storage.returncode not in (0, 1):
        raise ValueError("无法确认 LFS 缓存位置")
    root = base / (storage.stdout.strip() or "lfs") / "objects"
    if str(root).startswith("\\\\"):
        raise ValueError("仅支持本机 LFS 缓存")
    return root


def download(target, size, oid, receive):
    """按块验证数据，只有长度和 SHA-256 都一致时才将临时文件移入缓存。"""
    target.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    total = 0
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as temp:
        def write(chunk):
            nonlocal total
            total += len(chunk)
            if total > size:
                raise ValueError("LFS 对象超过声明的大小")
            digest.update(chunk)
            temp.write(chunk)

        try:
            receive(oid, size, write)
            if total != size or digest.hexdigest() != oid:
                raise ValueError("LFS 对象长度或 SHA-256 不匹配")
            temp.close()
            # Windows 下目标已存在时 rename 拒绝覆盖。
            os.rename(temp.name, target)
        finally:
            temp.close()
            Path(temp.name).unlink(missing_ok=True)


def inspect_head(mode, receive=None):
    root = cache_root()
    failed = False
    checked = {}
    for path, oid, size in pointers():
        target = root / oid[:2] / oid[2:4] / oid
        if oid in checked and checked[oid] != size:
            raise ValueError(f"LFS 指针对同一对象声明不同大小 {oid}")
        seen = oid in checked
        checked[oid] = size
        if mode == "list":
            print(oid, size, repr(path))
            continue
        if seen:
            continue
        if not target.exists() and mode == "fetch":
            download(target, size, oid, receive)
            print("LFS_FETCHED", oid)
        elif not target.is_file():
            print("LFS_MISSING", oid)
            failed = True
        else:
            with target.open("rb") as src:
                valid = target.stat().st_size == size and hashlib.file_digest(src, "sha256").hexdigest() == oid
            print("LFS_OK" if valid else "LFS_INVALID", oid)
            failed |= not valid
    if not checked:
        print("LFS_EMPTY HEAD")
    return int(failed)
