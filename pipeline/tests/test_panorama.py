import numpy as np
import pytest

from umgebung.common.config import load_defaults
from umgebung.preprocess.panorama import FACES, PanoRenderer, make_faces, quat_wxyz

ALL = ["front", "right", "back", "left", "up", "down"]


def _pano_pixel(yaw_deg, pitch_deg, w, h):
    """Pixel im equirektangulären Panorama für eine Blickrichtung (Konvention wie COLMAP)."""
    u = (1.0 + np.deg2rad(yaw_deg) / np.pi) / 2.0 * w - 0.5
    v = (1.0 - 2.0 * np.deg2rad(pitch_deg) / np.pi) / 2.0 * h - 0.5
    return int(round(u)) % w, int(np.clip(round(v), 0, h - 1))


def test_defaults_photos_full_cube_videos_without_floor():
    cfg = load_defaults()["preprocess"]["panorama"]
    assert [v.name for v in make_faces(cfg["image_faces"])] == ALL
    assert [v.name for v in make_faces(cfg["video_faces"])] == ["front", "right", "back", "left", "up"]  # Vertrag 3.4


def test_face_order_is_fixed_and_front_is_reference():
    views = make_faces(["down", "up", "left", "front"])
    assert [v.name for v in views] == ["front", "left", "up", "down"]
    assert views[0].name == "front"


def test_unknown_face_is_rejected():
    with pytest.raises(ValueError):
        make_faces(["front", "oben"])


def test_face_axes_point_in_the_named_direction():
    # Panorama-Koordinaten: x rechts, y unten, z vorne. Optische Achse = 3. Zeile von cam_from_pano.
    expected = {"front": [0, 0, 1], "right": [1, 0, 0], "back": [0, 0, -1], "left": [-1, 0, 0], "up": [0, -1, 0], "down": [0, 1, 0]}
    for view in make_faces(ALL):
        assert np.allclose(view.cam_from_pano[2, :], expected[view.name], atol=1e-12), view.name


def test_rotations_are_orthonormal_and_quat_consistent():
    for view in make_faces(ALL):
        r = view.cam_from_pano
        assert np.allclose(r @ r.T, np.eye(3), atol=1e-12)
        w, x, y, z = quat_wxyz(r)
        rq = np.array([
            [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
            [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
            [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)],
        ])
        assert np.allclose(rq, r, atol=1e-9)


def test_cube_at_90_degrees_needs_no_masks_but_overlap_does():
    assert PanoRenderer(800, 400, make_faces(ALL), 90.0, 4096).needs_masks is False
    assert PanoRenderer(800, 400, make_faces(["front", "right", "back", "left"]), 90.0, 4096).needs_masks is False
    assert PanoRenderer(800, 400, make_faces(ALL), 100.0, 4096).needs_masks is True


def test_each_face_shows_its_direction():
    """Je Richtung ein Farbfleck im Panorama; er muss in der Mitte der passenden Würfelseite erscheinen."""
    w, h = 1024, 512
    pano = np.zeros((h, w, 3), np.uint8)
    colors = {}
    for i, (name, (yaw, pitch)) in enumerate(FACES.items()):
        color = (40 * (i + 1), 255 - 30 * i, 128)
        colors[name] = color
        if abs(pitch) == 90:  # Pol: ganze Zeilenkante einfärben
            rows = slice(0, 6) if pitch > 0 else slice(h - 6, h)
            pano[rows, :] = color
        else:  # Fleck um die Richtung, horizontal über die Naht des Panoramas hinweg
            u, v = _pano_pixel(yaw, pitch, w, h)
            pano[np.ix_(np.arange(v - 6, v + 7), np.arange(u - 6, u + 7) % w)] = color
    renderer = PanoRenderer(w, h, make_faces(ALL), 90.0, 4096)
    c = renderer.size // 2
    for view, img in zip(renderer.views, renderer.render(pano)):
        assert tuple(int(x) for x in img[c, c]) == colors[view.name], view.name


def test_up_and_down_orientation():
    """oben: Bildunterkante zeigt nach vorne; unten: Bildoberkante zeigt nach vorne."""
    w, h = 1024, 512
    pano = np.zeros((h, w, 3), np.uint8)
    for pitch in (75.0, -75.0):  # Fleck vorne, knapp unter dem Zenit bzw. über dem Nadir
        u, v = _pano_pixel(0.0, pitch, w, h)
        pano[v - 4 : v + 5, u - 4 : u + 5] = 255
    renderer = PanoRenderer(w, h, make_faces(["up", "down"]), 90.0, 4096)
    up, down = renderer.render(pano)
    rows_up = np.nonzero(up[..., 0] > 128)[0]
    rows_down = np.nonzero(down[..., 0] > 128)[0]
    assert rows_up.mean() > renderer.size / 2  # untere Bildhälfte
    assert rows_down.mean() < renderer.size / 2  # obere Bildhälfte


def test_horizontal_faces_match_pycolmap():
    pytest.importorskip("pycolmap")
    from pycolmap import panorama as ref

    ours = make_faces(["front", "right", "back", "left"])
    theirs = ref.get_virtual_rotations(4, (0.0,))  # COLMAP-Vorgabe PERSPECTIVE_NON_OVERLAPPING
    assert all(np.allclose(a.cam_from_pano, b) for a, b in zip(ours, theirs))
