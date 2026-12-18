"""Build a clean, secret-free Hugging Face Spaces Docker bundle at deploy/hf_space_bundle."""

from __future__ import annotations

import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BUNDLE_DIR = ROOT / "deploy" / "hf_space_bundle"

IGNORE_PATTERNS = shutil.ignore_patterns(
    "__pycache__",
    "*.pyc",
    "*.pyo",
    ".env",
    ".env.*",
    "*.env",
    "venv",
    ".venv",
    "dist",
    "build",
    "assets",
    "vendors",
    "temp",
    ".pytest_cache",
    ".gradio",
    ".vscode",
    "docs",
    "tests",
    "tests_e2e",
    "output",
    "output_*",
    "outputs",
    "THƯ_MỤC_XUẤT_FILE",
    "node_modules",
    ".git",
    "*.mp4",
    "*.wav",
    "*.mp3",
    "*.zip",
    "*.log",
    "*.xlsx",
    "*.exe",
    "*.dll",
    "*.pyd",
    "*.spec",
)


def main() -> None:
    if BUNDLE_DIR.exists():
        shutil.rmtree(BUNDLE_DIR)
    BUNDLE_DIR.mkdir(parents=True, exist_ok=True)

    shutil.copy2(ROOT / "deploy" / "huggingface" / "README_SPACE.md", BUNDLE_DIR / "README.md")
    shutil.copy2(ROOT / "Dockerfile", BUNDLE_DIR / "Dockerfile")
    shutil.copy2(ROOT / ".dockerignore", BUNDLE_DIR / ".dockerignore")
    shutil.copy2(ROOT / "requirements-hf.txt", BUNDLE_DIR / "requirements-hf.txt")

    for folder in ("webapp", "crawVideoYoutube", "pipeline"):
        src = ROOT / folder
        if src.is_dir():
            shutil.copytree(src, BUNDLE_DIR / folder, ignore=IGNORE_PATTERNS)

    # Remove any stray binary/media files > 10 MB (HF rejects >10MB without Git LFS)
    for p in list(BUNDLE_DIR.rglob("*")):
        if p.is_file() and p.stat().st_size > 10 * 1024 * 1024:
            p.unlink()

    # Compute total bundle size for user info
    total_files = 0
    total_bytes = 0
    for p in BUNDLE_DIR.rglob("*"):
        if p.is_file():
            total_files += 1
            total_bytes += p.stat().st_size

    print(f"[HF Bundle] Ready at: {BUNDLE_DIR}")
    print(f"[HF Bundle] Files: {total_files}, Size: {total_bytes / (1024 * 1024):.2f} MB (clean, no secrets/media)")


if __name__ == "__main__":
    main()
