"""Tests for ply_to_usd.py with a small synthetic splat PLY (needs numpy and usd-core).

    pip install -r convert/requirements.txt pytest && pytest convert
"""
import math
import os
import sys

import numpy as np
import pytest
from pxr import Usd, UsdGeom, UsdVol

sys.path.insert(0, os.path.dirname(__file__))
import ply_to_usd  # noqa: E402

N = 4


def write_ply(path, n=N, rest=45, fmt="binary_little_endian", extra=True, shuffle=False):
    """A PLY like fVDB writes it: vertex element first, then a metadata element (ignored by the converter)."""
    names = ["x", "y", "z", "opacity", "scale_0", "scale_1", "scale_2", "rot_0", "rot_1", "rot_2", "rot_3",
             "f_dc_0", "f_dc_1", "f_dc_2"] + [f"f_rest_{i}" for i in range(rest)]
    if shuffle:
        names = names[::-1]
    order = "<" if fmt == "binary_little_endian" else ">"
    data = np.zeros(n, dtype=[(p, order + "f4") for p in names])
    for i in range(n):
        data["x"][i], data["y"][i], data["z"][i] = i, 2 * i, -i
        data["opacity"][i] = [-2.0, 0.0, 2.0, 50.0][i % 4]
        data["scale_0"][i], data["scale_1"][i], data["scale_2"][i] = 0.0, math.log(2), math.log(0.5)
        data["rot_0"][i], data["rot_1"][i], data["rot_2"][i], data["rot_3"][i] = 2.0, 0.0, 0.0, 0.0  # w x y z
        data["f_dc_0"][i], data["f_dc_1"][i], data["f_dc_2"][i] = 0.1, 0.2, 0.3
        for j in range(rest):
            data[f"f_rest_{j}"][i] = j        # channel-major: red 0..14, green 15..29, blue 30..44
    data["rot_0"][1], data["rot_3"][1] = 0.0, 3.0  # 180° about z, not normalised
    header = ["ply", f"format {fmt} 1.0", "comment written by a test", f"element vertex {n}"]
    header += [f"property float {p}" for p in names]
    if extra:
        header += ["element meta 2", "property uchar a", "property list uchar int b"]
    header += ["end_header"]
    with open(path, "wb") as f:
        f.write(("\n".join(header) + "\n").encode())
        f.write(data.tobytes())
        if extra:
            f.write(b"\x01\x02\x05\x00\x00\x00\x06\x00\x00\x00" * 2)
    return data


def convert(tmp_path, **kw):
    ply, usd = tmp_path / "scene.ply", tmp_path / "scene.usd"
    write_ply(ply, **kw)
    assert ply_to_usd.main([str(ply), str(usd)]) == 0
    stage = Usd.Stage.Open(str(usd))
    return stage, UsdVol.ParticleField3DGaussianSplat(stage.GetPrimAtPath("/World/Scene"))


def test_prim_and_stage(tmp_path):
    stage, gs = convert(tmp_path)
    assert gs.GetPrim().GetTypeName() == "ParticleField3DGaussianSplat"
    assert UsdGeom.GetStageUpAxis(stage) == UsdGeom.Tokens.z
    assert UsdGeom.GetStageMetersPerUnit(stage) == 1.0
    assert stage.GetDefaultPrim().GetPath() == "/World"
    assert list(gs.GetPositionsAttr().Get()[2]) == [2, 4, -2]
    lo, hi = gs.GetExtentAttr().Get()
    assert list(lo) == [0, 0, -3] and list(hi) == [3, 6, 0]
    assert not os.path.exists(tmp_path / ".partial-scene.usd")


def test_values(tmp_path):
    _, gs = convert(tmp_path)
    op = list(gs.GetOpacitiesAttr().Get())
    assert op[0] == pytest.approx(1 / (1 + math.exp(2)), rel=1e-5)
    assert op[1] == pytest.approx(0.5) and op[3] == pytest.approx(1.0)
    assert list(gs.GetScalesAttr().Get()[0]) == pytest.approx([1.0, 2.0, 0.5], rel=1e-5)
    q0, q1 = gs.GetOrientationsAttr().Get()[0], gs.GetOrientationsAttr().Get()[1]
    assert q0.GetReal() == pytest.approx(1.0) and list(q0.GetImaginary()) == pytest.approx([0, 0, 0])
    assert q1.GetReal() == pytest.approx(0.0) and list(q1.GetImaginary()) == pytest.approx([0, 0, 1])


def test_spherical_harmonics(tmp_path):
    _, gs = convert(tmp_path)
    assert gs.GetRadianceSphericalHarmonicsDegreeAttr().Get() == 3
    attr = gs.GetRadianceSphericalHarmonicsCoefficientsAttr()
    pv = UsdGeom.Primvar(attr)
    assert pv.GetElementSize() == 16 and pv.GetInterpolation() == UsdGeom.Tokens.vertex
    sh = attr.Get()
    assert len(sh) == N * 16
    assert list(sh[0]) == pytest.approx([0.1, 0.2, 0.3])      # DC first, unchanged
    assert list(sh[1]) == [0, 15, 30]                         # 1st rest coefficient of red, green, blue
    assert list(sh[15]) == [14, 29, 44]
    assert list(sh[16]) == pytest.approx([0.1, 0.2, 0.3])     # next splat


def test_lower_degree_property_order_and_big_endian(tmp_path):
    _, gs = convert(tmp_path, rest=9, fmt="binary_big_endian", extra=False, shuffle=True)
    assert gs.GetRadianceSphericalHarmonicsDegreeAttr().Get() == 1
    sh = gs.GetRadianceSphericalHarmonicsCoefficientsAttr().Get()
    assert len(sh) == N * 4 and list(sh[1]) == [0, 3, 6] and list(sh[3]) == [2, 5, 8]
    assert list(gs.GetPositionsAttr().Get()[3]) == [3, 6, -3]


@pytest.mark.parametrize("change, message", [
    (lambda p: p.write_bytes(b"not a ply"), "not a PLY"),
    (lambda p: p.write_bytes(p.read_bytes().replace(b"binary_little_endian", b"ascii")), "not supported"),
    (lambda p: p.write_bytes(p.read_bytes()[:-60]), "truncated"),
    (lambda p: p.write_bytes(p.read_bytes().replace(b"property float opacity\n", b"")), None),
])
def test_bad_input(tmp_path, capsys, change, message):
    ply = tmp_path / "scene.ply"
    write_ply(ply, extra=False)
    change(ply)
    assert ply_to_usd.main([str(ply), str(tmp_path / "scene.usd")]) == 1
    err = capsys.readouterr().err
    assert err.startswith("USD conversion failed")
    if message:
        assert message in err
    assert not os.path.exists(tmp_path / "scene.usd")
