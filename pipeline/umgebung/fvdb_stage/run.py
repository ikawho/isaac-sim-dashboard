"""Stufe fvdb: Umgebung berechnen (Gaussian Splatting mit fVDB Reality Capture 0.4.0) und exportieren.

Eingang:  output/dataset (images/ + sparse/) aus der COLMAP-Stufe
Ausgang:  output/scene.ply, optional output/checkpoint.pt, output/result.json

Entspricht `frgs reconstruct output/dataset -o output/scene.ply` (gleiche Szenen-Transformationen wie
SceneTransformConfig.scene_transform in 0.4.0), nutzt aber die Python-API, um den Fortschritt je
Trainingsschritt zu melden und die Trainingsdauer an die Bildzahl anzupassen.
"""

from __future__ import annotations

import logging
import os
import shutil
import time
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from .. import __version__
from ..common.errors import PipelineError
from ..common.events import Heartbeat, Progress
from ..common.stage import StageContext, run_stage
from ..common.util import reset_dir
from .planning import plan_training

log = logging.getLogger(__name__)


def _pkg_version(name: str) -> str | None:
    try:
        return version(name)
    except PackageNotFoundError:
        return None


def _shadow_dataset(job_dataset: Path, shadow: Path) -> Path:
    """fVDB legt neben dem Datensatz einen Cache (_cache/) an. Damit output/dataset sauber bleibt,
    bekommt fVDB einen Schatten-Ordner mit Verweisen auf images/ und sparse/."""
    reset_dir(shadow)
    for name in ("images", "sparse"):
        os.symlink(job_dataset.resolve() / name, shadow / name, target_is_directory=True)
    return shadow


def fvdb_api() -> SimpleNamespace:
    """Alle Klassen aus fVDB Reality Capture 0.4.0, die diese Stufe verwendet.

    Der Image-Bau ruft diese Funktion auf (fVDB lässt sich ohne GPU importieren), damit ein fehlender oder
    umbenannter Name schon beim Bauen auffällt und nicht erst auf der GPU-Instanz."""
    from fvdb_reality_capture import radiance_fields, sfm_scene, transforms

    return SimpleNamespace(
        SfmScene=sfm_scene.SfmScene,
        Compose=transforms.Compose,
        NormalizeScene=transforms.NormalizeScene,
        PercentileFilterPoints=transforms.PercentileFilterPoints,
        DownsampleImages=transforms.DownsampleImages,
        FilterImagesWithLowPoints=transforms.FilterImagesWithLowPoints,
        GaussianSplatReconstruction=radiance_fields.GaussianSplatReconstruction,
        GaussianSplatReconstructionConfig=radiance_fields.GaussianSplatReconstructionConfig,
        GaussianSplatOptimizerConfig=radiance_fields.GaussianSplatOptimizerConfig,
        GaussianSplatOptimizerMCMCConfig=radiance_fields.GaussianSplatOptimizerMCMCConfig,
        GaussianSplatReconstructionWriter=radiance_fields.GaussianSplatReconstructionWriter,
        GaussianSplatReconstructionWriterConfig=radiance_fields.GaussianSplatReconstructionWriterConfig,
    )


def _make_writer_class(base: type) -> type:
    class ProgressWriter(base):
        """Leitet die Trainingsmetriken an progress.jsonl weiter (Schritt, Restzeit)."""

        def __init__(self, *args, progress: Progress, total_steps: int, **kwargs):
            super().__init__(*args, **kwargs)
            self._progress = progress
            self._total = max(1, int(total_steps))
            self._t0 = time.monotonic()
            self.last_metrics: dict[str, float] = {}
            self.last_step = 0

        def log_metric(self, global_step, metric_name, metric_value):
            super().log_metric(global_step, metric_name, metric_value)
            try:
                self.last_metrics[metric_name.rsplit("/", 1)[-1]] = float(metric_value)
            except (TypeError, ValueError):
                pass
            if metric_name.endswith("/loss"):
                self.last_step = int(global_step)
                frac = min(1.0, global_step / self._total)
                elapsed = time.monotonic() - self._t0
                eta = int(elapsed * (1.0 - frac) / frac) if frac > 0.01 else None
                self._progress.update(frac, f"Training: Schritt {global_step} von {self._total}", eta_seconds=eta)

    return ProgressWriter


def _is_oom(exc: BaseException) -> bool:
    return "out of memory" in str(exc).lower()


def fvdb_stage(ctx: StageContext) -> None:
    job, cfg = ctx.job, ctx.config["training"]
    for required in (job.dataset / "images", job.dataset / "sparse"):
        if not required.exists():
            raise PipelineError("STAGE_INPUT_MISSING", path=str(required.relative_to(job.root)))

    import torch

    if not torch.cuda.is_available():
        raise PipelineError("GPU_UNAVAILABLE")
    fv = fvdb_api()

    device = cfg["device"]
    props = torch.cuda.get_device_properties(torch.device(device))
    ctx.versions.update({
        "pipeline": __version__,
        "torch": torch.__version__,
        "cuda": torch.version.cuda,
        "fvdb_core": _pkg_version("fvdb-core"),
        "fvdb_reality_capture": _pkg_version("fvdb-reality-capture"),
    })
    ctx.details["gpu"] = {"name": props.name, "memory_gb": round(props.total_memory / 1024**3, 1)}
    log.info("GPU: %s (%.1f GB)", props.name, props.total_memory / 1024**3)

    progress = ctx.progress("training")
    progress.start("Szene wird geladen")
    shadow = _shadow_dataset(job.dataset, job.fvdb / "dataset")
    with Heartbeat(progress.heartbeat):
        scene = fv.SfmScene.from_colmap(shadow)
        sizes = np.asarray(scene.image_sizes)  # (N, 2) = (Höhe, Breite)
        long_side = int(np.median(sizes.max(axis=1)))

        # Reihenfolge wie `frgs reconstruct` 0.4.0: normieren, Punkte filtern, Bilder verkleinern, Bilder mit zu
        # wenigen 3D-Punkten verwerfen. Normierung standardmäßig "none", weil die COLMAP-Stufe die Szene bereits
        # ausgerichtet hat (Vertrag 4.3). Perzentile 0/100 = alle Punkte behalten (Vorgabe von frgs).
        factor = plan_training(scene.num_images, long_side, cfg).image_downsample_factor
        transform = fv.Compose(
            fv.NormalizeScene(normalization_type=cfg["normalization_type"]),
            fv.PercentileFilterPoints(percentile_min=np.full((3,), 0.0), percentile_max=np.full((3,), 100.0)),
            fv.DownsampleImages(image_downsample_factor=factor, rescaled_jpeg_quality=95),
            fv.FilterImagesWithLowPoints(min_num_points=int(cfg["min_points_per_image"])),
        )
        progress.update(0.0, "Bilder werden für das Training vorbereitet", force=True)
        scene = transform(scene)
    plan = plan_training(scene.num_images, long_side, cfg)
    ctx.details["plan"] = plan.to_dict()
    log.info("Trainingsplan: %s", plan)
    if plan.budget_applied:
        ctx.warn("TRAINING_SHORTENED", f"{plan.num_images} Bilder: Training auf {plan.max_epochs} Epochen ({plan.total_steps} Schritte) begrenzt.")

    recon_cfg = fv.GaussianSplatReconstructionConfig(
        max_epochs=plan.max_epochs,
        refine_start_epoch=plan.refine_start_epoch,
        refine_stop_epoch=plan.refine_stop_epoch,
        refine_every_epoch=plan.refine_every_epoch,
        increase_sh_degree_every_epoch=plan.increase_sh_degree_every_epoch,
        pose_opt_stop_epoch=plan.max_epochs,
        sh_degree=int(cfg["sh_degree"]),
        save_at_percent=[100] if cfg["save_checkpoint"] else [],
        eval_at_percent=[],
    )
    opt_cfg = fv.GaussianSplatOptimizerMCMCConfig() if cfg["optimizer"] == "mcmc" else fv.GaussianSplatOptimizerConfig()
    if int(cfg.get("max_gaussians", -1)) > 0:
        opt_cfg.max_gaussians = int(cfg["max_gaussians"])

    runs = reset_dir(job.fvdb / "runs")
    writer = _make_writer_class(fv.GaussianSplatReconstructionWriter)(
        run_name="train",
        save_path=runs,
        exist_ok=True,
        config=fv.GaussianSplatReconstructionWriterConfig(
            save_images=False,
            save_checkpoints=bool(cfg["save_checkpoint"]),
            save_plys=False,
            save_metrics=True,
            use_tensorboard=False,
        ),
        progress=progress,
        total_steps=plan.total_steps,
    )

    t0 = time.monotonic()
    try:
        runner = fv.GaussianSplatReconstruction.from_sfm_scene(
            scene,
            writer=writer,
            config=recon_cfg,
            optimizer_config=opt_cfg,
            use_every_n_as_val=-1,
            viz_update_interval_epochs=-1,
            log_interval_steps=10,
            device=device,
        )
        runner.optimize(show_progress=False)
    except torch.cuda.OutOfMemoryError as exc:
        raise PipelineError("GPU_OUT_OF_MEMORY") from exc
    except RuntimeError as exc:
        if _is_oom(exc):
            raise PipelineError("GPU_OUT_OF_MEMORY") from exc
        raise PipelineError("TRAINING_FAILED", details=f"{type(exc).__name__}: {exc}") from exc
    train_seconds = time.monotonic() - t0
    num_gaussians = int(runner.model.num_gaussians)
    if num_gaussians == 0:
        raise PipelineError("TRAINING_FAILED", details="Das Modell enthält keine Gaussians.")
    progress.finish(f"{num_gaussians} Gaussians")

    # --- Schritt 4: Export ---------------------------------------------------------------------------
    export = ctx.progress("export")
    export.start("PLY wird geschrieben")
    partial = job.output / "scene.partial.ply"  # erst vollständig schreiben, dann umbenennen
    partial.unlink(missing_ok=True)
    with Heartbeat(export.heartbeat):
        runner.save_ply(partial)
        os.replace(partial, job.scene_ply)
        if cfg["save_checkpoint"]:
            ckpts = sorted(runs.rglob("*.pt"), key=lambda p: p.stat().st_mtime)
            if ckpts:
                shutil.copyfile(ckpts[-1], job.output / "checkpoint.pt")
    norm = runner.reconstruction_metadata.get("normalization_transform")
    norm = np.asarray(norm.cpu().numpy() if hasattr(norm, "cpu") else norm, dtype=np.float64) if norm is not None else np.eye(4)
    ctx.details.update({
        "sh_degree": int(cfg["sh_degree"]),
        "optimizer": cfg["optimizer"],
        "normalization_type": cfg["normalization_type"],
        "ply_from_dataset": np.round(norm, 10).tolist(),
        "last_metrics": writer.last_metrics,
    })
    ctx.metrics.update({
        "train_images": plan.num_images,
        "train_long_side_px": plan.train_long_side,
        "training_steps": writer.last_step or plan.total_steps,
        "training_seconds": round(train_seconds, 1),
        "gaussians": num_gaussians,
        "scene_ply_bytes": job.scene_ply.stat().st_size,
    })
    export.finish("Ergebnis gespeichert")


def main(argv: list[str] | None = None) -> int:
    return run_stage("fvdb", fvdb_stage, argv, final=True)
