"""fVDB-Stufe mit Attrappen (ohne GPU): Steuerlogik, Export und result.json."""

import json
import shutil

import pytest
from jsonschema import Draft202012Validator

import fake_fvdb
from umgebung.common.config import load_schema
from umgebung.fvdb_stage.run import main


@pytest.fixture
def job(tmp_path):
    root = tmp_path / "job"
    (root / "input").mkdir(parents=True)
    (root / "input" / "manifest.json").write_text(json.dumps({
        "contract": "umgebung.input/v1", "project_id": "p", "job_id": "j-fvdb",
        "media": [{"path": "media/a.mp4", "kind": "video", "projection": "perspective"}],
    }))
    for sub in ("output/dataset/images/s01", "output/dataset/sparse"):
        (root / sub).mkdir(parents=True)
    (root / "output" / "dataset" / "images" / "s01" / "f000000.jpg").write_bytes(b"x")
    (root / "output" / "reports").mkdir(parents=True)
    (root / "output" / "reports" / "colmap.json").write_text(json.dumps({
        "stage": "colmap", "status": "succeeded", "metrics": {"registered_images": 45}, "warnings": [],
        "versions": {"colmap": "4.2.0.dev0", "colmap_commit": "fff58c7"}, "started_at": "2026-12-07T20:00:00Z",
        "details": {"coordinate_system": {"handedness": "right", "up_axis": "+z", "units": "arbitrary",
                                          "metric_scale": False}},
    }))
    yield root
    fake_fvdb.uninstall()


def test_fvdb_stage_success(job):
    fake_fvdb.install(num_images=45)
    assert main(["--job-dir", str(job)]) == 0
    result = json.loads((job / "output" / "result.json").read_text())
    Draft202012Validator(load_schema("result.schema.json")).validate(result)
    assert result["status"] == "succeeded"
    assert {"scene_ply", "dataset", "checkpoint"} <= set(result["artifacts"])
    assert result["metrics"]["gaussians"] == 123456
    assert fake_fvdb.CALLS["normalization_type"] == "none"
    assert fake_fvdb.CALLS["downsample"] == 1  # 958 px -> keine Verkleinerung
    # Szenen-Transformationen wie `frgs reconstruct` in fVDB Reality Capture 0.4.0
    assert fake_fvdb.CALLS["transforms_applied"] == [
        "NormalizeScene", "PercentileFilterPoints", "DownsampleImages", "FilterImagesWithLowPoints"]
    assert fake_fvdb.CALLS["percentiles"] == ([0.0] * 3, [100.0] * 3)
    assert fake_fvdb.CALLS["jpeg_quality"] == 95 and fake_fvdb.CALLS["min_num_points"] == 5
    assert result["versions"]["torch"] == "2.10.0+cu128" and result["versions"]["cuda"] == "12.8"
    assert not (job / "output" / "dataset" / "_cache").exists()  # Cache landet im Schatten-Ordner
    events = [json.loads(line) for line in (job / "progress.jsonl").read_text().splitlines()]
    assert events[-1]["event"] == "succeeded" and events[-1]["progress"] == 1.0
    steps = [(e.get("step_key"), e["event"]) for e in events]
    assert ("training", "step_started") in steps and ("export", "step_finished") in steps
    validator = Draft202012Validator(load_schema("progress-event.schema.json"))
    for e in events:
        validator.validate(e)


def test_fvdb_stage_out_of_memory(job):
    fake_fvdb.install(oom=True)
    assert main(["--job-dir", str(job)]) == 1
    result = json.loads((job / "output" / "result.json").read_text())
    assert result["status"] == "failed" and result["error"]["code"] == "GPU_OUT_OF_MEMORY"
    assert result["error"]["category"] == "technical"


def test_fvdb_stage_requires_dataset(job):
    fake_fvdb.install()
    shutil.rmtree(job / "output" / "dataset" / "sparse")
    assert main(["--job-dir", str(job)]) == 1
    assert json.loads((job / "output" / "result.json").read_text())["error"]["code"] == "STAGE_INPUT_MISSING"
