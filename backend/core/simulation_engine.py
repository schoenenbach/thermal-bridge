# Copyright (C) 2026 Thomas
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as
# published by the Free Software Foundation, either version 3 of the
# License, or (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.

"""
Simulation Engine for Thermal Bridge Calculations

Provides scenario definitions and solving workflow for window reveal geometries.
"""

import argparse
import glob
import os
import re
import warnings

import numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from backend.core.config import TEMP_INT, TEMP_EXT, RSI_WALL, RSE, RSI_CORNER
from backend.core.geometry import build_material_grid, build_transient_grid, check_air_separation, MaterialID
from backend.core.mesh import UniformMesh, AdaptiveMesh
from backend.core.solver import (
    calculate_conductances, heat_flow_from_mask, reference_conductance, surface_temperatures,
    solve, solve_transient, plot_temperature_map, plot_geometry,
)
from backend.core.declarative_geometry import DeclarativeGeometry
from backend.core.boundary import (
    apply_film_coefficients,
    pad_domain_for_convective_bc,
    apply_convective_boundary_conductances,
)
import yaml

# --- Scenarios ---
def get_scenarios():
    """Give equally numbered variants stable indices across filesystems."""
    def sort_key(path):
        match = re.search(r"scenario_(\d+)", path)
        return (int(match.group(1)) if match else float("inf"), path)

    scenarios = []
    for path in sorted(glob.glob("scenarios/scenario_*.yaml"), key=sort_key):
        stem = os.path.splitext(os.path.basename(path))[0]
        try:
            with open(path, encoding="utf-8") as source:
                data = yaml.safe_load(source)
            name = data.get("name", stem) if isinstance(data, dict) else stem
        except (OSError, yaml.YAMLError) as exc:
            warnings.warn(f"Cannot read scenario {path}: {exc}")
            name = stem
        scenarios.append({"name": name, "file_suffix": stem, "cfg": path})
    return scenarios


# --- Measurement Helpers ---

def probe_temperature(mesh, temp_field, cond, x, y, y_offset=0, x_offset=0):
    """
    Probe temperature at (x, y) according to ISO 10211 rules.
    
    y_offset and x_offset handle padding if the temp_field is larger than the mesh.
    
    IMPORTANT: cond should be the ORIGINAL (unpadded) conductivity array for correct
    ISO 10211 weighting. temp_field may be padded and offset is applied only to it.
    """
    eps = 1e-5
    
    col_candidates = []
    for i in range(mesh.nx):
        if mesh.x_coords[i] <= x + eps and mesh.x_coords[i+1] >= x - eps:
            col_candidates.append(i)
            
    row_candidates = []
    for j in range(mesh.ny):
        if mesh.y_coords[j] <= y + eps and mesh.y_coords[j+1] >= y - eps:
            row_candidates.append(j)
            
    weighted_sum = 0.0
    weight_sum = 0.0
    found_cells = 0
    
    for i in col_candidates:
        for j in row_candidates:
            # cell center
            xc = (mesh.x_coords[i] + mesh.x_coords[i+1]) / 2.0
            yc = (mesh.y_coords[j] + mesh.y_coords[j+1]) / 2.0
            
            s = np.sqrt((x - xc)**2 + (y - yc)**2)
            if s < 1e-9:
                return temp_field[j + y_offset, i + x_offset]
            
            # Use original cond (no offset) for material conductivity weighting
            # Apply offset only to temp_field which may be padded
            lam = cond[j, i]
            t_cell = temp_field[j + y_offset, i + x_offset]
            
            w = lam / s
            weighted_sum += w * t_cell
            weight_sum += w
            found_cells += 1
            
    if found_cells == 0:
        raise ValueError(f"Temperature probe ({x}, {y}) is outside the mesh")
        
    return weighted_sum / weight_sum


SIDES = {
    "bottom": np.s_[0, :], "top": np.s_[-1, :],
    "left": np.s_[:, 0], "right": np.s_[:, -1],
}


def _reading(definition, value, tolerance):
    result = {"value": float(value)}
    if definition.get("expected") is not None:
        expected = float(definition["expected"])
        diff = abs(float(value) - expected)
        result.update(expected=expected, diff=diff, passed=diff <= definition.get("tolerance", tolerance))
    return result


def _design_measurements(definitions, mesh, temp, cond, grid_map, Gh, Gv, offsets, sides):
    """Probe the design solution, retaining the original, unpadded conductivity grid."""
    readings = {}
    for probe in definitions.get("point_probes", []):
        value = probe_temperature(mesh, temp, cond, probe["x"], probe["y"], *offsets)
        readings[probe["name"]] = _reading(probe, value, 0.1)

    for measurement in definitions.get("boundary_flux", []):
        side = measurement["boundary"]
        if side in ("internal", "external"):
            region = grid_map == (MaterialID.AIR_INT if side == "internal" else MaterialID.AIR_EXT)
        elif side in sides:
            region = np.zeros(temp.shape, dtype=bool)
            region[SIDES[side]] = True
        else:
            raise ValueError(f"No convective boundary configured on {side}")
        flux = heat_flow_from_mask(temp, Gh, Gv, region)
        readings[measurement["name"]] = _reading(measurement, flux, 0.5)
    return readings


def _surface_measurements(geom, temp, grid_map, Gh, Gv, dx, dy, rsi, rse, offsets):
    """Read each air/solid face once per boundary, even with multiple filters."""
    readings = {}
    faces = {}
    minima = {}
    canvas = geom.get_canvas_config()
    y_off, x_off = offsets
    origin = (canvas.x_min_mm - dx[:x_off].sum(), canvas.y_min_mm - dy[:y_off].sum())
    for metric in geom.model.measurements.surface_metrics:
        boundary = metric.boundary
        if boundary not in faces:
            air, resistance = ((MaterialID.AIR_INT, rsi) if boundary == "internal"
                               else (MaterialID.AIR_EXT, rse))
            faces[boundary] = surface_temperatures(
                temp, Gh, Gv, grid_map, grid_map == air, dx / 1000, dy / 1000, resistance,
                origin_mm=origin,
            )
        temperatures, materials, lengths, xs, ys = faces[boundary]
        indices = np.arange(temperatures.size)
        if metric.materials is not None:
            ids = [geom.material_id(name) for name in metric.materials]
            indices = np.flatnonzero(np.isin(materials, [mid for mid in ids if mid is not None]))

        reading = {"value": None}
        if indices.size and metric.type == "avg":
            reading["value"] = float(np.average(temperatures[indices], weights=lengths[indices]))
        elif indices.size:
            select = np.argmin if metric.type == "min" else np.argmax
            i = indices[select(temperatures[indices])]
            reading = {
                "value": float(temperatures[i]),
                "location": {"x_mm": float(xs[i]), "y_mm": float(ys[i]),
                             "material": geom.material_name(int(materials[i]))},
            }
        readings[metric.name] = reading
        if metric.type == "min" and boundary == "internal":
            minima[metric.name] = reading

    # Existing studies use MinT_* for the assessed building surfaces and
    # Surface_* for supplementary frame and glazing readings.
    assessed = [name for name in minima if name.startswith("MinT")] or list(minima)
    coldest = min((name for name in assessed if minima[name]["value"] is not None),
                  key=lambda name: minima[name]["value"], default=None)
    if coldest is None:
        return readings, None
    minimum = minima[coldest]
    return readings, {"metric": coldest, "value": minimum["value"], **minimum["location"]}


def _output_name(name):
    """Keep slashes in display names out of file paths."""
    return str(name).replace("/", "_").replace("\\", "_")


def solve_transient_scenario(geom, mesh, temp_init, Gh, Gv, mask, values, grid_map,
                             t_int, t_ext, cfg, return_plot_data=False, *, render_plot=True,
                             domain=np.s_[:, :], dx=None, dy=None, rsi=RSI_WALL, rse=RSE,
                             sides=None, offsets=(0, 0)):
    """Run implicit time steps with optional animation and final temperature plot."""
    from io import BytesIO
    from PIL import Image

    dx = mesh.dx_array if dx is None else dx
    dy = mesh.dy_array if dy is None else dy
    rho, cp = build_transient_grid(geom, grid_map)
    capacitance = rho * cp * (dx / 1000) * (dy[:, None] / 1000)
    dt = float(cfg.get("dt_seconds", 300))
    duration_s = float(cfg.get("duration_hours", 24)) * 3600
    interval = int(cfg.get("save_interval_steps", 1))
    if dt <= 0 or duration_s <= 0 or interval <= 0:
        raise ValueError("Duration, time step and frame interval must be positive")
    steps = int(np.ceil(duration_s / dt))
    temp = temp_init.copy()
    frames = []
    name = geom.data.get("name", "transient")
    stem = f"result_{_output_name(name)}"
    for step in range(steps):
        elapsed = min((step + 1) * dt, duration_s)
        temp = solve_transient(temp, temp, Gh, Gv, capacitance, mask, values,
                               elapsed - step * dt, max_iter=100, tol=1e-4, omega=1.0)
        if render_plot and (step % interval == 0 or step == steps - 1):
            fig, ax = plt.subplots(figsize=(8, 6))
            ax.imshow(temp[domain], cmap="jet", origin="lower", vmin=min(t_int, t_ext), vmax=max(t_int, t_ext))
            ax.set_title(f"Transient State t={elapsed/3600:.1f}h")
            ax.axis("off")
            with BytesIO() as buf:
                fig.savefig(buf, format="png", dpi=80)
                plt.close(fig)
                buf.seek(0)
                frames.append(Image.open(buf).copy())

    _, original_cond = build_material_grid(geom, mesh.xc, mesh.yc)
    readings = _design_measurements(geom.data.get("measurements", {}), mesh, temp, original_cond,
                                    grid_map, Gh, Gv, offsets, sides or {})
    surface, cold_spot = _surface_measurements(geom, temp, grid_map, Gh, Gv, dx, dy, rsi, rse, offsets)
    readings.update(surface)
    canvas = geom.get_canvas_config()
    results = {
        "name": name, "measurements": readings, "measurements_frsi": {},
        "temp": temp[domain], "final_temp": temp[domain], "cold_spot": cold_spot,
        "temp_min": cold_spot["value"] if cold_spot else None,
        "mesh": {"x_coords": mesh.x_coords, "y_coords": mesh.y_coords, "dx": mesh.dx_array},
        "canvas_width": canvas.width_mm, "canvas_height": canvas.height_mm,
    }
    if render_plot:
        animation = BytesIO() if return_plot_data else f"{stem}.gif"
        frames[0].save(animation, save_all=True, append_images=frames[1:], optimize=True,
                       duration=100, loop=0, format="GIF")
        plot = plot_temperature_map(
            temp[domain], canvas.width_mm, canvas.height_mm,
            None if return_plot_data else f"{stem}_final.png",
            title=f"Transient End State (t={duration_s/3600:.1f}h)",
            wall_thick_mm=geom.data.get("variables", {}).get("wall_thick"),
            x_coords=mesh.x_coords, y_coords=mesh.y_coords, cold_spot=cold_spot,
        )
        if return_plot_data:
            animation.seek(0)
            results.update(plot_buffer=plot, anim_buffer=animation)
    return results


def _boundary_setup(convective):
    """Resolve named air regions and optional padded sides independently of YAML order."""
    sides = {side: dict(convective[side]) for side in SIDES if side in convective}
    for side, params in sides.items():
        params["T"] = float(params.get("T", TEMP_INT if side in ("bottom", "left") else TEMP_EXT))

    internal = convective.get("internal", {})
    external = convective.get("external", {})
    temperatures = {side["T"] for side in sides.values()}
    # Side-only inputs (including ISO case 2) conventionally use the warmer
    # side as interior. Named air temperatures take precedence, also in summer.
    ti = float(internal.get("T", max(temperatures) if len(temperatures) > 1 else TEMP_INT))
    te = float(external.get("T", min(temperatures) if len(temperatures) > 1 else TEMP_EXT))
    if len(temperatures) == 1:
        side_temp = next(iter(temperatures))
        if "T" not in internal and side_temp > 10:
            ti = side_temp
        elif "T" not in external:
            te = side_temp

    def resistance(named, temperature, default):
        side_r = next((p["R"] for p in sides.values() if p["T"] == temperature and "R" in p), default)
        return float(named.get("R", side_r))

    rsi = resistance(internal, ti, RSI_WALL)
    rse = resistance(external, te, RSE)
    check = float(convective.get("internal_check", {}).get("R", RSI_CORNER))
    for params in sides.values():
        params["R"] = float(params.get("R", rsi if params["T"] == ti else rse))
    if any(not np.isfinite(r) or r <= 0 for r in (rsi, rse, check, *(p["R"] for p in sides.values()))):
        raise ValueError("Surface resistances must be finite and positive")
    return ti, te, rsi, rse, check, sides


def solve_scenario(scenario_def, use_adaptive_mesh=True, progress_callback=None,
                   return_plot_data=False, *, render_plot=True):
    """Solve a YAML scenario. API and batch callers can omit plot rendering."""
    name = scenario_def["name"]
    print(f"\nrunning {name}...")
    cfg = scenario_def["cfg"]
    if isinstance(cfg, str) and cfg.endswith(".yaml"):
        with open(cfg, encoding="utf-8") as source:
            cfg = yaml.safe_load(source)
    if isinstance(cfg, DeclarativeGeometry):
        geom = cfg
    elif isinstance(cfg, dict):
        geom = DeclarativeGeometry(cfg)
    else:
        raise ValueError("Expected a scenario dictionary, prepared geometry or YAML file path")
    canvas = geom.get_canvas_config()
    mesh = AdaptiveMesh(geom) if use_adaptive_mesh else UniformMesh(geom, grid_size_mm=canvas.default_dx_mm)
    mesh.generate()
    print(f"  {mesh.info()}")
    grid_map, original_cond = build_material_grid(geom, mesh.xc, mesh.yc)
    if geom.strict:
        check_air_separation(grid_map, mesh)
    cond = original_cond
    dx, dy = mesh.dx_array, mesh.dy_array

    bcs = geom.data.get("boundary_conditions", {})
    ti, te, rsi, rse, check, sides = _boundary_setup(bcs.get("convective", {}))
    y_off = x_off = 0
    if sides:
        cond, grid_map, dx, dy, y_off, x_off = pad_domain_for_convective_bc(
            cond, grid_map, dx, dy, sides, interior_temperature=ti
        )
    domain = np.s_[y_off:y_off + mesh.ny, x_off:x_off + mesh.nx]
    mask_int = grid_map == MaterialID.AIR_INT
    mask_ext = grid_map == MaterialID.AIR_EXT
    mask = mask_int | mask_ext
    values = np.zeros_like(cond)
    values[mask_int] = ti
    values[mask_ext] = te
    for side, params in sides.items():
        values[SIDES[side]] = params["T"]
    # A missing neighbour already means zero normal flux. An adiabatic
    # edge must not release fixed air cells or intersecting Dirichlet nodes.
    for side, value in bcs.get("dirichlet", {}).items():
        mask[domain][SIDES[side]] = True
        values[domain][SIDES[side]] = float(value)

    def conductances(interior_r, check_pass=False):
        Gh, Gv = calculate_conductances(cond, dx, dy)
        apply_film_coefficients(Gh, Gv, grid_map, cond, dx, dy,
                                {MaterialID.AIR_INT: interior_r, MaterialID.AIR_EXT: rse})
        if sides:
            films = {side: {"R": interior_r if check_pass and p["T"] == ti else p["R"]}
                     for side, p in sides.items()}
            apply_convective_boundary_conductances(Gh, Gv, dx, films, len(dy), dy)
        return Gh, Gv

    Gh, Gv = conductances(rsi)
    transient = geom.data.get("transient", {})
    initial = np.full_like(cond, float(transient.get("initial_temp", (ti + te) / 2)))
    initial[mask] = values[mask]
    if transient.get("enabled"):
        return solve_transient_scenario(
            geom, mesh, initial, Gh, Gv, mask, values, grid_map, ti, te, transient,
            return_plot_data, render_plot=render_plot, domain=domain, dx=dx, dy=dy,
            rsi=rsi, rse=rse, sides=sides, offsets=(y_off, x_off),
        )

    def solve_pass(phase, guess, horizontal, vertical):
        print(f"  {phase}")
        callback = None
        if progress_callback:
            callback = lambda step, total, diff: progress_callback(phase, step, total, diff)
        return solve(guess, horizontal, vertical, mask, values, progress_callback=callback)

    design = solve_pass(f"Pass 1: Design (Rsi={rsi})", initial, Gh, Gv)
    flux_int = heat_flow_from_mask(design, Gh, Gv, mask_int)
    flux_ext = heat_flow_from_mask(design, Gh, Gv, mask_ext)
    delta = ti - te
    two_air_regions = (mask_int.any() and mask_ext.any() and not bcs.get("dirichlet")
                       and all(p["T"] in (ti, te) for p in sides.values()))
    l2d = flux_int / delta if delta and two_air_regions else None
    definitions = geom.data.get("measurements", {})
    readings = _design_measurements(definitions, mesh, design, original_cond, grid_map,
                                    Gh, Gv, (y_off, x_off), sides)
    derived = geom.model.measurements.derived
    needs_frsi = any(metric.formula == "frsi" for metric in derived)
    reference = reference_conductance(
        geom.model.measurements.psi_reference,
        {key: mat.lambda_val for key, mat in geom.local_materials.items()}, rsi, rse
    )
    psi = l2d - reference if l2d is not None and reference is not None else None

    field = design
    if needs_frsi:
        Gh, Gv = conductances(check, check_pass=True)
        field = solve_pass(f"Pass 2: fRsi (Rsi={check})", design, Gh, Gv)
    surface_rsi = check if needs_frsi else rsi
    surface, cold_spot = _surface_measurements(geom, field, grid_map, Gh, Gv, dx, dy,
                                               surface_rsi, rse, (y_off, x_off))
    minimum = cold_spot["value"] if cold_spot else None
    readings.update(surface)
    frsi = None
    if needs_frsi and minimum is not None and delta and two_air_regions:
        frsi = (minimum - te) / delta
    for metric in derived:
        if metric.formula == "psi_value":
            readings[metric.name] = {"value": psi}
        elif metric.formula == "frsi":
            readings[metric.name] = {"value": frsi, "min_t": minimum}

    print("\n  --- Measurement Results ---")
    if l2d is not None:
        print(f"    Interior heat flow: {flux_int:.4f} W/m, L2D: {l2d:.4f} W/(m·K)")
    if cold_spot:
        print(f"    Coldest assessed face: {cold_spot['material']} at "
              f"({cold_spot['x_mm']:.2f}, {cold_spot['y_mm']:.2f}) mm, {minimum:.3f} °C")
    for label, reading in readings.items():
        value = reading["value"]
        display = f"{value:.4f}" if value is not None else "N/A"
        if "expected" in reading:
            status = "PASS" if reading["passed"] else "FAIL"
            display += f" (expected {reading['expected']:.4f}) -> {status}"
        print(f"    {label}: {display}")

    results = {
        "name": name,
        "measurements": readings,
        "temp": field[domain],
        "psi_value": psi,
        "frsi_factor": frsi,
        "temp_min": minimum,
        "cold_spot": cold_spot,
        "conditions": {"ti": ti, "te": te, "rsi": rsi, "rse": rse, "surface_rsi": surface_rsi},
        "temp_max": float(np.max(field[domain])),
        "flux_int": flux_int,
        "flux_ext": flux_ext,
        "l2d": l2d,
        "reference_conductance": reference,
        "iterations": 0,
        "mesh": {"x_coords": mesh.x_coords, "y_coords": mesh.y_coords},
        "canvas_width": canvas.width_mm,
        "canvas_height": canvas.height_mm,
    }
    if render_plot:
        plot = plot_temperature_map(
            field[domain], canvas.width_mm, canvas.height_mm,
            None if return_plot_data else f"result_{_output_name(name)}.png",
            title=f"{name}\n(Ti={ti}°C, Te={te}°C)",
            wall_thick_mm=geom.data.get("variables", {}).get("wall_thick"),
            grid_size_mm=getattr(mesh, "grid_size_mm", None),
            x_coords=mesh.x_coords, y_coords=mesh.y_coords, cold_spot=cold_spot,
        )
        if return_plot_data:
            results["plot_buffer"] = plot
    return results


def _select_scenarios(scenarios, indices):
    if indices is None:
        return scenarios
    selected = []
    for token in indices:
        for index in str(token).split(","):
            if not index.strip().isdecimal() or not 1 <= int(index) <= len(scenarios):
                raise ValueError(f"Unknown scenario index {index!r}. Use --list to see valid indices.")
            selected.append(scenarios[int(index) - 1])
    return selected


def run_scenarios(scenario_indices=None, use_adaptive_mesh=True, *, render_plot=True, scenarios=None):
    """Run selected scenarios, retaining only summary values between solves."""
    available = get_scenarios() if scenarios is None else scenarios
    rows = []
    for scenario in _select_scenarios(available, scenario_indices):
        result = solve_scenario(scenario, use_adaptive_mesh=use_adaptive_mesh, render_plot=render_plot)
        readings = {k: v.get("value") for k, v in result["measurements"].items()}
        rows.append((result["name"], readings))
        del result

    print("\n--- Summary ---")
    keys = sorted({key for _, readings in rows for key in readings})
    width = max([len("Scenario"), *(len(name) for name, _ in rows)])
    header = f"{'Scenario':<{width}}" + "".join(f" | {key:<10}" for key in keys)
    print(header)
    print("-" * len(header))
    for name, readings in rows:
        line = f"{name:<{width}}"
        for key in keys:
            value = readings.get(key)
            display = f"{value:.3f}" if value is not None else ("N/A" if key in readings else "-")
            line += f" | {display:<{max(10, len(key))}}"
        print(line)


def generate_geometries(scenarios=None, use_adaptive_mesh=True):
    """Generate material maps for the selected scenarios."""
    for scenario in get_scenarios() if scenarios is None else scenarios:
        with open(scenario["cfg"], encoding="utf-8") as source:
            geom = DeclarativeGeometry(source.read())
        canvas = geom.get_canvas_config()
        mesh = AdaptiveMesh(geom) if use_adaptive_mesh else UniformMesh(geom, grid_size_mm=canvas.default_dx_mm)
        mesh.generate()
        grid_map, _ = build_material_grid(geom, mesh.xc, mesh.yc)
        filename = f"geometry_check_{scenario['file_suffix']}.png"
        plot_geometry(grid_map, canvas.width_mm, canvas.height_mm, filename=filename,
                      x_coords=mesh.x_coords, y_coords=mesh.y_coords)
        print(f"Saved {filename}")


def main():
    parser = argparse.ArgumentParser(description="Thermal Bridge Simulation Engine")
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--list", action="store_true", help="List available scenarios")
    selection.add_argument("--run-all", action="store_true", help="Run all scenarios (default)")
    selection.add_argument("--scenarios", nargs="+", help="Indices from --list, e.g. 1,3,5 or 1 3 5")
    selection.add_argument("--scenario-file", help="Path to one YAML scenario")
    parser.add_argument("--use-uniform-mesh", action="store_true", help="Use a uniform mesh")
    plots = parser.add_mutually_exclusive_group()
    plots.add_argument("--geometries-only", action="store_true", help="Plot geometry without solving")
    plots.add_argument("--no-plots", action="store_true", help="Calculate results without writing images")
    args = parser.parse_args()
    if args.scenario_file:
        stem = os.path.splitext(os.path.basename(args.scenario_file))[0]
        scenarios = [{"name": stem, "file_suffix": stem, "cfg": args.scenario_file}]
    else:
        try:
            scenarios = _select_scenarios(get_scenarios(), args.scenarios)
        except ValueError as exc:
            parser.error(str(exc))
    if args.list:
        for i, scenario in enumerate(scenarios, 1):
            print(f"  {i}: {scenario['name']}")
    elif args.geometries_only:
        generate_geometries(scenarios, use_adaptive_mesh=not args.use_uniform_mesh)
    else:
        run_scenarios(scenarios=scenarios, use_adaptive_mesh=not args.use_uniform_mesh,
                      render_plot=not args.no_plots)


if __name__ == "__main__":
    main()
