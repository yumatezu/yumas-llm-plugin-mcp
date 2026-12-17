"""Build/runtime checks for independently installed headless engineering libraries."""
import argparse
import json
import math
import os
import sys
import tempfile
from importlib.metadata import version
from pathlib import Path

os.environ.setdefault("MPLBACKEND", "Agg")


def require_outputs(output, names):
    for name in names:
        if (output / name).stat().st_size <= 0:
            raise RuntimeError(f"Missing or empty output: {name}")


def check_cadquery(output):
    import cadquery as cq

    body = cq.Workplane("XY").box(10, 20, 5)
    volume = body.val().Volume()
    if not math.isclose(volume, 1000.0, rel_tol=1e-8):
        raise RuntimeError("CadQuery solid volume check failed")
    cq.exporters.export(body, str(output / "cadquery-box.step"))
    cq.exporters.export(body, str(output / "cadquery-box.stl"))
    require_outputs(output, ("cadquery-box.step", "cadquery-box.stl"))
    return {"cadquery": version("cadquery"),
            "checks": {"cadquery_export": True}}


def check_openvsp(output):
    import openvsp as vsp
    import numpy as np
    import scipy
    from pybemt.airfoil import load_airfoil
    from pybemt.solver import Solver

    vsp.ClearVSPModel()
    geom = vsp.AddGeom("POD", "")
    if not geom:
        raise RuntimeError("OpenVSP failed to create geometry")
    vsp.Update()
    vsp.WriteVSPFile(str(output / "openvsp-pod.vsp3"), vsp.SET_ALL)
    vsp.ClearVSPModel()
    require_outputs(output, ("openvsp-pod.vsp3",))

    foil = load_airfoil("NACA_4412")
    coefficients = [float(foil.Cl(0.0)), float(foil.Cd(0.0))]
    if not all(math.isfinite(x) for x in coefficients):
        raise RuntimeError("pyBEMT interpolation check failed")
    return {"openvsp": vsp.GetVSPVersion(), "pybemt": version("pybemt"),
            "numpy": np.__version__, "scipy": scipy.__version__,
            "checks": {"openvsp_geometry": True,
                       "pybemt_import_and_interpolation": True}}


def check(component, output):
    output.mkdir(parents=True, exist_ok=True)
    result = (check_cadquery if component == "cadquery" else check_openvsp)(output)
    return {"component": component, "python": sys.version.split()[0],
            **result, "status": "passed"}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--component", required=True, choices=("openvsp", "cadquery"))
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args()
    if args.output_dir is not None:
        result = check(args.component, args.output_dir.resolve())
    else:
        with tempfile.TemporaryDirectory(prefix="engineering-smoke-") as temp:
            result = check(args.component, Path(temp))
    if args.manifest is not None:
        args.manifest.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
