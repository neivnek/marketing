"""Thread-safe, atomic per-job artifact store for the 5-Stage Web Studio."""

from __future__ import annotations

import json
import os
import re
import shutil
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from uuid import uuid4

from webapp.config import get_settings

_JOB_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

CANONICAL_ARTIFACTS: Dict[str, str] = {
    "source": "source.mp4",
    "asr": "asr.json",
    "bgm": "bgm.wav",
    "vocals": "vocals.wav",
    "dubbed_audio": "dubbed_audio.wav",
    "mask_regions": "mask_regions.json",
    "master": "master.mp4",
    "scenes": "scenes.json",
}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class JobStore:
    """Manages `d:\\ADS\\output\\jobs\\<job_id>\\` workspaces with per-job locking & atomic writes."""

    def __init__(self, jobs_root: Optional[Path | str] = None) -> None:
        self._explicit_root = Path(jobs_root).resolve() if jobs_root is not None else None
        self._global_lock = threading.Lock()
        self._job_locks: Dict[str, threading.RLock] = {}

    @property
    def jobs_root(self) -> Path:
        root = self._explicit_root if self._explicit_root is not None else get_settings().jobs_dir
        root.mkdir(parents=True, exist_ok=True)
        return root

    def _validate_job_id(self, job_id: str) -> str:
        if not isinstance(job_id, str) or not _JOB_ID_RE.fullmatch(job_id):
            raise ValueError(f"Invalid job_id: {job_id!r}")
        return job_id

    def _lock_for(self, job_id: str) -> threading.RLock:
        self._validate_job_id(job_id)
        with self._global_lock:
            lock = self._job_locks.get(job_id)
            if lock is None:
                lock = threading.RLock()
                self._job_locks[job_id] = lock
            return lock

    def job_dir(self, job_id: str) -> Path:
        self._validate_job_id(job_id)
        candidate = (self.jobs_root / job_id).resolve()
        if not candidate.is_relative_to(self.jobs_root):
            raise ValueError(f"Path traversal detected for job_id: {job_id!r}")
        return candidate

    def variants_dir(self, job_id: str) -> Path:
        return self.job_dir(job_id) / "variants"

    def artifact_path(self, job_id: str, key: str) -> Path:
        filename = CANONICAL_ARTIFACTS.get(key, key)
        if not filename or "/" in filename or "\\" in filename or ".." in filename:
            raise ValueError(f"Invalid artifact key: {key!r}")
        return self.job_dir(job_id) / filename

    def _atomic_write_json(self, target: Path, payload: Any) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = target.with_name(f".{target.name}.tmp.{os.getpid()}.{threading.get_ident()}")
        try:
            with open(tmp_path, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False, indent=2)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_path, target)
        finally:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass

    def _read_json(self, target: Path) -> Any:
        with open(target, "r", encoding="utf-8") as fh:
            return json.load(fh)

    def create_job(
        self,
        source_meta: Optional[Dict[str, Any]] = None,
        config: Optional[Dict[str, Any]] = None,
        job_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        resolved_id = self._validate_job_id(job_id or f"job_{uuid4().hex[:12]}")
        lock = self._lock_for(resolved_id)
        with lock:
            jdir = self.job_dir(resolved_id)
            jfile = jdir / "job.json"
            if jfile.exists():
                raise FileExistsError(f"Job already exists: {resolved_id}")
            jdir.mkdir(parents=True, exist_ok=True)
            (jdir / "variants").mkdir(parents=True, exist_ok=True)

            now = _utc_now_iso()
            record: Dict[str, Any] = {
                "job_id": resolved_id,
                "created_at": now,
                "updated_at": now,
                "current_stage": 1,
                "status": "created",
                "source_meta": dict(source_meta or {}),
                "config": dict(config or {}),
                "artifacts": dict(CANONICAL_ARTIFACTS),
                "variants": [],
            }
            self._atomic_write_json(jfile, record)
            return self.get_job_payload(resolved_id)

    def _file_nonempty(self, path: Path) -> bool:
        try:
            return path.is_file() and path.stat().st_size > 0
        except OSError:
            return False

    def get_job_payload(self, job_id: str) -> Dict[str, Any]:
        lock = self._lock_for(job_id)
        with lock:
            jdir = self.job_dir(job_id)
            jfile = jdir / "job.json"
            if not jfile.is_file():
                raise FileNotFoundError(f"Job not found: {job_id}")
            data = self._read_json(jfile)
            if not isinstance(data, dict):
                raise ValueError(f"Corrupted job.json for {job_id}")

            variants_path = jdir / "variants"
            variant_files: List[str] = []
            if variants_path.is_dir():
                for p in sorted(variants_path.iterdir(), key=lambda x: x.name):
                    if p.is_file() and p.suffix.lower() == ".mp4" and p.stat().st_size > 0:
                        variant_files.append(f"variants/{p.name}")

            data["has_source"] = self._file_nonempty(jdir / CANONICAL_ARTIFACTS["source"])
            data["has_asr"] = self._file_nonempty(jdir / CANONICAL_ARTIFACTS["asr"])
            data["has_bgm"] = self._file_nonempty(jdir / CANONICAL_ARTIFACTS["bgm"])
            data["has_vocals"] = self._file_nonempty(jdir / CANONICAL_ARTIFACTS["vocals"])
            data["has_dubbed_audio"] = self._file_nonempty(jdir / CANONICAL_ARTIFACTS["dubbed_audio"])
            data["has_mask_regions"] = self._file_nonempty(jdir / CANONICAL_ARTIFACTS["mask_regions"])
            data["has_master"] = self._file_nonempty(jdir / CANONICAL_ARTIFACTS["master"])
            data["has_scenes"] = self._file_nonempty(jdir / CANONICAL_ARTIFACTS["scenes"])
            data["variant_files"] = variant_files
            data["job_dir"] = str(jdir)
            return data

    def list_jobs(self) -> List[Dict[str, Any]]:
        root = self.jobs_root
        items: List[Dict[str, Any]] = []
        for entry in root.iterdir():
            if not entry.is_dir():
                continue
            if not _JOB_ID_RE.fullmatch(entry.name):
                continue
            if not (entry / "job.json").is_file():
                continue
            try:
                items.append(self.get_job_payload(entry.name))
            except Exception:
                continue
        items.sort(key=lambda item: item.get("created_at", ""), reverse=True)
        return items

    def update_job(self, job_id: str, **updates: Any) -> Dict[str, Any]:
        lock = self._lock_for(job_id)
        with lock:
            jfile = self.job_dir(job_id) / "job.json"
            if not jfile.is_file():
                raise FileNotFoundError(f"Job not found: {job_id}")
            data = self._read_json(jfile)

            for key, value in updates.items():
                if key in {"source_meta", "config"} and isinstance(value, dict) and isinstance(data.get(key), dict):
                    merged = dict(data[key])
                    merged.update(value)
                    data[key] = merged
                else:
                    data[key] = value
            data["updated_at"] = _utc_now_iso()
            self._atomic_write_json(jfile, data)
            return self.get_job_payload(job_id)

    def delete_job(self, job_id: str) -> bool:
        lock = self._lock_for(job_id)
        with lock:
            jdir = self.job_dir(job_id)
            if not jdir.exists():
                return False
            shutil.rmtree(jdir)
        with self._global_lock:
            self._job_locks.pop(job_id, None)
        return True

    def write_artifact_json(self, job_id: str, key: str, payload: Any) -> Path:
        lock = self._lock_for(job_id)
        with lock:
            if not (self.job_dir(job_id) / "job.json").is_file():
                raise FileNotFoundError(f"Job not found: {job_id}")
            target = self.artifact_path(job_id, key)
            self._atomic_write_json(target, payload)
            return target

    def read_artifact_json(self, job_id: str, key: str) -> Optional[Any]:
        lock = self._lock_for(job_id)
        with lock:
            target = self.artifact_path(job_id, key)
            if not target.is_file():
                return None
            return self._read_json(target)

    def _remove_file_if_exists(self, path: Path) -> None:
        try:
            if path.is_file():
                path.unlink()
        except OSError:
            pass

    def _clear_variants(self, job_id: str) -> None:
        vdir = self.variants_dir(job_id)
        if vdir.is_dir():
            for child in vdir.iterdir():
                try:
                    if child.is_file():
                        child.unlink()
                    elif child.is_dir():
                        shutil.rmtree(child)
                except OSError:
                    pass

    def invalidate_from_stage(self, job_id: str, stage: int) -> Dict[str, Any]:
        """
        Remove artifacts produced at `stage` and all downstream stages while preserving
        upstream cached artifacts so re-running a stage never wipes prior stages unnecessarily.
        """
        if stage < 1 or stage > 5:
            raise ValueError(f"stage must be between 1 and 5, got {stage}")

        lock = self._lock_for(job_id)
        with lock:
            jfile = self.job_dir(job_id) / "job.json"
            if not jfile.is_file():
                raise FileNotFoundError(f"Job not found: {job_id}")
            data = self._read_json(jfile)

            if stage <= 1:
                self._remove_file_if_exists(self.artifact_path(job_id, "source"))
            if stage <= 2:
                for k in ("asr", "bgm", "vocals", "dubbed_audio"):
                    self._remove_file_if_exists(self.artifact_path(job_id, k))
            if stage <= 3:
                for k in ("mask_regions", "master"):
                    self._remove_file_if_exists(self.artifact_path(job_id, k))
            if stage <= 5:
                if stage <= 4:
                    self._remove_file_if_exists(self.artifact_path(job_id, "scenes"))
                else:
                    self._remove_file_if_exists(self.artifact_path(job_id, "scenes"))
                self._clear_variants(job_id)
                data["variants"] = []

            if int(data.get("current_stage", 1)) > stage:
                data["current_stage"] = stage
            data["updated_at"] = _utc_now_iso()
            self._atomic_write_json(jfile, data)
            return self.get_job_payload(job_id)

    def invalidate_dubbing_outputs(self, job_id: str) -> Dict[str, Any]:
        """
        Invalidate only re-dubbed audio and downstream renders/variants while preserving
        `source.mp4`, `asr.json`, `bgm.wav`, `vocals.wav`, and `mask_regions.json`.
        """
        lock = self._lock_for(job_id)
        with lock:
            jfile = self.job_dir(job_id) / "job.json"
            if not jfile.is_file():
                raise FileNotFoundError(f"Job not found: {job_id}")
            data = self._read_json(jfile)
            self._remove_file_if_exists(self.artifact_path(job_id, "dubbed_audio"))
            self._remove_file_if_exists(self.artifact_path(job_id, "master"))
            self._remove_file_if_exists(self.artifact_path(job_id, "scenes"))
            self._clear_variants(job_id)
            data["variants"] = []
            if int(data.get("current_stage", 1)) > 2:
                data["current_stage"] = 2
            data["updated_at"] = _utc_now_iso()
            self._atomic_write_json(jfile, data)
            return self.get_job_payload(job_id)


default_job_store = JobStore()
