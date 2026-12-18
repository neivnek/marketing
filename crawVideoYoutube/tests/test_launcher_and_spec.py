import ast
import importlib
import os
import py_compile
import shutil
import sys
import tempfile
import types
import unittest
from unittest.mock import MagicMock, patch

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)


class TestLauncherAndSpec(unittest.TestCase):
    def test_launch_gui_ast_no_pywin32_and_import_safe(self):
        launch_path = os.path.join(PROJECT_ROOT, "launch_gui.py")
        with open(launch_path, "r", encoding="utf-8") as f:
            src = f.read()

        tree = ast.parse(src, filename=launch_path)
        imported_modules = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported_modules.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported_modules.add(node.module.split(".")[0])

        for forbidden in ("win32process", "win32event", "win32api", "pywintypes"):
            self.assertNotIn(forbidden, imported_modules)

        self.assertIn("ctypes", imported_modules)
        self.assertIn("subprocess", imported_modules)

        with patch("subprocess.run") as mock_run:
            if "launch_gui" in sys.modules:
                mod = importlib.reload(sys.modules["launch_gui"])
            else:
                mod = importlib.import_module("launch_gui")
            mock_run.assert_not_called()
            self.assertTrue(callable(mod.resolve_python_executable))
            self.assertTrue(callable(mod.launch_app))

    def test_launch_gui_resolve_python_prefers_venv_and_falls_back(self):
        import launch_gui

        with tempfile.TemporaryDirectory() as tmpdir:
            venv_py = os.path.join(tmpdir, "venv", "Scripts", "python.exe")
            os.makedirs(os.path.dirname(venv_py), exist_ok=True)
            with open(venv_py, "wb") as f:
                f.write(b"stub")

            with patch("launch_gui._has_webview", side_effect=lambda p: os.path.normcase(p) == os.path.normcase(venv_py)):
                resolved = launch_gui.resolve_python_executable(base_dir=tmpdir)
            self.assertEqual(os.path.normcase(resolved), os.path.normcase(venv_py))

            # Fallback to sys.executable when venv python lacks webview
            with patch("launch_gui._has_webview", side_effect=lambda p: os.path.normcase(p) == os.path.normcase(sys.executable)):
                resolved_fb = launch_gui.resolve_python_executable(base_dir=tmpdir)
            self.assertEqual(os.path.normcase(resolved_fb), os.path.normcase(sys.executable))

            # Error when no interpreter has webview
            with patch("launch_gui._has_webview", return_value=False):
                with self.assertRaises(RuntimeError):
                    launch_gui.resolve_python_executable(base_dir=tmpdir)

    def test_launch_gui_build_command_and_win32_and_fallback(self):
        import launch_gui

        cmd = launch_gui.build_launch_command(
            r"C:\Program Files\Python\python.exe",
            r"D:\My Folder\app.py",
            ["--flag", "value with spaces"],
        )
        self.assertEqual(
            cmd,
            [
                r"C:\Program Files\Python\python.exe",
                r"D:\My Folder\app.py",
                "--flag",
                "value with spaces",
            ],
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            app_py = os.path.join(tmpdir, "app.py")
            with open(app_py, "w", encoding="utf-8") as f:
                f.write("print('ok')\n")

            if os.name == "nt":
                mock_kernel32 = MagicMock()

                def fake_create_process(
                    app_name, cmdline, proc_attrs, thread_attrs, inherit,
                    flags, env, cwd, si_ptr, pi_ptr
                ):
                    pi_ptr._obj.hProcess = 101
                    pi_ptr._obj.hThread = 102
                    pi_ptr._obj.dwProcessId = 4321
                    return 1

                mock_kernel32.CreateProcessW.side_effect = fake_create_process
                mock_kernel32.WaitForSingleObject.return_value = 0

                def fake_get_exit_code(handle, ptr):
                    ptr._obj.value = 7
                    return 1

                mock_kernel32.GetExitCodeProcess.side_effect = fake_get_exit_code

                with patch("launch_gui.resolve_python_executable", return_value=sys.executable), patch(
                    "launch_gui.ctypes.WinDLL", return_value=mock_kernel32
                ):
                    code = launch_gui.launch_app(base_dir=tmpdir, use_win32_desktop=True)

                self.assertEqual(code, 7)
                si_ptr = mock_kernel32.CreateProcessW.call_args[0][8]
                self.assertEqual(si_ptr._obj.lpDesktop, r"WinSta0\default")
                self.assertEqual(mock_kernel32.CloseHandle.call_count, 2)
                closed_handles = [call.args[0] for call in mock_kernel32.CloseHandle.call_args_list]
                self.assertIn(101, closed_handles)
                self.assertIn(102, closed_handles)

                # Test fallback to subprocess.run if CreateProcessW raises OSError
                with patch("launch_gui.resolve_python_executable", return_value=sys.executable), patch(
                    "launch_gui.launch_with_win32_desktop", side_effect=OSError("desktop denied")
                ), patch("launch_gui.subprocess.run") as mock_sub:
                    mock_sub.return_value = MagicMock(returncode=0)
                    fb_code = launch_gui.launch_app(base_dir=tmpdir, use_win32_desktop=True)
                self.assertEqual(fb_code, 0)
                mock_sub.assert_called_once()

            # Missing app.py raises FileNotFoundError
            with self.assertRaises(FileNotFoundError):
                launch_gui.launch_app(base_dir=os.path.join(tmpdir, "missing_dir"))

    def test_spec_syntax_paths_hiddenimports_excludes_and_binaries(self):
        spec_path = os.path.join(PROJECT_ROOT, "TubeCrawlerPro.spec")
        with open(spec_path, "r", encoding="utf-8") as f:
            src = f.read()

        self.assertNotIn("D:/tool/toolCrawVideoYoutube", src)
        self.assertNotIn("D:\\tool\\toolCrawVideoYoutube", src)
        ast.parse(src, filename=spec_path)

        with tempfile.TemporaryDirectory() as tmpdir:
            py_compile.compile(spec_path, cfile=os.path.join(tmpdir, "spec.pyc"), doraise=True)

        class StubObj:
            def __init__(self, *args, **kwargs):
                self.args = args
                self.kwargs = kwargs
                self.pure = []
                self.scripts = args[0] if args else []
                self.binaries = kwargs.get("binaries", [])
                self.datas = kwargs.get("datas", [])
                self.hiddenimports = kwargs.get("hiddenimports", [])
                self.excludes = kwargs.get("excludes", [])
                self.pathex = kwargs.get("pathex", [])

        pi = types.ModuleType("PyInstaller")
        pi_utils = types.ModuleType("PyInstaller.utils")
        pi_hooks = types.ModuleType("PyInstaller.utils.hooks")
        pi_hooks.collect_all = lambda pkg: ([], [], [pkg])

        saved_modules = {
            name: sys.modules.get(name)
            for name in ("PyInstaller", "PyInstaller.utils", "PyInstaller.utils.hooks")
        }
        try:
            sys.modules["PyInstaller"] = pi
            sys.modules["PyInstaller.utils"] = pi_utils
            sys.modules["PyInstaller.utils.hooks"] = pi_hooks

            ns = {
                "SPECPATH": PROJECT_ROOT,
                "Analysis": StubObj,
                "PYZ": StubObj,
                "EXE": StubObj,
                "COLLECT": StubObj,
            }
            exec(compile(src, spec_path, "exec"), ns)
        finally:
            for name, orig in saved_modules.items():
                if orig is None:
                    sys.modules.pop(name, None)
                else:
                    sys.modules[name] = orig

        a = ns["a"]
        exe = ns["exe"]
        self.assertEqual(os.path.normpath(a.scripts[0]), os.path.normpath(os.path.join(PROJECT_ROOT, "app.py")))
        self.assertEqual([os.path.normpath(p) for p in a.pathex], [os.path.normpath(PROJECT_ROOT)])
        self.assertTrue(
            any(os.path.normpath(src_d) == os.path.normpath(os.path.join(PROJECT_ROOT, "ui")) and dst_d == "ui" for src_d, dst_d in a.datas)
        )
        for req_mod in (
            "core",
            "core.youtube_engine",
            "core.reporter",
            "webview.platforms.winforms",
            "webview.platforms.edgechromium",
            "clr",
            "imageio_ffmpeg",
        ):
            self.assertIn(req_mod, a.hiddenimports)
        self.assertTrue(os.path.isfile(os.path.join(PROJECT_ROOT, "core", "__init__.py")))

        for ml_pkg in ("torch", "tensorflow", "cv2", "transformers", "onnxruntime", "pytest"):
            self.assertIn(ml_pkg, a.excludes)

        self.assertEqual(
            os.path.normpath(exe.kwargs["icon"][0]),
            os.path.normpath(os.path.join(PROJECT_ROOT, "app_icon.ico")),
        )
        if shutil.which("ffprobe"):
            self.assertTrue(
                any(os.path.basename(src_b).lower() == "ffprobe.exe" for src_b, _ in a.binaries)
            )

    def test_build_dist_does_not_clobber_spec_and_uses_spec(self):
        build_path = os.path.join(PROJECT_ROOT, "build_dist.py")
        with open(build_path, "r", encoding="utf-8") as f:
            src = f.read()

        ast.parse(src, filename=build_path)
        self.assertNotIn("os.remove(spec_file)", src)

        import build_dist

        cmd = build_dist.build_pyinstaller_command(
            os.path.join(PROJECT_ROOT, "TubeCrawlerPro.spec"),
            python_exe=sys.executable,
        )
        self.assertEqual(
            cmd,
            [sys.executable, "-m", "PyInstaller", "--noconfirm", os.path.join(PROJECT_ROOT, "TubeCrawlerPro.spec")],
        )

        # Simulate build() in an isolated temp copy so workspace stays clean
        with tempfile.TemporaryDirectory() as tmpdir:
            temp_spec = os.path.join(tmpdir, "TubeCrawlerPro.spec")
            temp_ui = os.path.join(tmpdir, "ui")
            os.makedirs(temp_ui, exist_ok=True)
            with open(temp_spec, "w", encoding="utf-8") as f:
                f.write("# spec placeholder\n")
            with open(os.path.join(temp_ui, "index.html"), "w", encoding="utf-8") as f:
                f.write("<html></html>\n")

            fake_build_py = os.path.join(tmpdir, "build_dist.py")
            with open(fake_build_py, "w", encoding="utf-8") as f:
                f.write(src)

            orig_cwd = os.getcwd()
            try:
                with patch.object(build_dist, "__file__", fake_build_py), patch(
                    "build_dist.importlib.util.find_spec", return_value=object()
                ), patch("build_dist.subprocess.run") as mock_run, patch(
                    "build_dist.shutil.make_archive"
                ) as mock_zip:
                    def fake_pyinstaller(run_cmd):
                        os.makedirs(os.path.join(tmpdir, "dist", "TubeCrawlerPro"), exist_ok=True)
                        return MagicMock(returncode=0)

                    def fake_make_archive(base, fmt, root_dir):
                        zip_path = base + ".zip"
                        with open(zip_path, "wb") as zf:
                            zf.write(b"PK")
                        return zip_path

                    mock_run.side_effect = fake_pyinstaller
                    mock_zip.side_effect = fake_make_archive
                    build_dist.build()
            finally:
                os.chdir(orig_cwd)

            self.assertTrue(os.path.isfile(temp_spec))
            mock_run.assert_called_once()
            invoked_cmd = mock_run.call_args[0][0]
            self.assertEqual(invoked_cmd[-2:], ["--noconfirm", temp_spec])

    def test_launch_with_win32_desktop_succeeds_when_stdout_is_none(self):
        import launch_gui

        if os.name != "nt":
            self.skipTest("Win32 CreateProcessW test requires Windows")

        mock_kernel32 = MagicMock()

        def fake_create_process(
            app_name, cmdline, proc_attrs, thread_attrs, inherit,
            flags, env, cwd, si_ptr, pi_ptr
        ):
            pi_ptr._obj.hProcess = 201
            pi_ptr._obj.hThread = 202
            pi_ptr._obj.dwProcessId = 5432
            return 1

        mock_kernel32.CreateProcessW.side_effect = fake_create_process
        mock_kernel32.WaitForSingleObject.return_value = 0

        def fake_get_exit_code(handle, ptr):
            ptr._obj.value = 7
            return 1

        mock_kernel32.GetExitCodeProcess.side_effect = fake_get_exit_code

        with tempfile.TemporaryDirectory() as tmpdir, patch.object(
            sys, "stdout", None
        ), patch("launch_gui.ctypes.WinDLL", return_value=mock_kernel32):
            code = launch_gui.launch_with_win32_desktop(
                [sys.executable, "-c", "pass"],
                cwd=tmpdir,
            )

        self.assertEqual(code, 7)
        self.assertEqual(mock_kernel32.CloseHandle.call_count, 2)

    def test_has_webview_ignores_cwd_decoy_and_resolve_supports_bare_command(self):
        import launch_gui
        import subprocess

        with tempfile.TemporaryDirectory() as tmpdir:
            decoy_file = os.path.join(tmpdir, "webview.py")
            with open(decoy_file, "w", encoding="utf-8") as f:
                f.write("# decoy webview module\n")

            orig_cwd = os.getcwd()
            orig_run = subprocess.run
            try:
                os.chdir(tmpdir)

                # 1. In-process branch: strip site-packages so only ""/CWD remains
                with patch.object(sys, "path", ["", tmpdir]), patch.dict(
                    sys.modules, {}, clear=False
                ):
                    saved_wv = sys.modules.pop("webview", None)
                    try:
                        self.assertFalse(launch_gui._has_webview(sys.executable))
                    finally:
                        if saved_wv is not None:
                            sys.modules["webview"] = saved_wv

                # 2. External probe branch: execute exact probe_code under `python -S`
                # (-S omits site-packages while leaving ""/CWD in sys.path unless sanitized)
                def run_with_no_site(cmd, **kwargs):
                    return orig_run([sys.executable, "-S", *cmd[1:]], **kwargs)

                with patch("launch_gui.subprocess.run", side_effect=run_with_no_site):
                    self.assertFalse(launch_gui._has_webview(r"C:\non_current\python_probe.exe"))
            finally:
                os.chdir(orig_cwd)

            # 3. Bare command resolution via shutil.which
            fake_exe = os.path.join(tmpdir, "custom_py.exe")
            with open(fake_exe, "wb") as f:
                f.write(b"stub")

            with patch(
                "launch_gui.shutil.which",
                side_effect=lambda name: fake_exe if name == "custom_py" else None,
            ), patch(
                "launch_gui._has_webview",
                side_effect=lambda p: os.path.normcase(p) == os.path.normcase(fake_exe),
            ):
                resolved = launch_gui.resolve_python_executable(
                    base_dir=tmpdir,
                    preferred_python="custom_py",
                )
            self.assertEqual(os.path.normcase(resolved), os.path.normcase(fake_exe))


if __name__ == "__main__":
    unittest.main()
