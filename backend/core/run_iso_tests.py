#!/usr/bin/env python3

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
ISO 10211 Test Runner

Uses the unified geometry/mesh/solver module structure for clean, reusable code.

Usage:
    python3 -m backend.core.run_iso_tests [1|2|all]
"""

import yaml
import os
import sys
import numpy as np

# Local imports
from backend.core.geometry import build_material_grid
from backend.core.mesh import UniformMesh, AdaptiveMesh
from backend.core.declarative_geometry import DeclarativeGeometry
from backend.core.simulation_engine import solve_scenario
from backend.core.solver import plot_temperature_map, plot_geometry


def column_probes():
    """Analytical solution on the mirrored 400 mm square at all 28 locations."""
    npi = np.arange(1, 151, 2) * np.pi
    for x in range(0, 200, 50):
        for y in range(50, 400, 50):
            t = 80 * np.sum(np.sin(npi * (200 - x) / 400) * np.sinh(npi * y / 400)
                            / (npi * np.sinh(npi)))
            yield {"name": f"({x}, {y})", "x": x, "y": y, "expected": float(t), "tolerance": 0.1}


def _run_case(number, use_adaptive):
    """Run the same boundary assembly, probes and flux sums used by scenarios."""
    with open(f"scenarios/iso_case_{number}.yaml", encoding="utf-8") as source:
        cfg = yaml.safe_load(source)
    if number == 1:
        cfg["measurements"]["point_probes"] = list(column_probes())
    result = solve_scenario({"name": cfg["name"], "cfg": cfg},
                            use_adaptive_mesh=use_adaptive, render_plot=False)
    readings = result["measurements"]
    errors = [readings[p["name"]]["diff"] for p in cfg["measurements"]["point_probes"]]
    print(f"Maximum temperature deviation over {len(errors)} points: {max(errors):.5f} K")
    plot_temperature_map(result["temp"], result["canvas_width"], result["canvas_height"],
                         f"test_case_{number}_result.png", title=cfg["name"],
                         x_coords=result["mesh"]["x_coords"], y_coords=result["mesh"]["y_coords"])
    return all(r["passed"] for r in readings.values())


def run_case_1(use_adaptive=False):
    return _run_case(1, use_adaptive)


def run_case_2(use_adaptive=False):
    return _run_case(2, use_adaptive)


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description='Run ISO 10211 Tests (Refactored)')
    parser.add_argument('test', nargs='?', default='all', choices=['1', '2', 'all'],
                        help='Test case to run (1, 2, or all)')
    parser.add_argument('--mesh', default='adaptive', choices=['uniform', 'adaptive'],
                        help='Mesh type to use (default: adaptive)')
    parser.add_argument('--geometry-only', action='store_true',
                        help='Generate geometry plots only, skip simulation')
    parser.add_argument('--equal-aspect', action='store_true',
                        help='Use equal aspect ratio for geometry plots (shows true proportions)')
    args = parser.parse_args()
    
    use_adaptive = (args.mesh == 'adaptive')
    
    if args.geometry_only:
        # Generate geometry plots only
        print("Generating geometry plots for ISO cases...")
        
        if args.test in ['1', 'all']:
            fpath = os.path.abspath("scenarios/iso_case_1.yaml")
            with open(fpath, 'r') as f:
                data = yaml.safe_load(f)
            geom = DeclarativeGeometry(data)
            mesh = AdaptiveMesh(geom) if use_adaptive else UniformMesh(geom, grid_size_mm=geom.get_canvas_config().default_dx_mm)
            mesh.generate()
            grid_map, _ = build_material_grid(geom, mesh.xc, mesh.yc)
            plot_geometry(grid_map, mesh.width_mm, mesh.height_mm, 
                         filename='geometry_iso_case_1.png',
                         x_coords=mesh.x_coords, y_coords=mesh.y_coords,
                         equal_aspect=args.equal_aspect)
            print("  Saved geometry_iso_case_1.png")
            
        if args.test in ['2', 'all']:
            fpath = os.path.abspath("scenarios/iso_case_2.yaml")
            with open(fpath, 'r') as f:
                data = yaml.safe_load(f)
            geom = DeclarativeGeometry(data)
            mesh = AdaptiveMesh(geom) if use_adaptive else UniformMesh(geom, grid_size_mm=geom.get_canvas_config().default_dx_mm)
            mesh.generate()
            grid_map, _ = build_material_grid(geom, mesh.xc, mesh.yc)
            plot_geometry(grid_map, mesh.width_mm, mesh.height_mm, 
                         filename='geometry_iso_case_2.png',
                         x_coords=mesh.x_coords, y_coords=mesh.y_coords,
                         equal_aspect=args.equal_aspect)
            print("  Saved geometry_iso_case_2.png")
            
        sys.exit(0)
    
    
    results = {}
    
    if args.test in ['1', 'all']:
        results['Case 1'] = run_case_1(use_adaptive=use_adaptive)
    
    if args.test in ['2', 'all']:
        results['Case 2'] = run_case_2(use_adaptive=use_adaptive)
    
    # Summary
    print("\n" + "="*60)
    print("SUMMARY")
    print("="*60)
    for case, passed in results.items():
        status = "✓ PASS" if passed else "✗ FAIL"
        print(f"  {case}: {status}")
    
    all_passed = all(results.values())
    sys.exit(0 if all_passed else 1)
