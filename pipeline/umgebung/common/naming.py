"""Bildnamen im gemeinsamen Bildordner (work/preprocess/images/ und output/dataset/images/).

Alle Bilder liegen in einem Ordner. Der Name enthält Quelle, bei 360°-Aufnahmen die Ansicht und den Frame:
  s01_f000123.jpg          Perspektivbild (Video-Frame oder Foto) der Quelle s01
  s02_front_f000123.jpg    Ansicht "front" des Panoramas f000123 der 360°-Quelle s02
Bilder mit gleichem Frame-Namen hinter dem Präfix "s02_<ansicht>_" gehören zu derselben Aufnahmeposition
(COLMAP-Rig: image_prefix, siehe rig_config.json).
"""

from __future__ import annotations


def view_prefix(source_id: str, view_id: str) -> str:
    """Namenspräfix aller Bilder einer 360°-Ansicht, z. B. 's02_front_'."""
    return f"{source_id}_{view_id}_"


def camera_id(source_id: str, view_id: str | None = None) -> str:
    """Kennung einer Kamera: Perspektivquelle 's01' oder 360°-Ansicht 's02_front'."""
    return f"{source_id}_{view_id}" if view_id else source_id


def image_name(source_id: str, frame: str, view_id: str | None = None) -> str:
    """Dateiname eines Bildes, z. B. 's01_f000123.jpg' oder 's02_front_f000123.jpg'."""
    return f"{camera_id(source_id, view_id)}_{frame}.jpg"
