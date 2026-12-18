"""Stufe colmap: Kamerapositionen berechnen (Vertrag Abschnitt 3.5).

Ablauf:
  1. Merkmale: ein Lauf von feature_extractor je Kamera (Bildliste aus sources.json, single_camera)
     - Perspektivquelle: Modell OPENCV, Intrinsik wird verfeinert
     - 360°-Ansicht (z. B. s02_front): SIMPLE_PINHOLE (Masken nur bei Überlappung, also Bildwinkel > 90°)
  2. rig_configurator: Ansichten über ihr Namenspräfix (s02_front_ …) als Rig, bekannte Rotationen und Brennweite
  3. Matching: exhaustive bis exhaustive_max_images Bilder, darüber sequential mit Schleifenerkennung
  4. Mapping: incremental (Standard) oder global (ab global_mapper_min_images Bildern)
  5. Größtes Teilmodell wählen, Verortungsquote prüfen
  6. Ausrichten: +Z = oben (aus Kamerahaltung geschätzt), Ursprung = Median der Punkte (model_transformer)
  7. image_undistorter -> output/dataset (images/ als ein Ordner + sparse/), dazu sparse_points.ply (model_converter)
     und cameras.json

Alle Dateien schreibt das COLMAP-Programm des Containers (gepinnter Snapshot 4.2.0.dev0, siehe
docker/colmap.Dockerfile). pycolmap 4.2.0 liest nur; Datei- und Datenbankformat sind identisch.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import sqlite3
import subprocess
from pathlib import Path

import numpy as np
import pycolmap

from .. import __version__
from ..common.errors import PipelineError
from ..common.events import SubProgress
from ..common.naming import view_prefix
from ..common.proc import run_tool
from ..common.stage import StageContext, run_stage
from ..common.util import read_json, reset_dir, write_json
from .model import cameras_json, load_models, transform_deviation, up_alignment, write_sim3d

log = logging.getLogger(__name__)

COLMAP = os.environ.get("COLMAP_BIN", "colmap")
VOCAB_TREE = Path(os.environ.get("COLMAP_VOCAB_TREE", "/opt/colmap/vocab_tree_faiss_flickr100K_words256K.bin"))

RE_EXTRACT = re.compile(r"Processed file \[(\d+)/(\d+)\]")
RE_BLOCK = re.compile(r"Processing block \[(\d+)/(\d+), (\d+)/(\d+)\]")
RE_IMAGE = re.compile(r"Processing image \[(\d+)/(\d+)\]")
RE_REGISTER = re.compile(r"num_reg_frames=(\d+)")
RE_UNDISTORT = re.compile(r"Undistorting image \[(\d+)/(\d+)\]")


def parse_build_info(text: str) -> tuple[str, str | None, bool]:
    """Version, Commit und CUDA aus der Kopfzeile von `colmap help`, z. B.
    'COLMAP 4.2.0.dev0 (Commit fff58c7 on 2026-07-23 with CUDA)'."""
    version = re.search(r"COLMAP (\d+\.\d+\S*)", text)
    commit = re.search(r"Commit ([0-9a-fA-F]{7,40})\b", text)
    return (version.group(1) if version else "unbekannt"), (commit.group(1) if commit else None), ("with CUDA" in text)


def build_info() -> tuple[str, str | None, bool]:
    try:
        proc = subprocess.run([COLMAP, "help"], capture_output=True, text=True, timeout=60)
    except FileNotFoundError as exc:
        raise PipelineError("TOOL_MISSING", tool=COLMAP) from exc
    return parse_build_info(proc.stdout + proc.stderr)


def database_counts(db: Path) -> tuple[int, int]:
    """Anzahl Bilder und Frames in der COLMAP-Datenbank, nur lesend (unabhängig von der pycolmap-Version)."""
    con = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True)
    try:
        images = con.execute("SELECT COUNT(*) FROM images").fetchone()[0]
        frames = con.execute("SELECT COUNT(*) FROM frames").fetchone()[0]
    finally:
        con.close()
    return int(images), int(frames)


def gpu_available() -> bool:
    if shutil.which("nvidia-smi"):
        proc = subprocess.run(["nvidia-smi", "-L"], capture_output=True, text=True)
        return proc.returncode == 0 and "GPU" in proc.stdout
    return Path("/dev/nvidia0").exists()


def load_cameras(job) -> list[dict]:
    """Kameras aus work/preprocess/sources.json, je mit Bildliste (Perspektivquelle oder 360°-Ansicht)."""
    if not job.sources.exists():
        raise PipelineError("STAGE_INPUT_MISSING", path=str(job.sources.relative_to(job.root)))
    cameras = read_json(job.sources).get("cameras") or []
    for cam in cameras:
        if not (job.pre / cam["list"]).exists():
            raise PipelineError("STAGE_INPUT_MISSING", path=f"work/preprocess/{cam['list']}")
    return cameras


def colmap_stage(ctx: StageContext) -> None:
    job, cfg = ctx.job, ctx.config["colmap"]
    cameras = load_cameras(job)

    version, commit, has_cuda = build_info()
    use_gpu = bool(cfg["use_gpu"]) if cfg["use_gpu"] != "auto" else (has_cuda and gpu_available())
    if cfg["use_gpu"] is True and not has_cuda:
        ctx.warn("COLMAP_WITHOUT_CUDA", "COLMAP wurde ohne CUDA gebaut, Merkmale werden auf der CPU berechnet.")
        use_gpu = False
    elif cfg["use_gpu"] == "auto" and has_cuda and not use_gpu:
        ctx.warn("COLMAP_NO_GPU", "Keine GPU gefunden, COLMAP rechnet auf der CPU (deutlich langsamer).")
    ctx.versions.update({"pipeline": __version__, "colmap": version, "colmap_commit": commit, "pycolmap": pycolmap.__version__})
    gpu = "1" if use_gpu else "0"
    log.info("COLMAP %s (Commit %s), CUDA im Build: %s, GPU wird genutzt: %s", version, commit or "?", has_cuda, use_gpu)

    n_persp = sum(int(c["images"]) for c in cameras if c["projection"] == "perspective")
    n_pano = sum(int(c["images"]) for c in cameras if c["projection"] == "equirectangular")
    n_images = n_persp + n_pano
    has_rigs = job.rig_config.exists() and n_pano > 0
    only_virtual = n_pano > 0 and n_persp == 0  # nur synthetische Lochkameras -> Intrinsik ist exakt
    if n_images == 0:
        raise PipelineError("STAGE_INPUT_MISSING", path="work/preprocess/images")

    progress = ctx.progress("colmap")
    progress.start("Merkmale werden erkannt")
    sub = SubProgress(progress, {"extract": 0.25, "match": 0.35, "map": 0.35, "undistort": 0.05})
    work = reset_dir(job.colmap)
    db = work / "database.db"
    log_file = job.logs / "colmap_tools.log"
    images = job.pre_images

    # --- 1) Merkmale ---------------------------------------------------------------------------------
    done = {"n": 0}

    def on_extract(line: str) -> None:
        if m := RE_EXTRACT.search(line):
            sub.update("extract", (done["n"] + int(m.group(1))) / n_images, "Merkmale werden erkannt")

    # Alle Bilder liegen in einem Ordner. Jede Kamera (Perspektivquelle oder 360°-Ansicht) wird in einem eigenen
    # Durchgang mit single_camera eingelesen, damit ihre Bilder genau eine gemeinsame COLMAP-Kamera bekommen.
    base_extract = [
        COLMAP, "feature_extractor",
        "--database_path", db,
        "--image_path", images,
        "--ImageReader.single_camera", "1",
        "--FeatureExtraction.use_gpu", gpu,
        "--SiftExtraction.max_num_features", str(cfg["max_num_features"]),
    ]
    # Masken gibt es nur bei überlappenden Ansichten (Bildwinkel > 90°), beim Würfel mit 90° nicht.
    masks = ["--ImageReader.mask_path", job.pre_masks] if job.pre_masks.is_dir() else []
    for cam in cameras:
        if not int(cam["images"]):
            continue
        if cam["projection"] == "perspective":
            model_args = ["--ImageReader.camera_model", cfg["camera_model"]]
        else:
            model_args = ["--ImageReader.camera_model", "SIMPLE_PINHOLE", *masks]
        run_tool(base_extract + ["--image_list_path", job.pre / cam["list"], *model_args],
                 log_file, on_extract, tool="colmap feature_extractor", heartbeat=progress.heartbeat)
        done["n"] += int(cam["images"])
    if has_rigs:
        run_tool([COLMAP, "rig_configurator", "--database_path", db, "--rig_config_path", job.rig_config],
                 log_file, tool="colmap rig_configurator", heartbeat=progress.heartbeat)

    n_db_images, n_frames = database_counts(db)
    if n_db_images < n_images:
        ctx.warn("IMAGES_SKIPPED", f"{n_images - n_db_images} Bilder konnten nicht gelesen werden.")

    # --- 2) Matching ---------------------------------------------------------------------------------
    matcher = cfg["matcher"]
    if matcher == "auto":
        matcher = "exhaustive" if n_images <= int(cfg["exhaustive_max_images"]) else "sequential"
    match_args = ["--database_path", db, "--FeatureMatching.use_gpu", gpu]
    if has_rigs:
        # Würfelseiten eines Panoramas überlappen nicht -> nicht gegeneinander matchen,
        # Geometrieprüfung mit den bekannten Rig-Rotationen.
        match_args += ["--FeatureMatching.rig_verification", "1", "--FeatureMatching.skip_image_pairs_in_same_frame", "1"]

    def on_match(line: str) -> None:
        if m := RE_BLOCK.search(line):
            a, b, c, d = map(int, m.groups())
            sub.update("match", ((a - 1) * d + c) / (b * d), "Bilder werden verglichen")
        elif m := RE_IMAGE.search(line):
            sub.update("match", int(m.group(1)) / int(m.group(2)), "Bilder werden verglichen")

    if matcher == "exhaustive":
        run_tool([COLMAP, "exhaustive_matcher", *match_args], log_file, on_match, tool="colmap exhaustive_matcher", heartbeat=progress.heartbeat)
    else:
        seq = ["--SequentialMatching.overlap", str(cfg["sequential_overlap"]), "--SequentialMatching.quadratic_overlap", "1"]
        loop = bool(cfg["loop_detection"])
        if loop and VOCAB_TREE.exists():
            seq += ["--SequentialMatching.loop_detection", "1", "--SequentialMatching.vocab_tree_path", VOCAB_TREE]
        elif loop:
            ctx.warn("NO_VOCAB_TREE", f"Vokabelbaum fehlt ({VOCAB_TREE}), COLMAP lädt ihn bei Bedarf selbst herunter.")
            seq += ["--SequentialMatching.loop_detection", "1"]
        run_tool([COLMAP, "sequential_matcher", *match_args, *seq], log_file, on_match, tool="colmap sequential_matcher", heartbeat=progress.heartbeat)

    # --- 3) Mapping ----------------------------------------------------------------------------------
    mapper = cfg["mapper"]
    if mapper == "auto":
        mapper = "global" if n_images >= int(cfg["global_mapper_min_images"]) else "incremental"
    sparse = work / "sparse"
    sparse.mkdir()

    def on_map(line: str) -> None:
        if m := RE_REGISTER.search(line):
            sub.update("map", int(m.group(1)) / max(n_frames, 1), "Kamerapositionen werden berechnet")

    sub.update("map", 0.0, "Kamerapositionen werden berechnet", force=True)
    if mapper == "incremental":
        args = [COLMAP, "mapper", "--database_path", db, "--image_path", images, "--output_path", sparse]
        if has_rigs:
            args += ["--Mapper.ba_refine_sensor_from_rig", "0"]
        if only_virtual:
            args += ["--Mapper.ba_refine_focal_length", "0", "--Mapper.ba_refine_principal_point", "0",
                     "--Mapper.ba_refine_extra_params", "0"]
        run_tool(args, log_file, on_map, tool="colmap mapper", heartbeat=progress.heartbeat)
    else:
        args = [COLMAP, "global_mapper", "--database_path", db, "--image_path", images, "--output_path", sparse]
        if has_rigs:
            args += ["--GlobalMapper.refine_sensor_from_rig", "0"]
        if only_virtual:
            args += ["--GlobalMapper.ba_refine_focal_length", "0", "--GlobalMapper.ba_refine_principal_point", "0",
                     "--GlobalMapper.ba_refine_extra_params", "0"]
        run_tool(args, log_file, tool="colmap global_mapper", heartbeat=progress.heartbeat)
    sub.update("map", 1.0, "Kamerapositionen berechnet", force=True)

    # --- 4) Bestes Teilmodell ------------------------------------------------------------------------
    models = load_models(sparse)
    if not models or models[0][1].num_reg_images() == 0:
        raise PipelineError("SFM_NO_MODEL")
    best_dir, rec = models[0]
    registered = rec.num_reg_images()
    ratio = registered / max(n_db_images, 1)
    log.info("Modell %s: %d von %d Bildern verortet (%.0f %%), %d Punkte", best_dir.name, registered, n_db_images,
             100 * ratio, rec.num_points3D())
    if registered < int(cfg["min_registered_images"]) or ratio < float(cfg["min_registered_ratio"]):
        raise PipelineError("SFM_TOO_FEW_REGISTERED", registered=registered, total=n_db_images, ratio=ratio)
    if ratio < float(cfg["warn_registered_ratio"]):
        ctx.warn("LOW_REGISTRATION", f"Nur {ratio:.0%} der Bilder wurden verortet. Lücken in der Umgebung sind möglich.")
    if len(models) > 1 and models[1][1].num_reg_images() >= 0.1 * n_db_images:
        ctx.warn("MULTIPLE_MODELS", f"Die Aufnahme zerfällt in {len(models)} Teile. Verwendet wird nur der größte Teil.")

    # --- 5) Ausrichten -------------------------------------------------------------------------------
    # Würfelseiten mit Neigung (oben/unten) zählen nicht für die Oben-Richtung (Bild-Oben liegt waagerecht).
    sources = read_json(job.sources).get("sources", [])
    tilted = tuple(
        view_prefix(src["id"], view["id"])
        for src in sources
        for view in (src.get("panorama") or {}).get("views", [])
        if abs(float(view["pitch_deg"])) > 1e-6
    )
    transform = up_alignment(rec, tilted) if cfg["align_up"] else np.eye(4)
    transform_file = work / "aligned_from_colmap.txt"
    write_sim3d(transform_file, transform)
    aligned = work / "aligned"
    aligned.mkdir()
    run_tool([COLMAP, "model_transformer", "--input_path", best_dir, "--output_path", aligned,
              "--transform_path", transform_file], log_file, tool="colmap model_transformer", heartbeat=progress.heartbeat)
    deviation = transform_deviation(rec, pycolmap.Reconstruction(str(aligned)), transform)
    if not deviation < 1e-6:
        raise PipelineError("INTERNAL_ERROR", details=f"Ausrichtung durch colmap model_transformer weicht ab ({deviation:.3g}).")

    # --- 6) Entzerren -> output/dataset --------------------------------------------------------------
    job.output.mkdir(parents=True, exist_ok=True)
    reset_dir(job.dataset)

    def on_undistort(line: str) -> None:
        if m := RE_UNDISTORT.search(line):
            sub.update("undistort", int(m.group(1)) / int(m.group(2)), "Bilder werden entzerrt")

    run_tool([COLMAP, "image_undistorter", "--image_path", images, "--input_path", aligned,
              "--output_path", job.dataset, "--output_type", "COLMAP"], log_file, on_undistort, tool="colmap image_undistorter", heartbeat=progress.heartbeat)
    shutil.rmtree(job.dataset / "stereo", ignore_errors=True)
    for script in job.dataset.glob("run-colmap-*.sh"):
        script.unlink()
    undistorted = pycolmap.Reconstruction(str(job.dataset / "sparse"))

    # --- 7) Zusatzartefakte und Kennzahlen -----------------------------------------------------------
    run_tool([COLMAP, "model_converter", "--input_path", job.dataset / "sparse", "--output_path", job.sparse_ply,
              "--output_type", "PLY"], log_file, tool="colmap model_converter", heartbeat=progress.heartbeat)
    coord = {
        "handedness": "right",
        "up_axis": "+z" if cfg["align_up"] else "unknown",
        "up_source": "camera_orientation" if cfg["align_up"] else "none",
        "origin": "median_sparse_points" if cfg["align_up"] else "colmap",
        "units": "arbitrary",
        "metric_scale": False,
        "transform_from_colmap": np.round(transform, 10).tolist(),
    }
    write_json(job.cameras_json, {"coordinate_system": coord, "pixel_convention": "colmap", "cameras": cameras_json(undistorted)})
    ctx.details["coordinate_system"] = coord
    ctx.details["model_dir"] = str(best_dir.relative_to(job.root))
    ctx.details["sources"] = sources
    ctx.metrics.update({
        "sfm_images": n_db_images,
        "registered_images": registered,
        "registered_ratio": round(ratio, 4),
        "sparse_points": undistorted.num_points3D(),
        "mean_reprojection_error_px": round(float(rec.compute_mean_reprojection_error()), 4),
        "mean_track_length": round(float(rec.compute_mean_track_length()), 3),
        "sfm_models": len(models),
        "matcher": matcher,
        "mapper": mapper,
        "colmap_gpu": use_gpu,
    })
    progress.finish(f"{registered} von {n_db_images} Bildern verortet")


def main(argv: list[str] | None = None) -> int:
    return run_stage("colmap", colmap_stage, argv)
