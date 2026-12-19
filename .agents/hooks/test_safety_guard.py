"""Unit and subprocess tests for the Antigravity PreToolUse safety guard."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

HOOKS_DIR = Path(__file__).resolve().parent
AGENTS_DIR = HOOKS_DIR.parent
HOOKS_JSON = AGENTS_DIR / "hooks.json"
GUARD_SCRIPT = HOOKS_DIR / "safety_guard.py"


def _load_guard_module() -> Any:
    spec = importlib.util.spec_from_file_location("safety_guard", GUARD_SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


guard = _load_guard_module()


class TestHooksConfig(unittest.TestCase):
    def test_hooks_json_schema_and_command_path(self) -> None:
        self.assertTrue(HOOKS_JSON.is_file(), ".agents/hooks.json 必须存在")
        data = json.loads(HOOKS_JSON.read_text(encoding="utf-8"))
        self.assertIsInstance(data, dict)
        self.assertIn("comic-workbench-safety-guard", data)

        group = data["comic-workbench-safety-guard"]
        entries = group["PreToolUse"]
        self.assertEqual(len(entries), 1)
        matcher = entries[0]["matcher"]
        self.assertEqual(matcher, "run_command|write_file|edit_file")
        pattern = re.compile(f"^(?:{matcher})$")
        for tool in ("run_command", "write_file", "edit_file"):
            self.assertIsNotNone(pattern.match(tool))
        self.assertIsNone(pattern.match("read_file"))

        handler = entries[0]["hooks"][0]
        self.assertEqual(handler["type"], "command")
        self.assertEqual(handler["command"], "python3 -B ./hooks/safety_guard.py")
        self.assertEqual(handler["timeout"], 10)
        resolved = (AGENTS_DIR / handler["command"].split()[-1]).resolve()
        self.assertEqual(resolved, GUARD_SCRIPT.resolve())
        self.assertTrue(resolved.is_file())


class TestSafetyGuardLogic(unittest.TestCase):
    def setUp(self) -> None:
        self.workspace = "/fake/repo/comic-workbench"
        self.home = "/fake/users/alice"
        self.env = {
            "HOME": self.home,
            "XDG_DATA_HOME": "/fake/xdg/data",
        }

    def _eval_tool(
        self,
        name: str,
        args: dict[str, Any],
        *,
        cwd: str | None = None,
        workspace_paths: list[str] | None = None,
        env: dict[str, str] | None = None,
    ) -> dict[str, str]:
        payload = {
            "hookEventName": "PreToolUse",
            "cwd": self.workspace if cwd is None else cwd,
            "workspacePaths": (
                [self.workspace] if workspace_paths is None else workspace_paths
            ),
            "toolCall": {"id": "call_test", "name": name, "args": args},
        }
        return guard.evaluate_hook_payload(
            payload, env=self.env if env is None else env
        )

    # --- write_file / edit_file ---

    def test_write_and_edit_allow_normal_and_tmp_paths(self) -> None:
        allowed_paths = [
            f"{self.workspace}/AGENTS.md",
            f"{self.workspace}/comic_workbench/app.py",
            "assets/js/app.js",
            "/tmp/ComicWorkbench/test.db",
            "/tmp/candidate/漫画工作台.app/Contents/Info.plist",
            f"{self.workspace}/dist/notes.txt",
        ]
        for tool in ("write_file", "edit_file"):
            for path in allowed_paths:
                with self.subTest(tool=tool, path=path):
                    self.assertEqual(self._eval_tool(tool, {"Path": path})["decision"], "allow")

    def test_write_and_edit_deny_formal_app_and_root_symlink(self) -> None:
        denied_cases = [
            ("write_file", {"Path": f"{self.workspace}/dist/漫画工作台.app"}, None),
            ("edit_file", {"Path": f"{self.workspace}/dist/漫画工作台.app/Contents/Info.plist"}, None),
            ("write_file", {"Path": "dist/./漫画工作台.app/Contents/x"}, None),
            ("edit_file", {"Path": "../dist/漫画工作台.app/x"}, f"{self.workspace}/scripts"),
            ("write_file", {"Path": f"{self.workspace}/漫画工作台.app"}, None),
            ("edit_file", {"Path": "./漫画工作台.app"}, None),
            ("edit_file", {"TargetFile": f"{self.workspace}/漫画工作台.app"}, None),
        ]
        for tool, args, cwd in denied_cases:
            with self.subTest(tool=tool, args=args, cwd=cwd):
                res = self._eval_tool(tool, args, cwd=cwd)
                self.assertEqual(res["decision"], "deny")
                self.assertTrue(res.get("reason"))

    def test_write_and_edit_deny_real_user_data_dirs(self) -> None:
        denied_paths = [
            "~/Library/Application Support/ComicWorkbench",
            "~/Library/Application Support/ComicWorkbench/workbench.db",
            "$HOME/Library/Application Support/ComicWorkbench/projects/a.json",
            f"{self.home}/Library/Application Support/ComicWorkbench/x",
            "~/.local/share/ComicWorkbench/workbench.db",
            "$XDG_DATA_HOME/ComicWorkbench/workbench.db",
            "${XDG_DATA_HOME:-~/.local/share}/ComicWorkbench/workbench.db",
        ]
        for tool in ("write_file", "edit_file"):
            for path in denied_paths:
                with self.subTest(tool=tool, path=path):
                    res = self._eval_tool(tool, {"Path": path})
                    self.assertEqual(res["decision"], "deny")
                    self.assertTrue(res.get("reason"))

    def test_write_and_rm_real_symlink_without_dereferencing_miss(self) -> None:
        with tempfile.TemporaryDirectory(prefix="guard-sym-") as td:
            ws = Path(td) / "repo"
            ws.mkdir()
            other = Path(td) / "other-target"
            other.mkdir()
            (ws / "漫画工作台.app").symlink_to(other)

            res = self._eval_tool("write_file", {"Path": "./漫画工作台.app"}, cwd=str(ws), workspace_paths=[str(ws)])
            self.assertEqual(res["decision"], "deny")

            rm_res = self._eval_tool("run_command", {"CommandLine": "rm ./漫画工作台.app"}, cwd=str(ws), workspace_paths=[str(ws)])
            self.assertEqual(rm_res["decision"], "force_ask")

    # --- Rule A: git push ---

    def test_rule_a_git_push_and_evasion_force_ask(self) -> None:
        blocked = [
            "git push",
            "git push origin main",
            "git -C /fake/repo push --force",
            "git -C/fake/repo push",
            "git -c color.ui=always --no-pager push origin HEAD",
            "git --git-dir /tmp/.git --work-tree /tmp/wt push",
            "GIT_TRACE=1 env git push",
            "env -S 'git push origin main'",
            'env -iS "git push"',
            'env -0S"git push"',
            'env --split-string="git push"',
            'env --split-string "git push origin main"',
            'env -S "-u HOME git push"',
            'env -S "FOO=1 git -C /fake/repo" push',
            "nohup git push origin main",
            "exec -a fake git push",
            "nice -10 git push",
            "bash -c 'git push origin main'",
            "bash -euo pipefail -c 'git push origin main'",
            'zsh -lc "echo ok && git -C . push"',
            "git status && git push",
            "echo $(git push)",
            "echo $(( $(git push) + 1 ))",
            "cat <(git push)",
            "{ git push; }",
            "! git push",
            "if true; then git push; fi",
            "if false; then echo a; elif true; then git push; fi",
            'eval "git push origin main"',
            "git $'push'",
            r"git $'\x70ush'",
            "echo origin main | xargs git push",
            "echo origin main | xargs git -C /fake/repo push",
            "git push 'unclosed quote",
        ]
        for cmd in blocked:
            with self.subTest(cmd=cmd):
                res = self._eval_tool("run_command", {"CommandLine": cmd})
                self.assertEqual(res["decision"], "force_ask")
                self.assertIn("git push", res.get("reason", ""))

    def test_rule_a_git_non_push_and_quoted_allow(self) -> None:
        allowed = [
            "git status --short",
            "git diff --stat",
            "git log --grep=push -n 5",
            'git commit -m "不要 git push"',
            "git commit -m 'example: $(git push)'",
            "git commit -m 'example: <(git push)'",
            'git grep "git push"',
            'echo "git push"',
            "git branch -D push",
            'sh -c \'git commit -m "不要 git push"\'',
            'env -S "git status --short"',
            "{ git status; }",
            "if true; then git status; fi",
            'eval \'echo "不要 git push"\'',
            "# git push origin main\ngit status",
            "command -v git",
        ]
        for cmd in allowed:
            with self.subTest(cmd=cmd):
                self.assertEqual(self._eval_tool("run_command", {"CommandLine": cmd})["decision"], "allow")

    # --- Rule B: formal packaging entry ---

    def test_rule_b_packaging_and_bundle_writes_force_ask(self) -> None:
        blocked = [
            "python3 scripts/package_desktop.py",
            ".venv/bin/python -B scripts/package_desktop.py dist",
            "python3 scripts/package_desktop.py ./dist",
            "python3 scripts/package_desktop.py dist/candidate",
            "python3 scripts/package_desktop.py .",
            "python3 scripts/package_desktop.py dist/..",
            f"python3 scripts/package_desktop.py {self.workspace}",
            "python3 -Bm scripts.package_desktop",
            "python3 -Bm scripts.package_desktop .",
            "python3 scripts/package_desktop.py --install-root-link",
            "python3 scripts/package_desktop.py /tmp/candidate --install-root-link",
            "python3 scripts/package_desktop.py --install-root /tmp/candidate",
            "python3 scripts/package_desktop.py --install /tmp/candidate",
            "rm -rf dist/漫画工作台.app",
            "rm -rf dist/./漫画工作台.app",
            "rm ./漫画工作台.app",
            "rm -rf dist",
            "rm -rf dist/*",
            "rm -rf dist/*.app",
            "rm -rf *.app",
            "mv dist/漫画工作台.app /tmp/old.app",
            "mv /tmp/new.app dist/漫画工作台.app",
            "mv dist dist.bak",
            "mv /tmp/漫画工作台.app dist/",
            "cp -R /tmp/new.app dist/漫画工作台.app",
            "cp -R /tmp/漫画工作台.app dist/",
            "ln -sfn dist/漫画工作台.app 漫画工作台.app",
            "ln -s /tmp/foo.app ./漫画工作台.app",
            "ln -s dist/漫画工作台.app",
            "rsync -a /tmp/new/ dist/漫画工作台.app/",
            "ditto /tmp/new dist/漫画工作台.app",
            "touch dist/漫画工作台.app/Contents/Info.plist",
            "mkdir -p dist/漫画工作台.app/Contents/New",
            "chmod -R 755 dist/漫画工作台.app",
            "sed -i '' 's/a/b/' dist/漫画工作台.app/Contents/Info.plist",
            "xattr -cr dist/漫画工作台.app",
            "xattr -d com.apple.quarantine dist/漫画工作台.app",
            "xattr -w com.example.k v dist/漫画工作台.app",
            "codesign --force --sign - dist/漫画工作台.app",
            "codesign -s - -v dist/漫画工作台.app",
            "plutil -replace CFBundleVersion -string 9 dist/漫画工作台.app/Contents/Info.plist",
            "tar -xf /tmp/pkg.tar -C dist/漫画工作台.app",
            "tar -xf /tmp/pkg.tar -Cdist/漫画工作台.app",
            "tar -cf dist/漫画工作台.app/x.tar README.md",
            "tar -czf dist/漫画工作台.app/x.tar.gz README.md",
            "tar cf dist/漫画工作台.app/x.tar README.md",
            "unzip /tmp/pkg.zip -d dist/漫画工作台.app",
            "zip dist/漫画工作台.app/x.zip README.md",
            "find dist/漫画工作台.app -delete",
            "find -L dist/漫画工作台.app -delete",
            "find -f dist/漫画工作台.app -delete",
            "find dist/漫画工作台.app -exec rm -rf {} +",
            "find dist -delete",
            "find . -delete",
            "echo x > dist/漫画工作台.app/Contents/test.txt",
            "echo x >> ./漫画工作台.app",
            "cat README.md >dist/漫画工作台.app/Contents/Info.plist",
            "> ./漫画工作台.app",
            "cd dist && rm -rf 漫画工作台.app",
            "cd dist && echo $(rm -rf 漫画工作台.app)",
            "bash -c 'rm -rf ./漫画工作台.app'",
            'env -S "rm -rf dist/漫画工作台.app"',
            "nice --5 rm -rf dist/漫画工作台.app",
            "if true; then rm -rf dist/漫画工作台.app; fi",
            "while true; do rm -rf ./漫画工作台.app; done",
            'eval "rm -rf dist/漫画工作台.app"',
            r"rm -rf $'dist/\u6f2b\u753b\u5de5\u4f5c\u53f0.app'",
            "diff <(ls) <(rm -rf dist/漫画工作台.app)",
            "tee >(cat > dist/漫画工作台.app/out.txt)",
            "echo dist/漫画工作台.app | xargs rm -rf",
            "echo dist/漫画工作台.app | xargs -I{} rm -rf {}",
            "printf '%s\\n' /tmp/safe dist/漫画工作台.app | xargs -I{} rm -rf {}",
            "(cd /tmp && ls) && rm -rf dist/漫画工作台.app",
            "(cd /tmp && true) && rm -rf 漫画工作台.app",
            "(cd dist && rm -rf 漫画工作台.app)",
            "(cd dist/漫画工作台.app && echo $(( (1+2)*3 )) && rm -rf Contents)",
            "(cd /tmp && ls) > dist/漫画工作台.app/out.txt",
            "python3 -c \"import shutil; shutil.rmtree('dist/漫画工作台.app')\"",
            "python3 -c \"import os; os.unlink('漫画工作台.app')\"",
            "python3 -Bc \"import shutil; shutil.rmtree('dist/漫画工作台.app')\"",
        ]
        for cmd in blocked:
            with self.subTest(cmd=cmd):
                res = self._eval_tool("run_command", {"CommandLine": cmd})
                self.assertEqual(res["decision"], "force_ask")
                self.assertTrue(res.get("reason"))

    def test_rule_b_readonly_and_isolated_packaging_allow(self) -> None:
        allowed = [
            "python3 scripts/package_desktop.py /tmp/candidate",
            ".venv/bin/python -B scripts/package_desktop.py /tmp/candidate",
            "python3 -Bm scripts.package_desktop /tmp/candidate",
            "python3 scripts/package_desktop.py --help",
            "python3 /tmp/isolated_copy/scripts/package_desktop.py",
            "ls -la dist/漫画工作台.app",
            "stat dist/漫画工作台.app",
            "readlink 漫画工作台.app",
            "file dist/漫画工作台.app/Contents/MacOS/ComicWorkbench",
            "codesign --verify --deep --strict dist/漫画工作台.app",
            "sed -n '1,10p' dist/漫画工作台.app/Contents/Info.plist",
            "xattr -l dist/漫画工作台.app",
            "plutil -lint dist/漫画工作台.app/Contents/Info.plist",
            "plutil -convert xml1 -o /tmp/info.plist dist/漫画工作台.app/Contents/Info.plist",
            "cp -R dist/漫画工作台.app /tmp/backup/app",
            "mv /tmp/notes.txt dist/",
            "rm -rf dist/*.txt",
            "rm -rf dist/backups/*",
            "rm -rf /*.app",
            "find dist/漫画工作台.app -maxdepth 2",
            "find dist/backups -delete",
            "find -L /tmp/foo -delete",
            "tar -czf /tmp/bak.tgz dist/漫画工作台.app",
            "tar -tfdist/漫画工作台.app/backup.tar",
            "(echo $((1+2)) && git status)",
            'git grep "dist/漫画工作台.app"',
            'rg "dist/漫画工作台.app" AGENTS.md',
            "cat AGENTS.md",
            "wc -l AGENTS.md",
            "echo README.md | xargs cat",
            "echo /tmp/a.txt | xargs rm -f",
            "PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -B scripts/test_all.py",
            "PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -B tests/test_v1_packaging.py",
            "PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -B .agents/hooks/test_safety_guard.py",
            ".venv/bin/ruff check .agents/hooks comic_workbench scripts tests",
            "bash -n scripts/start.sh",
            "bash -euo pipefail -n scripts/start.sh",
            "bash -en scripts/start.sh",
            "bash --noexec scripts/start.sh",
            "zsh -n assets/launch.command",
            'echo "a > dist/漫画工作台.app"',
            "python3 scripts/test_all.py 2>&1",
            'python3 -c \'import shutil; shutil.rmtree("/tmp/candidate/漫画工作台.app")\'',
            'python3 -Bc \'print("ok")\'',
        ]
        for cmd in allowed:
            with self.subTest(cmd=cmd):
                self.assertEqual(self._eval_tool("run_command", {"CommandLine": cmd})["decision"], "allow")

    # --- Rule C: real user data directory & workbench default launch ---

    def test_rule_c_user_data_dir_and_default_launch_force_ask(self) -> None:
        blocked = [
            r"rm -rf ~/Library/Application\ Support/ComicWorkbench",
            r"rm -rf ~/Library/Application\ Support/Comic*",
            r"rm -rf ~/Library/Application\ Support/Comic*/*.db",
            'rm -f "$HOME/Library/Application Support/ComicWorkbench/workbench.db"',
            "touch ~/.local/share/ComicWorkbench/tmp.txt",
            r'sqlite3 ~/Library/Application\ Support/ComicWorkbench/workbench.db "SELECT 1;"',
            'sqlite3 "$XDG_DATA_HOME/ComicWorkbench/workbench.db" "VACUUM;"',
            'sqlite3 "${XDG_DATA_HOME:-~/.local/share}/ComicWorkbench/workbench.db" ".tables"',
            r"python3 -m comic_workbench ~/Library/Application\ Support/ComicWorkbench",
            r"COMIC_DATA_ROOT=~/Library/Application\ Support/ComicWorkbench python3 -m comic_workbench",
            r"export COMIC_DATA_ROOT=~/Library/Application\ Support/ComicWorkbench && python3 -m comic_workbench",
            r'export COMIC_DATA_ROOT=~/Library/Application\ Support/ComicWorkbench && python3 -c "print(1)"',
            "(export COMIC_DATA_ROOT=/tmp/dev) && python3 -m comic_workbench",
            (
                'python3 -c \'import pathlib; '
                'pathlib.Path("~/Library/Application Support/ComicWorkbench/x")'
                '.expanduser().write_text("hi")\''
            ),
            (
                'python3 -Bc \'import pathlib; '
                'pathlib.Path("~/Library/Application Support/ComicWorkbench/x")'
                '.expanduser().write_text("hi")\''
            ),
            f'python3 -Oc \'open("{self.home}/Library/Application Support/ComicWorkbench/db", "w")\'',
            r"echo hi > ~/Library/Application\ Support/ComicWorkbench/a.txt",
            "cat /tmp/a >> ~/.local/share/ComicWorkbench/log.txt",
            r"find ~/Library/Application\ Support/ComicWorkbench -delete",
            r"cd ~/Library/Application\ Support/ComicWorkbench && rm -f workbench.db",
            r"cd ~/Library/Application\ Support && echo $(rm -rf ComicWorkbench)",
            r"(cd ~/Library/Application\ Support && echo $((1+2)) && rm -rf ComicWorkbench)",
            r"printf '%s\n' ~/Library/Application\ Support/ComicWorkbench | xargs -I{} rm -rf {}",
            r"python3 scripts/package_desktop.py ~/Library/Application\ Support/ComicWorkbench",
            # Default-dir workbench launches without temp dir / COMIC_DATA_ROOT
            "python3 -m comic_workbench",
            "python3 -Bm comic_workbench",
            "comic-workbench",
            "comic-workbench --open",
            "python3 scripts/comic_studio.py",
            "./scripts/start.sh",
            "./scripts/start.sh --no-open",
            "bash scripts/start.sh",
            "bash -euo pipefail scripts/start.sh",
        ]
        for cmd in blocked:
            with self.subTest(cmd=cmd):
                res = self._eval_tool("run_command", {"CommandLine": cmd})
                self.assertEqual(res["decision"], "force_ask")
                self.assertTrue(res.get("reason"))

    def test_rule_c_user_data_dir_xdg_fallback_when_unset(self) -> None:
        res = self._eval_tool(
            "run_command",
            {"CommandLine": 'sqlite3 "${XDG_DATA_HOME:-~/.local/share}/ComicWorkbench/studio.db" "SELECT 1;"'},
            env={"HOME": self.home},
        )
        self.assertEqual(res["decision"], "force_ask")

    def test_rule_c_readonly_subshell_isolation_and_tmp_allow(self) -> None:
        allowed = [
            r"ls -la ~/Library/Application\ Support/ComicWorkbench",
            r"stat ~/Library/Application\ Support/ComicWorkbench",
            "cat ~/.local/share/ComicWorkbench/notes.txt",
            r"find ~/Library/Application\ Support/ComicWorkbench -maxdepth 2",
            r"du -sh ~/Library/Application\ Support/ComicWorkbench",
            "wc -l ~/.local/share/ComicWorkbench/notes.txt",
            r'rg "foo" ~/Library/Application\ Support/ComicWorkbench',
            r"(cd ~/Library/Application\ Support/ComicWorkbench && ls) && touch README.md",
            r"(export COMIC_DATA_ROOT=~/Library/Application\ Support/ComicWorkbench && ls) && python3 -m comic_workbench /tmp/dev",
            "rm -rf /tmp/ComicWorkbench",
            "rm -rf /tmp/Comic*",
            r"rm -rf ~/Library/Application\ Support/Other*",
            'sqlite3 /tmp/test_comic/workbench.db "DELETE FROM projects;"',
            "python3 -m comic_workbench --help",
            "python3 -m comic_workbench /tmp/comic-workbench-dev",
            "comic-workbench --help",
            "comic-workbench --version",
            "comic-workbench --diagnose",
            "comic-workbench --open /tmp/dev",
            "./scripts/start.sh --help",
            "./scripts/start.sh /tmp/dev",
            "bash scripts/start.sh --help",
            "COMIC_DATA_ROOT=/tmp/dev python3 -m comic_workbench",
            "COMIC_DATA_ROOT=/tmp/dev ./scripts/start.sh",
            "export COMIC_DATA_ROOT=/tmp/dev && python3 -m comic_workbench",
            'python3 -c \'open("/tmp/ComicWorkbench/test.db", "w").close()\'',
            'XDG_DATA_HOME=/tmp/isolated_xdg sqlite3 "$XDG_DATA_HOME/ComicWorkbench/workbench.db" "SELECT 1;"',
            "cd /tmp && rm -rf ComicWorkbench",
            "cd /tmp && echo $(rm -rf ComicWorkbench)",
        ]
        for cmd in allowed:
            with self.subTest(cmd=cmd):
                self.assertEqual(self._eval_tool("run_command", {"CommandLine": cmd})["decision"], "allow")

    def test_unrelated_tool_allow(self) -> None:
        res = self._eval_tool("read_file", {"Path": f"{self.workspace}/dist/漫画工作台.app"})
        self.assertEqual(res["decision"], "allow")


class TestSubprocessContract(unittest.TestCase):
    def _run_hook(self, stdin_text: str) -> tuple[int, str, str]:
        env = {
            **os.environ,
            "PYTHONDONTWRITEBYTECODE": "1",
            "HOME": "/fake/users/alice",
            "XDG_DATA_HOME": "/fake/xdg/data",
        }
        proc = subprocess.run(
            [sys.executable, "-B", "./hooks/safety_guard.py"],
            input=stdin_text,
            text=True,
            capture_output=True,
            cwd=str(AGENTS_DIR),
            env=env,
            check=False,
        )
        return proc.returncode, proc.stdout, proc.stderr

    def test_valid_decisions_and_strict_protojson_keys(self) -> None:
        cases = [
            ({"cwd": "/fake/repo", "workspacePaths": ["/fake/repo"], "toolCall": {"name": "run_command", "args": {"CommandLine": "git status"}}}, "allow"),
            ({"cwd": "/fake/repo", "workspacePaths": ["/fake/repo"], "toolCall": {"name": "run_command", "args": {"CommandLine": "git push origin main"}}}, "force_ask"),
            ({"cwd": "/fake/repo", "workspacePaths": ["/fake/repo"], "toolCall": {"name": "write_file", "args": {"Path": "/fake/repo/dist/漫画工作台.app/Contents/x"}}}, "deny"),
        ]
        for payload, expected in cases:
            with self.subTest(expected=expected):
                code, out, err = self._run_hook(json.dumps(payload))
                self.assertEqual(code, 0, f"stderr={err!r}")
                self.assertEqual(err, "")
                lines = out.strip().splitlines()
                self.assertEqual(len(lines), 1)
                parsed = json.loads(lines[0])
                self.assertTrue(set(parsed.keys()).issubset({"decision", "reason"}))
                self.assertEqual(parsed["decision"], expected)
                if expected == "allow":
                    self.assertEqual(set(parsed.keys()), {"decision"})
                else:
                    self.assertTrue(parsed.get("reason"))

    def test_empty_and_malformed_stdin_fail_safe_allow(self) -> None:
        for raw in ("", "   \n", "{broken json", "[]", '"just a string"', "{}"):
            with self.subTest(raw=raw):
                code, out, err = self._run_hook(raw)
                self.assertEqual(code, 0, f"stderr={err!r}")
                self.assertEqual(err, "")
                self.assertEqual(json.loads(out.strip()), {"decision": "allow"})


if __name__ == "__main__":
    unittest.main()
