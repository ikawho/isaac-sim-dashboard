"""Attrappen für torch und fvdb_reality_capture, um die fVDB-Stufe ohne GPU durchzuspielen.

Geprüft wird die Steuerlogik der Stufe (Schatten-Datensatz, Plan, Transformationen, Fortschritt, Export,
result.json), nicht fVDB selbst. Signaturen und Konfigurationsfelder entsprechen fvdb-reality-capture 0.4.0:
ein falscher Parametername in der Stufe führt hier zu einem TypeError.
"""

from __future__ import annotations

import dataclasses
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import numpy as np

CALLS: dict = {}

# Felder der Konfigurationsklassen in fvdb-reality-capture 0.4.0 (radiance_fields/*.py)
RECONSTRUCTION_CONFIG_FIELDS = [
    "seed", "max_epochs", "max_steps", "eval_at_percent", "save_at_percent", "batch_size", "crops_per_image",
    "sh_degree", "increase_sh_degree_every_epoch", "initial_opacity", "initial_covariance_scale", "ssim_lambda",
    "lpips_net", "sparse_depth_reg", "random_bkgd", "refine_start_epoch", "refine_stop_epoch", "refine_every_epoch",
    "ignore_masks", "remove_gaussians_outside_scene_bbox", "optimize_camera_poses", "pose_opt_lr", "pose_opt_reg",
    "pose_opt_lr_decay", "pose_opt_start_epoch", "pose_opt_stop_epoch", "pose_opt_init_std", "near_plane",
    "far_plane", "min_radius_2d", "eps_2d", "antialias", "tile_size",
]
WRITER_CONFIG_FIELDS = [
    "save_images", "save_checkpoints", "save_plys", "save_metrics", "metrics_file_buffer_size", "use_tensorboard",
    "save_images_to_tensorboard",
]
OPTIMIZER_CONFIG_FIELDS = [
    "max_gaussians", "insertion_grad_2d_threshold_mode", "deletion_opacity_threshold", "deletion_scale_3d_threshold",
    "deletion_scale_2d_threshold", "insertion_grad_2d_threshold", "insertion_scale_3d_threshold",
    "insertion_scale_2d_threshold", "opacity_updates_use_revised_formulation", "insertion_split_factor",
    "insertion_duplication_factor", "reset_opacities_every_n_refinements",
    "use_scales_for_deletion_after_n_refinements", "use_screen_space_scales_for_refinement_until",
    "post_refinement_sort", "spatial_scale_mode", "spatial_scale_multiplier", "means_lr", "log_scales_lr",
    "quats_lr", "logit_opacities_lr", "sh0_lr", "shN_lr",
]
MCMC_EXTRA_FIELDS = [
    "initial_opacity", "initial_covariance_scale", "noise_lr", "insertion_rate", "binomial_coeffs_n_max",
    "opacity_regularization", "scale_regularization",
]
DEFAULTS = {"max_epochs": 200, "save_checkpoints": True, "max_gaussians": -1}


def _config_class(name: str, fields: list[str], bases: tuple = ()) -> type:
    spec = [(f, object, dataclasses.field(default=DEFAULTS.get(f))) for f in fields]
    return dataclasses.make_dataclass(name, spec, bases=bases)


def install(num_images: int = 45, image_size=(540, 958), oom: bool = False) -> None:
    torch = types.ModuleType("torch")
    oom_error = type("OutOfMemoryError", (RuntimeError,), {})
    torch.cuda = SimpleNamespace(
        is_available=lambda: True,
        get_device_properties=lambda d: SimpleNamespace(name="Fake GPU", total_memory=24 * 1024**3),
        OutOfMemoryError=oom_error,
    )
    torch.device = lambda d: d
    torch.version = SimpleNamespace(cuda="12.8")
    torch.__version__ = "2.10.0+cu128"

    frc = types.ModuleType("fvdb_reality_capture")
    rf = types.ModuleType("fvdb_reality_capture.radiance_fields")
    ss = types.ModuleType("fvdb_reality_capture.sfm_scene")
    tf = types.ModuleType("fvdb_reality_capture.transforms")

    class Scene:
        def __init__(self, n):
            self.num_images = n
            self.image_sizes = np.tile(np.array(image_size), (n, 1))

    class SfmScene:
        @classmethod
        def from_colmap(cls, colmap_path):
            p = Path(colmap_path)
            assert (p / "images").is_dir() and (p / "sparse").is_dir(), "Datensatz unvollständig"
            CALLS["dataset"] = p
            return Scene(num_images)

    def _record(name):
        def __call__(self, input_scene):
            CALLS.setdefault("transforms_applied", []).append(name)
            return input_scene
        return __call__

    class NormalizeScene:
        valid_normalization_types = ["pca", "ecef2enu", "similarity", "none"]

        def __init__(self, normalization_type):
            if normalization_type not in self.valid_normalization_types:
                raise ValueError(f"Unbekannte Normierung {normalization_type}")
            CALLS["normalization_type"] = normalization_type

        __call__ = _record("NormalizeScene")

    class PercentileFilterPoints:
        def __init__(self, percentile_min, percentile_max):
            CALLS["percentiles"] = (np.asarray(percentile_min).tolist(), np.asarray(percentile_max).tolist())

        __call__ = _record("PercentileFilterPoints")

    class DownsampleImages:
        def __init__(self, image_downsample_factor, image_type="jpg", rescale_sampling_mode=3, rescaled_jpeg_quality=98):
            CALLS["downsample"] = image_downsample_factor
            CALLS["jpeg_quality"] = rescaled_jpeg_quality

        __call__ = _record("DownsampleImages")

    class FilterImagesWithLowPoints:
        def __init__(self, min_num_points=0):
            CALLS["min_num_points"] = min_num_points

        __call__ = _record("FilterImagesWithLowPoints")

    class Compose:
        def __init__(self, *transforms):
            self.transforms = transforms

        def __call__(self, input_scene):
            for t in self.transforms:
                input_scene = t(input_scene)
            return input_scene

    ReconstructionConfig = _config_class("GaussianSplatReconstructionConfig", RECONSTRUCTION_CONFIG_FIELDS)
    WriterConfig = _config_class("GaussianSplatReconstructionWriterConfig", WRITER_CONFIG_FIELDS)
    OptimizerConfig = _config_class("GaussianSplatOptimizerConfig", OPTIMIZER_CONFIG_FIELDS)
    MCMCConfig = _config_class("GaussianSplatOptimizerMCMCConfig", MCMC_EXTRA_FIELDS, bases=(OptimizerConfig,))

    class Writer:
        def __init__(self, run_name, save_path, exist_ok=False, config=WriterConfig()):  # noqa: B008 (wie fVDB)
            self.dir = Path(save_path) / run_name
            self.dir.mkdir(parents=True, exist_ok=exist_ok)
            self.config = config

        def log_metric(self, global_step, metric_name, metric_value):
            CALLS.setdefault("metrics", []).append((global_step, metric_name))

    class Runner:
        def __init__(self, scene, writer, config):
            self.writer, self.config, self.scene = writer, config, scene
            self.model = SimpleNamespace(num_gaussians=123456)

        @property
        def reconstruction_metadata(self):
            return {"normalization_transform": np.eye(4)}

        def optimize(self, show_progress=True, log_tag="reconstruct"):
            if oom:
                raise oom_error("CUDA out of memory")
            total = self.config.max_epochs * self.scene.num_images
            for step in range(0, total + 1, max(1, total // 20)):
                self.writer.log_metric(step, f"{log_tag}/loss", 0.1)
                self.writer.log_metric(step, f"{log_tag}/l1loss", 0.05)
            if self.writer.config.save_checkpoints:
                ckpt = self.writer.dir / "checkpoints" / f"{total:08d}" / "reconstruct_ckpt.pt"
                ckpt.parent.mkdir(parents=True, exist_ok=True)
                ckpt.write_bytes(b"ckpt")

        def save_ply(self, path):
            Path(path).write_bytes(b"ply\nformat binary_little_endian 1.0\nend_header\n")

    class Reconstruction:
        @classmethod
        def from_sfm_scene(cls, sfm_scene, writer=None, viz_scene=None, config=ReconstructionConfig(),  # noqa: B008
                           optimizer_config=OptimizerConfig(), use_every_n_as_val=-1, viz_update_interval_epochs=10,  # noqa: B008
                           log_interval_steps=10, device="cuda"):
            CALLS["config"] = config
            CALLS["optimizer_config"] = optimizer_config
            return Runner(sfm_scene, writer, config)

    rf.GaussianSplatOptimizerConfig = OptimizerConfig
    rf.GaussianSplatOptimizerMCMCConfig = MCMCConfig
    rf.GaussianSplatReconstruction = Reconstruction
    rf.GaussianSplatReconstructionConfig = ReconstructionConfig
    rf.GaussianSplatReconstructionWriter = Writer
    rf.GaussianSplatReconstructionWriterConfig = WriterConfig
    ss.SfmScene = SfmScene
    for cls in (Compose, DownsampleImages, FilterImagesWithLowPoints, NormalizeScene, PercentileFilterPoints):
        setattr(tf, cls.__name__, cls)
    frc.radiance_fields, frc.sfm_scene, frc.transforms = rf, ss, tf
    sys.modules.update({
        "torch": torch,
        "fvdb_reality_capture": frc,
        "fvdb_reality_capture.radiance_fields": rf,
        "fvdb_reality_capture.sfm_scene": ss,
        "fvdb_reality_capture.transforms": tf,
    })


def uninstall() -> None:
    for name in ["torch", "fvdb_reality_capture", "fvdb_reality_capture.radiance_fields",
                 "fvdb_reality_capture.sfm_scene", "fvdb_reality_capture.transforms"]:
        sys.modules.pop(name, None)
    CALLS.clear()
