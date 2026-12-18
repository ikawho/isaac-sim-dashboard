"""Synthetische Testszene: texturierter Raum mit Objekten, gerendert per Raycasting.

Erzeugt Perspektiv-Videos, 360°-Fotos und 360°-Videos mit bekannter Geometrie, damit sich
Vorverarbeitung und COLMAP ohne echte Aufnahmen Ende-zu-Ende prüfen lassen.
Weltkoordinaten: X rechts, Y vorne, Z oben (Meter).
"""

from __future__ import annotations

import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

PX_PER_M = 260


@dataclass
class Face:
    p0: np.ndarray
    e1: np.ndarray
    e2: np.ndarray
    texture: np.ndarray


def _texture(width_m: float, height_m: float, rng: np.random.Generator) -> np.ndarray:
    w, h = max(64, int(width_m * PX_PER_M)), max(64, int(height_m * PX_PER_M))
    base = rng.integers(40, 220, (max(2, h // 40), max(2, w // 40), 3), dtype=np.uint8)
    tex = cv2.resize(base, (w, h), interpolation=cv2.INTER_CUBIC)
    for _ in range(int(w * h / 900)):
        color = tuple(int(c) for c in rng.integers(0, 255, 3))
        kind = rng.integers(0, 4)
        x, y = int(rng.integers(0, w)), int(rng.integers(0, h))
        s = int(rng.integers(4, 28))
        if kind == 0:
            cv2.rectangle(tex, (x, y), (x + s, y + int(rng.integers(4, 28))), color, -1)
        elif kind == 1:
            cv2.circle(tex, (x, y), s // 2, color, -1)
        elif kind == 2:
            cv2.line(tex, (x, y), (x + int(rng.integers(-40, 40)), y + int(rng.integers(-40, 40))), color, 2)
        else:
            txt = "".join(chr(int(c)) for c in rng.integers(65, 90, 3))
            cv2.putText(tex, txt, (x, y), cv2.FONT_HERSHEY_SIMPLEX, 0.4 + rng.random(), color, 1, cv2.LINE_AA)
    return cv2.GaussianBlur(tex, (0, 0), 0.7)


class Scene:
    def __init__(self, seed: int = 0):
        rng = np.random.default_rng(seed)
        self.faces: list[Face] = []
        # Raum (Innenflächen)
        self._box((-3.0, -2.5, 0.0), (3.0, 2.5, 2.8), rng)
        # Objekte: Tisch, Schrank, Säule, Kiste
        self._box((-0.8, -0.5, 0.0), (0.8, 0.5, 0.8), rng)
        self._box((2.2, 1.2, 0.0), (2.9, 2.3, 1.8), rng)
        self._box((-2.0, -1.9, 0.0), (-1.6, -1.5, 2.8), rng)
        self._box((-2.6, 1.0, 0.0), (-1.8, 1.8, 0.6), rng)

    def _box(self, lo, hi, rng) -> None:
        x0, y0, z0 = lo
        x1, y1, z1 = hi
        corners = [
            ((x0, y0, z0), (x1 - x0, 0, 0), (0, y1 - y0, 0)),  # unten
            ((x0, y0, z1), (x1 - x0, 0, 0), (0, y1 - y0, 0)),  # oben
            ((x0, y0, z0), (x1 - x0, 0, 0), (0, 0, z1 - z0)),  # vorne/hinten
            ((x0, y1, z0), (x1 - x0, 0, 0), (0, 0, z1 - z0)),
            ((x0, y0, z0), (0, y1 - y0, 0), (0, 0, z1 - z0)),  # links/rechts
            ((x1, y0, z0), (0, y1 - y0, 0), (0, 0, z1 - z0)),
        ]
        for p0, e1, e2 in corners:
            e1, e2 = np.array(e1, float), np.array(e2, float)
            self.faces.append(Face(np.array(p0, float), e1, e2, _texture(np.linalg.norm(e1), np.linalg.norm(e2), rng)))

    def shade(self, origin: np.ndarray, dirs: np.ndarray) -> np.ndarray:
        """dirs: (N,3) Weltstrahlen ab origin. Liefert (N,3) uint8 BGR."""
        n = dirs.shape[0]
        best_t = np.full(n, np.inf)
        best_face = np.full(n, -1)
        best_ab = np.zeros((n, 2), np.float32)
        for k, f in enumerate(self.faces):
            normal = np.cross(f.e1, f.e2)
            denom = dirs @ normal
            with np.errstate(divide="ignore", invalid="ignore"):
                t = ((f.p0 - origin) @ normal) / denom
            valid = (t > 1e-6) & (t < best_t) & np.isfinite(t)
            if not valid.any():
                continue
            idx = np.nonzero(valid)[0]
            p = origin + dirs[idx] * t[idx, None]
            a = (p - f.p0) @ f.e1 / (f.e1 @ f.e1)
            b = (p - f.p0) @ f.e2 / (f.e2 @ f.e2)
            inside = (a >= 0) & (a <= 1) & (b >= 0) & (b <= 1)
            idx = idx[inside]
            best_t[idx] = t[idx]
            best_face[idx] = k
            best_ab[idx] = np.stack([a[inside], b[inside]], 1)
        out = np.zeros((n, 3), np.uint8)
        for k, f in enumerate(self.faces):
            idx = np.nonzero(best_face == k)[0]
            if idx.size == 0:
                continue
            th, tw = f.texture.shape[:2]
            m, cols = idx.size, 1024
            rows = -(-m // cols)
            pad = rows * cols - m
            mx = np.pad((best_ab[idx, 0] * (tw - 1)).astype(np.float32), (0, pad)).reshape(rows, cols)
            my = np.pad(((1 - best_ab[idx, 1]) * (th - 1)).astype(np.float32), (0, pad)).reshape(rows, cols)
            sampled = cv2.remap(f.texture, mx, my, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
            out[idx] = sampled.reshape(-1, 3)[:m]
        return out


def camera_frame(yaw_deg: float, pitch_deg: float = 0.0) -> np.ndarray:
    """Spalten: rechts, unten, vorne (Kamerakonvention x rechts, y unten, z vorne)."""
    psi, th = np.deg2rad(yaw_deg), np.deg2rad(pitch_deg)
    fwd = np.array([np.cos(th) * np.sin(psi), np.cos(th) * np.cos(psi), np.sin(th)])
    right = np.array([np.cos(psi), -np.sin(psi), 0.0])
    down = np.cross(fwd, right)
    return np.stack([right, down, fwd], axis=1)


def render_pinhole(scene: Scene, pos, yaw_deg, pitch_deg, width=960, height=540, hfov_deg=70.0) -> np.ndarray:
    f = width / 2 / np.tan(np.deg2rad(hfov_deg) / 2)
    u, v = np.meshgrid(np.arange(width) + 0.5, np.arange(height) + 0.5)
    rays = np.stack([(u - width / 2) / f, (v - height / 2) / f, np.ones_like(u)], -1).reshape(-1, 3)
    rays /= np.linalg.norm(rays, axis=1, keepdims=True)
    world = rays @ camera_frame(yaw_deg, pitch_deg).T
    return scene.shade(np.asarray(pos, float), world).reshape(height, width, 3)


def render_equirect(scene: Scene, pos, heading_deg=0.0, width=1600) -> np.ndarray:
    height = width // 2
    u, v = np.meshgrid(np.arange(width) + 0.5, np.arange(height) + 0.5)
    yaw = u / width * 2 * np.pi - np.pi
    pitch = np.pi / 2 - v / height * np.pi
    rays = np.stack([np.cos(pitch) * np.sin(yaw), -np.sin(pitch), np.cos(pitch) * np.cos(yaw)], -1).reshape(-1, 3)
    world = rays @ camera_frame(heading_deg, 0.0).T
    return scene.shade(np.asarray(pos, float), world).reshape(height, width, 3)


def encode_video(frames: list[np.ndarray], path: Path, fps: float, extra_args: list[str] | None = None) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        for i, fr in enumerate(frames):
            cv2.imwrite(str(Path(tmp) / f"{i:05d}.png"), fr)
        cmd = ["ffmpeg", "-y", "-loglevel", "error", "-framerate", str(fps), "-i", str(Path(tmp) / "%05d.png"),
               "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "16", *(extra_args or []), str(path)]
        subprocess.run(cmd, check=True)


def motion_blur(img: np.ndarray, length: int = 15) -> np.ndarray:
    kernel = np.zeros((length, length), np.float32)
    kernel[length // 2, :] = 1.0 / length
    return cv2.filter2D(img, -1, kernel)


def path_positions(n: int, radius_x=1.7, radius_y=1.3, z=1.5, turns=1.0, look="inward") -> list[tuple[np.ndarray, float]]:
    """Rundgang um den Tisch: Position und Gier-Winkel (Grad, 0 = +Y).

    look="inward": Blick zur Raummitte (typisch für einen Rundgang um eine Anlage), leicht pendelnd.
    """
    out = []
    for i in range(n):
        a = 2 * np.pi * turns * i / n
        pos = np.array([radius_x * np.sin(a), -radius_y * np.cos(a), z])
        base = -np.rad2deg(a) if look == "inward" else np.rad2deg(a) + 180.0
        out.append((pos, base + 25 * np.sin(3 * a)))
    return out
