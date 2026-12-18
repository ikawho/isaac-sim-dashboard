#!/usr/bin/env python3
"""Converts the pipeline's Gaussian splat (scene.ply) into a USD file that Isaac Sim 6 opens directly.

    python ply_to_usd.py scene.ply scene.usd

The USD file holds one prim /World/Scene of the OpenUSD type ParticleField3DGaussianSplat (OpenUSD 26.03+),
which Omniverse RTX renders natively. Input format: pipeline/vertrag/VERTRAG.md, section 4.2 and 4.3:
binary PLY, element "vertex" with x y z, opacity (logit), scale_0..2 (log), rot_0..3 (quaternion w x y z),
f_dc_0..2 and f_rest_* (spherical harmonics, channel by channel). +Z is up; the unit is arbitrary.
Properties are read by name, so their order doesn't matter, and other elements after "vertex" (fVDB writes
its metadata there) are ignored. The conversion follows OpenUSD's example converter
extras/imaging/examples/hdParticleField/py3dgsPlyToUsd.py.

Exit code 0 on success, 1 with a short message on stderr if the file can't be converted.
"""
import os
import sys

import numpy as np
from pxr import Gf, Usd, UsdGeom, UsdVol, Vt

PLY_TYPES = {"char": "i1", "int8": "i1", "uchar": "u1", "uint8": "u1", "short": "i2", "int16": "i2",
             "ushort": "u2", "uint16": "u2", "int": "i4", "int32": "i4", "uint": "u4", "uint32": "u4",
             "float": "f4", "float32": "f4", "double": "f8", "float64": "f8"}
SH_DEGREE = {0: 0, 9: 1, 24: 2, 45: 3}      # number of f_rest_* properties -> SH degree
EXTENT_LIMIT = 50000.0                      # as the OpenUSD converter: one stray splat must not blow up the bounds


class ConvertError(Exception):
    pass


def read_vertices(path):
    """The "vertex" element of a binary PLY as a numpy structured array (read-only memory map)."""
    with open(path, "rb") as f:
        if f.readline().strip() != b"ply":
            raise ConvertError("not a PLY file")
        fmt, elements = None, []            # elements: [name, count, [(prop, dtype)], has_list]
        while True:
            line = f.readline()
            if not line:
                raise ConvertError("PLY header has no end_header")
            words = line.decode("ascii", "replace").split()
            if not words or words[0] in ("comment", "obj_info"):
                continue
            if words[0] == "end_header":
                break
            if words[0] == "format":
                fmt = words[1]
            elif words[0] == "element":
                elements.append([words[1], int(words[2]), [], False])
            elif words[0] == "property" and elements:
                if words[1] == "list":
                    elements[-1][3] = True
                elif words[1] in PLY_TYPES:
                    elements[-1][2].append((words[2], PLY_TYPES[words[1]]))
                else:
                    raise ConvertError(f"unknown PLY type {words[1]}")
        header_end = f.tell()
    if fmt not in ("binary_little_endian", "binary_big_endian"):
        raise ConvertError(f"PLY format {fmt} is not supported (binary PLY expected)")
    order = "<" if fmt == "binary_little_endian" else ">"
    offset = header_end
    for name, count, props, has_list in elements:
        dtype = np.dtype([(p, order + t) for p, t in props])
        if name == "vertex":
            if has_list:
                raise ConvertError("the vertex element has list properties")
            if count == 0:
                raise ConvertError("the PLY file contains no splats")
            if os.path.getsize(path) < offset + count * dtype.itemsize:
                raise ConvertError("the PLY file is truncated")
            return np.memmap(path, dtype=dtype, mode="r", offset=offset, shape=(count,))
        if has_list:
            raise ConvertError(f"element {name} before vertex has list properties")
        offset += count * dtype.itemsize
    raise ConvertError("the PLY file has no vertex element")


def columns(v, names):
    missing = [n for n in names if n not in v.dtype.names]
    if missing:
        raise ConvertError("missing PLY properties: " + ", ".join(missing))
    return np.stack([np.asarray(v[n], dtype=np.float32) for n in names], axis=1)


def convert(ply_path, usd_path):
    """Writes usd_path and returns the number of splats."""
    v = read_vertices(ply_path)
    n = len(v)
    rest = sorted((p for p in v.dtype.names if p.startswith("f_rest_")), key=lambda p: int(p[7:]))
    if len(rest) not in SH_DEGREE:
        raise ConvertError(f"unexpected number of SH coefficients ({len(rest)} f_rest properties)")
    degree = SH_DEGREE[len(rest)]

    positions = columns(v, ["x", "y", "z"])
    if not np.isfinite(positions).all():
        raise ConvertError("the PLY file contains invalid positions")
    with np.errstate(over="ignore"):
        opacities = 1.0 / (1.0 + np.exp(-columns(v, ["opacity"])[:, 0]))
        scales = np.exp(columns(v, ["scale_0", "scale_1", "scale_2"]))
    wxyz = columns(v, ["rot_0", "rot_1", "rot_2", "rot_3"])
    norm = np.linalg.norm(wxyz, axis=1, keepdims=True)
    wxyz = np.where(norm > 0, wxyz / np.where(norm > 0, norm, 1), np.array([1, 0, 0, 0], np.float32))
    xyzw = np.ascontiguousarray(wxyz[:, [1, 2, 3, 0]])      # GfQuatf's memory layout: imaginary, then real
    # SH: per splat (degree+1)^2 RGB coefficients, DC first. f_rest holds all red, then green, then blue.
    k = len(rest) // 3
    sh = np.empty((n, k + 1, 3), dtype=np.float32)
    sh[:, 0, :] = columns(v, ["f_dc_0", "f_dc_1", "f_dc_2"])
    if k:
        sh[:, 1:, :] = columns(v, rest).reshape(n, 3, k).transpose(0, 2, 1)

    tmp = os.path.join(os.path.dirname(os.path.abspath(usd_path)), ".partial-" + os.path.basename(usd_path))
    if os.path.exists(tmp):
        os.remove(tmp)
    stage = Usd.Stage.CreateNew(tmp)
    UsdGeom.SetStageUpAxis(stage, UsdGeom.Tokens.z)
    UsdGeom.SetStageMetersPerUnit(stage, 1.0)
    stage.GetRootLayer().comment = f"Gaussian splat converted from {os.path.basename(ply_path)} ({n} splats)"
    world = UsdGeom.Xform.Define(stage, "/World")
    stage.SetDefaultPrim(world.GetPrim())
    gs = UsdVol.ParticleField3DGaussianSplat.Define(stage, "/World/Scene")
    gs.CreatePositionsAttr(Vt.Vec3fArray.FromNumpy(positions))
    gs.CreateOrientationsAttr(Vt.QuatfArray.FromNumpy(xyzw))
    gs.CreateScalesAttr(Vt.Vec3fArray.FromNumpy(np.ascontiguousarray(scales)))
    gs.CreateOpacitiesAttr(Vt.FloatArray.FromNumpy(np.ascontiguousarray(opacities)))
    gs.CreateRadianceSphericalHarmonicsDegreeAttr(degree)
    coeffs = gs.CreateRadianceSphericalHarmonicsCoefficientsAttr(Vt.Vec3fArray.FromNumpy(sh.reshape(-1, 3)))
    primvar = UsdGeom.Primvar(coeffs)
    primvar.SetElementSize(k + 1)
    primvar.SetInterpolation(UsdGeom.Tokens.vertex)
    lo = np.clip(positions.min(axis=0), -EXTENT_LIMIT, EXTENT_LIMIT)
    hi = np.clip(positions.max(axis=0), -EXTENT_LIMIT, EXTENT_LIMIT)
    gs.CreateExtentAttr(Vt.Vec3fArray([Gf.Vec3f(*map(float, lo)), Gf.Vec3f(*map(float, hi))]))
    stage.GetRootLayer().Save()
    del stage
    os.replace(tmp, usd_path)
    return n


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 2:
        print("usage: ply_to_usd.py <in.ply> <out.usd>", file=sys.stderr)
        return 2
    try:
        n = convert(argv[0], argv[1])
    except (ConvertError, OSError, ValueError) as exc:
        print(f"USD conversion failed: {exc}", file=sys.stderr)
        return 1
    print(f"Wrote {argv[1]} ({n} splats)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
