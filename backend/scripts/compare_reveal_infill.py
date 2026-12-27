"""Reproducible surface-temperature study of an outward-moved window.

Run from the repository root:
    python3 -m backend.scripts.compare_reveal_infill --checks

The surface pass uses Rsi=0.25 on the building fabric and 0.13 on the
window. No reference assembly is specified for linear transmittance.
"""

import argparse
from contextlib import redirect_stdout
from copy import deepcopy
import csv
import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.colors import BoundaryNorm, ListedColormap
from matplotlib.patches import Patch, Polygon
import numpy as np
import yaml

from backend.core.declarative_geometry import DeclarativeGeometry
from backend.core.geometry import MaterialID, build_material_grid
from backend.core.simulation_engine import solve_scenario


ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / "scenarios/scenario_13_reveal_infill.yaml"
VARIANTS = {
    "open": ("Offene innere Laibung", None, 0.0),
    "aac": ("60 mm Porenbeton", 0.12, 0.0),
    "calcium": ("60 mm Kalziumsilikat", 0.062, 0.0),
    "mineral": ("60 mm Mineraldämmplatte", 0.042, 0.0),
    "aac_lining20": ("60 mm Porenbeton + 20 mm durchgehend", 0.12, 20.0),
    "mineral_lining20": ("60 mm Mineraldämmplatte + 20 mm durchgehend", 0.042, 20.0),
    "mineral_lining40": ("60 mm Mineraldämmplatte + 40 mm durchgehend", 0.042, 40.0),
    "local_external_collar": ("60 mm mineralisch + 20 mm innen + lokaler Außenkragen", 0.042, 20.0),
}
COLORS = ["#DCECF4", "#FFFFFF", "#B4AEA5", "#79BCAE", "#E7BE75",
          "#606970", "#8CBED0", "#E7D483", "#EEEEEE", "#B9A4D0"]
BUILDING = [MaterialID.WALL, MaterialID.INSULATION, MaterialID.REVEAL_INS,
            MaterialID.SPACER]


def make_config(variant, wall_thick=360.0, grid_size=2.5, **overrides):
    """Keep the retained rebate and frame identical across material variants."""
    with BASE.open(encoding="utf-8") as stream:
        config = yaml.safe_load(stream)
    label, conductivity, lining = VARIANTS[variant]
    config["name"] = f"Scenario 13 {variant}: {label}, Wand {wall_thick:g} mm"
    variables = config["variables"]
    variables.update(wall_thick=wall_thick, grid_size=grid_size, lining_thick=lining)
    if variant == "local_external_collar":
        variables["external_ins_thick"] = 60.0
    if conductivity is not None:
        variables["infill_lambda"] = conductivity
    unknown = overrides.keys() - variables.keys()
    if unknown:
        raise ValueError(f"Unknown study variables: {sorted(unknown)}")
    variables.update(overrides)
    if not 0 < variables["frame_depth"] < variables["rebate_depth"] < wall_thick:
        raise ValueError("Require frame_depth < rebate_depth < wall_thick")
    if grid_size <= 0:
        raise ValueError("grid_size must be positive")
    if conductivity is None:
        config["elements"] = [e for e in config["elements"]
                              if e["name"] != "Laibungsergaenzung"]
    if variables["lining_thick"] == 0:
        config["elements"] = [e for e in config["elements"]
                              if e["name"] != "Durchgehende Laibungsplatte"]
    if variables["external_ins_thick"] > 0:
        config["materials"].append({"id": "STYRODUR", "lambda": 0.035, "color": COLORS[9],
                                    "description": "Lokale Aussendaemmung, generischer Bemessungswert 035; kein festgelegtes Produkt"})
        config["elements"].append({
            "type": "rect", "name": "Lokaler aeusserer Daemmkragen", "material": "STYRODUR",
            "params": {"x": "${x_wall_ext}", "y": "${y_rebate} - ${external_band_width}",
                       "width": "${external_ins_thick}",
                       "height": "${external_band_width} + ${joint_thick} + ${external_frame_overlap}"},
        })
    return config


def surface_details(result, geom):
    """Evaluate the same indoor faces as the solver, restricted to each area."""
    faces = result["indoor_faces"]
    building = np.isin(faces["material_ids"], BUILDING)
    x, y = faces["segments"][building].mean(axis=1).T
    surface = faces["temperature"][building]
    v = geom.data["variables"]
    location = result["measurements"]["MinT_Wall"]["location"]
    # Include the exposed fill or the same bare reveal in the open reference.
    fill_surface = ((x >= v["x_wall_int"]) & (x < v["x_rebate"]) & (y >= v["y_reveal"]))
    connection = y >= v["y_reveal"] - 100
    xc, yc = ((edges[:-1] + edges[1:]) / 2 for edges in
              (result["mesh"]["x_coords"], result["mesh"]["y_coords"]))
    material, _ = build_material_grid(geom, xc, yc)
    return {
        "cold_x_from_inner_wall_mm": location["x_mm"] - v["x_wall_int"],
        "cold_y_from_old_reveal_mm": location["y_mm"] - v["y_reveal"],
        "fill_area_surface_min_c": float(np.min(surface[fill_surface])),
        "connection_surface_min_c": float(np.min(surface[connection])),
    }, material


def run_variant(config, slug, output):
    with (output / f"{slug}.log").open("w", encoding="utf-8") as log:
        with redirect_stdout(log):
            result = solve_scenario(
                {"name": config["name"], "file_suffix": slug, "cfg": deepcopy(config)},
                use_adaptive_mesh=False, render_plot=False,
            )
    geom = DeclarativeGeometry(deepcopy(config))
    details, material = surface_details(result, geom)
    m = result["measurements"]
    row = {
        "case": slug,
        "wall_mm": config["variables"]["wall_thick"],
        "grid_mm": config["variables"]["grid_size"],
        "surface_min_c": m["MinT_Wall"]["value"],
        "frsi": m["fRsi"]["value"],
        "frame_surface_min_c": m["Surface_Frame"]["value"],
        "glass_surface_min_c": m["Surface_Glass"]["value"],
        **details,
    }
    print(f"{slug:42s}  Tmin={row['surface_min_c']:.3f} °C  fRsi={row['frsi']:.4f}", flush=True)
    return row, result, geom, material


def comparison_plot(cases, output, filename, temperature=False):
    show_collar = any(case[3].data["variables"]["external_ins_thick"] > 0 for case in cases)
    right = max(g.data["variables"]["wall_thick"] + g.data["variables"]["external_ins_thick"]
                for _, _, _, g, _ in cases) + 65
    fig, axes = plt.subplots(1, len(cases), figsize=(5 * len(cases), 7 if show_collar else 6.5),
                             layout="constrained" if temperature else None)
    if not temperature:
        fig.subplots_adjust(left=0.07, right=0.98, bottom=0.18, top=0.77, wspace=0.3)
    for ax, (label, row, result, geom, material) in zip(np.atleast_1d(axes), cases):
        v = geom.data["variables"]
        x = result["mesh"]["x_coords"] - v["x_wall_int"]
        y = result["mesh"]["y_coords"] - v["y_reveal"]
        if temperature:
            field = np.ma.masked_where(np.isin(material, [0, 1]), result["temp"])
            artist = ax.pcolormesh(x, y, field, cmap="RdYlBu_r", vmin=-5, vmax=20, rasterized=True)
            xc, yc = (x[:-1] + x[1:]) / 2, (y[:-1] + y[1:]) / 2
            contours = ax.contour(xc, yc, field, levels=[5, 10, 15], colors="#444444", linewidths=0.5)
            ax.clabel(contours, fontsize=8, fmt="%.0f°")
            ax.contour(xc, yc, field, levels=[12.6], colors="black", linestyles="--", linewidths=1)
            ax.plot(row["cold_x_from_inner_wall_mm"], row["cold_y_from_old_reveal_mm"],
                    "x", color="#9F1239", mew=2, ms=9)
            local_min = row.get("connection_surface_min_c", row["surface_min_c"])
            ax.set_title(f"{label}\nBaukörper gesamt {row['surface_min_c']:.1f} °C · fRsi {row['frsi']:.3f}"
                         f"\nAnschlusszone {local_min:.1f} °C", fontsize=11)
        else:
            ax.pcolormesh(x, y, material, cmap=ListedColormap(COLORS),
                          norm=BoundaryNorm(np.arange(-0.5, 10.5), 10), rasterized=True)
            ax.set_title(label, fontsize=11)
            ax.annotate("60 mm", ((v["x_rebate"] - v["x_wall_int"]) / 2, 30),
                        ha="center", va="center", fontsize=9)
            ax.annotate("Anschlag\nbleibt", (v["wall_thick"] - 110, 25),
                        ha="center", va="center", fontsize=9)
        for region in geom.get_regions():
            if region.material_id in (0, 1):
                continue
            vertices = [(p.x - v["x_wall_int"], p.y - v["y_reveal"]) for p in region.points]
            ax.add_patch(Polygon(vertices, fill=False, edgecolor="#444444", linewidth=0.55))
        ax.text(-30, 225, "INNEN\n20 °C", fontsize=10, va="top")
        ax.text(right - 12, 225, "AUSSEN\n−5 °C", fontsize=9, va="top", ha="right")
        ax.set(xlim=(-45, right),
               ylim=(-300 if show_collar else -140, 240), aspect="equal",
               xlabel="Wandtiefe ab Innenkante [mm]", ylabel="Abstand zur alten Laibung [mm]")
    if temperature:
        fig.colorbar(artist, ax=list(np.atleast_1d(axes)), label="Temperatur [°C]", shrink=0.7)
        fig.suptitle("36-cm-Wand · Rsi am Baukörper 0,25 und am Fenster 0,13 m²K/W\n"
                     "Gestrichelte Linie bei 12,6 °C · Kreuz am Baukörperminimum, sofern im Ausschnitt", fontsize=13)
    else:
        names = [(2, "Bestand / Anschlag"), (4, "60-mm-Ergänzung"),
                 (3, "zusätzliche Laibungsplatte"), (7, "10-mm-Montagefuge"), (5, "Rahmen / Flügel")]
        if show_collar:
            names.append((9, "lokaler Außenkragen"))
        fig.legend(handles=[Patch(facecolor=COLORS[i], label=label) for i, label in names],
                   loc="lower center", bbox_to_anchor=(0.5, 0.01), ncol=3)
        fig.suptitle("Modellierter Horizontalschnitt · Rahmenaußenkante bündig mit Bestandsfassade\n"
                     "60 mm Ergänzung bis zum erhaltenen, 150 mm tiefen Anschlag", fontsize=13)
    fig.savefig(output / f"{filename}.png", dpi=160, bbox_inches="tight")
    fig.savefig(output / f"{filename}.pdf", bbox_inches="tight")
    plt.close(fig)


def write_csv(path, rows):
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "results/reveal_infill")
    parser.add_argument("--grid", type=float, default=2.5)
    parser.add_argument("--checks", action="store_true", help="Refine every case, double cut-off distances, test material uncertainty")
    parser.add_argument("--export-scenarios", action="store_true", help="Also make the alternatives discoverable in scenarios/")
    args = parser.parse_args()
    output = args.output
    output.mkdir(parents=True, exist_ok=True)
    (output / "scenarios").mkdir(exist_ok=True)
    rows, check_rows, plot_cases, collar_cases = [], [], [], []
    main_rows = {}
    for wall in (360.0, 450.0):
        for index, (variant, (label, _, _)) in enumerate(VARIANTS.items()):
            config = make_config(variant, wall, args.grid)
            slug = f"{int(wall)}_{variant}"
            serialized = yaml.safe_dump(config, sort_keys=False, allow_unicode=True)
            (output / "scenarios" / f"{slug}.yaml").write_text(serialized, encoding="utf-8")
            if args.export_scenarios and wall == 360 and variant != "aac":
                target = ROOT / "scenarios" / f"scenario_13{chr(98 + index)}_{variant}.yaml"
                target.write_text("# Generated by backend.scripts.compare_reveal_infill; edit the base scenario and regenerate.\n" + serialized, encoding="utf-8")
            row, result, geom, material = run_variant(config, slug, output)
            rows.append(row)
            main_rows[slug] = row
            if wall == 360 and variant in ("open", "aac", "mineral_lining40"):
                plot_cases.append((label.replace(" + ", "\n+ "), row, result, geom, material))
            if wall == 360 and variant in ("aac", "local_external_collar"):
                collar_cases.append((label.replace(" + ", "\n+ "), row, result, geom, material))
            if args.checks:
                fine = make_config(variant, wall, args.grid / 2)
                fine_row, *_ = run_variant(fine, slug + "_fine", output)
                fine_row["delta_surface_min_c"] = fine_row["surface_min_c"] - row["surface_min_c"]
                check_rows.append(fine_row)
    if args.checks:
        for wall in (360.0, 450.0):
            for variant in ("aac", "mineral_lining40", "local_external_collar"):
                slug = f"{int(wall)}_{variant}"
                config = make_config(variant, wall, args.grid, wall_length=3000.0, glass_length=1000.0)
                check, *_ = run_variant(config, slug + "_long", output)
                check["delta_surface_min_c"] = check["surface_min_c"] - main_rows[slug]["surface_min_c"]
                check_rows.append(check)
        sensitivity = [
            ("aac_dense", "aac", {"infill_lambda": 0.16}),
            ("wall_lambda_060", "aac", {"wall_lambda": 0.6}),
            ("wall_lambda_120", "aac", {"wall_lambda": 1.2}),
            ("rebate_100", "aac", {"rebate_depth": 100.0}),
            ("rebate_200", "aac", {"rebate_depth": 200.0}),
        ]
        for slug, variant, overrides in sensitivity:
            config = make_config(variant, 360.0, args.grid, **overrides)
            (output / "scenarios" / f"{slug}.yaml").write_text(
                yaml.safe_dump(config, sort_keys=False, allow_unicode=True), encoding="utf-8")
            check, *_ = run_variant(config, slug, output)
            check["delta_surface_min_c"] = check["surface_min_c"] - main_rows["360_aac"]["surface_min_c"]
            check_rows.append(check)
        # Thin lining ends touch the colder frame. Check the steep local gradient
        # beyond the first refinement, rather than claiming grid convergence.
        for wall, variant in ((360.0, "aac_lining20"), (360.0, "mineral_lining40"),
                              (360.0, "local_external_collar"), (450.0, "local_external_collar")):
            slug = f"{int(wall)}_{variant}"
            config = make_config(variant, wall, args.grid / 4)
            check, *_ = run_variant(config, slug + "_finer", output)
            check["delta_surface_min_c"] = check["surface_min_c"] - main_rows[slug]["surface_min_c"]
            check_rows.append(check)
        write_csv(output / "checks.csv", check_rows)
        write_csv(output / "comparison_fine.csv", [r for r in check_rows if r["case"].endswith("_fine")])
    write_csv(output / "comparison.csv", rows)
    (output / "comparison.json").write_text(json.dumps({"results": rows, "checks": check_rows}, indent=2), encoding="utf-8")
    comparison_plot(plot_cases, output, "geometry")
    comparison_plot(plot_cases, output, "temperatures", temperature=True)
    comparison_plot(collar_cases, output, "external_collar_geometry")
    comparison_plot(collar_cases, output, "external_collar_temperatures", temperature=True)
    print(f"\nResults, editable YAMLs and figures: {output}")


if __name__ == "__main__":
    main()
