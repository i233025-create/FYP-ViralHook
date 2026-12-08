"""
workspace.py — One folder per user for everything the AI pipeline produces.

  data/users/<user_id>/
    input_videos/  chroma_db/  creator_profile.json          (Module 1)
    creator_profile_multimodal.json  qdrant_snapshot.json    (Module 2)
    assets/<library_id>/      the creator's uploaded photos (E3)
    videos/<job_id>/          rendered videos
    archive/<stamp>/          the previous profile, kept when onboarding re-runs
    creator_meta.json         who the creator is: name, handle, niche, new/experienced

No path in a request ever reaches the filesystem unchecked: user ids come
from the session, library/job ids must be 12 hex characters, and file names
are reduced to their base name.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

from fastapi import Depends

from backend.auth import get_current_user
from backend.config import DATA_DIR
from backend.models import User
from pipeline.creator_paths import WORKSPACE_ENV, CreatorPaths

USERS_DIR = DATA_DIR / "users"
_ID = re.compile(r"[0-9a-f]{12,32}")


@dataclass(frozen=True)
class Workspace:
    """One user's folder."""

    root: Path

    @property
    def creator(self) -> CreatorPaths:
        """Paths of the creator's videos, profile and vector stores."""
        return CreatorPaths.at(self.root)

    @property
    def assets_dir(self) -> Path:
        """Photos the creator uploaded for videos."""
        return self.root / "assets"

    @property
    def videos_dir(self) -> Path:
        """Rendered videos."""
        return self.root / "videos"

    @property
    def archive_dir(self) -> Path:
        """Earlier profiles, kept as backups."""
        return self.root / "archive"

    def ensure(self) -> "Workspace":
        """Create the folder if it is missing."""
        self.root.mkdir(parents=True, exist_ok=True)
        return self

    def has_profile(self) -> bool:
        """True once a creator profile exists."""
        return self.creator.text_profile.exists()

    # ── Creator details (kept across re-onboarding, unlike the profile) ──────

    @property
    def meta_path(self) -> Path:
        """File with the creator's name, handle and niche."""
        return self.root / "creator_meta.json"

    def read_meta(self) -> dict:
        """Read that file ({} if missing or broken)."""
        try:
            meta = json.loads(self.meta_path.read_text(encoding="utf-8"))
            return meta if isinstance(meta, dict) else {}
        except (OSError, ValueError):
            return {}

    def write_meta(self, **fields) -> dict:
        """Merge non-empty fields into creator_meta.json and return the result."""
        meta = self.read_meta()
        meta.update({k: v for k, v in fields.items() if v not in (None, "")})
        self.root.mkdir(parents=True, exist_ok=True)
        tmp = self.meta_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.meta_path)
        return meta

    def subprocess_env(self) -> dict[str, str]:
        """Environment for Module 1 / 2 subprocesses so they write here."""
        return {WORKSPACE_ENV: str(self.root)}

    # ── Re-running onboarding replaces the creator's profile ─────────────────

    def backup_profile(self, stamp: str) -> Path:
        """
        Copy the current profile artifacts to archive/<stamp>/ and keep using them
        (videos are added to the profile). Videos are hard links, so they take no extra space.
        """
        dest = self.archive_dir / stamp
        dest.mkdir(parents=True, exist_ok=True)
        for src in self.creator.artifacts():
            if src == self.creator.input_videos and src.exists():
                shutil.copytree(src, dest / src.name, copy_function=_link_or_copy)
            elif src.is_dir():
                shutil.copytree(src, dest / src.name)
            elif src.exists():
                shutil.copy2(src, dest / src.name)
        return dest

    def archive_profile(self, stamp: str) -> Path:
        """Move the current profile artifacts to archive/<stamp>/ (restorable)."""
        dest = self.archive_dir / stamp
        for src in self.creator.artifacts():
            if src.exists():
                dest.mkdir(parents=True, exist_ok=True)
                shutil.move(str(src), str(dest / src.name))
        return dest

    def restore_profile(self, archive: Path) -> None:
        """Undo a failed extraction: park its partial output, bring the old profile back."""
        failed = archive.with_name(archive.name + "_failed")
        for cur in self.creator.artifacts():
            old = archive / cur.name
            if cur.exists():
                failed.mkdir(parents=True, exist_ok=True)
                shutil.move(str(cur), str(failed / cur.name))
            if old.exists():
                shutil.move(str(old), str(cur))


def _link_or_copy(src: str, dst: str) -> None:
    """Hard link a file; copy it where the disk has no hard links."""
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


def workspace_for(user_id: str) -> Workspace:
    """The workspace of a user id; a malformed id is refused."""
    if not _ID.fullmatch(user_id or ""):
        raise ValueError(f"Bad user id: {user_id!r}")
    return Workspace(USERS_DIR / user_id)


def current_workspace(user: User = Depends(get_current_user)) -> Workspace:
    """FastAPI dependency: the signed-in user's workspace (created on first use)."""
    return workspace_for(user.id).ensure()


def child_dir(parent: Path, item_id: str) -> Path | None:
    """parent/<item_id> for a 12-hex id that exists, else None (never escapes parent)."""
    if not re.fullmatch(r"[0-9a-f]{12}", item_id or ""):
        return None
    path = parent / item_id
    return path if path.is_dir() else None


__all__ = ["Workspace", "workspace_for", "current_workspace", "child_dir", "USERS_DIR"]
