"""Ordnerstruktur eines Jobs. Alle Stufen arbeiten auf demselben Job-Ordner.

<job>/
  input/manifest.json, input/media/...      vom Aufrufer (nur lesen)
  work/preprocess|colmap|fvdb/              Zwischenstände
  output/                                   Ergebnisse für den Aufrufer
  logs/                                     Protokolle je Stufe
  progress.jsonl                            Fortschrittsereignisse
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class JobDir:
    root: Path

    # Eingang
    @property
    def input(self) -> Path:
        return self.root / "input"

    @property
    def manifest(self) -> Path:
        return self.input / "manifest.json"

    # Zwischenstände
    @property
    def work(self) -> Path:
        return self.root / "work"

    @property
    def pre(self) -> Path:
        return self.work / "preprocess"

    @property
    def pre_images(self) -> Path:
        return self.pre / "images"

    @property
    def pre_masks(self) -> Path:
        return self.pre / "masks"

    @property
    def rig_config(self) -> Path:
        return self.pre / "rig_config.json"

    @property
    def sources(self) -> Path:
        return self.pre / "sources.json"

    @property
    def colmap(self) -> Path:
        return self.work / "colmap"

    @property
    def fvdb(self) -> Path:
        return self.work / "fvdb"

    # Ausgang
    @property
    def output(self) -> Path:
        return self.root / "output"

    @property
    def dataset(self) -> Path:
        return self.output / "dataset"

    @property
    def scene_ply(self) -> Path:
        return self.output / "scene.ply"

    @property
    def sparse_ply(self) -> Path:
        return self.output / "sparse_points.ply"

    @property
    def cameras_json(self) -> Path:
        return self.output / "cameras.json"

    @property
    def reports(self) -> Path:
        return self.output / "reports"

    def report(self, stage: str) -> Path:
        return self.reports / f"{stage}.json"

    @property
    def result(self) -> Path:
        return self.output / "result.json"

    # Laufzeit
    @property
    def logs(self) -> Path:
        return self.root / "logs"

    @property
    def progress(self) -> Path:
        return self.root / "progress.jsonl"
