"""Job-Ordner aus einem Datensatz-Ordner anlegen (scripts/new_job.sh -> umgebung.tools.new_job)."""

import io
import json
import shutil

import numpy as np
import pytest
from jsonschema import Draft202012Validator
from PIL import Image

from umgebung.common.config import load_schema
from umgebung.tools.new_job import build_job, main, safe_job_id

HAS_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def _jpeg(path, w, h, seed=0):
    path.parent.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(seed)
    Image.fromarray(rng.integers(0, 255, (h, w, 3), dtype=np.uint8)).save(path, quality=80)


@pytest.fixture
def dataset(tmp_path):
    src = tmp_path / "test_pipeline"
    for i in range(20):
        _jpeg(src / f"IMG_{i:04d}.JPG", 1600, 1200, seed=i)
    _jpeg(src / "pano" / "halle.jpg", 4000, 2000)          # 360°-Foto (2:1)
    _jpeg(src / "a_b.jpg", 1600, 1200)                     # Namenskollision mit a/b.jpg
    _jpeg(src / "a" / "b.jpg", 1600, 1200)
    _jpeg(src / "klein.jpg", 640, 480)                     # zu klein
    _jpeg(src / ".thumbs" / "x.jpg", 1600, 1200)           # versteckt -> ignoriert
    (src / ".DS_Store").write_bytes(b"x")
    (src / "kaputt.jpg").write_bytes(b"kein Bild")         # nicht lesbar
    (src / "notizen.txt").write_text("hallo")              # nicht unterstützt
    (src / "rundgang.insv").write_bytes(b"\0" * 16)        # 360°-Rohformat
    return src


def test_build_job(dataset, tmp_path):
    job = tmp_path / "jobs" / "test1"
    out = io.StringIO()
    assert build_job(dataset, job, "test1", step_budget=15000, source_name="test_pipeline", out=out) == 0
    text = out.getvalue()

    manifest = json.loads((job / "input" / "manifest.json").read_text(encoding="utf-8"))
    assert not list(Draft202012Validator(load_schema("manifest.schema.json")).iter_errors(manifest))
    assert manifest["job_id"] == "test1" and manifest["capture_type"] == "360"
    assert manifest["options"] == {"training": {"step_budget": 15000}}
    by_label = {m["label"]: m for m in manifest["media"]}
    assert len(by_label) == 23  # 20 Fotos + 360°-Foto + a_b.jpg + a/b.jpg
    assert by_label["pano/halle.jpg"]["projection"] == "equirectangular"
    assert by_label["IMG_0000.JPG"] == {"path": "media/IMG_0000.JPG", "kind": "image",
                                        "projection": "perspective", "label": "IMG_0000.JPG"}
    assert {by_label["a_b.jpg"]["path"], by_label["a/b.jpg"]["path"]} == {"media/a_b.jpg", "media/a_b_2.jpg"}
    for m in manifest["media"]:
        assert (job / "input" / m["path"]).is_file()
    assert not any("x.jpg" in m["label"] for m in manifest["media"])

    assert "Datensatz test_pipeline: 23 verwendbare Dateien" in text
    assert "klein.jpg: Foto 640x480 zu klein" in text
    assert "kaputt.jpg: nicht lesbar" in text
    assert "notizen.txt: Format wird nicht unterstützt" in text
    assert "rundgang.insv: 360°-Rohformat" in text
    assert "(22x)" in text  # 22 Fotos 1600x1200 zusammengefasst (ohne das 360°-Foto)

    # Ein zweiter Aufruf überschreibt nichts
    assert build_job(dataset, job, "test1", out=io.StringIO()) == 2


def test_projection_override_and_checks(dataset, tmp_path):
    out = io.StringIO()
    # Alles als 360° erzwingen: Fotos mit 4:3 sind dann ungültig und werden übersprungen
    assert build_job(dataset, tmp_path / "j360", "j360", projection="equirectangular", out=out) == 0
    manifest = json.loads((tmp_path / "j360" / "input" / "manifest.json").read_text(encoding="utf-8"))
    assert [m["label"] for m in manifest["media"]] == ["pano/halle.jpg"]
    assert "IMG_0000.JPG: 1600x1200 ist kein 360°-Bild im Format 2:1" in out.getvalue()

    # Als normales Foto erzwungen, ist das 2:1-Bild ein Perspektivbild
    assert build_job(dataset, tmp_path / "jp", "jp", projection="perspective", out=io.StringIO()) == 0
    manifest = json.loads((tmp_path / "jp" / "input" / "manifest.json").read_text(encoding="utf-8"))
    assert {m["projection"] for m in manifest["media"]} == {"perspective"}
    assert manifest["capture_type"] == "photos"


def test_too_few_and_empty(tmp_path):
    src = tmp_path / "wenig"
    for i in range(5):
        _jpeg(src / f"{i}.jpg", 1600, 1200, seed=i)
    out = io.StringIO()
    assert build_job(src, tmp_path / "j", "j", out=out) == 0
    assert "Warnung: nur 5 Bilder" in out.getvalue()

    leer = tmp_path / "leer"
    leer.mkdir()
    (leer / "liesmich.txt").write_text("x")
    out = io.StringIO()
    assert build_job(leer, tmp_path / "j2", "j2", out=out) == 2
    assert "keine verwendbaren Fotos oder Videos" in out.getvalue()
    assert not (tmp_path / "j2" / "input" / "manifest.json").exists()


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg fehlt")
def test_videos(tmp_path):
    from synthetic import encode_video

    src = tmp_path / "videos"
    src.mkdir()
    rng = np.random.default_rng(1)
    frames = [rng.integers(0, 255, (720, 1280, 3), dtype=np.uint8) for _ in range(30)]
    encode_video(frames, src / "rundgang.mp4", fps=10)          # 3 s, normal
    encode_video(frames[:10], src / "kurz.mov", fps=10)         # 1 s, zu kurz
    pano = [rng.integers(0, 255, (1920, 3840, 3), dtype=np.uint8) for _ in range(12)]
    encode_video(pano, src / "pano360.mp4", fps=4)              # 3 s, 360° (2:1)
    out = io.StringIO()
    assert build_job(src, tmp_path / "jv", "jv", out=out) == 0
    manifest = json.loads((tmp_path / "jv" / "input" / "manifest.json").read_text(encoding="utf-8"))
    by_label = {m["label"]: m for m in manifest["media"]}
    assert set(by_label) == {"rundgang.mp4", "pano360.mp4"}
    assert by_label["pano360.mp4"]["projection"] == "equirectangular" and by_label["pano360.mp4"]["kind"] == "video"
    assert by_label["rundgang.mp4"]["projection"] == "perspective"
    assert "kurz.mov: Video mit 1.0 s zu kurz" in out.getvalue()


def test_cli_job_id_from_folder(dataset, tmp_path, capsys):
    job = tmp_path / "Mein Test (1)"
    assert main(["--source", str(dataset), "--job-dir", str(job)]) == 0
    manifest = json.loads((job / "input" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["job_id"] == "Mein-Test-1" and manifest["project_id"] == "lokal"
    assert main(["--source", str(tmp_path / "gibtsnicht"), "--job-dir", str(tmp_path / "x")]) == 2


def test_safe_job_id():
    assert safe_job_id("test_pipeline") == "test_pipeline"
    assert safe_job_id("Halle 3 / Linie 2") == "Halle-3-Linie-2"
    assert safe_job_id("...") == "job"
