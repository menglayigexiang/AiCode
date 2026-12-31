"""只用临时 Git 仓库检查分流，不依赖 Windows 组件或 GitHub 连接。"""
from contextlib import chdir
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import git_route


def git(*args):
    return subprocess.check_output(["git", *args], timeout=30).decode().strip()


class RouteTests(unittest.TestCase):
    def test_host_and_path(self):
        for value in ("git@github.com:Owner/App.git", "ssh://git@ssh.github.com:443/Owner/App",
                      "https://GitHub.com:443/Owner/App.git/", "ssh://git@github.com:22/Owner/App"):
            with self.subTest(value=value):
                self.assertEqual(git_route.classify(value), "github Owner/App")
        for value in ("https://github.com.example.org/team/project.git", "https://gitlab.com/github.com/x",
                      "git@gitee.com:a/b", "ssh://git@internal.example/team/project",
                      r"E:\Work\github.com\a.git", "../a.git", "file:///tmp/a.git"):
            with self.subTest(value=value):
                self.assertEqual(git_route.classify(value), "native")

    def test_unsupported_never_falls_back_or_prints_credentials(self):
        for value in ("https://secret@github.com/a/b", "git://github.com/a/b",
                      "https://github.com/a/b/tree/main", "ssh://git@github.com:2022/a/b",
                      "https://github.com/a/b?token=secret", "ext::program", "https://api.github.com/x"):
            with self.subTest(value=value), self.assertRaises(ValueError) as caught:
                git_route.classify(value)
            self.assertNotIn("secret", str(caught.exception))

    def test_named_remotes_and_rewrites(self):
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            git("init", "-q", "-b", "main")
            git("config", "url.https://github.com/.insteadOf", "gh:")
            git("remote", "add", "origin", "gh:Owner/App.git")
            git("remote", "add", "gitlab", "git@gitlab.com:Owner/App.git")
            self.assertEqual(git_route.route(url="gh:Owner/App.git"), "github Owner/App")
            self.assertEqual(git_route.route(), "github Owner/App")
            self.assertEqual(git_route.route("gitlab"), "native")
            git("remote", "set-url", "--push", "origin", "git@gitlab.com:Owner/App.git")
            self.assertEqual(git_route.route(push=True), "native")
            self.assertEqual(git_route.route(), "github Owner/App")
            git("remote", "set-url", "--push", "gitlab", "git@github.com:Owner/App.git")
            with self.assertRaises(ValueError):
                git_route.route("gitlab", push=True)
            git("remote", "set-url", "--add", "--push", "origin", "git@github.com:Owner/App.git")
            with self.assertRaises(ValueError):
                git_route.route(push=True)
            with self.assertRaises(ValueError):
                git_route.route("absent")

    def test_native_without_windows_dependencies(self):
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            git("init", "-q", "--bare", "-b", "main", "server.git")
            git("init", "-q", "-b", "main", "client")
            with chdir("client"):
                git("remote", "add", "origin", "../server.git")
                self.assertEqual(subprocess.check_output(
                    [sys.executable, "-I", "-S", "-B", git_route.__file__, "--push"]
                ).strip(), b"native")
                git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                    "-c", "commit.gpgSign=false", "commit", "-qm", "initial", "--allow-empty")
                sha = git("rev-parse", "HEAD")
                git("push", "-q", "origin", sha + ":refs/heads/main")
                self.assertEqual(git("ls-remote", "--refs", "origin", "refs/heads/main"),
                                 sha + "\trefs/heads/main")
                git("fetch", "-q", "origin")
                self.assertEqual(git("rev-parse", "origin/main"), sha)


if __name__ == "__main__":
    unittest.main()
