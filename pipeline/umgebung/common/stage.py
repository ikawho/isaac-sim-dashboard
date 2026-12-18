"""Gemeinsamer Rahmen für alle Stufen: Argumente, Logging, Signale, Bericht, Fehlerbehandlung."""

from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .config import effective_config
from .errors import EXIT_OK, Cancelled, PipelineError
from .events import EventLog, Progress, utc_now
from .jobdir import JobDir
from .result import write_result
from .util import write_json

log = logging.getLogger("umgebung")


@dataclass
class StageContext:
    job: JobDir
    stage: str
    manifest: dict[str, Any] | None
    config: dict[str, Any]
    events: EventLog
    started_at: str = field(default_factory=utc_now)
    started_mono: float = field(default_factory=time.monotonic)
    metrics: dict[str, Any] = field(default_factory=dict)
    warnings: list[dict[str, Any]] = field(default_factory=list)
    details: dict[str, Any] = field(default_factory=dict)
    versions: dict[str, Any] = field(default_factory=dict)

    def progress(self, step_key: str) -> Progress:
        return Progress(self.events, step_key)

    def warn(self, code: str, message: str, **details) -> None:
        log.warning("%s: %s", code, message)
        item = {"code": code, "stage": self.stage, "message": message}
        if details:
            item["details"] = details
        self.warnings.append(item)
        self.events.emit("warning", code=code, message=message)

    def write_report(self, status: str, error: dict | None = None) -> None:
        write_json(
            self.job.report(self.stage),
            {
                "stage": self.stage,
                "status": status,
                "started_at": self.started_at,
                "finished_at": utc_now(),
                "duration_seconds": round(time.monotonic() - self.started_mono, 1),
                "versions": self.versions,
                "metrics": self.metrics,
                "warnings": self.warnings,
                "details": self.details,
                "error": error,
            },
        )


def _setup_logging(log_file: Path) -> None:
    log_file.parent.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    for handler in list(root.handlers):
        root.removeHandler(handler)
    stderr = logging.StreamHandler(sys.stderr)
    stderr.setFormatter(fmt)
    root.addHandler(stderr)
    fh = logging.FileHandler(log_file, encoding="utf-8")
    fh.setFormatter(fmt)
    root.addHandler(fh)


def _raise_cancelled(signum, frame):  # noqa: ARG001
    raise Cancelled()


def _read_manifest_quietly(job: JobDir) -> dict[str, Any] | None:
    try:
        data = json.loads(job.manifest.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def run_stage(stage: str, body: Callable[[StageContext], None], argv: list[str] | None = None, final: bool = False) -> int:
    """Führt eine Stufe aus. final=True: letzte Stufe, schreibt bei Erfolg result.json."""
    parser = argparse.ArgumentParser(prog=f"umgebung.{stage}", description=f"Stufe {stage} der Umgebung-Pipeline")
    parser.add_argument("--job-dir", default=os.environ.get("UMGEBUNG_JOB_DIR", "/job"), help="Job-Ordner (Standard: /job)")
    args = parser.parse_args(argv)

    job = JobDir(Path(args.job_dir).resolve())
    _setup_logging(job.logs / f"{stage}.log")
    signal.signal(signal.SIGTERM, _raise_cancelled)
    signal.signal(signal.SIGINT, _raise_cancelled)

    manifest = _read_manifest_quietly(job)
    try:
        config = effective_config(manifest)
    except Exception:  # Optionen kaputt: Stufe "preprocess" meldet das sauber über die Schema-Prüfung
        config = effective_config(None)
    events = EventLog(job.progress, (manifest or {}).get("job_id"), stage)
    ctx = StageContext(job=job, stage=stage, manifest=manifest, config=config, events=events)
    events.emit("stage_started")

    error: PipelineError | None = None
    try:
        body(ctx)
    except PipelineError as exc:
        error = exc
    except (Cancelled, KeyboardInterrupt):
        error = PipelineError("CANCELLED")
    except Exception as exc:  # noqa: BLE001
        log.exception("Unerwarteter Fehler in Stufe %s", stage)
        error = PipelineError("INTERNAL_ERROR", details=f"{type(exc).__name__}: {exc}")

    # Während des Aufräumens keine weiteren Abbruchsignale annehmen.
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    signal.signal(signal.SIGINT, signal.SIG_IGN)

    if error is None:
        ctx.write_report("succeeded")
        events.emit("stage_finished", status="succeeded")
        if final:
            result = write_result(job, ctx.manifest, "succeeded")
            events.emit("succeeded", progress=1.0, message="Umgebung fertig", artifacts=sorted(result["artifacts"]))
        return EXIT_OK

    err = error.to_dict(stage)
    status = "cancelled" if error.category == "cancelled" else "failed"
    log.error("Stufe %s: %s (%s)", stage, error.message, error.code)
    ctx.write_report(status, err)
    write_result(job, ctx.manifest, status, err)
    events.emit(status, code=error.code, category=error.category, message=error.message, hint=error.hint)
    return error.exit_code
