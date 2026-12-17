"""Build/runtime smoke test for headless engineering libraries."""
import argparse
import json
import math
import os
import sys
import tempfile
from importlib.metadata import version
from pathlib import Path

# Prevent GUI/matplotlib cache requirements on headless read-only containers.
os.environ.setdefault("MPLBACKEND", "Agg")


def check(output):
    import cadquery as cq
    import openvsp as vsp
    import numpy as np
    import scipy
    from pybemt.airfoil import load_airfoil
    from pybemt.solver import Solver

    output.mkdir(parents=True, exist_ok=True)
    body = cq.Workplane("XY").box(10, 20, 5)
    volume = body.val().Volume()
    if not math.isclose(volume, 1000.0, rel_tol=1e-8):
        raise RuntimeError("CadQuery solid volume check failed")
    cq.exporters.export(body, str(output / "cadquery-box.step"))
    cq.exporters.export(body, str(output / "cadquery-box.stl"))

    vsp.ClearVSPModel()
    geom = vsp.AddGeom("POD", "")
    if not geom:
        raise RuntimeError("OpenVSP failed to create geometry")
    vsp.Update()
    vsp.WriteVSPFile(str(output / "openvsp-pod.vsp3"), vsp.SET_ALL)
    vsp.ClearVSPModel()

    # Check that pyBEMT was installed with its bundled airfoil data
    # and that its interpolation runs with the pinned NumPy/SciPy stack.
    foil = load_airfoil("NACA_4412")
    coefficients = [float(foil.Cl(0.0)), float(foil.Cd(0.0))]
    if not all(math.isfinite(x) for x in coefficients):
        raise RuntimeError("pyBEMT interpolation check failed")
    for name in ("cadquery-box.step", "cadquery-box.stl", "openvsp-pod.vsp3"):
        if (output / name).stat().st_size <= 0:
            raise RuntimeError(f"Missing or empty output: {name}")
    return {
        "python": sys.version.split()[0], "cadquery": version("cadquery"),
        "openvsp": vsp.GetVSPVersion(), "pybemt": version("pybemt"),
        "numpy": np.__version__, "scipy": scipy.__version__,
        "checks": {"cadquery_export": True, "openvsp_geometry": True,
                   "pybemt_import_and_interpolation": True},
        "status": "passed",
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args()
    if args.output_dir is not None:
        result = check(args.output_dir.resolve())
    else:
        with tempfile.TemporaryDirectory(prefix="engineering-smoke-") as temp:
            result = check(Path(temp))
    if args.manifest is not None:
        args.manifest.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
