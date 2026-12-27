# Thermal Bridge Simulation (Fensterlaibung)

This project models heat conduction through 2D sections of window reveals,
walls, corners and floors. It computes a cell-centred temperature field,
signed heat flows, linear thermal transmittance (Ψ) and the interior surface
temperature factor (fRsi). The supplied models are examples. Review their
geometry, material data, boundary conditions and reference lengths before
using a result for a building detail.

## Installation

From the repository root on Linux, use Python 3.10 or later. The default
steady-state solver uses SciPy. Transient calculations, the optional iterative
solver and the full test suite also need a C++ compiler with OpenMP.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m backend.solver.build_solver
```

The build produces `backend/solver/thermal_solver_core.so`. The system
packages for the web app and PDF reports are listed in `packages.txt`.

## Running simulations

```bash
# List scenario indices and run two window details
python -m backend.core.simulation_engine --list
python -m backend.core.simulation_engine --scenarios 1,5

# Compute all summaries without producing images
python -m backend.core.simulation_engine --run-all --no-plots

# Select a single file by name, independently of list order
python -m backend.core.simulation_engine --scenario-file scenarios/scenario_1.yaml --use-uniform-mesh
```

Indices are 1-based positions in the current list. Use `--scenario-file` for
a reproducible selection when adding variants. Adaptive meshing is the default.
Plots are written to the working directory unless `--no-plots` is set.

## Comparing details from a description

A useful request in chat is “Start with Scenario 5, keep the 360 mm wall and
150 mm frame setback, and compare 0 to 40 mm of reveal insulation in 10 mm
steps. Show heat loss and where the indoor surface is coldest.” Specify which
dimensions stay fixed, the materials, and the indoor and outdoor conditions
if they differ from the example. The comparison can be reproduced locally
with one command.

```bash
python -m backend.scripts.compare scenarios/scenario_5.yaml \
  --vary reveal_ins_mm=0,10,20,30,40 --target-frsi 0.70 --out results/reveal_comparison
```

Open `results/reveal_comparison/index.html` in a browser. Select any row
to see its cross-section, temperature field and individual surface readings.
Hover over a region for its material and conductivity. The circle marks one
midpoint of the coldest assessed face on the mesh. Coordinates are in mm
from the model origin. When several faces tie, one is shown.

The report works offline and embeds the CSV and each case's editable YAML.
Use **Save case YAML** to rerun a variant with `--scenario-file`. Select the
same mesh mode when rerunning. The output folder also contains
`summary.csv` with full precision values. Running again in that folder
replaces the report and CSV. Source scenarios stay unchanged.

```bash
# Compare independent files, with the first file as the reference
python -m backend.scripts.compare scenarios/scenario_1.yaml scenarios/scenario_3.yaml \
  scenarios/scenario_5.yaml --out results/window_comparison

# Compare frame positions and reveal insulation together
python -m backend.scripts.compare scenarios/scenario_5.yaml \
  --vary win_pos=150,100,50 --vary reveal_ins_mm=30,40 \
  --target-frsi 0.70 --out results/frame_setback_comparison

# Test every combination at two grid spacings, omitting graphics
python -m backend.scripts.compare scenarios/scenario_5.yaml \
  --vary grid_size=2.5,1.25 --vary reveal_ins_mm=0,10,20,30,40 \
  --no-plots --target-frsi 0.70 --out results/reveal_mesh_check
```

- The **first case** is the reference for all differences. Compare like
  sections, air temperatures, surface resistances and assessed materials.
  The optional margin is fRsi minus your chosen study target.
  At 20 °C indoors and −5 °C outdoors a target of 0.70 corresponds to
  12.5 °C. The dashed 12.6 °C isotherm is a separate, fixed plot reference.
- Scenarios 1–9 link `wall_thick` and `win_pos` (setback from the exterior
  masonry face) to the geometry. Scenario 5 also supports `reveal_ins_mm`
  and the facade taper. The window,
  indoor air and shutter rails move together. The reveal stays at its finished
  height as the insulation thickness changes. All these dimensions are in mm.
- `--vary` accepts numeric variables or existing numeric paths such as
  `boundary_conditions.convective.external.T=-5,-10`. Repeating it forms
  every combination in the supplied order. Optional `variable_info` entries
  provide display labels, units and inclusive bounds evaluated after substitution.
- The comparison checks for disconnected input controls, unknown materials
  and elements, and indoor air touching outdoor air across a grid face.
  Check the drawing for clipped or overlapping parts as well. A geometry
  change can still be smaller than the mesh resolution.
- The comparison runs steady-state models. Use `--use-uniform-mesh` for
  uniform spacing. Missing measurements appear as dashes and empty CSV cells.

## Reading the results

The design pass sums heat leaving each air region in W/m. A positive interior
flow means the room loses heat. For two air temperatures and no other heat
sources, the two signed flows should sum to zero. The coupling coefficient
L₂D is the interior flow divided by the indoor–outdoor temperature difference.

**Ψ** is L₂D minus the conductance of the reference assembly. Each
`psi_reference` entry contributes the projected length in metres times
its U-value in W/(m²·K). Supply either `u_value` including both films,
or layer thicknesses in mm for use with the scenario conductivities and
design surface resistances. A missing reference or zero temperature
difference gives `None` (JSON `null`).

Scenarios 1–9 extend the wall 1,500 mm and the window section 500 mm from
the junction. The wall is the only 1D reference. With `reference_window`
enabled, a second solve adds the conductance of the detached window.
It retains the frame, sash, glazing and indoor air on the same mesh,
replaces the rest of the reveal with outdoor air, and cuts the frame base
and far glass edge adiabatically. Omit frame and glass entries from
`psi_reference` to avoid counting the window twice. Check the cut distances
and refine the mesh when adapting this horizontal section.

```yaml
boundary_conditions:
  convective:
    internal_check: { R: 0.25 }
  surface_resistance: { FRAME: 0.13, GLASS: 0.13 }
measurements:
  reference_window: true
  psi_reference:
    - length_mm: 1500
      layers_mm: { WALL: 360, INSULATION: 200 }
  surface_metrics:
    - { name: Wall, type: min, boundary: internal, materials: [WALL, INSULATION], assess: true }
    - { name: Frame, type: min, boundary: internal, materials: [FRAME], assess: false }
    - { name: Glass, type: min, boundary: internal, materials: [GLASS], assess: false }
  derived:
    - { name: Psi, formula: psi_value }
    - { name: fRsi, formula: frsi }
```

**fRsi** uses (minimum assessed interior surface temperature − outdoor
temperature) divided by (indoor temperature − outdoor temperature).
The check pass applies `internal_check.R` (default 0.25 m²·K/W) to the
building fabric. Frame and glazing retain the indoor design resistance
by default. Use `surface_resistance` for material-specific overrides.
These are [assumptions for the horizontal section](https://www.zub-systems.de/de/support/faqs/zub-argos/zub-argos-aenderung-der-waermeuebergangswiderstaende-gemaess-din-4108-2).

Use `assess` to select the interior minima that contribute to fRsi.
If omitted, only minima filtered exclusively to frame or glazing are
excluded. An unfiltered minimum includes all indoor faces. If any assessed
group has no exposed face, fRsi is unavailable. The plotted field comes
from the check pass when requested. Point probes and heat flows always
refer to the design pass.

**Rails** use a solid seal and assume unventilated rectangular cavities.
Setting `params.cavity_emissivity` on a rectangular `CAVITY` calculates
an equivalent conductivity for horizontal heat flow at a 10 °C mean and
a 10 K difference. The examples assume 0.9 on both faces. Check the
[reference conditions](https://www.physibel.be/uploads/knowledge_bases/document/107/VoltraManual.pdf?t=1764682454#page=63)
and ventilation against the actual profile.

**Prescribed temperatures** on a `dirichlet` edge apply at the cell face.
The pipe example uses `boundary_conditions.fixed_materials: { WATER: 10 }`
to hold the water at 10 °C. Include `flux_fixed` in the signed heat
balance for fixed temperatures. The solver leaves L₂D, Ψ and fRsi unset
for these models. All flows are per metre of the 2D section.

**Transient runs** require density in kg/m³ and specific heat in J/(kg·K)
for the solids. Supply `density` and `heat_capacity` locally for materials
without registered values. The implicit solver checks each time step
against the heat equation and falls back to a sparse direct solve when
needed.

**Humidity** in the Streamlit view refers to exposed indoor faces.
The monthly Glaser check flags supersaturation at layer interfaces.
It does not track annual condensate accumulation or drying. The VTT
approximation uses a [climate-dependent growth limit](https://arxiv.org/pdf/1804.02992#page=8).

### Reveal infill before facade insulation

For flush-mounted windows with retained masonry rebates and 60 mm internal
reveal infill, see the [German comparison and recommendations](docs/laibung_ohne_fassadendaemmung.md).
Scenario 13 and its alternatives compare aerated concrete, mineral insulation,
continuous reveal lining, and a local external insulation band for 360/450 mm walls.

```bash
python3 -m backend.scripts.compare_reveal_infill --checks

# Compare the previous position behind the rebate, including a U=1.3 sensitivity
python3 -m backend.scripts.compare_window_position --export-scenarios
```

The study documents its geometry assumptions and numerical limits. These
extended scenarios omit Ψ because they do not define a reference assembly.

### Importing DXF/CAD
The importer converts DXF drawing units to mm before filtering polygons.
Unitless drawings are assumed to use mm.

The application supports importing 2D geometry from **DXF** files. It extracts geometry from:
- **Polylines** (LWPOLYLINE, POLYLINE)
- **Hatches** (HATCH boundaries)
- **Lines** (Automatically stitches connected lines into closed loops)

1.  Open the Web Interface.

2.  Go to the **"Import DXF"** tab.
3.  Upload your `.dxf` file.
4.  Map the DXF Layers to Simulation Materials (e.g., `Layer_0` -> `WALL`).
5.  Click "Convert to Scenario".
6.  Load the generated scenario into the Editor to fine-tune or run simulations.

> **Note:** Binary **DWG** files are not directly supported. Please convert them to DXF first using a tool like *ODA File Converter* or *LibreDWG*.


### Debugging Geometries
To check your geometry definitions without running the full thermal simulation, use the `--geometries-only` flag. This will generate material map images (`geometry_check_*.png`) for visual inspection.
```bash
python -m backend.core.simulation_engine --scenarios 1 --geometries-only
```

### Running the Web Interface
To start the interactive web application:
```bash
python -m streamlit run streamlit_app/app.py
```
Open `http://localhost:8501` in your browser.

#### Transient Simulation (Time-Dependent)
The web interface includes a "Transient Simulation" mode:
1.  Open the **Scenario Editor** tab.
2.  In the Sidebar, expand the **"Transient Simulation"** section.
3.  Check **"Enable Transient"**.
4.  Configure **Duration** (hours) and **Time Step** (seconds).
5.  Click "Run Simulation". The result will be displayed as an animated GIF.

#### Side-by-Side Comparison
The **Compare** tab allows you to select two different scenarios (Reference vs. Proposed) and compare their results directly.
- **Metrics Table**: Shows differences in Psi-value and fRsi factor.
- **Side-by-Side Maps**: Visual comparison of temperature fields.
- **Delta Map**: Plots the temperature difference ($T_{prop} - T_{ref}$) to highlight areas of improvement (requires identical grid dimensions).

### Docker Support
Build and run the containerized application:
```bash
docker build -t thermal-sim .
docker run -p 8501:8501 thermal-sim
```

### Running ISO Verification Tests
To verify the solver accuracy against ISO 10211:
```bash
python -m backend.core.run_iso_tests all
python -m backend.core.run_iso_tests all --mesh uniform
```
The runner checks 28 temperatures against the analytical solution in Case 1 and nine temperatures and the heat flow in Case 2. These checks cover the supplied benchmarks. Separate regression tests exercise Ψ, mirrored geometry and energy conservation.

### Running Unit Tests
Include the numerical integration tests by enabling `--slow`.

```bash
python -m pytest --slow
```

## Configuration (YAML)

Geometries are defined in `.yaml` files. See `scenarios/scenario_1.yaml` for a simple example or `scenarios/scenario_5.yaml` for a complex parametric example.

### A wall with a known solution

This example uses 100 mm of material between indoor and outdoor air. The 1D
reference has the same resistance and height, so Ψ should be close to zero.

```yaml
name: Homogeneous wall
materials:
  - { id: WALL, lambda: 0.5 }
canvas:
  bounds: [0, 120, 0, 60]
  grid: 2
elements:
  - type: rect
    material: AIR_INT
    params: { x: 0, y: 0, width: 10, height: 60 }
  - type: rect
    material: WALL
    params: { x: 10, y: 0, width: 100, height: 60 }
  # Unfilled cells on the right are outdoor air.
measurements:
  psi_reference:
    - { length_mm: 60, layers_mm: { WALL: 100 } }
  derived:
    - { name: Psi, formula: psi_value }
```

### Supported Element Types
-   `rect`: Simple rectangle.
-   `polygon`: Arbitrary polygon defined by a list of points.
-   `wall`: Macro for wall sections.
-   `window_detail`: Macro for standard window frames (Sash + Frame + Glass).
-   `insulation_tapered`: Macro for external insulation with a tapered top edge.

## Boundary Conditions
The window examples use the following defaults.
-   **Interior**: 20.0 °C (Rsi = 0.13 m²K/W)
-   **Exterior**: -5.0 °C (Rse = 0.04 m²K/W)
-   **Surface check** uses Rsi = 0.25 m²K/W for the building fabric and 0.13 m²K/W for frame and glazing.

You can override these standards per scenario in the YAML file:

```yaml
boundary_conditions:
  convective:
    # Essential for Temperature Field
    internal: { T: 22.0, R: 0.13 }
    external: { T: -10.0, R: 0.04 }
    
    internal_check: { R: 0.25 }
    
  # Boundaries with no heat flow
  adiabatic:
    - top
    - right
```

### Visualizing Results
The output plots will display the actual temperatures used (`Ti` and `Te`) in the title, allowing you to instantly verify if your overrides were applied correctly. Note that metric results like **fRsi** and **Psi-value** are generally invariant to the absolute temperature difference, so check absolute temperatures (e.g., `MinT`) to confirm changes.

### Room Profiles (Presets)
Instead of manually specifying temperatures, you can select a **Room Type** from the Inspector panel:

| Room Type | Temperature | RH | Humidity Class |
|-----------|------------|-----|----------------|
| Living Room | 20°C | 50% | 3 |
| Bedroom | 18°C | 50% | 3 |
| Bathroom | 24°C | 70% | 4 |
| Kitchen | 20°C | 65% | 4 |
| Office | 20°C | 45% | 2 |
| Warehouse | 15°C | 40% | 1 |

Values follow **DIN 4108-2** and **EN ISO 13788**. Humidity classes (1-5) are per ISO 13788 Table 2.


## Project structure

- `backend/core/simulation_engine.py` runs the scenarios and assembles measurements.
- `backend/core/solver.py` calculates conductances, solves the field and integrates heat flow.
- `backend/core/boundary.py` handles surface films and padded convective boundaries.
- `backend/core/declarative_geometry.py`, `geometry.py`, `elements.py` and `mesh.py` create the material grid.
- `backend/solver/` contains the C++ kernels and build script.
- `scenarios/` and `library/` contain YAML models and material data.
- `tests/` includes the numerical, API and integration tests.

## React interface

Run the API from the repository root in one terminal and the frontend in a second.

```bash
python -m uvicorn backend.app.main:app --reload --port 8000
```

```bash
cd frontend
npm ci
npm run dev
```

## License

This project is licensed under the **GNU Affero General Public License v3.0 (AGPLv3)**.
See the [LICENSE](LICENSE) file for details.
