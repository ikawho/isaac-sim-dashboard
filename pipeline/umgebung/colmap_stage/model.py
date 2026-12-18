"""Hilfen rund um COLMAP-Modelle: bestes Teilmodell wählen, Ausrichtung berechnen, Kameras exportieren.

pycolmap wird nur zum Lesen verwendet. Geschrieben werden Modelle ausschließlich vom COLMAP-Programm des
Containers (model_transformer, image_undistorter, model_converter), damit alle Ergebnisse von genau der
gepinnten COLMAP-Version stammen.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pycolmap

from ..common.geometry import quat_wxyz


def load_models(sparse_dir: Path) -> list[tuple[Path, pycolmap.Reconstruction]]:
    models = []
    for d in sorted(p for p in sparse_dir.iterdir() if p.is_dir()) if sparse_dir.exists() else []:
        if (d / "images.bin").exists() or (d / "images.txt").exists():
            models.append((d, pycolmap.Reconstruction(str(d))))
    models.sort(key=lambda m: m[1].num_reg_images(), reverse=True)
    return models


def _rotation_between(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Kleinste Rotation, die Einheitsvektor a auf b dreht (Rodrigues)."""
    a = a / np.linalg.norm(a)
    b = b / np.linalg.norm(b)
    v = np.cross(a, b)
    c = float(a @ b)
    if c < -0.999999:  # entgegengesetzt: 180° um eine zu a senkrechte Achse
        axis = np.cross(a, [1.0, 0.0, 0.0])
        if np.linalg.norm(axis) < 1e-6:
            axis = np.cross(a, [0.0, 1.0, 0.0])
        axis /= np.linalg.norm(axis)
        return 2.0 * np.outer(axis, axis) - np.eye(3)
    vx = np.array([[0.0, -v[2], v[1]], [v[2], 0.0, -v[0]], [-v[1], v[0], 0.0]])
    return np.eye(3) + vx + vx @ vx / (1.0 + c)


def camera_up_vector(rec: pycolmap.Reconstruction, exclude_prefixes: tuple[str, ...] = ()) -> np.ndarray:
    """Mittlere 'Oben'-Richtung der Kameras in Weltkoordinaten.

    Kamera: x rechts, y unten -> oben = -y. Menschen halten Kameras überwiegend aufrecht.
    exclude_prefixes: Bilder, deren Bild-Oben nicht nach oben zeigt, z. B. die Würfelseiten 'oben' und 'unten'
    (deren Bild-Oben liegt waagerecht und würde die Schätzung verkippen)."""
    ups = []
    for img in rec.images.values():
        if img.has_pose and not img.name.startswith(exclude_prefixes):
            r_cw = img.cam_from_world().rotation.matrix()
            ups.append(-r_cw[1, :])
    if not ups:  # nur ausgeschlossene Bilder vorhanden: dann alle verwenden
        return camera_up_vector(rec)
    up = np.mean(ups, axis=0)
    return up / np.linalg.norm(up)


def up_alignment(rec: pycolmap.Reconstruction, exclude_prefixes: tuple[str, ...] = ()) -> np.ndarray:
    """4x4-Transformation COLMAP-Welt -> ausgerichtete Welt: +Z = Kamera-Oben, Ursprung = Median der Punkte.
    Nur Rotation und Verschiebung, der (beliebige) Maßstab bleibt."""
    rot = _rotation_between(camera_up_vector(rec, exclude_prefixes), np.array([0.0, 0.0, 1.0]))
    pts = np.array([p.xyz for p in rec.points3D.values()], dtype=np.float64)
    center = np.median(pts @ rot.T, axis=0) if len(pts) else np.zeros(3)
    transform = np.eye(4)
    transform[:3, :3] = rot
    transform[:3, 3] = -center
    return transform


def write_sim3d(path: Path, transform: np.ndarray) -> None:
    """4x4-Transformation (Rotation + Verschiebung, Maßstab 1) als Datei für `colmap model_transformer`.

    Format von colmap::Sim3d::FromFile: eine Zeile `scale qw qx qy qz tx ty tz`."""
    values = [1.0, *quat_wxyz(transform[:3, :3]), *(float(v) for v in transform[:3, 3])]
    path.write_text(" ".join(f"{v:.17g}" for v in values) + "\n", encoding="utf-8")


def transform_deviation(before: pycolmap.Reconstruction, after: pycolmap.Reconstruction, transform: np.ndarray) -> float:
    """Größte Abweichung der Kamerapositionen in `after` von transform(before), relativ zur Größenordnung
    der Koordinaten. Prüft, dass COLMAP-Programm und pycolmap dieselben Konventionen verwenden
    (Rundungsfehler ≈ 1e-15, ein Konventionsfehler ergibt um Größenordnungen höhere Werte)."""
    ids = [i for i, img in before.images.items() if img.has_pose]
    if not ids or any(i not in after.images or not after.images[i].has_pose for i in ids):
        return float("inf")
    c0 = np.array([before.images[i].projection_center() for i in ids])
    c1 = np.array([after.images[i].projection_center() for i in ids])
    expected = c0 @ transform[:3, :3].T + transform[:3, 3]
    scale = max(1.0, float(np.abs(c0).max()), float(np.abs(expected).max()))
    return float(np.abs(expected - c1).max()) / scale


def cameras_json(rec: pycolmap.Reconstruction) -> list[dict]:
    """Kameras für Viewer: Intrinsik (Pixel, COLMAP-Konvention) und camera_to_world (4x4)."""
    out = []
    for img in sorted(rec.images.values(), key=lambda i: i.name):
        if not img.has_pose:
            continue
        cam = rec.cameras[img.camera_id]
        k = cam.calibration_matrix()
        c2w = np.eye(4)
        c2w[:3, :] = img.cam_from_world().inverse().matrix()
        out.append({
            "image": img.name,
            "width": int(cam.width),
            "height": int(cam.height),
            "fx": float(k[0, 0]),
            "fy": float(k[1, 1]),
            "cx": float(k[0, 2]),
            "cy": float(k[1, 2]),
            "camera_to_world": np.round(c2w, 8).tolist(),
        })
    return out
