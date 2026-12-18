import shutil
import subprocess

import cv2
import numpy as np
import pytest

from synthetic import encode_video
from umgebung.preprocess.video import extract_sharp_frames, probe_video

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg fehlt")


def _frame(seed: int, size=(240, 320)) -> np.ndarray:
    rng = np.random.default_rng(seed)
    return cv2.GaussianBlur(rng.integers(0, 255, (*size, 3), dtype=np.uint8), (0, 0), 0.8)


def _collect():
    shapes, names = [], []

    def write(name, frame):
        shapes.append(frame.shape)
        names.append(name)
        return []

    return write, shapes, names


def test_sharpest_frame_per_window(tmp_path):
    # 30 Frames bei 10 fps; je Fenster (0,5 s = 5 Frames) ist genau ein Frame scharf: Index 2, 7, 12, ...
    frames = []
    for i in range(30):
        f = _frame(i)
        frames.append(f if i % 5 == 2 else cv2.GaussianBlur(f, (0, 0), 3.0))
    path = tmp_path / "v.mp4"
    encode_video(frames, path, fps=10)
    info = probe_video(path)
    write, shapes, names = _collect()
    recs = extract_sharp_frames(info, select_fps=2.0, candidates_per_window=5, max_frames=100, max_side=4096,
                                tonemap_hdr=True, measure_long_side=1024, equirect=False, write_frame=write)
    assert len(recs) == 6
    assert [round(r.t * 10) % 5 for r in recs] == [2] * 6  # immer der scharfe Frame


def test_rotation_metadata_is_applied(tmp_path):
    raw, rotated = tmp_path / "raw.mp4", tmp_path / "rot.mp4"
    encode_video([_frame(i) for i in range(20)], raw, fps=10)  # gespeichert 320x240 (quer)
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-display_rotation:v:0", "90", "-i", str(raw),
                    "-c", "copy", str(rotated)], check=True)
    info = probe_video(rotated)
    assert (info.width, info.height) == (240, 320) and abs(info.rotation) == 90
    write, shapes, _ = _collect()
    extract_sharp_frames(info, select_fps=2.0, candidates_per_window=2, max_frames=10, max_side=4096,
                         tonemap_hdr=True, measure_long_side=1024, equirect=False, write_frame=write)
    assert shapes and all(s[:2] == (320, 240) for s in shapes)  # hochkant wie angezeigt


def test_max_frames_and_downscale(tmp_path):
    path = tmp_path / "v.mp4"
    encode_video([_frame(i, (480, 640)) for i in range(40)], path, fps=10)
    write, shapes, _ = _collect()
    recs = extract_sharp_frames(probe_video(path), select_fps=5.0, candidates_per_window=2, max_frames=8,
                                max_side=320, tonemap_hdr=True, measure_long_side=1024, equirect=False,
                                write_frame=write)
    assert len(recs) == 8
    assert all(max(s[:2]) == 320 for s in shapes)
