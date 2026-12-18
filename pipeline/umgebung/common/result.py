"""result.json zusammensetzen (Vertrag Abschnitt 4.4).

Jede Stufe schreibt output/reports/<stufe>.json. result.json wird aus diesen Berichten gebaut:
bei Erfolg von der letzten Stufe, bei Fehler oder Abbruch von der Stufe, in der es passiert ist.
"""

from __future__ import annotations

from typing import Any

from .. import OUTPUT_CONTRACT, __version__
from .events import utc_now
from .jobdir import JobDir
from .util import read_json, sha256_file, write_json

STAGE_ORDER = ("preprocess", "colmap", "fvdb")


def load_reports(job: JobDir) -> dict[str, dict[str, Any]]:
    reports = {}
    for stage in STAGE_ORDER:
        path = job.report(stage)
        if path.exists():
            try:
                reports[stage] = read_json(path)
            except ValueError:
                pass
    return reports


def _is_identity(matrix: list[list[float]]) -> bool:
    return all(abs(matrix[i][j] - (1.0 if i == j else 0.0)) < 1e-9 for i in range(4) for j in range(4))


def _file_artifact(job: JobDir, path, **extra) -> dict[str, Any] | None:
    if not path.exists():
        return None
    info = {"path": path.relative_to(job.output).as_posix(), "bytes": path.stat().st_size}
    info.update({k: v for k, v in extra.items() if v is not None})
    return info


def build_result(
    job: JobDir,
    manifest: dict[str, Any] | None,
    status: str,
    error: dict[str, Any] | None = None,
) -> dict[str, Any]:
    reports = load_reports(job)
    metrics: dict[str, Any] = {}
    warnings: list[dict[str, Any]] = []
    versions: dict[str, Any] = {"pipeline": __version__}
    started = None
    duration = 0.0
    for stage in STAGE_ORDER:
        rep = reports.get(stage)
        if not rep:
            continue
        metrics.update(rep.get("metrics", {}))
        warnings.extend(rep.get("warnings", []))
        versions.update({k: v for k, v in rep.get("versions", {}).items() if v is not None})
        started = started or rep.get("started_at")
        duration += float(rep.get("duration_seconds") or 0.0)

    artifacts: dict[str, Any] = {}
    if status == "succeeded":
        fvdb = reports.get("fvdb", {}).get("details", {})
        artifacts = {
            "scene_ply": _file_artifact(
                job,
                job.scene_ply,
                sha256=sha256_file(job.scene_ply) if job.scene_ply.exists() else None,
                format="3dgs-ply",
                gaussians=metrics.get("gaussians"),
                sh_degree=fvdb.get("sh_degree"),
            ),
            "sparse_points_ply": _file_artifact(job, job.sparse_ply, format="ply-points"),
            "cameras_json": _file_artifact(job, job.cameras_json),
            "dataset": (
                {"path": "dataset/", "format": "colmap", "images": metrics.get("registered_images")}
                if job.dataset.exists()
                else None
            ),
            "checkpoint": _file_artifact(job, job.output / "checkpoint.pt") if (job.output / "checkpoint.pt").exists() else None,
        }
        artifacts = {k: v for k, v in artifacts.items() if v is not None}

    coord = reports.get("colmap", {}).get("details", {}).get("coordinate_system")
    ply_from_dataset = reports.get("fvdb", {}).get("details", {}).get("ply_from_dataset")
    if coord is not None and ply_from_dataset is not None and not _is_identity(ply_from_dataset):
        # Nur wenn options.training.normalization_type != "none": PLY liegt dann in einem anderen Rahmen.
        coord = {**coord, "ply_from_dataset": ply_from_dataset}
    return {
        "contract": OUTPUT_CONTRACT,
        "project_id": (manifest or {}).get("project_id"),
        "job_id": (manifest or {}).get("job_id"),
        "status": status,
        "started_at": started,
        "finished_at": utc_now(),
        "duration_seconds": round(duration, 1),
        "error": error,
        "warnings": warnings,
        "artifacts": artifacts,
        "coordinate_system": coord,
        "metrics": metrics,
        "versions": versions,
        "reports": {stage: f"reports/{stage}.json" for stage in reports},
    }


def write_result(job: JobDir, manifest: dict[str, Any] | None, status: str, error: dict[str, Any] | None = None) -> dict:
    result = build_result(job, manifest, status, error)
    write_json(job.result, result)
    return result
