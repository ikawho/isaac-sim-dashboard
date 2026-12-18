"""360°-Panoramen (equirektangulär, 2:1) in Würfelansichten umrechnen (bis zu sechs Seiten).

Jedes Panorama wird in Seiten eines Würfels zerlegt: vorne, rechts, hinten, links, oben, unten (360°-Videos ohne unten).
Jede Seite ist eine quadratische Lochkamera mit 90° Bildwinkel. Zusammen decken die sechs Seiten die
Kugel lückenlos und ohne Überlappung ab.

Konventionen wie in COLMAP (pycolmap/panorama.py), damit Rig-Konfiguration und Bilder zusammenpassen:
  - Panorama-Koordinaten: x rechts, y unten, z vorne (Bildmitte des Panoramas = vorne)
  - Gier positiv = nach rechts, Neigung positiv = nach oben, Rotation cam_from_pano = Rx(-Neigung) Ry(-Gier)
  - Die vier waagerechten Seiten entsprechen COLMAPs Vorgabe PERSPECTIVE_NON_OVERLAPPING
  - oben: Bildunterkante zeigt nach vorne; unten: Bildoberkante zeigt nach vorne
  - Lochkamera SIMPLE_PINHOLE, Hauptpunkt in der Bildmitte
  - Masken (nur bei Bildwinkel > 90°, also bei Überlappung): jedes Panorama-Pixel liefert Merkmale nur in
    der Ansicht, deren Mittelachse am nächsten liegt

Alle Ansichten eines Panoramas teilen das Projektionszentrum. COLMAP modelliert sie deshalb als Rig
mit bekannter Rotation und Translation 0.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

import cv2
import numpy as np

from ..common.geometry import quat_wxyz
from ..common.naming import view_prefix

# Würfelseiten: Name (= Ordnername) -> (Gier, Neigung) in Grad. Die Reihenfolge ist fest; die erste
# verwendete Seite ist die Referenz des Rigs.
FACES: dict[str, tuple[float, float]] = {
    "front": (0.0, 0.0),
    "right": (90.0, 0.0),
    "back": (180.0, 0.0),
    "left": (270.0, 0.0),
    "up": (0.0, 90.0),
    "down": (0.0, -90.0),
}
FACE_LABELS_DE = {"front": "vorne", "right": "rechts", "back": "hinten", "left": "links", "up": "oben", "down": "unten"}


@dataclass(frozen=True)
class View:
    index: int
    name: str
    yaw_deg: float
    pitch_deg: float
    cam_from_pano: np.ndarray  # 3x3

    @property
    def id(self) -> str:
        return self.name


def cam_from_pano_rotation(yaw_deg: float, pitch_deg: float) -> np.ndarray:
    """Rotation Panorama -> Kamera einer Ansicht (Formel aus pycolmap.panorama.get_virtual_rotations)."""
    pitch, yaw = np.deg2rad([-pitch_deg, -yaw_deg])
    cp, sp = np.cos(pitch), np.sin(pitch)
    cy, sy = np.cos(yaw), np.sin(yaw)
    rot_x = np.array([[1.0, 0.0, 0.0], [0.0, cp, -sp], [0.0, sp, cp]])
    rot_y = np.array([[cy, 0.0, sy], [0.0, 1.0, 0.0], [-sy, 0.0, cy]])
    return rot_x @ rot_y


def make_faces(names: Sequence[str]) -> list[View]:
    """Ansichten für die gewünschten Würfelseiten, immer in der Reihenfolge von FACES."""
    unknown = sorted(set(names) - set(FACES))
    if unknown:
        raise ValueError(f"Unbekannte Würfelseite(n): {', '.join(unknown)}")
    chosen = [name for name in FACES if name in set(names)]
    if not chosen:
        raise ValueError("Mindestens eine Würfelseite angeben")
    return [View(i, name, *FACES[name], cam_from_pano_rotation(*FACES[name])) for i, name in enumerate(chosen)]


def view_size_and_focal(pano_width: int, fov_deg: float, max_view_size: int) -> tuple[int, float]:
    """Kantenlänge wie COLMAP (Breite * fov/360), begrenzt auf max_view_size. Brennweite passend dazu."""
    size = min(int(pano_width * fov_deg / 360.0), int(max_view_size))
    focal = size / (2.0 * np.tan(np.deg2rad(fov_deg) / 2.0))
    return size, float(focal)


def _camera_rays(size: int, focal: float) -> np.ndarray:
    """Normierte Sehstrahlen der Pixelmitten (COLMAP: Pixelmitte bei +0.5, Hauptpunkt size/2)."""
    c = size / 2.0
    coords = (np.arange(size, dtype=np.float64) + 0.5 - c) / focal
    x, y = np.meshgrid(coords, coords)  # x: Spalte, y: Zeile
    rays = np.stack([x, y, np.ones_like(x)], axis=-1).reshape(-1, 3)
    rays /= np.linalg.norm(rays, axis=1, keepdims=True)
    return rays


def _pano_pixel(rays_in_pano: np.ndarray, pano_width: int, pano_height: int) -> tuple[np.ndarray, np.ndarray]:
    """Strahl -> Pixelkoordinate im Panorama (OpenCV-Konvention, Pixelmitte bei 0)."""
    x, y, z = rays_in_pano[:, 0], rays_in_pano[:, 1], rays_in_pano[:, 2]
    yaw = np.arctan2(x, z)
    pitch = -np.arctan2(y, np.hypot(x, z))
    u = (1.0 + yaw / np.pi) / 2.0 * pano_width - 0.5
    v = (1.0 - 2.0 * pitch / np.pi) / 2.0 * pano_height - 0.5
    return u, v


class PanoRenderer:
    """Berechnet die Abbildungen einmal je Panoramagröße und rendert danach beliebig viele Panoramen."""

    def __init__(self, pano_width: int, pano_height: int, views: Sequence[View], fov_deg: float, max_view_size: int):
        if pano_width != 2 * pano_height:
            raise ValueError(f"Panorama muss 2:1 sein, ist {pano_width}x{pano_height}")
        self.pano_size = (pano_width, pano_height)
        self.views = list(views)
        self.size, self.focal = view_size_and_focal(pano_width, fov_deg, max_view_size)
        rays_cam = _camera_rays(self.size, self.focal)
        centers = np.stack([v.cam_from_pano[2, :] for v in self.views])  # optische Achsen im Panorama
        self._maps: list[tuple[np.ndarray, np.ndarray]] = []
        self.masks: list[np.ndarray] = []
        for view in self.views:
            rays_pano = rays_cam @ view.cam_from_pano  # = (pano_from_cam @ ray)^T
            u, v = _pano_pixel(rays_pano, pano_width, pano_height)
            map_x = u.reshape(self.size, self.size).astype(np.float32)
            map_y = v.reshape(self.size, self.size).astype(np.float32)
            self._maps.append(cv2.convertMaps(map_x, map_y, cv2.CV_16SC2))
            closest = np.argmax(rays_pano @ centers.T, axis=1)
            self.masks.append(((closest == view.index) * 255).astype(np.uint8).reshape(self.size, self.size))

    @property
    def needs_masks(self) -> bool:
        """Masken braucht es nur, wenn sich Ansichten überlappen (Bildwinkel > 90°). Beim Würfel mit 90°
        gehört jedes Pixel einer Seite ohnehin zu dieser Seite, alle Masken wären vollständig weiß."""
        return not all(bool(mask.all()) for mask in self.masks)

    def render(self, pano: np.ndarray) -> list[np.ndarray]:
        h, w = pano.shape[:2]
        if (w, h) != self.pano_size:
            raise ValueError(f"Panorama hat {w}x{h}, erwartet {self.pano_size[0]}x{self.pano_size[1]}")
        return [
            cv2.remap(pano, m1, m2, interpolation=cv2.INTER_LINEAR, borderMode=cv2.BORDER_WRAP) for (m1, m2) in self._maps
        ]

    def rig_config(self, source_id: str) -> dict:
        """Ein Eintrag für COLMAPs rig_config.json. Die Ansichten werden über ihr Namenspräfix zugeordnet,
        z. B. 's02_front_' (siehe common/naming.py). Referenz ist die erste Seite (normalerweise vorne)."""
        ref = self.views[0].cam_from_pano
        params = [self.focal, self.size / 2.0, self.size / 2.0]
        cameras = []
        for view in self.views:
            cam: dict = {"image_prefix": view_prefix(source_id, view.id)}
            if view.index == 0:
                cam["ref_sensor"] = True
            else:
                cam["cam_from_rig_rotation"] = quat_wxyz(view.cam_from_pano @ ref.T)
                cam["cam_from_rig_translation"] = [0.0, 0.0, 0.0]
            cam["camera_model_name"] = "SIMPLE_PINHOLE"
            cam["camera_params"] = params
            cameras.append(cam)
        return {"cameras": cameras}

    def describe(self) -> dict:
        return {
            "view_size": self.size,
            "focal_px": round(self.focal, 4),
            "views": [
                {"id": v.id, "label": FACE_LABELS_DE.get(v.name, v.name), "yaw_deg": v.yaw_deg, "pitch_deg": v.pitch_deg}
                for v in self.views
            ],
            "masks": self.needs_masks,
        }
