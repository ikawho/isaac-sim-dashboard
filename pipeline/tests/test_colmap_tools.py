"""COLMAP-Stufe: Versionserkennung, Transformationsdatei für model_transformer, Abweichungsprüfung."""

from types import SimpleNamespace

import numpy as np
import pytest

pytest.importorskip("pycolmap")

from umgebung.colmap_stage.model import transform_deviation, write_sim3d  # noqa: E402
from umgebung.colmap_stage.run import parse_build_info  # noqa: E402


@pytest.mark.parametrize(("text", "expected"), [
    # offizielles Image colmap/colmap@sha256:b8098825… (Snapshot, mit CUDA)
    ("COLMAP 4.2.0.dev0 (Commit fff58c7 on 2026-07-23 with CUDA)\nUsage:", ("4.2.0.dev0", "fff58c7", True)),
    # conda-forge 4.2.0 (CPU)
    ("COLMAP 4.2.0 (Commit Unknown on Unknown without GPU support)\n", ("4.2.0", None, False)),
    ("COLMAP 4.1.1 (Commit 1a2b3c4d on 2026-07-17 without CUDA)", ("4.1.1", "1a2b3c4d", False)),
    ("kein COLMAP", ("unbekannt", None, False)),
])
def test_parse_build_info(text, expected):
    assert parse_build_info(text) == expected


def _rotation(axis, angle_deg):
    axis = np.asarray(axis, dtype=float) / np.linalg.norm(axis)
    a = np.deg2rad(angle_deg)
    k = np.array([[0, -axis[2], axis[1]], [axis[2], 0, -axis[0]], [-axis[1], axis[0], 0]])
    return np.eye(3) + np.sin(a) * k + (1 - np.cos(a)) * k @ k


def _matrix_from_quat(w, x, y, z):
    return np.array([
        [1 - 2 * (y * y + z * z), 2 * (x * y - w * z), 2 * (x * z + w * y)],
        [2 * (x * y + w * z), 1 - 2 * (x * x + z * z), 2 * (y * z - w * x)],
        [2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y)],
    ])


@pytest.mark.parametrize(("axis", "angle"), [((1, 0, 0), 0.0), ((0.3, -1, 0.2), 37.0), ((1, 1, 0), 179.9), ((0, 0, 1), 180.0)])
def test_write_sim3d_format(tmp_path, axis, angle):
    transform = np.eye(4)
    transform[:3, :3] = _rotation(axis, angle)
    transform[:3, 3] = [0.25, -1.5, 3.0]
    path = tmp_path / "t.txt"
    write_sim3d(path, transform)
    values = [float(v) for v in path.read_text().split()]
    assert len(values) == 8 and values[0] == 1.0  # scale qw qx qy qz tx ty tz (colmap::Sim3d::FromFile)
    assert np.allclose(_matrix_from_quat(*values[1:5]), transform[:3, :3], atol=1e-12)
    assert np.allclose(values[5:], transform[:3, 3], atol=1e-15)


def _fake_rec(centers):
    points = np.asarray(centers, dtype=float)
    imgs = {i + 1: SimpleNamespace(has_pose=True, projection_center=lambda c=c: c) for i, c in enumerate(points)}
    return SimpleNamespace(images=imgs)


def test_transform_deviation_detects_convention_errors():
    rng = np.random.default_rng(0)
    centers = rng.normal(size=(20, 3)) * 3.0
    transform = np.eye(4)
    transform[:3, :3] = _rotation((0.2, 1.0, -0.4), 25.0)
    transform[:3, 3] = [1.0, 2.0, -0.5]
    good = centers @ transform[:3, :3].T + transform[:3, 3]
    inverse_rot = centers @ transform[:3, :3] + transform[:3, 3]  # z. B. vertauschte Rotationsrichtung
    assert transform_deviation(_fake_rec(centers), _fake_rec(good), transform) < 1e-12
    assert transform_deviation(_fake_rec(centers), _fake_rec(inverse_rot), transform) > 1e-2
    assert transform_deviation(_fake_rec(centers), _fake_rec(good[:-1]), transform) == float("inf")  # Bild fehlt
