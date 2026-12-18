"""Eingang prüfen (Vertrag Abschnitt 2): manifest.json gegen das Schema, danach jede Mediendatei."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from jsonschema import Draft202012Validator

from ..common.config import load_schema
from ..common.errors import PipelineError
from ..common.jobdir import JobDir
from ..common.util import sha256_file
from .photos import PhotoInfo, probe_photo
from .video import VideoInfo, probe_video

VIDEO_EXT = {".mp4", ".mov", ".m4v", ".mkv"}
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".heic", ".heif"}
EQUIRECT_TOLERANCE = 0.01  # Seitenverhältnis 2:1 +-1 %


@dataclass
class MediaItem:
    index: int
    rel: str
    path: Path
    kind: str  # video | image
    projection: str  # perspective | equirectangular
    width: int
    height: int
    video: VideoInfo | None = None
    photo: PhotoInfo | None = None

    @property
    def is_360(self) -> bool:
        return self.projection == "equirectangular"


def load_manifest(job: JobDir) -> dict[str, Any]:
    if not job.manifest.exists():
        raise PipelineError("MANIFEST_MISSING")
    try:
        manifest = json.loads(job.manifest.read_text(encoding="utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise PipelineError("MANIFEST_INVALID", details=f"kein gültiges JSON ({exc})") from exc
    validator = Draft202012Validator(load_schema("manifest.schema.json"))
    errors = sorted(validator.iter_errors(manifest), key=lambda e: list(e.absolute_path))
    if errors:
        details = "; ".join(f"{'/'.join(map(str, e.absolute_path)) or '(Wurzel)'}: {e.message}" for e in errors[:5])
        raise PipelineError("MANIFEST_INVALID", details=details)
    return manifest


def _resolve(job: JobDir, rel: str) -> Path:
    if ".." in Path(rel).parts:
        raise PipelineError("MANIFEST_INVALID", details=f"Pfad verlässt input/: {rel}")
    base = job.input.resolve()
    path = (base / rel).resolve()
    if base not in path.parents:
        raise PipelineError("MANIFEST_INVALID", details=f"Pfad verlässt input/: {rel}")
    return path


def probe_media(
    job: JobDir,
    manifest: dict[str, Any],
    cfg: dict[str, Any],
    on_progress: Callable[[float], None] | None = None,
) -> list[MediaItem]:
    items: list[MediaItem] = []
    media = manifest["media"]
    seen: set[Path] = set()
    for idx, entry in enumerate(media):
        rel, kind, projection = entry["path"], entry["kind"], entry["projection"]
        path = _resolve(job, rel)
        if path in seen:
            raise PipelineError("MANIFEST_INVALID", details=f"Datei doppelt aufgeführt: {rel}")
        seen.add(path)
        if not path.is_file():
            raise PipelineError("MEDIA_MISSING", path=rel)
        ext = path.suffix.lower()
        if (kind == "video" and ext not in VIDEO_EXT) or (kind == "image" and ext not in IMAGE_EXT):
            raise PipelineError("MEDIA_UNSUPPORTED", path=rel)
        if entry.get("sha256") and sha256_file(path) != entry["sha256"]:
            raise PipelineError("MEDIA_CHECKSUM_MISMATCH", path=rel)

        if kind == "video":
            info = probe_video(path)
            item = MediaItem(idx, rel, path, kind, projection, info.width, info.height, video=info)
            if info.duration and info.duration < float(cfg["min_video_seconds"]):
                raise PipelineError("VIDEO_TOO_SHORT", path=rel, duration=info.duration, minimum=cfg["min_video_seconds"])
        else:
            photo = probe_photo(path)
            item = MediaItem(idx, rel, path, kind, projection, photo.width, photo.height, photo=photo)

        if item.is_360:
            ratio = item.width / max(item.height, 1)
            if abs(ratio - 2.0) > 2.0 * EQUIRECT_TOLERANCE:
                raise PipelineError("PANORAMA_NOT_EQUIRECTANGULAR", path=rel, width=item.width, height=item.height)
            minimum = int(cfg["panorama"]["min_width"])
            if item.width < minimum:
                raise PipelineError("RESOLUTION_TOO_LOW", path=rel, width=item.width, height=item.height, minimum=minimum)
        else:
            minimum = int(cfg["min_long_side"])
            if max(item.width, item.height) < minimum:
                raise PipelineError("RESOLUTION_TOO_LOW", path=rel, width=item.width, height=item.height, minimum=minimum)
        items.append(item)
        if on_progress:
            on_progress((idx + 1) / len(media))
    return items
