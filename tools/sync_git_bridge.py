"""从 tools 单向发布运行文件，--check 只比较内容。"""
import argparse
from pathlib import Path


TOOLS = Path(__file__).resolve().parent
DEST = TOOLS.parent / "skills" / "git-solutions" / "scripts"
FILES = ("GitBridge/git_bridge.py", "GitBridge/git_route.py", "GitBridge/lfs_objects.py",
         "GitBridge/setup.py", "MyNet/mynet.py")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    changed = []
    for name in FILES:
        src = TOOLS / name
        dest = DEST / src.name
        if dest.is_file() and dest.read_bytes() == src.read_bytes():
            continue
        changed.append(src.name)
        if not args.check:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(src.read_bytes())
    if args.check and changed:
        raise SystemExit("未同步 " + ", ".join(changed))
    print("同步完成", *changed)


if __name__ == "__main__":
    main()
