"""Fehlerkatalog laut Vertrag (Abschnitt 6).

Kategorien:
  input      Fehler durch Aufnahmen oder Eingabe. Wiederholen hilft nicht, neue Aufnahmen schon.
  technical  Technischer Fehler. Ein erneuter Lauf kann helfen.
  cancelled  Vom Aufrufer abgebrochen (SIGTERM/SIGINT).

Exit-Codes der Container: 0 Erfolg, 1 technisch, 2 Eingabe, 3 abgebrochen.
"""

from __future__ import annotations

EXIT_OK = 0
EXIT_TECHNICAL = 1
EXIT_INPUT = 2
EXIT_CANCELLED = 3

# code: (kategorie, nachricht, hinweis)
CATALOG: dict[str, tuple[str, str, str | None]] = {
    # --- Eingabe / Aufnahmen ---
    "MANIFEST_MISSING": ("input", "input/manifest.json fehlt.", None),
    "MANIFEST_INVALID": ("input", "manifest.json entspricht nicht dem Vertrag: {details}", None),
    "MEDIA_MISSING": ("input", "Datei nicht gefunden: {path}", None),
    "MEDIA_UNSUPPORTED": ("input", "Dateiformat wird nicht unterstützt: {path}", "Erlaubt sind MP4/MOV/M4V/MKV sowie JPG/PNG/HEIC."),
    "MEDIA_UNREADABLE": ("input", "Datei kann nicht gelesen werden: {path}", "Datei erneut exportieren oder hochladen."),
    "MEDIA_CHECKSUM_MISMATCH": ("input", "Prüfsumme stimmt nicht: {path}", "Datei erneut hochladen."),
    "PANORAMA_NOT_EQUIRECTANGULAR": (
        "input",
        "360°-Datei ist kein equirektanguläres Panorama (Seitenverhältnis 2:1 erwartet): {path} ({width}×{height})",
        "In der Kamera-App als equirektanguläres 360°-Bild oder -Video exportieren (nicht Dual-Fisheye).",
    ),
    "RESOLUTION_TOO_LOW": ("input", "Auflösung zu gering: {path} ({width}×{height}, mindestens {minimum} px)", None),
    "VIDEO_TOO_SHORT": ("input", "Video zu kurz: {path} ({duration:.1f} s, mindestens {minimum:.0f} s)", None),
    "TOO_FEW_IMAGES": (
        "input",
        "Zu wenige verwertbare Bilder: {count} (mindestens {minimum}).",
        "Mehr Aufnahmen machen, langsamer bewegen und auf ausreichend Licht achten.",
    ),
    "SFM_NO_MODEL": (
        "input",
        "Aus den Aufnahmen konnten keine Kamerapositionen berechnet werden.",
        "Mehr Überlappung zwischen den Aufnahmen, strukturierte Flächen ins Bild nehmen, langsamer bewegen.",
    ),
    "SFM_TOO_FEW_REGISTERED": (
        "input",
        "Nur {registered} von {total} Bildern ({ratio:.0%}) konnten verortet werden.",
        "Die Aufnahmen überlappen zu wenig. Den Bereich lückenlos und langsam abgehen.",
    ),
    # --- Technisch ---
    "STAGE_INPUT_MISSING": ("technical", "Ergebnis der vorherigen Stufe fehlt: {path}", "Stufen in der Reihenfolge preprocess, colmap, fvdb ausführen."),
    "TOOL_FAILED": ("technical", "{tool} wurde mit Code {returncode} beendet.", "Protokoll unter logs/ prüfen."),
    "TOOL_MISSING": ("technical", "{tool} ist nicht installiert oder nicht im PATH.", None),
    "GPU_UNAVAILABLE": ("technical", "Keine CUDA-GPU verfügbar.", "Container mit GPU starten (docker run --gpus all)."),
    "GPU_OUT_OF_MEMORY": (
        "technical",
        "Der GPU-Speicher reicht nicht aus.",
        "Größere GPU wählen oder options.training.train_max_long_side verringern.",
    ),
    "TRAINING_FAILED": ("technical", "Training fehlgeschlagen: {details}", None),
    "INTERNAL_ERROR": ("technical", "Unerwarteter Fehler: {details}", "Protokoll unter logs/ prüfen."),
    # --- Abbruch ---
    "CANCELLED": ("cancelled", "Berechnung wurde abgebrochen.", None),
}


class PipelineError(Exception):
    """Fehler mit Code aus dem Katalog. Die Nachricht wird mit den Feldern formatiert."""

    def __init__(self, code: str, hint: str | None = None, **fields):
        category, template, default_hint = CATALOG[code]
        try:
            message = template.format(**fields)
        except (KeyError, IndexError, ValueError):
            message = template
        super().__init__(message)
        self.code = code
        self.category = category
        self.message = message
        self.hint = hint if hint is not None else default_hint
        self.fields = {k: v for k, v in fields.items() if isinstance(v, (str, int, float, bool)) or v is None}

    @property
    def exit_code(self) -> int:
        return {"input": EXIT_INPUT, "cancelled": EXIT_CANCELLED}.get(self.category, EXIT_TECHNICAL)

    def to_dict(self, stage: str) -> dict:
        return {
            "category": self.category,
            "code": self.code,
            "stage": stage,
            "message": self.message,
            "hint": self.hint,
            "details": self.fields,
        }


class Cancelled(BaseException):
    """Wird bei SIGTERM/SIGINT ausgelöst. BaseException, damit generische except-Blöcke sie nicht schlucken."""
