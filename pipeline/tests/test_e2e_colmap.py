"""Ende-zu-Ende: synthetische 360°-Fotos -> preprocess -> colmap, Vergleich mit den wahren Kamerapositionen.

Läuft nur, wenn eine COLMAP-CLI gefunden wird (COLMAP_BIN oder `colmap` im PATH). Dauer auf der CPU etwa 2 Minuten.
"""

import json
import os
import shutil

import numpy as np
import pytest

COLMAP = os.environ.get("COLMAP_BIN", "colmap")
pytestmark = pytest.mark.skipif(shutil.which(COLMAP) is None, reason="COLMAP-CLI nicht gefunden")


def _umeyama(src, dst):
    mu_s, mu_d = src.mean(0), dst.mean(0)
    s0, d0 = src - mu_s, dst - mu_d
    u, s, vt = np.linalg.svd(d0.T @ s0 / len(src))
    d = np.eye(3)
    if np.linalg.det(u @ vt) < 0:
        d[2, 2] = -1
    r = u @ d @ vt
    c = (s * np.diag(d)).sum() / (s0**2).sum() * len(src)
    return c, r, mu_d - c * r @ mu_s


def test_360_photos_end_to_end(tmp_path):
    import pycolmap
    from make_test_jobs import make_360_photo_job
    from synthetic import Scene, path_positions

    from umgebung.colmap_stage.run import main as colmap_main
    from umgebung.preprocess.run import main as preprocess_main

    make_360_photo_job(tmp_path, Scene(seed=0))
    job = tmp_path / "job_360photos"
    assert preprocess_main(["--job-dir", str(job)]) == 0
    assert colmap_main(["--job-dir", str(job)]) == 0

    result = json.loads((job / "output" / "reports" / "colmap.json").read_text())
    assert result["metrics"]["registered_ratio"] == 1.0

    rec = pycolmap.Reconstruction(str(job / "output" / "dataset" / "sparse"))
    # Alle Bilder in einem Ordner: Würfelseite "front" der Quelle s01 heißt s01_front_f000003.jpg
    assert all("/" not in img.name for img in rec.images.values())
    assert not [p for p in (job / "output" / "dataset" / "images").iterdir() if p.is_dir()]
    centers = {img.name[len("s01_front_"):]: img.projection_center() for img in rec.images.values()
               if img.name.startswith("s01_front_")}
    assert len(centers) == 12
    names = sorted(centers)
    est = np.array([centers[n] for n in names])
    truth = np.array([p for p, _ in path_positions(12, radius_x=1.6, radius_y=1.2, z=1.6)])[[int(n[1:7]) for n in names]]
    c, r, t = _umeyama(est, truth)
    err = np.linalg.norm((c * (r @ est.T)).T + t - truth, axis=1)
    assert err.max() < 0.02  # Meter, nach Ähnlichkeitstransformation
    assert est[:, 2].std() < 0.01 * est[:, :2].std()  # +Z oben: Kameras auf gleicher Höhe liegen in einer Ebene
