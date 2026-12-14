# SPDX-License-Identifier: AGPL-3.0-or-later
"""Compare steady-state YAML scenarios and numeric variants without editing the sources."""

import argparse
import base64
import csv
import io
import math
from copy import deepcopy
from itertools import product
from pathlib import Path

import yaml
from jinja2 import Environment, FileSystemLoader, StrictUndefined
from matplotlib.colors import to_hex

from backend.core.batch_simulator import get_nested_value, set_nested_value
from backend.core.declarative_geometry import DeclarativeGeometry
from backend.core.geometry import MaterialID
from backend.core.simulation_engine import solve_scenario


def parse_variations(specs):
    """Allow short variable names as well as numeric dotted paths in the source."""
    variations = {}
    for spec in specs:
        name, _, raw = spec.partition("=")
        path = name if "." in name else f"variables.{name}"
        if not name or path in variations:
            raise ValueError(f"Missing or repeated parameter in {spec!r}")
        try:
            values = [float(item) for item in raw.split(",")]
        except ValueError as exc:
            raise ValueError(f"Expected name=number,number in {spec!r}") from exc
        if not all(map(math.isfinite, values)) or len(set(values)) != len(values):
            raise ValueError(f"Use distinct finite values for {name}")
        variations[path] = values
    return variations


def _model_inputs(geom):
    """Ignore descriptions, unused variables and reference-only changes."""
    shapes = [(s.material_id, s.lambda_w_mk, [(p.x, p.y) for p in s.points])
              for s in geom.get_regions()]
    return (geom.model.canvas, geom.model.boundary_conditions, geom.model.refinement_zones, shapes)


def _prepare(cfg):
    geom = DeclarativeGeometry(cfg, strict=True)
    if geom.model.transient.enabled:
        raise ValueError("Comparison requires steady-state scenarios")
    canvas = geom.get_canvas_config()
    if not all(math.isfinite(v) and v > 0 for v in
               (canvas.width_mm, canvas.height_mm, canvas.default_dx_mm)):
        raise ValueError("Canvas dimensions and grid spacing must be finite and positive")
    for shape in geom.get_regions():
        if shape.lambda_w_mk is not None and not (0 < shape.lambda_w_mk < math.inf):
            raise ValueError(f"Invalid conductivity for {shape.name}")
    return geom


def variants(source, variations):
    """Expand a Cartesian product in command-line order, keeping the raw YAML reusable."""
    if not isinstance(source, dict):
        raise ValueError("Expected a YAML scenario mapping")
    base = _prepare(source)
    if not variations:
        yield {}, source, base
        return
    for path, values in variations.items():
        try:
            original = get_nested_value(source, path)
        except (KeyError, ValueError) as exc:
            raise ValueError(f"Unknown parameter {path!r}") from exc
        if type(original) not in (int, float):
            raise ValueError(f"{path} must be a numeric input")
        # Check each axis separately. A second varying parameter can otherwise
        # disguise a disconnected control, e.g. a thickness used only for Ψ.
        different = next((v for v in values if v != original), None)
        if different is not None:
            trial = deepcopy(source)
            set_nested_value(trial, path, different)
            # This probe is never solved. Cross-variable bounds only make sense
            # for the complete combinations checked below.
            trial.pop("variable_info", None)
            if _model_inputs(_prepare(trial)) == _model_inputs(base):
                raise ValueError(f"{path} does not change the geometry, materials, mesh or boundaries")

    for values in product(*variations.values()):
        cfg = deepcopy(source)
        inputs = dict(zip(variations, values))
        for path, value in inputs.items():
            set_nested_value(cfg, path, value)
        yield inputs, cfg, _prepare(cfg)


def drawing(geom):
    """Provide model polygons in mm for a true-scale SVG, in the solver's paint order."""
    canvas = geom.get_canvas_config()
    palette = {m.solver_id: to_hex(m.color) for m in geom.local_materials.values()}
    shapes = []
    for shape in geom.get_regions():
        material = geom.material_name(shape.material_id)
        shapes.append({
            "name": shape.name, "material": material, "conductivity": shape.lambda_w_mk,
            "color": palette.get(shape.material_id, "#ffffff" if shape.material_id == MaterialID.AIR_INT
                                 else "#bccbd1"),
            "points": " ".join(f"{p.x},{-p.y}" for p in shape.points),
        })
    return {
        "x": canvas.x_min_mm, "y": -canvas.y_max_mm,
        "width": canvas.width_mm, "height": canvas.height_mm,
        "background": palette.get(MaterialID.AIR_EXT, "#e1eef4"),
        "radius": max(canvas.width_mm, canvas.height_mm) / 95,
        "shapes": shapes,
    }


def _encoded(data):
    return base64.b64encode(data).decode("ascii")


def describe_inputs(model, inputs):
    labels = []
    for path, number in inputs.items():
        name = path.removeprefix("variables.")
        info = model.variable_info.get(name)
        if info:
            labels.append(f"{info.label} {number:g} {info.unit}".strip())
        else:
            labels.append(f"{name}={number:g}")
    return ", ".join(labels) or model.name


def summarize(result, baseline, target):
    spot = result["cold_spot"] or {}
    conditions = result["conditions"]

    def delta(key):
        if result[key] is not None and baseline[key] is not None:
            return result[key] - baseline[key]
        return None

    summary = {
        "indoor_C": conditions["ti"], "outdoor_C": conditions["te"],
        "design_Rsi": conditions["rsi"], "Rse": conditions["rse"],
        "surface_Rsi": conditions["surface_rsi"],
        "flow_W_m": result["flux_int"], "delta_flow_W_m": delta("flux_int"),
        "balance_W_m": result["flux_int"] + result["flux_ext"],
        "L2D_W_mK": result["l2d"], "reference_W_mK": result["reference_conductance"],
        "psi_W_mK": result["psi_value"], "delta_psi_W_mK": delta("psi_value"),
        "minimum_C": result["temp_min"], "delta_minimum_K": delta("temp_min"),
        "fRsi": result["frsi_factor"], "delta_fRsi": delta("frsi_factor"),
        "cold_metric": spot.get("metric"), "cold_material": spot.get("material"),
        "cold_x_mm": spot.get("x_mm"), "cold_y_mm": spot.get("y_mm"),
    }
    if target is not None:
        summary["target_fRsi"] = target
        summary["margin_fRsi"] = None if summary["fRsi"] is None else summary["fRsi"] - target
    return summary


def compare(paths, output, *, variations=None, target=None, adaptive=True, plots=True):
    """Write a portable HTML comparison and a spreadsheet-friendly CSV."""
    if target is not None and not math.isfinite(target):
        raise ValueError("The fRsi target must be finite")
    variations = variations or {}
    rows, details = [], []
    mesh = "adaptive" if adaptive else "uniform"
    for path in paths:
        source = yaml.safe_load(path.read_text(encoding="utf-8"))
        for inputs, cfg, geom in variants(source, variations):
            number = len(rows) + 1
            name = geom.model.name
            label = describe_inputs(geom.model, inputs)
            result = solve_scenario({"name": label, "cfg": geom}, use_adaptive_mesh=adaptive,
                                    return_plot_data=True, render_plot=plots)
            if not rows:
                baseline = {k: result[k] for k in ("flux_int", "temp_min", "psi_value", "frsi_factor")}
            row = {
                "case": number, "source": path.name, "scenario": name, "label": label, "mesh": mesh,
                **{f"input.{k}": v for k, v in inputs.items()},
                **summarize(result, baseline, target),
                **{f"measurement.{k}": v["value"] for k, v in result["measurements"].items()},
            }
            rows.append(row)
            details.append({
                "row": row,
                "measurements": result["measurements"],
                "yaml": _encoded(yaml.safe_dump(cfg, sort_keys=False, allow_unicode=True).encode()),
                "drawing": drawing(geom) if plots else None,
                "heatmap": _encoded(result["plot_buffer"].getvalue()) if plots else None,
            })
            del result

    if not rows:
        raise ValueError("Provide at least one scenario")
    csv_file = io.StringIO(newline="")
    writer = csv.DictWriter(csv_file, fieldnames=list(dict.fromkeys(k for row in rows for k in row)))
    writer.writeheader()
    writer.writerows(rows)
    csv_bytes = csv_file.getvalue().encode("utf-8-sig")
    env = Environment(loader=FileSystemLoader(Path(__file__).parent / "templates"),
                      autoescape=True, undefined=StrictUndefined)
    html = env.get_template("comparison.html").render(
        cases=details, target=target, mesh=mesh, csv_data=_encoded(csv_bytes),
        multiple_sources=len(paths) > 1, varying=bool(variations),
    )
    output.mkdir(parents=True, exist_ok=True)
    (output / "summary.csv").write_bytes(csv_bytes)
    (output / "index.html").write_text(html, encoding="utf-8")
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scenarios", type=Path, nargs="+", help="YAML files, reference first")
    parser.add_argument("--vary", action="append", default=[], metavar="NAME=VALUES",
                        help="e.g. reveal_ins_mm=0,10,20,30. Repeat to combine inputs")
    parser.add_argument("--target-frsi", type=float, help="Show the margin to this study target")
    parser.add_argument("--out", type=Path, default=Path("results/comparison"))
    parser.add_argument("--use-uniform-mesh", action="store_true")
    parser.add_argument("--no-plots", action="store_true", help="Skip the drawings and heatmaps")
    args = parser.parse_args()
    try:
        rows = compare(args.scenarios, args.out, variations=parse_variations(args.vary),
                       adaptive=not args.use_uniform_mesh, plots=not args.no_plots,
                       target=args.target_frsi)
    except (ValueError, OSError, yaml.YAMLError, ArithmeticError, TypeError) as exc:
        parser.error(str(exc))
    def number(value, digits=4):
        return "—" if value is None else f"{value:.{digits}f}"

    print("\n  W/m    Δ W/m  Ψ W/(m·K)  Min. °C     fRsi  Surface       Case")
    for r in rows:
        label = f"{r['source']} · {r['label']}" if args.vary and len(args.scenarios) > 1 else r["label"]
        print(f"{r['flow_W_m']:6.2f} {r['delta_flow_W_m']:+7.2f}  {number(r['psi_W_mK']):>9}  "
              f"{number(r['minimum_C'], 3):>7}  {number(r['fRsi']):>7}  "
              f"{r['cold_material'] or '—':13} {label}")
    print(f"\n{len(rows)} cases · {args.out / 'index.html'} · {args.out / 'summary.csv'}")


if __name__ == "__main__":
    main()
