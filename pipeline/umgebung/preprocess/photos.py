"""Fotos und 360°-Fotos laden: EXIF-Ausrichtung anwenden, HEIC lesen, verkleinern, Brennweite übernehmen."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
from PIL import ExifTags, Image, ImageOps

try:  # HEIC/HEIF von iPhones
    import pillow_heif

    pillow_heif.register_heif_opener()
except ImportError:  # pragma: no cover
    pillow_heif = None

from ..common.errors import PipelineError

Image.MAX_IMAGE_PIXELS = 400_000_000  # große 360°-Fotos erlauben

TAG_MAKE = ExifTags.Base.Make
TAG_MODEL = ExifTags.Base.Model
TAG_ORIENTATION = ExifTags.Base.Orientation
TAG_FOCAL = ExifTags.Base.FocalLength
TAG_FOCAL35 = ExifTags.Base.FocalLengthIn35mmFilm
TAG_FP_XRES = ExifTags.Base.FocalPlaneXResolution
TAG_FP_UNIT = ExifTags.Base.FocalPlaneResolutionUnit


@dataclass
class PhotoInfo:
    path: Path
    width: int  # nach EXIF-Ausrichtung
    height: int
    make: str | None
    model: str | None
    focal35: float | None

    def group_key(self) -> tuple:
        # Gleiche Kamera, gleiches Objektiv, gleiche Größe -> gleiche Intrinsik in COLMAP
        f = round(self.focal35, 1) if self.focal35 else None
        return (self.make or "", self.model or "", f, self.width, self.height)


def _clean(value) -> str | None:
    if value is None:
        return None
    text = str(value).strip().strip("\x00")
    return text or None


def _focal35(exif: Image.Exif, width: int, height: int) -> float | None:
    sub = exif.get_ifd(ExifTags.IFD.Exif)
    f35 = sub.get(TAG_FOCAL35)
    if f35:
        return float(f35)
    focal, xres, unit = sub.get(TAG_FOCAL), sub.get(TAG_FP_XRES), sub.get(TAG_FP_UNIT)
    try:
        if focal and xres and unit in (2, 3):  # Zoll oder Zentimeter
            mm_per_unit = 25.4 if unit == 2 else 10.0
            sensor_width_mm = max(width, height) / float(xres) * mm_per_unit
            return float(focal) * 36.0 / sensor_width_mm
    except (TypeError, ZeroDivisionError, ValueError):
        pass
    return None


def probe_photo(path: Path) -> PhotoInfo:
    try:
        with Image.open(path) as img:
            exif = img.getexif()
            width, height = img.size
            if exif.get(TAG_ORIENTATION) in (5, 6, 7, 8):
                width, height = height, width
            return PhotoInfo(
                path=path,
                width=width,
                height=height,
                make=_clean(exif.get(TAG_MAKE)),
                model=_clean(exif.get(TAG_MODEL)),
                focal35=_focal35(exif, width, height),
            )
    except Exception as exc:  # noqa: BLE001  (PIL wirft verschiedene Fehler)
        raise PipelineError("MEDIA_UNREADABLE", path=path.name) from exc


def load_rgb(path: Path, max_side: int | None = None, keep_2to1: bool = False) -> Image.Image:
    """Bild laden, EXIF-Ausrichtung anwenden, nach RGB wandeln, ggf. verkleinern."""
    try:
        with Image.open(path) as raw:
            img = ImageOps.exif_transpose(raw).convert("RGB")
    except Exception as exc:  # noqa: BLE001
        raise PipelineError("MEDIA_UNREADABLE", path=path.name) from exc
    if max_side and max(img.size) > max_side:
        w, h = img.size
        scale = max_side / max(w, h)
        new_w = int(round(w * scale))
        new_h = new_w // 2 if keep_2to1 else int(round(h * scale))
        img = img.resize((new_w, new_h), Image.Resampling.LANCZOS)
    return img


def to_bgr(img: Image.Image) -> np.ndarray:
    return cv2.cvtColor(np.asarray(img), cv2.COLOR_RGB2BGR)


def save_jpeg(img: Image.Image, dst: Path, quality: int, info: PhotoInfo | None = None) -> None:
    """JPEG schreiben. Hersteller, Modell und 35-mm-Brennweite bleiben erhalten:
    COLMAP startet damit mit einer guten Brennweiten-Schätzung."""
    exif = Image.Exif()
    if info is not None:
        if info.make:
            exif[TAG_MAKE] = info.make
        if info.model:
            exif[TAG_MODEL] = info.model
        if info.focal35:
            exif.get_ifd(ExifTags.IFD.Exif)[TAG_FOCAL35] = int(round(info.focal35))
    dst.parent.mkdir(parents=True, exist_ok=True)
    img.save(dst, format="JPEG", quality=quality, exif=exif)
