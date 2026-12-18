"""Externe Programme (COLMAP, ffmpeg) mit Protokoll, Zeilen-Callback und sauberem Abbruch starten."""

from __future__ import annotations

import logging
import shlex
import subprocess
import sys
from collections import deque
from pathlib import Path
from typing import Callable, Sequence

from .errors import PipelineError
from .events import Heartbeat

log = logging.getLogger(__name__)


def run_tool(
    cmd: Sequence[str],
    log_path: Path,
    on_line: Callable[[str], None] | None = None,
    tool: str | None = None,
    check: bool = True,
    echo: bool = True,
    cwd: Path | None = None,
    heartbeat: Callable[[], None] | None = None,
    heartbeat_s: float = 20.0,
) -> int:
    """Startet cmd, schreibt stdout+stderr zeilenweise ins Protokoll und ruft on_line je Zeile auf.

    heartbeat wird während der Laufzeit alle heartbeat_s Sekunden aufgerufen (Lebenszeichen für lange
    Phasen ohne Ausgabe). Bei Abbruch (Cancelled, KeyboardInterrupt) wird der Kindprozess beendet und
    die Ausnahme weitergereicht.
    """
    tool = tool or Path(cmd[0]).name
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log.info("Starte: %s", shlex.join(str(c) for c in cmd))
    tail: deque[str] = deque(maxlen=30)
    with Heartbeat(heartbeat, heartbeat_s):
        return _run(cmd, log_path, on_line, tool, check, echo, cwd, tail)


def _run(cmd, log_path, on_line, tool, check, echo, cwd, tail) -> int:
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(f"\n$ {shlex.join(str(c) for c in cmd)}\n")
        fh.flush()
        proc = subprocess.Popen(
            [str(c) for c in cmd],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            bufsize=1,
            cwd=str(cwd) if cwd else None,
        )
        try:
            assert proc.stdout is not None
            for line in proc.stdout:
                fh.write(line)
                tail.append(line.rstrip())
                if echo:
                    sys.stderr.write(line)
                if on_line is not None:
                    on_line(line)
            returncode = proc.wait()
        except BaseException:
            terminate(proc)
            raise
    if check and returncode != 0:
        log.error("%s fehlgeschlagen (Code %s). Letzte Zeilen:\n%s", tool, returncode, "\n".join(tail))
        raise PipelineError("TOOL_FAILED", tool=tool, returncode=returncode)
    return returncode


def terminate(proc: subprocess.Popen, timeout: float = 5.0) -> None:
    """Kindprozess beenden: SIGTERM, nach timeout ein zweites SIGTERM (COLMAP bricht dann sofort ab),
    nach weiterem timeout SIGKILL. Bleibt unter den 30 s, die z. B. AWS Batch/ECS vor SIGKILL lässt."""
    for _ in range(2):
        if proc.poll() is not None:
            return
        proc.terminate()
        try:
            proc.wait(timeout=timeout)
            return
        except subprocess.TimeoutExpired:
            continue
    proc.kill()
    proc.wait()
