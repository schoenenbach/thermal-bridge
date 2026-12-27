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

import copy
import multiprocessing
import numpy as np
import pandas as pd
from typing import Dict, Any, List, Tuple
from backend.core.simulation_engine import solve_scenario
from backend.core.declarative_geometry import DeclarativeGeometry

def get_nested_value(data: Dict[str, Any], path: str, sep: str = '.') -> Any:
    """Get value from nested dictionary using dot notation path."""
    keys = path.split(sep)
    val = data
    for key in keys:
        if isinstance(val, list):
            try:
                key = int(key)
            except ValueError:
                raise ValueError(f"Cannot access list with non-integer key: {key}")
        if isinstance(val, (dict, list)):
            try:
                val = val[key]
            except (KeyError, IndexError):
                 raise KeyError(f"Key '{key}' not found in path '{path}'")
        else:
             raise KeyError(f"Cannot traverse deeper at '{key}' in path '{path}'")
    return val

def set_nested_value(data: Dict[str, Any], path: str, value: Any, sep: str = '.') -> None:
    """Set value in nested dictionary using dot notation path."""
    keys = path.split(sep)
    ref = data
    for i, key in enumerate(keys[:-1]):
        if isinstance(ref, list):
            try:
                key = int(key)
            except ValueError:
                raise ValueError(f"Cannot access list with non-integer key: {key}")
        
        if isinstance(ref, (dict, list)):
             ref = ref[key]
        else:
             raise KeyError(f"Cannot traverse deeper at '{key}' in path '{path}'")
            
    last_key = keys[-1]
    if isinstance(ref, list):
        try:
            last_key = int(last_key)
        except ValueError:
             raise ValueError(f"Cannot access list with non-integer key: {last_key}")
    ref[last_key] = value

def flatten_dict(d: Dict[str, Any], parent_key: str = '', sep: str = '.') -> Dict[str, Any]:
    """Flatten a nested dictionary efficiently, handling lists as indices."""
    items = []
    for k, v in (d.items() if isinstance(d, dict) else enumerate(d)):
        k = str(k)
        new_key = f"{parent_key}{sep}{k}" if parent_key else k
        if isinstance(v, dict):
            items.extend(flatten_dict(v, new_key, sep=sep).items())
        elif isinstance(v, list):
             for i, item in enumerate(v):
                 list_key = f"{new_key}{sep}{i}"
                 if isinstance(item, (dict, list)):
                     items.extend(flatten_dict(item, list_key, sep=sep).items())
                 else:
                     items.append((list_key, item))
        else:
            items.append((new_key, v))
    return dict(items)

def _model_inputs(geom):
    """Fingerprint the physical calculation independently of output definitions."""
    shapes = [(s.material_id, s.lambda_w_mk, [(p.x, p.y) for p in s.points])
              for s in geom.get_regions()]
    return geom.model.canvas, geom.model.boundary_conditions, geom.model.refinement_zones, shapes


def validate_sweep_axis(source, base, path, values):
    """Reject controls that only change the reference, labels or measurements."""
    try:
        original = get_nested_value(source, path)
    except (KeyError, ValueError) as exc:
        raise ValueError(f"Unknown parameter {path!r}") from exc
    if type(original) not in (int, float):
        raise ValueError(f"{path} must be a numeric input")
    trial = copy.deepcopy(source)
    different = next((v for v in values if v != original), original + 1)
    set_nested_value(trial, path, float(different))
    # Cross-variable bounds are checked on each complete combination.
    trial.pop("variable_info", None)
    if _model_inputs(DeclarativeGeometry(trial, strict=True)) == _model_inputs(base):
        raise ValueError(f"{path} does not change the geometry, materials, mesh or boundaries")


def _worker_run_scenario(args: Tuple[Dict[str, Any], str, float]) -> Dict[str, Any]:
    """Worker function to run a single simulation."""
    config, param_path, value = args
    
    # Update configuration
    try:
        updated_config = copy.deepcopy(config)
        set_nested_value(updated_config, param_path, value)
    except Exception as e:
        return {"value": value, "error": f"Failed to update config: {e}"}

    # Run simulation
    try:
        # Wrap config in scenario definition
        scenario_def = {
            "name": f"Sweep_{param_path}_{value}",
            "file_suffix": "sweep",
            "cfg": updated_config
        }
        
        result = solve_scenario(scenario_def, use_adaptive_mesh=True, render_plot=False)
        measurements = result.get("measurements", {})
        psi = measurements.get("Psi", measurements.get("psi_value", {}))
        return {
            "value": value,
            "psi_value": result.get("psi_value", psi.get("value")),
            "fRsi": result.get("frsi_factor", measurements.get("fRsi", {}).get("value")),
            "error": None,
        }
    except Exception as e:
        return {"value": value, "error": str(e)}

class BatchSimulator:
    def __init__(self, base_config: Dict[str, Any]):
        self.base_config = base_config

    def get_optimizable_parameters(self) -> Dict[str, Any]:
        """Return a flat dictionary of parameters that can be optimized."""
        base = DeclarativeGeometry(self.base_config, strict=True)
        parameters = {}
        for path, number in flatten_dict(self.base_config).items():
            if type(number) not in (int, float) or path.startswith(("measurements.", "variable_info.")):
                continue
            if path.endswith(".solver_id"):
                continue
            try:
                validate_sweep_axis(self.base_config, base, path, [number * 1.01 if number else 0.1])
            except (ValueError, ArithmeticError):
                continue
            parameters[path] = number
        return parameters

    def run_sweep(self, param_path: str, start: float, end: float, step: float) -> pd.DataFrame:
        """Run a parameter sweep."""
        
        # Generated values
        try:
             # Ensure step is positive and loop makes sense
             if step <= 0: raise ValueError("Step must be positive")
             if start > end: start, end = end, start
             
             values = np.arange(start, end + step, step)
             # Filter to not exceed end significantly due to float errors
             values = values[values <= end + 1e-9]
        except Exception as e:
             raise ValueError(f"Invalid range generation: {e}")

        base = DeclarativeGeometry(self.base_config, strict=True)
        validate_sweep_axis(self.base_config, base, param_path, values)
        # Prepare tasks
        tasks = [(self.base_config, param_path, val) for val in values]
        
        # Run in parallel
        cpu_count = min(len(tasks), max(1, multiprocessing.cpu_count() - 1))
        
        results = []
        with multiprocessing.Pool(processes=cpu_count) as pool:
             results = pool.map(_worker_run_scenario, tasks)
             
        # Aggregate
        df = pd.DataFrame(results)
        return df
