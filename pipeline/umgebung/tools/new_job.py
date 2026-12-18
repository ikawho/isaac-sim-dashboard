"""Job-Ordner aus einem Ordner mit Fotos und Videos anlegen (für lokale Tests).

    python -m umgebung.tools.new_job --source /data --job-dir /job --job-id test1 [--projection auto]

Kopiert alle unterstützten Dateien (auch aus Unterordnern) nach <job>/input/media/ und schreibt
<job>/input/manifest.json nach Vertrag Abschnitt 2. Bei --projection auto gilt eine Datei mit Seitenverhältnis
2:1 als 360°-Aufnahme (equirectangular), alles andere als normales Foto oder Video. Dateien, an denen die
Pipeline scheitern würde (unlesbar, zu klein, zu kurz), werden mit Begründung übersprungen.
Aufruf normalerweise über scripts/new_job.sh. Im Produktivbetrieb schreibt der Aufrufer das Manifest.
"""

from __future__ import annotations

import argparse
import re
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from jsonschema import Draft202012Validator

from .. import INPUT_CONTRACT
from ..common.config import load_defaults, load_schema
from ..common.errors import PipelineError
from ..common.util import link_or_copy, write_json
from ..preprocess.photos import probe_photo
from ..preprocess.validate import EQUIRECT_TOLERANCE, IMAGE_EXT, VIDEO_EXT
from ..preprocess.video import probe_video

RAW_360_EXT = {".insv", ".insp", ".360", ".osv"}  # Rohformate von 360°-Kameras
MAX_MEDIA = 2000


def find_media(source: Path) -> tuple[list[Path], list[Path]]:
    """Unterstützte Dateien und übrige Dateien. Versteckte Dateien und Ordner werden ignoriert."""
    media, other = [], []
    for path in sorted(source.rglob("*")):
        rel = path.relative_to(source)
        if any(part.startswith(".") for part in rel.parts) or not path.is_file():
            continue
        (media if path.suffix.lower() in IMAGE_EXT | VIDEO_EXT else other).append(path)
    return media, other


def target_name(rel: Path, used: set[str]) -> str:
    """Dateiname in input/media/: Unterordner werden mit '_' verbunden, Doppelte nummeriert."""
    name = "_".join(rel.parts)
    stem, suffix = Path(name).stem, Path(name).suffix
    candidate, n = name, 1
    while candidate.lower() in used:
        n += 1
        candidate = f"{stem}_{n}{suffix}"
    used.add(candidate.lower())
    return candidate


def safe_job_id(name: str) -> str:
    job_id = re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-.")[:128]
    return job_id or "job"


def classify(path: Path, projection: str, pre: dict) -> tuple[dict | None, str, str]:
    """(Manifest-Eintrag, Art, Beschreibung) oder (None, "", Grund zum Überspringen)."""
    kind = "video" if path.suffix.lower() in VIDEO_EXT else "image"
    try:
        info = probe_video(path) if kind == "video" else probe_photo(path)
    except PipelineError:
        return None, "", "nicht lesbar"
    w, h = info.width, info.height
    is_2to1 = abs(w / max(h, 1) - 2.0) <= 2.0 * EQUIRECT_TOLERANCE
    if projection == "auto":
        projection = "equirectangular" if is_2to1 else "perspective"
    art = ("360°-" if projection == "equirectangular" else "") + ("Video" if kind == "video" else "Foto")
    if projection == "equirectangular":
        if not is_2to1:
            return None, "", f"{w}x{h} ist kein 360°-Bild im Format 2:1"
        if w < int(pre["panorama"]["min_width"]):
            return None, "", f"{art} {w}x{h} zu klein (mindestens {pre['panorama']['min_width']} px breit)"
    elif max(w, h) < int(pre["min_long_side"]):
        return None, "", f"{art} {w}x{h} zu klein (lange Seite mindestens {pre['min_long_side']} px)"
    if kind == "video" and info.duration and info.duration < float(pre["min_video_seconds"]):
        return None, "", f"Video mit {info.duration:.1f} s zu kurz"
    text = f"{w}x{h}" + (f", {info.duration:.0f} s" if kind == "video" else "")
    return {"kind": kind, "projection": projection}, art, text


def build_job(source: Path, job_dir: Path, job_id: str, project_id: str = "lokal", projection: str = "auto",
              step_budget: int | None = None, source_name: str | None = None, out=sys.stdout) -> int:
    def say(text: str = "") -> None:
        print(text, file=out)

    source_name = source_name or source.name

    manifest_path = job_dir / "input" / "manifest.json"
    if manifest_path.exists():
        say(f"Abbruch: {job_id}/input/manifest.json existiert schon.")
        return 2
    pre = load_defaults()["preprocess"]
    files, other = find_media(source)

    accepted: list[tuple[Path, dict]] = []
    skipped: list[str] = []
    used: set[str] = set()
    groups: Counter = Counter()
    for path in files:
        rel = path.relative_to(source)
        entry, art, text = classify(path, projection, pre)
        if entry is None:
            skipped.append(f"{rel}: {text}")
            continue
        name = target_name(rel, used)
        accepted.append((path, {"path": f"media/{name}", **entry, "label": str(rel)[:256]}))
        # Videos einzeln zeigen, Fotos nach Art und Auflösung zusammenfassen
        groups[(art, text if entry["kind"] == "image" else f"{text}: {rel}")] += 1
    for path in other:
        hint = ("360°-Rohformat: in der Kamera-Software als 2:1-Video bzw. -Foto (MP4/JPG) exportieren"
                if path.suffix.lower() in RAW_360_EXT else "Format wird nicht unterstützt")
        skipped.append(f"{path.relative_to(source)}: {hint}")

    say(f"Datensatz {source_name}: {len(accepted)} verwendbare Dateien")
    for (art, text), n in sorted(groups.items()):
        say(f"  {art:<10} {text}" + (f"  ({n}x)" if n > 1 else ""))
    if skipped:
        say(f"Übersprungen ({len(skipped)}):")
        for line in skipped[:30]:
            say(f"  {line}")
        if len(skipped) > 30:
            say(f"  ... und {len(skipped) - 30} weitere")
    if not accepted:
        say(f"Abbruch: keine verwendbaren Fotos oder Videos (unterstützt: {', '.join(sorted(IMAGE_EXT | VIDEO_EXT))}).")
        return 2
    if len(accepted) > MAX_MEDIA:
        say(f"Abbruch: {len(accepted)} Dateien, erlaubt sind höchstens {MAX_MEDIA}.")
        return 2

    entries = [entry for _, entry in accepted]
    kinds = {(e["kind"], e["projection"]) for e in entries}
    manifest: dict = {
        "contract": INPUT_CONTRACT,
        "project_id": project_id,
        "job_id": job_id,
        "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "note": f"Angelegt mit new_job aus dem Ordner {source_name}"[:4000],
        "media": entries,
    }
    if any(p == "equirectangular" for _, p in kinds):
        manifest["capture_type"] = "360"
    elif kinds == {("video", "perspective")}:
        manifest["capture_type"] = "video"
    elif kinds == {("image", "perspective")}:
        manifest["capture_type"] = "photos"
    if step_budget is not None:
        manifest["options"] = {"training": {"step_budget": step_budget}}
    errors = list(Draft202012Validator(load_schema("manifest.schema.json")).iter_errors(manifest))
    if errors:
        say(f"Abbruch: Manifest ungültig: {errors[0].message}")
        return 2

    # Nur Fotos: die Pipeline braucht nach der Vorverarbeitung mindestens min_images Bilder
    if all(e["kind"] == "image" for e in entries):
        n_views = sum(6 if e["projection"] == "equirectangular" else 1 for e in entries)
        if n_views < int(pre["min_images"]):
            say(f"Warnung: nur {n_views} Bilder, die Pipeline braucht mindestens {pre['min_images']}.")

    media_dir = job_dir / "input" / "media"
    for path, entry in accepted:
        link_or_copy(path, media_dir / entry["path"][len("media/"):])
    write_json(manifest_path, manifest)
    say(f"Job {job_id} angelegt: {len(entries)} Dateien nach input/media/ kopiert, Manifest input/manifest.json.")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Job-Ordner aus einem Ordner mit Fotos/Videos anlegen")
    ap.add_argument("--source", type=Path, required=True, help="Ordner mit Fotos und Videos (wird nur gelesen)")
    ap.add_argument("--job-dir", type=Path, required=True, help="Job-Ordner (input/ wird angelegt)")
    ap.add_argument("--job-id", default=None, help="Standard: Name des Job-Ordners")
    ap.add_argument("--project-id", default="lokal")
    ap.add_argument("--projection", choices=["auto", "perspective", "equirectangular"], default="auto")
    ap.add_argument("--step-budget", type=int, default=None, help="Trainingsschritte begrenzen (Schnelltest)")
    ap.add_argument("--source-name", default=None, help="Anzeigename des Datensatz-Ordners")
    args = ap.parse_args(argv)
    if not args.source.is_dir():
        print(f"Abbruch: Ordner {args.source} nicht gefunden.")
        return 2
    job_id = safe_job_id(args.job_id or args.job_dir.resolve().name)
    return build_job(args.source, args.job_dir, job_id, args.project_id, args.projection, args.step_budget,
                     args.source_name)


if __name__ == "__main__":
    sys.exit(main())
