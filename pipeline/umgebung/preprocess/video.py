"""Einzelbilder aus Videos gewinnen.

Verfahren (Vertrag 3.1): Das Video wird in gleich lange Zeitfenster geteilt (select_fps Fenster pro
Sekunde, höchstens max_frames). Aus jedem Fenster werden candidates_per_window Kandidaten dekodiert und
das schärfste behalten. So bleibt die zeitliche Abdeckung gleichmäßig und verwackelte Bilder fallen weg.

Dekodiert wird mit ffmpeg (Pipe, rohe BGR-Bilder). ffmpeg berücksichtigt die Rotations-Metadaten von
Smartphone-Videos automatisch. HDR-Videos (HLG/PQ, z. B. iPhone) werden auf SDR tonemapped.
"""

from __future__ import annotations

import json
import logging
import math
import subprocess
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import Callable

import cv2
import numpy as np

from ..common.errors import PipelineError
from ..common.proc import terminate
from .sharpness import sharpness

log = logging.getLogger(__name__)

HDR_TRANSFERS = {"smpte2084", "arib-std-b67"}
TONEMAP_CHAIN = (
    "zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,"
    "tonemap=tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv,format=yuv420p"
)


@dataclass
class VideoInfo:
    path: Path
    width: int  # wie angezeigt, also nach Rotation
    height: int
    duration: float
    fps: float | None
    codec: str
    rotation: int
    hdr: bool


@dataclass
class FrameRecord:
    name: str
    t: float | None  # Zeitpunkt im Video (s), bei Fotos None
    score: float
    files: list[Path] = field(default_factory=list)
    media: str | None = None  # Quelldatei relativ zu input/


def _fraction(value: str | None) -> float | None:
    try:
        f = float(Fraction(value)) if value else 0.0
        return f if f > 0 else None
    except (ValueError, ZeroDivisionError):
        return None


def probe_video(path: Path) -> VideoInfo:
    cmd = ["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", "-show_format", str(path)]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise PipelineError("MEDIA_UNREADABLE", path=path.name)
    data = json.loads(proc.stdout or "{}")
    streams = [s for s in data.get("streams", []) if s.get("codec_type") == "video"]
    # Vorschaubilder (attached pictures) ignorieren
    streams = [s for s in streams if not s.get("disposition", {}).get("attached_pic")]
    if not streams:
        raise PipelineError("MEDIA_UNREADABLE", path=path.name)
    s = streams[0]
    rotation = 0
    for sd in s.get("side_data_list", []) or []:
        if "rotation" in sd:
            rotation = int(round(float(sd["rotation"])))
    if not rotation and "rotate" in (s.get("tags") or {}):
        rotation = int(s["tags"]["rotate"])
    width, height = int(s.get("width") or 0), int(s.get("height") or 0)
    if abs(rotation) % 180 == 90:
        width, height = height, width
    duration = float(s.get("duration") or data.get("format", {}).get("duration") or 0.0)
    fps = _fraction(s.get("avg_frame_rate")) or _fraction(s.get("r_frame_rate"))
    return VideoInfo(
        path=path,
        width=width,
        height=height,
        duration=duration,
        fps=fps,
        codec=str(s.get("codec_name")),
        rotation=rotation,
        hdr=s.get("color_transfer") in HDR_TRANSFERS,
    )


def _fit(width: int, height: int, max_side: int) -> tuple[int, int]:
    scale = min(1.0, max_side / max(width, height))
    w = max(2, int(round(width * scale / 2)) * 2)
    h = max(2, int(round(height * scale / 2)) * 2)
    return w, h


def _first_frame_size(path: Path, prefix_filters: list[str]) -> tuple[int, int] | None:
    """Erstes Bild mit denselben Vorfiltern dekodieren und die tatsächliche Größe messen
    (deckt Rotation und Filterfehler ab, z. B. fehlendes zscale)."""
    vf = ",".join(prefix_filters + ["format=bgr24"])
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-i", str(path), "-map", "0:v:0",
           "-frames:v", "1", "-vf", vf, "-f", "image2pipe", "-vcodec", "png", "pipe:1"]
    proc = subprocess.run(cmd, capture_output=True)
    if proc.returncode != 0 or not proc.stdout:
        return None
    img = cv2.imdecode(np.frombuffer(proc.stdout, np.uint8), cv2.IMREAD_COLOR)
    return None if img is None else (img.shape[1], img.shape[0])


def extract_sharp_frames(
    info: VideoInfo,
    *,
    select_fps: float,
    candidates_per_window: int,
    max_frames: int,
    max_side: int,
    tonemap_hdr: bool,
    measure_long_side: int,
    equirect: bool,
    write_frame: Callable[[str, np.ndarray], list[Path]],
    on_progress: Callable[[float], None] | None = None,
    warn: Callable[[str, str], None] | None = None,
) -> list[FrameRecord]:
    """Schärfstes Bild je Zeitfenster auswählen und über write_frame speichern."""
    duration = info.duration if info.duration > 0 else 0.0
    if duration > 0:
        n_windows = int(min(max_frames, max(1, math.ceil(duration * select_fps))))
        window_len = duration / n_windows
    else:  # Dauer unbekannt: feste Fenster, Abbruch nach max_frames
        n_windows, window_len = max_frames, 1.0 / select_fps
    cand_fps = candidates_per_window / window_len
    if info.fps:
        cand_fps = min(cand_fps, info.fps)

    prefix: list[str] = []
    if info.hdr and tonemap_hdr:
        prefix.append(TONEMAP_CHAIN)
    size = _first_frame_size(info.path, prefix)
    if size is None and prefix:
        if warn:
            warn("HDR_TONEMAP_UNAVAILABLE", f"{info.path.name}: HDR-Video ohne Tonemapping verarbeitet, Farben wirken flau.")
        prefix = []
        size = _first_frame_size(info.path, prefix)
    if size is None:
        raise PipelineError("MEDIA_UNREADABLE", path=info.path.name)
    out_w, out_h = _fit(size[0], size[1], max_side)
    if equirect and out_w != 2 * out_h:
        out_h = out_w // 2  # 2:1 erzwingen (Rundung)

    vf = ",".join(prefix + [f"fps={cand_fps:.6f}", f"scale={out_w}:{out_h}:flags=area", "format=bgr24"])
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-i", str(info.path), "-map", "0:v:0",
           "-an", "-sn", "-dn", "-vf", vf, "-f", "rawvideo", "-pix_fmt", "bgr24", "pipe:1"]
    log.info("Dekodiere %s: %dx%d, %.2f Kandidaten/s, %d Fenster", info.path.name, out_w, out_h, cand_fps, n_windows)

    frame_bytes = out_w * out_h * 3
    expected = max(1.0, (duration or n_windows * window_len) * cand_fps)
    records: list[FrameRecord] = []
    best: tuple[float, np.ndarray, float] | None = None  # (score, frame, t)
    current_window = -1
    k = 0
    buf = bytearray(frame_bytes)
    view = memoryview(buf)

    def flush(window: int) -> None:
        nonlocal best
        if best is None:
            return
        score, frame, t = best
        name = f"f{window:06d}"
        records.append(FrameRecord(name=name, t=round(t, 3), score=round(score, 3), files=write_frame(name, frame)))
        best = None

    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    stopped_early = False
    try:
        assert proc.stdout is not None
        while True:
            got = 0
            while got < frame_bytes:
                n = proc.stdout.readinto(view[got:])
                if not n:
                    break
                got += n
            if got < frame_bytes:
                break
            t = k / cand_fps
            window = min(int(t / window_len), n_windows - 1)
            if duration <= 0 and int(t / window_len) >= max_frames:
                stopped_early = True
                break
            if window != current_window:
                flush(current_window)
                current_window = window
            frame = np.frombuffer(buf, np.uint8).reshape(out_h, out_w, 3)
            score = sharpness(frame, measure_long_side, equirect_band=equirect)
            if best is None or score > best[0]:
                best = (score, frame.copy(), t)
            k += 1
            if on_progress and k % 10 == 0:
                on_progress(min(1.0, k / expected))
        flush(current_window)
        if stopped_early:
            terminate(proc, timeout=5)
        else:
            try:
                proc.wait(timeout=60)
            except subprocess.TimeoutExpired:
                terminate(proc, timeout=5)
    except BaseException:
        terminate(proc, timeout=5)
        raise
    stderr = proc.stderr.read().decode("utf-8", "replace") if proc.stderr else ""
    if proc.returncode != 0 and not stopped_early:
        log.warning("ffmpeg (%s): %s", proc.returncode, stderr[-2000:])
        if not records:
            raise PipelineError("MEDIA_UNREADABLE", path=info.path.name)
        if warn:
            warn("VIDEO_DECODE_INCOMPLETE", f"{info.path.name}: Video wurde nicht vollständig dekodiert ({len(records)} Bilder).")
    if on_progress:
        on_progress(1.0)
    return records
