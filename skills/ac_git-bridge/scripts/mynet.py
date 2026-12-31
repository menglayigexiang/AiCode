"""兼容已注册的仓库内 MyNet 任务，保留原启动路径，不提供第二个技能。"""
from pathlib import Path
import runpy


if __name__ == "__main__":
    worker = Path(__file__).resolve().parents[2] / "git-solutions" / "scripts" / "mynet.py"
    runpy.run_path(str(worker), run_name="__main__")
