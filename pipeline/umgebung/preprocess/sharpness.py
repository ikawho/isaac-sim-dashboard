"""Schärfemaß und Unschärfefilter.

Maß: Varianz des Laplace-Operators auf einem Graustufenbild mit fester Kantenlänge
(measure_long_side). Die feste Größe macht Werte innerhalb einer Quelle vergleichbar.
"""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np


def sharpness(image_bgr: np.ndarray, measure_long_side: int = 1024, equirect_band: bool = False) -> float:
    """Varianz des Laplace-Operators. Höher = schärfer.

    equirect_band: bei 360°-Bildern nur das mittlere Band (Neigung -45°..+45°) bewerten.
    Pole sind stark verzerrt und enthalten oft Stativ oder Person.
    """
    img = image_bgr
    if equirect_band:
        h = img.shape[0]
        img = img[h // 4 : (3 * h) // 4]
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
    h, w = gray.shape[:2]
    # Beim Band die Breite normieren, sonst die längere Seite
    ref = w if equirect_band else max(h, w)
    if ref > measure_long_side:
        scale = measure_long_side / ref
        gray = cv2.resize(gray, (max(1, round(w * scale)), max(1, round(h * scale))), interpolation=cv2.INTER_AREA)
    return float(cv2.Laplacian(gray, cv2.CV_64F).var())


@dataclass
class BlurDecision:
    keep: list[bool]
    median: float
    threshold: float  # Median der lokalen Schwellen (für Berichte)


def blur_filter(
    scores: list[float],
    relative_threshold: float,
    absolute_min: float = 0.0,
    min_group_size: int = 5,
    enabled: bool = True,
    neighborhood: int = 5,
) -> BlurDecision:
    """Unscharfe Bilder einer Folge verwerfen.

    Ein Bild fällt weg, wenn seine Schärfe unter relative_threshold x Median seiner Nachbarn liegt
    (neighborhood Bilder davor und danach). Der lokale Vergleich ist wichtig: Die Schärfe hängt stark
    vom Bildinhalt ab (glatte Wand aus der Nähe vs. strukturierte Halle). Bewegungsunschärfe zeigt sich
    als Einbruch gegenüber den zeitlichen Nachbarn. Zusätzlich gilt das absolute Minimum absolute_min.
    Bei weniger als min_group_size Bildern wird nur das absolute Minimum angewendet.
    """
    if not scores:
        return BlurDecision([], 0.0, 0.0)
    arr = np.asarray(scores, dtype=np.float64)
    median = float(np.median(arr))
    if not enabled:
        return BlurDecision([True] * len(arr), median, 0.0)
    thresholds = np.full(len(arr), float(absolute_min))
    if len(arr) >= min_group_size:
        k = max(1, int(neighborhood))
        for i in range(len(arr)):
            local = np.median(arr[max(0, i - k) : i + k + 1])
            thresholds[i] = max(thresholds[i], relative_threshold * local)
    keep = [bool(s >= t) for s, t in zip(arr, thresholds)]
    return BlurDecision(keep, median, float(np.median(thresholds)))
