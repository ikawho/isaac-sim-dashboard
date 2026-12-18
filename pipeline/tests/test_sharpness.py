import cv2
import numpy as np

from umgebung.preprocess.sharpness import blur_filter, sharpness


def _textured(seed=0, size=(480, 640)):
    rng = np.random.default_rng(seed)
    img = rng.integers(0, 255, (*size, 3), dtype=np.uint8)
    return cv2.GaussianBlur(img, (0, 0), 1.0)


def test_blur_lowers_score():
    img = _textured()
    blurred = cv2.GaussianBlur(img, (0, 0), 4.0)
    assert sharpness(blurred) < 0.3 * sharpness(img)


def test_local_filter_rejects_dips_not_content_changes():
    # Inhalt wechselt von detailreich (1000) zu glatt (100); Bild 3 ist ein verwackelter Einbruch.
    scores = [1000, 980, 1010, 150, 990, 1005, 100, 110, 95, 105, 98, 102]
    decision = blur_filter(scores, relative_threshold=0.4, min_group_size=5, neighborhood=2)
    assert decision.keep[3] is False  # Einbruch gegenüber den Nachbarn
    assert all(decision.keep[i] for i in range(6, 12))  # glatter Abschnitt bleibt erhalten


def test_small_groups_only_use_absolute_minimum():
    decision = blur_filter([500, 20, 480], relative_threshold=0.4, absolute_min=10, min_group_size=5)
    assert decision.keep == [True, True, True]


def test_disabled_keeps_everything():
    assert blur_filter([1, 2, 3, 1000, 5], 0.9, enabled=False).keep == [True] * 5
