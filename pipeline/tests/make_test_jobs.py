"""Erzeugt Test-Jobs mit synthetischen Aufnahmen (Vertrag-konforme Job-Ordner).

    python tests/make_test_jobs.py /tmp/umgebung-tests

Legt an: job_video (Perspektivvideo mit verwackelten Frames), job_360photos (360°-Fotos),
job_360video (360°-Video). Die Optionen setzen Mindestauflösungen herab, weil die Testbilder klein sind.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import cv2

sys.path.insert(0, str(Path(__file__).parent))
from synthetic import Scene, encode_video, motion_blur, path_positions, render_equirect, render_pinhole  # noqa: E402

SMALL = {"preprocess": {"min_long_side": 640, "panorama": {"min_width": 1600}}}


def _manifest(job_id: str, media: list[dict], options: dict, capture_type: str) -> dict:
    return {
        "contract": "umgebung.input/v1",
        "project_id": "beispielprojekt",
        "job_id": job_id,
        "capture_type": capture_type,
        "site": "Halle 3",
        "media": media,
        "options": options,
    }


def _write_job(root: Path, name: str, manifest: dict) -> Path:
    job = root / name
    (job / "input" / "media").mkdir(parents=True, exist_ok=True)
    (job / "input" / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return job


def make_video_job(root: Path, scene: Scene) -> None:
    opts = json.loads(json.dumps(SMALL))
    opts["preprocess"]["video"] = {"select_fps": 3.0}
    job = _write_job(root, "job_video", _manifest("test-video", [
        {"path": "media/rundgang.mp4", "kind": "video", "projection": "perspective"},
    ], opts, "video"))
    frames = []
    for i, (pos, yaw) in enumerate(path_positions(150, z=1.5)):
        img = render_pinhole(scene, pos, yaw, -12.0)
        frames.append(motion_blur(img, 21) if i % 3 == 1 else img)  # jeder dritte Frame verwackelt
    encode_video(frames, job / "input" / "media" / "rundgang.mp4", fps=10)


def make_360_photo_job(root: Path, scene: Scene) -> None:
    poses = path_positions(12, radius_x=1.6, radius_y=1.2, z=1.6)
    media = [{"path": f"media/pano_{i:03d}.jpg", "kind": "image", "projection": "equirectangular"} for i in range(len(poses))]
    opts = json.loads(json.dumps(SMALL))
    opts["preprocess"]["min_images"] = 10
    job = _write_job(root, "job_360photos", _manifest("test-360photos", media, opts, "360"))
    for i, (pos, yaw) in enumerate(poses):
        eq = render_equirect(scene, pos, heading_deg=yaw, width=1600)
        cv2.imwrite(str(job / "input" / "media" / f"pano_{i:03d}.jpg"), eq, [cv2.IMWRITE_JPEG_QUALITY, 95])


def make_360_video_job(root: Path, scene: Scene) -> None:
    opts = json.loads(json.dumps(SMALL))
    opts["preprocess"]["video_360"] = {"select_fps": 1.5}
    job = _write_job(root, "job_360video", _manifest("test-360video", [
        {"path": "media/rundgang_360.mp4", "kind": "video", "projection": "equirectangular"},
    ], opts, "360"))
    frames = []
    for i, (pos, yaw) in enumerate(path_positions(80, radius_x=1.6, radius_y=1.2, z=1.7)):
        eq = render_equirect(scene, pos, heading_deg=yaw, width=1600)
        frames.append(motion_blur(eq, 25) if i % 5 == 2 else eq)
    encode_video(frames, job / "input" / "media" / "rundgang_360.mp4", fps=5)


if __name__ == "__main__":
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "/tmp/umgebung-tests")
    out.mkdir(parents=True, exist_ok=True)
    scene = Scene(seed=0)
    which = set(sys.argv[2:]) or {"video", "360photos", "360video"}
    if "video" in which:
        make_video_job(out, scene)
    if "360photos" in which:
        make_360_photo_job(out, scene)
    if "360video" in which:
        make_360_video_job(out, scene)
    print("Test-Jobs unter", out)
