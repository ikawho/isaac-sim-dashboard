"""Trainingsplan für fVDB Reality Capture (ohne fVDB-Import, daher ohne GPU testbar).

fVDB rechnet in Epochen (ein Durchlauf über alle Bilder). Der Standard (200 Epochen, Verdichtung bis
Epoche 100) ist auf Datensätze mit 100 bis 300 Bildern abgestimmt. Bei großen Datensätzen (z. B. 360°-Videos
mit 5 Ansichten je Position) wächst die Rechenzeit linear mit der Bildzahl. step_budget begrenzt deshalb die
Schritte. Alle epochenbasierten Zeitpunkte werden im selben Verhältnis skaliert, damit Verdichtung und
Feinschliff ihren Anteil am Training behalten.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

# Standardwerte von fvdb_reality_capture.radiance_fields.GaussianSplatReconstructionConfig (Version 0.4.0, unverändert in 0.7.0)
FVDB_MAX_EPOCHS = 200
FVDB_REFINE_START_EPOCH = 3
FVDB_REFINE_STOP_EPOCH = 100
FVDB_REFINE_EVERY_EPOCH = 0.65
FVDB_SH_EVERY_EPOCH = 5


@dataclass(frozen=True)
class TrainingPlan:
    num_images: int
    source_long_side: int
    image_downsample_factor: int
    train_long_side: int
    max_epochs: int
    total_steps: int
    refine_start_epoch: int
    refine_stop_epoch: int
    refine_every_epoch: float
    increase_sh_degree_every_epoch: int
    budget_applied: bool

    def to_dict(self) -> dict:
        return asdict(self)


def downsample_factor(long_side: int, train_max_long_side: int) -> int:
    """Ganzzahliger Faktor, damit die Trainingsauflösung nahe train_max_long_side liegt."""
    return max(1, int(round(long_side / max(1, train_max_long_side))))


def plan_training(num_images: int, long_side: int, cfg: dict) -> TrainingPlan:
    if num_images <= 0:
        raise ValueError("Keine Bilder für das Training")
    factor = downsample_factor(long_side, int(cfg["train_max_long_side"]))
    epochs = int(cfg["max_epochs"])
    budget = int(cfg.get("step_budget") or 0)
    budget_applied = False
    if budget and num_images * epochs > budget:
        epochs = max(int(cfg["min_epochs"]), budget // num_images)
        budget_applied = epochs < int(cfg["max_epochs"])
    s = epochs / FVDB_MAX_EPOCHS
    refine_start = max(1, round(FVDB_REFINE_START_EPOCH * s))
    refine_stop = max(refine_start + 1, round(FVDB_REFINE_STOP_EPOCH * s))
    return TrainingPlan(
        num_images=num_images,
        source_long_side=int(long_side),
        image_downsample_factor=factor,
        train_long_side=int(long_side // factor),
        max_epochs=epochs,
        total_steps=epochs * num_images,  # batch_size 1
        refine_start_epoch=refine_start,
        refine_stop_epoch=min(refine_stop, epochs),
        refine_every_epoch=max(0.02, round(FVDB_REFINE_EVERY_EPOCH * s, 4)),
        increase_sh_degree_every_epoch=max(1, round(FVDB_SH_EVERY_EPOCH * s)),
        budget_applied=budget_applied,
    )
