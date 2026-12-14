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
- Scenario 5 links `wall_thick`, `win_pos` (setback from the exterior masonry
  face), `reveal_ins_mm` and the facade taper to the geometry. The window,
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

**Ψ** is L₂D minus the sum of each reference U-value times its projected
length in metres. The solver returns `None` (JSON `null`) when a reference
is missing or when the temperature difference is zero. To migrate a custom
scenario, add `measurements.psi_reference`. Each section uses either a U-value
in W/(m²·K), including the films, or a mapping of scenario materials to layer
thicknesses in mm. The latter uses the design surface resistances and the
conductivities declared under `materials`.

```yaml
measurements:
  psi_reference:
    - length_mm: 250
      layers_mm: { WALL: 360, INSULATION: 200 }
    - { length_mm: 130, u_value: 1.3 }
    - { length_mm: 120, u_value: 1.1 }
  surface_metrics:
    - { name: MinT_Wall, type: min, boundary: internal, materials: [WALL] }
  derived:
    - { name: Psi, formula: psi_value }
    - { name: fRsi, formula: frsi }
```

Scenarios 1–9 use the projected wall, frame including the sash, and exposed
glazing lengths. The pipe example compares a 2D section to the undisturbed
floor of the same width. Its Ψ is a per-metre result and cannot describe
the total heat loss of a single 3D penetration.

**fRsi** uses (minimum interior surface temperature − outdoor temperature)
divided by (indoor temperature − outdoor temperature). When requested, the
second pass uses `internal_check.R` (default 0.25 m²·K/W). Interior minima
named `MinT*` select the assessed surfaces. If none have that prefix, all
interior minima are used. A missing surface yields an unavailable result.
The plotted field comes from this pass when present. Point probes and heat
flows always refer to the design pass.

### Importing DXF/CAD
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
The runner compares one temperature in Case 1 and nine temperatures and heat flow in Case 2. These checks cover the supplied benchmarks. Separate regression tests exercise Ψ, mirrored geometry and energy conservation.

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
-   **Condensation Check**: Rsi = 0.25 m²K/W (used in a second pass for fRsi calculation).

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