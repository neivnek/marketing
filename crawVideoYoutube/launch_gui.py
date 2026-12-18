"""Import-safe GUI launcher for TubeCrawlerPro using stdlib ctypes/subprocess."""

import ctypes
import importlib.util
import os
import shutil
import subprocess
import sys
from typing import List, Optional, Sequence

if os.name == "nt":
    from ctypes import wintypes

    INFINITE = 0xFFFFFFFF
    WAIT_FAILED = 0xFFFFFFFF

    class STARTUPINFOW(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("lpReserved", wintypes.LPWSTR),
            ("lpDesktop", wintypes.LPWSTR),
            ("lpTitle", wintypes.LPWSTR),
            ("dwX", wintypes.DWORD),
            ("dwY", wintypes.DWORD),
            ("dwXSize", wintypes.DWORD),
            ("dwYSize", wintypes.DWORD),
            ("dwXCountChars", wintypes.DWORD),
            ("dwYCountChars", wintypes.DWORD),
            ("dwFillAttribute", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("wShowWindow", wintypes.WORD),
            ("cbReserved2", wintypes.WORD),
            ("lpReserved2", ctypes.POINTER(wintypes.BYTE)),
            ("hStdInput", wintypes.HANDLE),
            ("hStdOutput", wintypes.HANDLE),
            ("hStdError", wintypes.HANDLE),
        ]

    class PROCESS_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("hProcess", wintypes.HANDLE),
            ("hThread", wintypes.HANDLE),
            ("dwProcessId", wintypes.DWORD),
            ("dwThreadId", wintypes.DWORD),
        ]


def _has_webview(python_exe: str) -> bool:
    """Return True if the given Python executable can import pywebview."""
    try:
        if os.path.normcase(os.path.abspath(python_exe)) == os.path.normcase(
            os.path.abspath(sys.executable)
        ):
            cwd = os.path.normcase(os.path.abspath(os.getcwd()))
            orig_path = list(sys.path)
            try:
                sys.path[:] = [
                    p for p in orig_path
                    if p and os.path.normcase(os.path.abspath(p)) != cwd
                ]
                return importlib.util.find_spec("webview") is not None
            finally:
                sys.path[:] = orig_path

        probe_code = (
            "import importlib.util, os, sys; "
            "cwd = os.path.normcase(os.path.abspath(os.getcwd())); "
            "sys.path[:] = [p for p in sys.path if p and os.path.normcase(os.path.abspath(p)) != cwd]; "
            "sys.exit(0 if importlib.util.find_spec('webview') else 1)"
        )
        proc = subprocess.run(
            [python_exe, "-c", probe_code],
            capture_output=True,
            text=True,
            timeout=10,
        )
        return proc.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _probe_py_launcher_312() -> Optional[str]:
    """Use Windows py launcher to locate Python 3.12 if present on PATH."""
    py_launcher = shutil.which("py")
    if not py_launcher:
        return None
    try:
        proc = subprocess.run(
            [py_launcher, "-3.12", "-c", "import sys; print(sys.executable)"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            cand = proc.stdout.strip().splitlines()[-1].strip()
            if os.path.isfile(cand):
                return cand
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def resolve_python_executable(
    base_dir: Optional[str] = None,
    preferred_python: Optional[str] = None,
) -> str:
    """
    Resolve a Python executable with pywebview installed, preferring the project venv.
    """
    resolved_base = os.path.abspath(base_dir or os.path.dirname(os.path.abspath(__file__)))
    raw_candidates: List[Optional[str]] = [
        preferred_python,
        os.environ.get("TUBECRAWLER_PYTHON"),
        os.path.join(resolved_base, "venv", "Scripts", "python.exe"),
        os.path.join(resolved_base, ".venv", "Scripts", "python.exe"),
        os.path.join(resolved_base, "venv", "bin", "python"),
        os.path.join(resolved_base, ".venv", "bin", "python"),
        sys.executable,
        shutil.which("python"),
        shutil.which("python3"),
    ]

    seen = set()
    checked: List[str] = []

    def _try_candidates(cands: Sequence[Optional[str]]) -> Optional[str]:
        for raw in cands:
            if not raw:
                continue
            candidate = raw if os.path.isfile(raw) else (shutil.which(raw) or raw)
            norm = os.path.normcase(os.path.abspath(candidate))
            if norm in seen:
                continue
            seen.add(norm)
            checked.append(candidate)
            if os.path.isfile(candidate) and _has_webview(candidate):
                return candidate
        return None

    matched = _try_candidates(raw_candidates)
    if matched:
        return matched

    if os.name == "nt":
        py312 = _probe_py_launcher_312()
        matched = _try_candidates([py312])
        if matched:
            return matched

    raise RuntimeError(
        f"Could not locate a Python interpreter with 'webview' installed. Checked: {checked}"
    )


def build_launch_command(
    python_exe: str,
    app_path: str,
    extra_args: Optional[Sequence[str]] = None,
) -> List[str]:
    """Build argument list for launching app.py with the resolved Python interpreter."""
    cmd = [python_exe, app_path]
    if extra_args:
        cmd.extend(extra_args)
    return cmd


def launch_with_win32_desktop(
    cmd_args: Sequence[str],
    cwd: str,
    desktop: str = r"WinSta0\default",
) -> int:
    """
    Launch a process on the target Win32 desktop using ctypes kernel32.CreateProcessW.
    """
    if os.name != "nt":
        raise OSError("Win32 CreateProcessW is only supported on Windows")

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    kernel32.CreateProcessW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.LPWSTR,
        wintypes.LPVOID,
        wintypes.LPVOID,
        wintypes.BOOL,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.LPCWSTR,
        ctypes.POINTER(STARTUPINFOW),
        ctypes.POINTER(PROCESS_INFORMATION),
    ]
    kernel32.CreateProcessW.restype = wintypes.BOOL

    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD

    kernel32.GetExitCodeProcess.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.GetExitCodeProcess.restype = wintypes.BOOL

    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    si = STARTUPINFOW()
    si.cb = ctypes.sizeof(STARTUPINFOW)
    si.lpDesktop = desktop
    pi = PROCESS_INFORMATION()

    cmdline_str = subprocess.list2cmdline(list(cmd_args))
    cmdline_buf = ctypes.create_unicode_buffer(cmdline_str)

    created = kernel32.CreateProcessW(
        None,
        cmdline_buf,
        None,
        None,
        False,
        0,
        None,
        cwd,
        ctypes.byref(si),
        ctypes.byref(pi),
    )
    if not created:
        err = ctypes.get_last_error()
        raise ctypes.WinError(err)

    try:
        if pi.hThread:
            kernel32.CloseHandle(pi.hThread)
            pi.hThread = None

        print(f"TubeCrawler Pro running with PID {pi.dwProcessId} on desktop {desktop}.")
        print("Waiting for user to close window...")
        if sys.stdout is not None:
            sys.stdout.flush()

        wait_result = kernel32.WaitForSingleObject(pi.hProcess, INFINITE)
        if wait_result == WAIT_FAILED:
            err = ctypes.get_last_error()
            raise ctypes.WinError(err)

        exit_code = wintypes.DWORD(0)
        if not kernel32.GetExitCodeProcess(pi.hProcess, ctypes.byref(exit_code)):
            err = ctypes.get_last_error()
            raise ctypes.WinError(err)

        return int(exit_code.value)
    finally:
        if getattr(pi, "hThread", None):
            kernel32.CloseHandle(pi.hThread)
        if getattr(pi, "hProcess", None):
            kernel32.CloseHandle(pi.hProcess)


def launch_app(
    base_dir: Optional[str] = None,
    python_exe: Optional[str] = None,
    extra_args: Optional[Sequence[str]] = None,
    use_win32_desktop: bool = True,
) -> int:
    """Resolve interpreter and launch app.py, falling back to subprocess.run if Win32 fails."""
    resolved_base = os.path.abspath(base_dir or os.path.dirname(os.path.abspath(__file__)))
    app_py = os.path.join(resolved_base, "app.py")
    if not os.path.isfile(app_py):
        raise FileNotFoundError(f"app.py not found at {app_py}")

    resolved_python = resolve_python_executable(
        base_dir=resolved_base,
        preferred_python=python_exe,
    )
    cmd_args = build_launch_command(resolved_python, app_py, extra_args=extra_args)

    if os.name == "nt" and use_win32_desktop and hasattr(ctypes, "WinDLL"):
        print(f"Launching on user desktop (WinSta0\\default): {subprocess.list2cmdline(cmd_args)}")
        try:
            return launch_with_win32_desktop(cmd_args, cwd=resolved_base, desktop=r"WinSta0\default")
        except OSError as exc:
            print(
                f"Win32 CreateProcessW failed ({exc}); falling back to subprocess.run...",
                file=sys.stderr,
            )

    proc = subprocess.run(cmd_args, cwd=resolved_base)
    return int(proc.returncode)


def main(argv: Optional[Sequence[str]] = None) -> int:
    """CLI entrypoint for launching TubeCrawler Pro."""
    args = list(sys.argv[1:] if argv is None else argv)
    try:
        code = launch_app(extra_args=args)
        print(f"TubeCrawler Pro exited with code {code}")
        return code
    except (FileNotFoundError, RuntimeError, OSError) as exc:
        print(f"Error launching TubeCrawler Pro: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
