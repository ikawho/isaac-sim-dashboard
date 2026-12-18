import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from umgebung.common.config import effective_config, load_defaults, load_schema
from umgebung.common.errors import CATALOG, PipelineError
from umgebung.common.jobdir import JobDir
from umgebung.preprocess.validate import load_manifest

EXAMPLES = Path(__file__).resolve().parents[1] / "vertrag" / "beispiele"


def _job(tmp_path, manifest) -> JobDir:
    (tmp_path / "input" / "media").mkdir(parents=True)
    (tmp_path / "input" / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return JobDir(tmp_path)


def _manifest(**over):
    m = {
        "contract": "umgebung.input/v1",
        "project_id": "p",
        "job_id": "j1",
        "media": [{"path": "media/a.mp4", "kind": "video", "projection": "perspective"}],
    }
    m.update(over)
    return m


def test_valid_manifest(tmp_path):
    assert load_manifest(_job(tmp_path, _manifest()))["job_id"] == "j1"


@pytest.mark.parametrize(
    "bad",
    [
        {"contract": "umgebung.input/v2"},
        {"media": []},
        {"media": [{"path": "a.mp4", "kind": "video", "projection": "perspective"}]},
        {"media": [{"path": "media/a.mp4", "kind": "audio", "projection": "perspective"}]},
        {"options": {"preprocess": {"panorama": {"video_faces": ["front", "oben"]}}}},  # unbekannte Seite
        {"options": {"preprocess": {"panorama": {"video_faces": ["front", "down"]}}}},  # Boden bei 360°-Video
        {"options": {"preprocess": {"panorama": {"image_faces": ["front", "front"]}}}},  # doppelte Seite
        {"options": {"preprocess": {"panorama": {"video_pitches_deg": [0, 35]}}}},  # alte Option gibt es nicht mehr
        {"options": {"unbekannt": 1}},
    ],
)
def test_invalid_manifest(tmp_path, bad):
    with pytest.raises(PipelineError) as err:
        load_manifest(_job(tmp_path, _manifest(**bad)))
    assert err.value.code == "MANIFEST_INVALID" and err.value.category == "input"


def test_defaults_satisfy_options_schema():
    schema = load_schema("manifest.schema.json")
    validator = Draft202012Validator(schema)
    validator.validate(_manifest(options=load_defaults()))


def test_options_override_defaults():
    cfg = effective_config(_manifest(options={"preprocess": {"video": {"select_fps": 3.0}}}))
    assert cfg["preprocess"]["video"]["select_fps"] == 3.0
    assert cfg["preprocess"]["video"]["max_frames"] == load_defaults()["preprocess"]["video"]["max_frames"]


def test_error_catalog_categories():
    assert {c for c, _, _ in CATALOG.values()} == {"input", "technical", "cancelled"}
    assert PipelineError("SFM_TOO_FEW_REGISTERED", registered=5, total=50, ratio=0.1).exit_code == 2
    assert PipelineError("GPU_OUT_OF_MEMORY").exit_code == 1
    assert PipelineError("CANCELLED").exit_code == 3


@pytest.mark.parametrize("name", sorted(p.name for p in EXAMPLES.glob("manifest*.json")))
def test_example_manifests_are_valid(name):
    Draft202012Validator(load_schema("manifest.schema.json")).validate(json.loads((EXAMPLES / name).read_text()))


@pytest.mark.parametrize("name", sorted(p.name for p in EXAMPLES.glob("result*.json")))
def test_example_results_are_valid(name):
    Draft202012Validator(load_schema("result.schema.json")).validate(json.loads((EXAMPLES / name).read_text()))


def test_example_progress_events_are_valid():
    validator = Draft202012Validator(load_schema("progress-event.schema.json"))
    for line in (EXAMPLES / "progress.jsonl").read_text().splitlines():
        validator.validate(json.loads(line))
