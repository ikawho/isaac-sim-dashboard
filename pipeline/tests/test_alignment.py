"""Oben-Richtung aus den Kamerahaltungen: Würfelseiten 'oben'/'unten' dürfen die Schätzung nicht verkippen."""

from types import SimpleNamespace

import numpy as np
import pytest

pytest.importorskip("pycolmap")

from umgebung.colmap_stage.model import camera_up_vector  # noqa: E402
from umgebung.preprocess.panorama import make_faces  # noqa: E402

# Welt: z oben. Panorama-Koordinaten: x rechts, y unten, z vorne. Panorama blickt nach +x (Welt).
WORLD_FROM_PANO = np.array([[0.0, 0.0, 1.0], [-1.0, 0.0, 0.0], [0.0, -1.0, 0.0]])


def _fake_rec(face_names, heading_deg_list):
    images = []
    for k, heading in enumerate(heading_deg_list):
        c, s = np.cos(np.deg2rad(heading)), np.sin(np.deg2rad(heading))
        yaw_world = np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]])
        for view in make_faces(face_names):
            cam_from_world = view.cam_from_pano @ (yaw_world @ WORLD_FROM_PANO).T
            pose = SimpleNamespace(rotation=SimpleNamespace(matrix=lambda r=cam_from_world: r))
            images.append(SimpleNamespace(name=f"s01/{view.id}/f{k:06d}.jpg", has_pose=True, cam_from_world=lambda p=pose: p))
    return SimpleNamespace(images={i: img for i, img in enumerate(images)})


def test_up_vector_without_down_face_is_biased_unless_excluded():
    # Gerader Weg, Kamera blickt immer gleich: ohne 'unten' kippt 'oben' die Schätzung, wenn es mitzählt.
    rec = _fake_rec(["front", "right", "back", "left", "up"], [0.0] * 10)
    biased = camera_up_vector(rec)
    fixed = camera_up_vector(rec, ("s01/up/", "s01/down/"))
    assert np.degrees(np.arccos(biased @ [0, 0, 1])) > 5.0
    assert np.allclose(fixed, [0, 0, 1], atol=1e-9)


def test_full_cube_is_unbiased():
    rec = _fake_rec(["front", "right", "back", "left", "up", "down"], [0.0, 37.0, 120.0])
    assert np.allclose(camera_up_vector(rec, ("s01/up/", "s01/down/")), [0, 0, 1], atol=1e-9)
