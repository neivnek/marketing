import glob
import importlib.util
import os
import shutil
import subprocess
import sys
from typing import List, Optional

if sys.stdout and hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass


def build_pyinstaller_command(
    spec_file: str,
    python_exe: Optional[str] = None,
) -> List[str]:
    """Build the PyInstaller command targeting TubeCrawlerPro.spec without overwriting it."""
    return [
        python_exe or sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        spec_file,
    ]


def _find_media_binary(current_dir: str, exe_name: str) -> Optional[str]:
    """Find ffmpeg.exe or ffprobe.exe for fallback copying into dist."""
    stem = os.path.splitext(exe_name)[0]
    candidates: List[Optional[str]] = [
        os.path.join(current_dir, exe_name),
        os.path.join(current_dir, "bin", exe_name),
    ]

    tools_dir = os.path.abspath(os.path.join(current_dir, "..", ".tools", "ffmpeg"))
    if os.path.isdir(tools_dir):
        candidates.extend(
            glob.glob(os.path.join(tools_dir, "**", exe_name), recursive=True)
        )

    try:
        import imageio_ffmpeg

        ffmpeg_src = imageio_ffmpeg.get_ffmpeg_exe()
        if ffmpeg_src:
            if stem == "ffmpeg":
                candidates.append(ffmpeg_src)
            candidates.append(os.path.join(os.path.dirname(ffmpeg_src), exe_name))
    except Exception:
        pass

    candidates.append(shutil.which(stem))
    candidates.append(shutil.which(exe_name))

    for cand in candidates:
        if cand and os.path.isfile(cand):
            return os.path.abspath(cand)
    return None


def _ensure_dist_binary(current_dir: str, dist_app_dir: str, exe_name: str) -> None:
    """Copy exe_name into dist_app_dir if neither root nor _internal already contains it."""
    root_dest = os.path.join(dist_app_dir, exe_name)
    internal_dest = os.path.join(dist_app_dir, "_internal", exe_name)
    if os.path.isfile(root_dest) or os.path.isfile(internal_dest):
        print(f"[OK] {exe_name} da co san trong thu muc dist.")
        return

    src = _find_media_binary(current_dir, exe_name)
    if src and os.path.isfile(src):
        os.makedirs(dist_app_dir, exist_ok=True)
        shutil.copy2(src, root_dest)
        size_mb = os.path.getsize(root_dest) // (1024 * 1024)
        print(f"[OK] Da sao chep {exe_name} ({size_mb} MB) vao thu muc app.")
    else:
        print(f"[?] Khong tim thay {exe_name} de sao chep fallback.")


def build() -> None:
    current_dir = os.path.dirname(os.path.abspath(__file__))
    os.chdir(current_dir)

    print("=" * 60)
    print("   BAT DAU DONG GOI TUBECRAWLER PRO THANH FILE .EXE")
    print("=" * 60)

    spec_file = os.path.join(current_dir, "TubeCrawlerPro.spec")
    if not os.path.isfile(spec_file):
        raise FileNotFoundError(f"Missing spec file: {spec_file}")

    if importlib.util.find_spec("PyInstaller") is None:
        print(
            "[!] Thieu PyInstaller trong Python hien tai. Hay cai dat bang: pip install pyinstaller",
            file=sys.stderr,
        )
        sys.exit(1)

    # 1. Clean previous builds (do NOT delete TubeCrawlerPro.spec)
    for folder in ["build", "dist"]:
        p = os.path.join(current_dir, folder)
        if os.path.exists(p):
            print(f"[*] Dang don dep thu muc cu: {folder}/")
            shutil.rmtree(p, ignore_errors=True)

    # 2. Run PyInstaller directly from TubeCrawlerPro.spec
    cmd = build_pyinstaller_command(spec_file)
    print(f"[*] Dang chay PyInstaller voi {os.path.basename(spec_file)}...")
    ret = subprocess.run(cmd)
    if ret.returncode != 0:
        print("[!] Loi khi dong goi voi PyInstaller!")
        sys.exit(ret.returncode)

    dist_app_dir = os.path.join(current_dir, "dist", "TubeCrawlerPro")

    # 3. Ensure FFmpeg & FFprobe fallback binaries exist in dist directory
    print("[*] Dang kiem tra / tich hop FFmpeg & FFprobe vao thu muc phan mem...")
    _ensure_dist_binary(current_dir, dist_app_dir, "ffmpeg.exe")
    _ensure_dist_binary(current_dir, dist_app_dir, "ffprobe.exe")

    # 4. Ensure ui/index.html exists in dist
    dest_ui = os.path.join(dist_app_dir, "ui")
    os.makedirs(dest_ui, exist_ok=True)
    shutil.copy2(
        os.path.join(current_dir, "ui", "index.html"),
        os.path.join(dest_ui, "index.html"),
    )

    # 5. Create User Guide for Client
    readme_content = """============================================================
              TUBECRAWLER PRO - HUONG DAN SU DUNG
============================================================

1. CACH KHOI DONG PHAN MEM:
   - Nhap dup chuot vao file: TubeCrawlerPro.exe (hoac Chay_Phan_Mem.bat)
   - Phan mem se mo ngay lap tuc tren may tinh.

2. LUU Y KHI MO LAN DAU TREN WINDOWS:
   - Neu Windows Defender hien thong bao: "Windows protected your PC" (hoac SmartScreen)
   - Ban chi can nhap: "More info" (Xem them) -> Bam chon "Run anyway" (Van chay).
   - Day la thong bao mac dinh cua Windows doi voi cac phan mem moi chua dang ky chung chi so Microsoft.

3. TINH NANG CHINH:
   - Tim kiem video theo tu khoa (co bo loc Shorts / Video dai).
   - Tai video voi nhieu tuy chon chat luong: Best, 1080p, 720p, 480p hoac Audio MP3.
   - Tai phu de (Viet / Anh) va trich xuat Metadata (JSON + Description).
   - Xuat bao cao tong hop ra file Excel chuyen nghiep (Summary_Report.xlsx).
   - Tuy chinh thu muc luu video theo y muon.

============================================================
Chuc ban su dung phan mem hieu qua!
"""
    with open(os.path.join(dist_app_dir, "HUONG_DAN_SU_DUNG.txt"), "w", encoding="utf-8") as f:
        f.write(readme_content)

    # 6. Create convenient launcher .bat
    launcher_bat = """@echo off
cd /d "%~dp0"
start "" "TubeCrawlerPro.exe"
"""
    with open(os.path.join(dist_app_dir, "Chay_Phan_Mem.bat"), "w", encoding="utf-8") as f:
        f.write(launcher_bat)

    # 7. Auto-create ZIP for distribution
    print("[*] Dang tao file zip de tien gui khach...")
    zip_output_base = os.path.join(current_dir, "dist", "TubeCrawlerPro_v1.0")
    shutil.make_archive(zip_output_base, "zip", dist_app_dir)
    zip_file = zip_output_base + ".zip"
    zip_size_mb = os.path.getsize(zip_file) / (1024 * 1024)

    print("=" * 60)
    print("   DONG GOI HOAN TAT THANH CONG!")
    print(f"   1. Thu muc phan mem: {dist_app_dir}")
    print(f"   2. File ZIP gui khach: {zip_file} ({zip_size_mb:.1f} MB)")
    print("=" * 60)


if __name__ == "__main__":
    build()
