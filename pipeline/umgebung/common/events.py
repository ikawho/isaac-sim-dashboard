"""Fortschrittsereignisse (Vertrag Abschnitt 5).

Jedes Ereignis ist eine JSON-Zeile. Es wird an <job>/progress.jsonl angehängt und auf stdout ausgegeben,
damit der Aufrufer (z. B. über CloudWatch Logs) den Fortschritt live verfolgen kann.
"""

from __future__ import annotations

import json
import signal
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path


@dataclass(frozen=True)
class Step:
    number: int
    key: str
    name: str
    weight: float


# Die vier Schritte für die Fortschrittsanzeige. Gewichte summieren sich zu 1.
STEPS: tuple[Step, ...] = (
    Step(1, "preprocess", "Aufnahmen vorbereiten", 0.10),
    Step(2, "colmap", "Kamerapositionen berechnen", 0.25),
    Step(3, "training", "Umgebung berechnen", 0.60),
    Step(4, "export", "Ergebnis exportieren", 0.05),
)
STEP_BY_KEY = {s.key: s for s in STEPS}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


class EventLog:
    """Schreibt Ereignisse nach progress.jsonl und stdout."""

    def __init__(self, path: Path, job_id: str | None, stage: str):
        self.path = path
        self.job_id = job_id
        self.stage = stage
        self._lock = threading.Lock()
        path.parent.mkdir(parents=True, exist_ok=True)

    def emit(self, event: str, **fields) -> dict:
        record = {"ts": utc_now(), "job_id": self.job_id, "stage": self.stage, "event": event}
        record.update({k: v for k, v in fields.items() if v is not None})
        line = json.dumps(record, ensure_ascii=False)
        with self._lock:
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
            sys.stdout.write(line + "\n")
            sys.stdout.flush()
        return record


class Progress:
    """Fortschritt eines Schritts (0..1) mit Umrechnung auf den Gesamtfortschritt und einfacher Restzeit."""

    MIN_INTERVAL_S = 2.0  # höchstens ein Ereignis alle 2 s
    MIN_DELTA = 0.01  # ... und nur bei mindestens 1 % Fortschritt oder neuer Meldung
    HEARTBEAT_S = 30.0  # spätestens alle 30 s ein Lebenszeichen

    def __init__(self, log: EventLog, step_key: str):
        self.log = log
        self.step = STEP_BY_KEY[step_key]
        self.started = time.monotonic()
        self._last_emit = 0.0
        self._last_fraction = -1.0
        self._last_message: str | None = None
        self.fraction = 0.0

    @property
    def overall(self) -> float:
        before = sum(s.weight for s in STEPS if s.number < self.step.number)
        return round(before + self.step.weight * self.fraction, 4)

    def _eta(self, fraction: float) -> int | None:
        elapsed = time.monotonic() - self.started
        if fraction < 0.03 or elapsed < 10:
            return None
        return int(elapsed * (1.0 - fraction) / fraction)

    def start(self, message: str | None = None) -> None:
        self.started = time.monotonic()
        self.fraction = 0.0
        self._emit("step_started", message, None)

    def update(self, fraction: float, message: str | None = None, eta_seconds: int | None = None, force: bool = False):
        fraction = min(max(float(fraction), 0.0), 1.0)
        self.fraction = max(self.fraction, fraction)  # Fortschritt läuft nie rückwärts
        if not force:
            since = time.monotonic() - self._last_emit
            if since < self.MIN_INTERVAL_S:
                return
            changed = (self.fraction - self._last_fraction) >= self.MIN_DELTA or message != self._last_message
            if not changed and since < self.HEARTBEAT_S:
                return
        self._emit("progress", message, eta_seconds if eta_seconds is not None else self._eta(self.fraction))

    def heartbeat(self) -> None:
        """Lebenszeichen ohne neuen Fortschritt (höchstens alle HEARTBEAT_S Sekunden ein Ereignis)."""
        self.update(self.fraction, self._last_message)

    def finish(self, message: str | None = None) -> None:
        self.fraction = 1.0
        self._emit("step_finished", message, 0)

    def _emit(self, event: str, message: str | None, eta: int | None) -> None:
        self._last_emit = time.monotonic()
        self._last_fraction = self.fraction
        self._last_message = message
        self.log.emit(
            event,
            step=self.step.number,
            step_key=self.step.key,
            step_name=self.step.name,
            step_progress=round(self.fraction, 4),
            progress=self.overall,
            message=message,
            eta_seconds=eta,
        )


class Heartbeat:
    """Ruft callback im Hintergrund alle interval Sekunden auf, solange der with-Block läuft.

        with Heartbeat(progress.heartbeat):
            lange_phase_ohne_rückmeldung()
    """

    def __init__(self, callback, interval: float = 20.0):
        self.callback = callback
        self.interval = interval
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def _run(self) -> None:
        # Abbruchsignale in diesem Thread sperren: Der Kernel stellt sie dann dem Hauptthread zu und
        # unterbricht dort das blockierende Lesen der Prozessausgabe (sonst verzögert sich der Abbruch).
        signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM, signal.SIGINT})
        while not self._stop.wait(self.interval):
            try:
                self.callback()
            except Exception:  # noqa: BLE001  Lebenszeichen darf den Lauf nie stören
                pass

    def __enter__(self) -> "Heartbeat":
        if self.callback is not None:
            self._thread = threading.Thread(target=self._run, daemon=True)
            self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self._stop.set()


class SubProgress:
    """Teilt einen Schritt in gewichtete Abschnitte auf (z. B. COLMAP: Extraktion, Matching, Mapping)."""

    def __init__(self, progress: Progress, parts: dict[str, float]):
        total = sum(parts.values())
        self.progress = progress
        self.parts = {k: v / total for k, v in parts.items()}
        self.offsets: dict[str, float] = {}
        acc = 0.0
        for key, weight in self.parts.items():
            self.offsets[key] = acc
            acc += weight

    def update(self, part: str, fraction: float, message: str | None = None, force: bool = False) -> None:
        fraction = min(max(fraction, 0.0), 1.0)
        self.progress.update(self.offsets[part] + self.parts[part] * fraction, message, force=force)
