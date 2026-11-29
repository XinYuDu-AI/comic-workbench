"""Offline verification tests for v1.0 isolated macOS desktop packaging."""

from __future__ import annotations

import json
import os
import plistlib
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SOURCE_DIR = Path(__file__).resolve().parent.parent
REPO_DIR = SOURCE_DIR
PACKAGER = SOURCE_DIR / "scripts" / "package_desktop.py"
ROOT_LINK = REPO_DIR / "漫画工作台.app"
DIST_APP = REPO_DIR / "dist" / "漫画工作台.app"

if str(SOURCE_DIR) not in sys.path:
    sys.path.insert(0, str(SOURCE_DIR))

from comic_workbench import runtime

EXPECTED_JS = {
    "api.js",
    "app.js",
    "chat.js",
    "gallery.js",
    "markdown.js",
    "publication.js",
    "settings.js",
    "sidebar.js",
    "storyboard.js",
}
EXPECTED_PY = {
    "__init__.py",
    "__main__.py",
    "app.py",
    "backend.py",
    "chat.py",
    "cli.py",
    "codex.py",
    "db.py",
    "export.py",
    "library.py",
    "models.py",
    "pipeline.py",
    "prompts.py",
    "runtime.py",
    "server.py",
    "sse.py",
    "text_check.py",
}


def _symlink_snapshot(path: Path) -> tuple[bool, str | None, int | None]:
    if not path.is_symlink():
        return (False, None, None)
    return (True, os.readlink(path), os.lstat(path).st_mtime_ns)


def _dist_snapshot() -> tuple[bool, int | None, bytes | None]:
    if not DIST_APP.exists():
        return (False, None, None)
    plist_path = DIST_APP / "Contents" / "Info.plist"
    plist_bytes = plist_path.read_bytes() if plist_path.is_file() else None
    return (True, DIST_APP.stat().st_mtime_ns, plist_bytes)


@unittest.skipUnless(sys.platform == "darwin", "macOS packaging verification only")
class PackagingV1Test(unittest.TestCase):
    _tmpdir: tempfile.TemporaryDirectory[str]
    out_dir: Path
    app_path: Path
    launcher_path: Path
    runtime_dir: Path
    link_before: tuple[bool, str | None, int | None]
    dist_before: tuple[bool, int | None, bytes | None]

    @classmethod
    def setUpClass(cls) -> None:
        cls.link_before = _symlink_snapshot(ROOT_LINK)
        cls.dist_before = _dist_snapshot()
        cls._tmpdir = tempfile.TemporaryDirectory(prefix="comic-v1-pkg-test-")
        cls.out_dir = Path(cls._tmpdir.name) / "candidate"
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
        proc = subprocess.run(
            [sys.executable, "-B", str(PACKAGER), str(cls.out_dir)],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        if proc.returncode != 0:
            cls._tmpdir.cleanup()
            raise AssertionError(
                f"package_desktop.py failed ({proc.returncode}):\n"
                f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
            )
        cls.app_path = cls.out_dir / "漫画工作台.app"
        cls.launcher_path = cls.out_dir / "打开漫画工作台.command"
        cls.runtime_dir = cls.app_path / "Contents" / "Resources" / "runtime"

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmpdir.cleanup()

    def test_bundle_and_launcher_created(self) -> None:
        self.assertTrue(self.app_path.is_dir())
        self.assertTrue(self.launcher_path.is_file())
        self.assertTrue(os.access(self.launcher_path, os.X_OK))
        exe = self.app_path / "Contents" / "MacOS" / "ComicWorkbench"
        self.assertTrue(exe.is_file())
        self.assertTrue(os.access(exe, os.X_OK))
        with (self.app_path / "Contents" / "Info.plist").open("rb") as fh:
            plist = plistlib.load(fh)
        self.assertEqual(plist["CFBundleShortVersionString"], "1.0.1")
        self.assertEqual(plist["CFBundleVersion"], "2")
        self.assertEqual(plist["CFBundleExecutable"], "ComicWorkbench")

    def test_build_info_and_byte_identical_runtime(self) -> None:
        info = json.loads(
            (self.runtime_dir / "build-info.json").read_text(encoding="utf-8")
        )
        self.assertEqual(info["version"], "1.0.1")
        self.assertEqual(info["build_number"], "2")
        self.assertEqual(info["kind"], "package")
        source_digest = runtime.content_digest(SOURCE_DIR)
        runtime_digest = runtime.content_digest(self.runtime_dir)
        self.assertEqual(info["content_sha256"], source_digest)
        self.assertEqual(runtime_digest, source_digest)

        js_files = {p.name for p in (self.runtime_dir / "assets" / "js").glob("*.js")}
        self.assertEqual(js_files, EXPECTED_JS)
        py_files = {
            p.name for p in (self.runtime_dir / "comic_workbench").glob("*.py")
        }
        self.assertEqual(py_files, EXPECTED_PY)

        checked_rels = [
            Path("assets/index.html"),
            Path("assets/style.css"),
            Path("assets/launch.command"),
            Path("assets/desktop_launcher.m"),
            *(Path("assets/js") / name for name in sorted(EXPECTED_JS)),
            *(Path("comic_workbench") / name for name in sorted(EXPECTED_PY)),
            Path("scripts/comic_studio.py"),
            Path("scripts/package_desktop.py"),
        ]
        for rel in checked_rels:
            pkg_file = self.runtime_dir / rel
            src_file = SOURCE_DIR / rel
            self.assertTrue(pkg_file.is_file(), f"missing {rel}")
            self.assertEqual(
                pkg_file.read_bytes(), src_file.read_bytes(), f"mismatch {rel}"
            )

        launch_text = (self.runtime_dir / "assets" / "launch.command").read_text(
            encoding="utf-8"
        )
        self.assertIn("Pillow 图像校验组件", launch_text)
        self.assertNotIn("Pillow 排版组件", launch_text)

        all_files = list(self.runtime_dir.rglob("*"))
        self.assertEqual(
            [p for p in all_files if p.name.startswith("test_")],
            [],
        )
        self.assertEqual([p for p in all_files if p.suffix == ".pyc"], [])
        self.assertEqual([p for p in all_files if p.name == "__pycache__"], [])
        self.assertEqual([p for p in all_files if p.name == ".DS_Store"], [])

    def test_codesign_strict(self) -> None:
        proc = subprocess.run(
            ["codesign", "--verify", "--deep", "--strict", str(self.app_path)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"codesign verify failed: {proc.stdout}\n{proc.stderr}",
        )

    def test_diagnose_accepts_temp_and_rejects_legacy_root(self) -> None:
        native_exe = self.app_path / "Contents" / "MacOS" / "ComicWorkbench"
        packaged_shell = self.runtime_dir / "assets" / "launch.command"
        with tempfile.TemporaryDirectory(prefix="comic-v1-diag-") as td:
            clean_root = (Path(td) / "clean-data").resolve()
            legacy_root = (Path(td) / "legacy-data").resolve()
            legacy_root.mkdir(parents=True)
            (legacy_root / "workbench.json").write_text("{}", encoding="utf-8")

            clean_env = {
                **os.environ,
                "PYTHONDONTWRITEBYTECODE": "1",
                "COMIC_DATA_ROOT": str(clean_root),
                "COMIC_PYTHON": sys.executable,
            }
            native_ok = subprocess.run(
                [str(native_exe), "--diagnose"],
                capture_output=True,
                text=True,
                env=clean_env,
                check=False,
            )
            self.assertEqual(native_ok.returncode, 0, native_ok.stderr)
            native_info = json.loads(native_ok.stdout)
            self.assertTrue(native_info["nativeLauncher"])
            self.assertTrue(native_info["entryExists"])
            self.assertEqual(native_info["dataRoot"], str(clean_root))

            for shell_cmd in (packaged_shell, self.launcher_path):
                shell_ok = subprocess.run(
                    [str(shell_cmd), "--diagnose"],
                    capture_output=True,
                    text=True,
                    env=clean_env,
                    check=False,
                )
                self.assertEqual(shell_ok.returncode, 0, shell_ok.stderr)
                shell_info = json.loads(shell_ok.stdout)
                self.assertEqual(shell_info["dataRoot"], str(clean_root))
                self.assertTrue(Path(shell_info["pythonExecutable"]).is_file())
                self.assertEqual(
                    Path(shell_info["scriptPath"]).resolve(),
                    (self.runtime_dir / "scripts" / "comic_studio.py").resolve(),
                )

            legacy_env = {**clean_env, "COMIC_DATA_ROOT": str(legacy_root)}
            native_bad = subprocess.run(
                [str(native_exe), "--diagnose"],
                capture_output=True,
                text=True,
                env=legacy_env,
                check=False,
            )
            self.assertNotEqual(native_bad.returncode, 0)
            bad_info = json.loads(native_bad.stdout)
            self.assertEqual(bad_info["dataRoot"], "")
            self.assertIn("旧作品目录", bad_info["error"])

            for shell_cmd in (packaged_shell, self.launcher_path):
                shell_bad = subprocess.run(
                    [str(shell_cmd), "--diagnose"],
                    capture_output=True,
                    text=True,
                    env=legacy_env,
                    check=False,
                )
                self.assertNotEqual(shell_bad.returncode, 0)
                self.assertIn("旧作品目录", shell_bad.stderr)

    def test_launcher_prefers_sibling_app_over_parent_scripts(self) -> None:
        with tempfile.TemporaryDirectory(prefix="comic-v1-dist-sibling-") as td:
            fake_repo = Path(td)
            parent_scripts = fake_repo / "scripts"
            parent_scripts.mkdir(parents=True)
            parent_studio = parent_scripts / "comic_studio.py"
            parent_studio.write_text("raise SystemExit('wrong parent script')\n", encoding="utf-8")

            fake_dist = fake_repo / "dist"
            fake_dist.mkdir(parents=True)
            dist_launcher = fake_dist / "打开漫画工作台.command"
            dist_launcher.write_bytes(self.launcher_path.read_bytes())
            dist_launcher.chmod(0o755)
            (fake_dist / "漫画工作台.app").symlink_to(self.app_path)

            clean_root = (fake_repo / "isolated-data").resolve()
            env = {
                **os.environ,
                "PYTHONDONTWRITEBYTECODE": "1",
                "COMIC_DATA_ROOT": str(clean_root),
                "COMIC_PYTHON": sys.executable,
            }
            proc = subprocess.run(
                [str(dist_launcher), "--diagnose"],
                capture_output=True,
                text=True,
                env=env,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            info = json.loads(proc.stdout)
            expected_script = (
                self.runtime_dir / "scripts" / "comic_studio.py"
            ).resolve()
            self.assertEqual(Path(info["scriptPath"]).resolve(), expected_script)
            self.assertNotEqual(
                Path(info["scriptPath"]).resolve(), parent_studio.resolve()
            )

            # Source assets/launch.command still falls back to ../scripts/comic_studio.py
            src_proc = subprocess.run(
                [str(SOURCE_DIR / "assets" / "launch.command"), "--diagnose"],
                capture_output=True,
                text=True,
                env=env,
                check=False,
            )
            self.assertEqual(src_proc.returncode, 0, src_proc.stderr)
            src_info = json.loads(src_proc.stdout)
            self.assertEqual(
                Path(src_info["scriptPath"]).resolve(),
                (SOURCE_DIR / "scripts" / "comic_studio.py").resolve(),
            )

    def test_root_symlink_and_dist_untouched(self) -> None:
        self.assertEqual(_symlink_snapshot(ROOT_LINK), self.link_before)
        self.assertEqual(_dist_snapshot(), self.dist_before)

    def test_install_root_link_rejected_for_non_dist_target(self) -> None:
        link_before = _symlink_snapshot(ROOT_LINK)
        with tempfile.TemporaryDirectory(prefix="comic-v1-bad-link-") as td:
            target_dir = Path(td) / "not-dist"
            env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
            proc = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(PACKAGER),
                    "--install-root-link",
                    str(target_dir),
                ],
                capture_output=True,
                text=True,
                env=env,
                check=False,
            )
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("--install-root-link", proc.stderr)
            self.assertFalse((target_dir / "漫画工作台.app").exists())
        self.assertEqual(_symlink_snapshot(ROOT_LINK), link_before)
        self.assertEqual(_dist_snapshot(), self.dist_before)


if __name__ == "__main__":
    unittest.main()
