"""Stufe preprocess: Aufnahmen vorbereiten (Vertrag Abschnitt 3.1 bis 3.4).

Ergebnis in work/preprocess/ (alle Bilder in einem gemeinsamen Ordner, Namen siehe common/naming.py):
  images/s01_f000123.jpg                 Perspektivbilder (Video-Frames, Fotos)
  images/s02_front_f000123.jpg           Würfelansichten: front, right, back, left, up, down (360°-Videos ohne down)
  masks/s02_front_f000123.jpg.png        Merkmalsmasken, nur bei Bildwinkel > 90° (Überlappung)
  lists/<kamera>.txt                     Bildliste je Kamera (Perspektivquelle oder 360°-Ansicht) für COLMAP
  rig_config.json                        Rig je 360°-Quelle (bekannte Rotationen, Translation 0)
  sources.json, frames.json              Herkunft jedes Bildes, Kameras mit Bildlisten
"""

from __future__ import annotations

import logging
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import cv2
import numpy as np

from .. import __version__
from ..common.errors import PipelineError
from ..common.jobdir import JobDir
from ..common.naming import camera_id, image_name
from ..common.stage import StageContext, run_stage
from ..common.util import link_or_copy, reset_dir, write_json
from .panorama import PanoRenderer, make_faces
from .photos import load_rgb, save_jpeg, to_bgr
from .sharpness import blur_filter, sharpness
from .validate import MediaItem, load_manifest, probe_media
from .video import FrameRecord, extract_sharp_frames

log = logging.getLogger(__name__)


@dataclass
class Source:
    id: str
    kind: str  # video | image
    projection: str  # perspective | equirectangular
    items: list[MediaItem]
    weight: float
    records: list[FrameRecord] = field(default_factory=list)
    kept: list[FrameRecord] = field(default_factory=list)
    images: list[str] = field(default_factory=list)
    blur: dict | None = None
    renderer: PanoRenderer | None = None

    @property
    def is_360(self) -> bool:
        return self.projection == "equirectangular"


def plan_sources(items: list[MediaItem]) -> list[Source]:
    """Jedes Video ist eine Quelle. Fotos werden nach Kamera, Brennweite und Größe gruppiert,
    360°-Fotos nach Größe. Eine Quelle entspricht in COLMAP einer Kamera bzw. einem Rig."""
    sources: list[Source] = []
    photo_groups: OrderedDict[tuple, list[MediaItem]] = OrderedDict()
    pano_groups: OrderedDict[tuple, list[MediaItem]] = OrderedDict()
    for it in items:
        if it.kind == "video":
            seconds = max(it.video.duration if it.video else 1.0, 1.0)
            sources.append(Source("", "video", it.projection, [it], weight=seconds * (2.5 if it.is_360 else 1.0)))
        elif it.is_360:
            pano_groups.setdefault((it.width, it.height), []).append(it)
        else:
            assert it.photo is not None
            photo_groups.setdefault(it.photo.group_key(), []).append(it)
    for group in photo_groups.values():
        sources.append(Source("", "image", "perspective", sorted(group, key=lambda i: i.rel), weight=0.15 * len(group)))
    for group in pano_groups.values():
        sources.append(Source("", "image", "equirectangular", sorted(group, key=lambda i: i.rel), weight=0.6 * len(group)))
    sources.sort(key=lambda s: min(i.index for i in s.items))
    for n, src in enumerate(sources, start=1):
        src.id = f"s{n:02d}"
    return sources


class Writer:
    def __init__(self, job: JobDir, quality: int):
        self.job = job
        self.quality = int(quality)

    def jpeg(self, rel: str, bgr: np.ndarray) -> Path:
        path = self.job.pre_images / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if not cv2.imwrite(str(path), bgr, [cv2.IMWRITE_JPEG_QUALITY, self.quality]):
            raise OSError(f"Bild konnte nicht geschrieben werden: {path}")
        return path


def _ensure_2to1(bgr: np.ndarray) -> np.ndarray:
    h, w = bgr.shape[:2]
    w2 = (w // 2) * 2
    if w2 == 2 * h and w2 == w:
        return bgr
    return cv2.resize(bgr, (w2, w2 // 2), interpolation=cv2.INTER_AREA)


def _pano_writer(src: Source, writer: Writer, views, pano_cfg: dict) -> Callable[[str, np.ndarray], list[Path]]:
    def write(name: str, frame: np.ndarray) -> list[Path]:
        frame = _ensure_2to1(frame)
        if src.renderer is None:
            src.renderer = PanoRenderer(frame.shape[1], frame.shape[0], views, float(pano_cfg["fov_deg"]), int(pano_cfg["max_view_size"]))
        return [
            writer.jpeg(image_name(src.id, name, view.id), img)
            for view, img in zip(src.renderer.views, src.renderer.render(frame))
        ]

    return write


def _apply_blur(src: Source, blur_cfg: dict, images_root: Path) -> None:
    decision = blur_filter(
        [r.score for r in src.records],
        relative_threshold=float(blur_cfg["relative_threshold"]),
        absolute_min=float(blur_cfg["absolute_min"]),
        min_group_size=int(blur_cfg["min_group_size"]),
        enabled=bool(blur_cfg["enabled"]),
        neighborhood=int(blur_cfg["neighborhood"]),
    )
    src.kept = []
    for rec, keep in zip(src.records, decision.keep):
        if keep:
            src.kept.append(rec)
        else:
            for f in rec.files:
                f.unlink(missing_ok=True)
    src.blur = {
        "median": round(decision.median, 3),
        "threshold": round(decision.threshold, 3),
        "selected": len(src.records),
        "rejected": len(src.records) - len(src.kept),
    }
    src.images = [f.relative_to(images_root).as_posix() for rec in src.kept for f in rec.files]


def _process_video(ctx: StageContext, src: Source, writer: Writer, on_progress) -> None:
    cfg = ctx.config["preprocess"]
    item = src.items[0]
    assert item.video is not None
    vcfg = cfg["video_360"] if src.is_360 else cfg["video"]
    if src.is_360:
        pcfg = cfg["panorama"]
        views = make_faces(pcfg["video_faces"])
        write = _pano_writer(src, writer, views, pcfg)
        max_side = int(pcfg["max_width"])
    else:
        def write(name: str, frame: np.ndarray) -> list[Path]:
            return [writer.jpeg(image_name(src.id, name), frame)]
        max_side = int(cfg["max_image_size"])
    src.records = extract_sharp_frames(
        item.video,
        select_fps=float(vcfg["select_fps"]),
        candidates_per_window=int(vcfg["candidates_per_window"]),
        max_frames=int(vcfg["max_frames"]),
        max_side=max_side,
        tonemap_hdr=bool(cfg["tonemap_hdr"]),
        measure_long_side=int(cfg["blur"]["measure_long_side"]),
        equirect=src.is_360,
        write_frame=write,
        on_progress=on_progress,
        warn=ctx.warn,
    )
    for rec in src.records:
        rec.media = item.rel


def _process_photos(ctx: StageContext, src: Source, writer: Writer, on_progress) -> None:
    cfg = ctx.config["preprocess"]
    measure = int(cfg["blur"]["measure_long_side"])
    if src.is_360:
        pcfg = cfg["panorama"]
        views = make_faces(pcfg["image_faces"])
        write_pano = _pano_writer(src, writer, views, pcfg)
    for i, item in enumerate(src.items):
        name = f"f{i:06d}"
        if src.is_360:
            bgr = _ensure_2to1(to_bgr(load_rgb(item.path, int(pcfg["max_width"]), keep_2to1=True)))
            files = write_pano(name, bgr)
            score = sharpness(bgr, measure, equirect_band=True)
        else:
            img = load_rgb(item.path, int(cfg["max_image_size"]))
            dst = writer.job.pre_images / image_name(src.id, name)
            save_jpeg(img, dst, int(cfg["jpeg_quality"]), item.photo)
            files = [dst]
            score = sharpness(to_bgr(img), measure)
        src.records.append(FrameRecord(name=name, t=None, score=round(score, 3), files=files, media=item.rel))
        on_progress((i + 1) / len(src.items))


def _finish_panorama(job: JobDir, src: Source, write_masks: bool) -> dict | None:
    """Rig-Eintrag und, falls nötig, Masken je Ansicht (für alle Frames identisch, daher Hardlinks).

    COLMAP verlangt mit --ImageReader.mask_path für jedes Bild eine Maske. Deshalb gilt: entweder alle
    360°-Quellen bekommen Masken oder keine (write_masks wird für alle Quellen gemeinsam entschieden)."""
    if src.renderer is None or not src.kept:
        return None
    if write_masks:
        master_dir = job.pre / "_masks" / src.id
        master_dir.mkdir(parents=True, exist_ok=True)
        for view, mask in zip(src.renderer.views, src.renderer.masks):
            master = master_dir / f"{view.id}.png"
            cv2.imwrite(str(master), mask)
            for rec in src.kept:
                link_or_copy(master, job.pre_masks / f"{image_name(src.id, rec.name, view.id)}.png")
    return src.renderer.rig_config(src.id)


def _cameras(src: Source) -> list[dict]:
    """Kameras einer Quelle mit ihren Bildern: eine je Perspektivquelle, eine je 360°-Ansicht."""
    if not src.kept:
        return []
    if not src.is_360:
        return [{"id": camera_id(src.id), "source": src.id, "projection": "perspective", "view": None,
                 "images": [image_name(src.id, rec.name) for rec in src.kept]}]
    assert src.renderer is not None
    return [
        {"id": camera_id(src.id, view.id), "source": src.id, "projection": "equirectangular", "view": view.id,
         "images": [image_name(src.id, rec.name, view.id) for rec in src.kept]}
        for view in src.renderer.views
    ]


def preprocess(ctx: StageContext) -> None:
    job, cfg = ctx.job, ctx.config["preprocess"]
    ctx.versions.update({"pipeline": __version__, "opencv": cv2.__version__})
    progress = ctx.progress("preprocess")
    progress.start("Aufnahmen werden geprüft")

    manifest = load_manifest(job)
    ctx.manifest = manifest
    ctx.events.job_id = manifest["job_id"]
    items = probe_media(job, manifest, cfg, on_progress=lambda f: progress.update(0.05 * f, "Aufnahmen werden geprüft"))
    sources = plan_sources(items)
    log.info("%d Dateien, %d Quellen", len(items), len(sources))

    reset_dir(job.pre)
    writer = Writer(job, cfg["jpeg_quality"])
    total_weight = sum(s.weight for s in sources)
    done_weight = 0.0
    for src in sources:
        base = done_weight

        def on_progress(f: float, base=base, w=src.weight, name=src.items[0].path.name) -> None:
            progress.update(0.05 + 0.95 * (base + w * f) / total_weight, f"Bilder aus {name}")

        if src.kind == "video":
            _process_video(ctx, src, writer, on_progress)
        else:
            _process_photos(ctx, src, writer, on_progress)
        _apply_blur(src, cfg["blur"], job.pre_images)
        done_weight += src.weight
        if src.blur and src.blur["rejected"]:
            log.info("%s: %d von %d Bildern wegen Unschärfe verworfen", src.id, src.blur["rejected"], src.blur["selected"])

    # Rig-Konfiguration und (nur bei überlappenden Ansichten) Masken für 360°-Quellen
    write_masks = any(src.renderer is not None and src.renderer.needs_masks for src in sources if src.is_360)
    rigs = [rig for src in sources if src.is_360 and (rig := _finish_panorama(job, src, write_masks))]
    if rigs:
        write_json(job.rig_config, rigs)

    # Eine Bildliste je Kamera: COLMAP liest jede Kamera in einem eigenen Durchgang ein (single_camera),
    # damit alle Bilder einer Perspektivquelle bzw. einer 360°-Ansicht dieselbe Kamera bekommen.
    cameras = [cam for src in sources for cam in _cameras(src)]
    lists = job.pre / "lists"
    lists.mkdir(parents=True, exist_ok=True)
    for cam in cameras:
        (lists / f"{cam['id']}.txt").write_text("".join(n + "\n" for n in cam["images"]), encoding="utf-8")
    persp = [n for cam in cameras if cam["projection"] == "perspective" for n in cam["images"]]
    pano = [n for cam in cameras if cam["projection"] == "equirectangular" for n in cam["images"]]

    positions = sum(len(src.kept) for src in sources)
    selected = sum(len(src.records) for src in sources)
    write_json(job.sources, {
        "sources": [
            {
                "id": src.id,
                "kind": src.kind,
                "projection": src.projection,
                "media": [i.rel for i in src.items],
                "positions": len(src.kept),
                "images": len(src.images),
                "blur": src.blur,
                **({"panorama": src.renderer.describe()} if src.renderer is not None else {}),
            }
            for src in sources
        ],
        "cameras": [
            {k: cam[k] for k in ("id", "source", "projection", "view")} | {"list": f"lists/{cam['id']}.txt", "images": len(cam["images"])}
            for cam in cameras
        ],
        "rig_config": "rig_config.json" if rigs else None,
        "masks": "masks/" if write_masks and rigs else None,
    })
    write_json(job.pre / "frames.json", {
        src.id: [{"name": r.name, "media": r.media, "t": r.t, "score": r.score, "kept": r in src.kept} for r in src.records]
        for src in sources
    })

    ctx.metrics.update({
        "media_files": len(items),
        "videos": sum(1 for i in items if i.kind == "video" and not i.is_360),
        "videos_360": sum(1 for i in items if i.kind == "video" and i.is_360),
        "photos": sum(1 for i in items if i.kind == "image" and not i.is_360),
        "photos_360": sum(1 for i in items if i.kind == "image" and i.is_360),
        "frames_selected": selected,
        "frames_rejected_blur": selected - positions,
        "capture_positions": positions,
        "images_for_sfm": len(persp) + len(pano),
    })
    ctx.details["sources"] = [{"id": s.id, "media": [i.rel for i in s.items], "projection": s.projection, "blur": s.blur} for s in sources]

    rejected_share = (selected - positions) / selected if selected else 0.0
    if rejected_share > 0.3:
        ctx.warn("MANY_BLURRY_FRAMES", f"{rejected_share:.0%} der Bilder waren unscharf und wurden verworfen. Langsamer bewegen, mehr Licht.")
    minimum = int(cfg["min_images"])
    if positions < minimum:
        raise PipelineError("TOO_FEW_IMAGES", count=positions, minimum=minimum)
    progress.finish(f"{len(persp) + len(pano)} Bilder vorbereitet")


def main(argv: list[str] | None = None) -> int:
    return run_stage("preprocess", preprocess, argv)
