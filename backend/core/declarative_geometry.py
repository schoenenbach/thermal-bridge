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
Declarative Geometry Loader
Parses YAML scenario files to construct a SketchGeometry.
"""

import math
import yaml
from typing import Dict, Any, List, Union
from backend.core.geometry import SketchGeometry, MaterialID, RefinementZone
from backend.core import elements
from backend.core.scenario_schema import Scenario, MaterialDef
from library.material_registry import MaterialRegistry
import re

class DeclarativeGeometry(SketchGeometry):
    """
    Geometry defined by a YAML configuration file.
    Supports parametric definitions via variables and both 
    polygon-based (raw) and element-based (macro) construction.
    """
    
    def __init__(self, yaml_content: Union[str, Dict[str, Any]], *, strict=False):
        super().__init__()
        self.strict = strict
        
        if isinstance(yaml_content, str):
            self.data = yaml.safe_load(yaml_content)
        else:
            self.data = yaml_content
            
        self.vars = dict(self.data.get('variables', {}))
        self._resolve_variables()
        
        # --- Validate with Pydantic ---
        try:
            self.model = Scenario(**self.data)
        except Exception as e:
            print(f"[FATAL] Schema Validation Failed for scenario '{self.data.get('name', 'Unknown')}':")
            print(e)
            raise e
            
        # Check bounds after substitution, including bounds defined by other inputs.
        for key, info in self.model.variable_info.items():
            value = self.model.variables.get(key)
            for number in (value, info.min, info.max):
                if number is not None and (isinstance(number, str) or not math.isfinite(number)):
                    raise ValueError(f"{key} and its limits must resolve to finite numbers")
            if value is None:
                raise ValueError(f"Unknown variable {key!r} in variable_info")
            if info.min is not None and value < info.min:
                raise ValueError(f"{key} must be at least {info.min:g} {info.unit}")
            if info.max is not None and value > info.max:
                raise ValueError(f"{key} must be at most {info.max:g} {info.unit}")

        # 1. Register Local Materials
        self._register_materials()
        
        # 2. Setup Canvas
        self._setup_canvas()
        
        # 3. Define Points
        self._define_points()
        
        # 4. Build Elements (Recursive for components)
        self._build_elements()
        
    def _resolve_variables(self):
        """
        Resolve variables recursively with expressions support.
        Handles:
        - Simple substitution: ${var} -> value
        - String interpolation: prefix_${var} -> prefix_value
        - Math expressions: ${a} + ${b} -> result
        """
        max_iterations = 10
        safe_scope = {"__builtins__": None, "math": math, "abs": abs, "min": min, "max": max}
        
        for _ in range(max_iterations):
            changes_count = 0
            current_vars = self.vars.copy()
            
            for key, val in self.vars.items():
                if isinstance(val, str) and "${" in val:
                    resolved = self._substitute_and_eval(val, current_vars, safe_scope)
                    if resolved != val:
                        self.vars[key] = resolved
                        changes_count += 1
            if changes_count == 0: break
        
        self.data = self._recursive_resolve(self.data, self.vars, safe_scope)

    def _substitute_and_eval(self, val_str: str, context: Dict[str, Any], scope: Dict[str, Any]) -> Any:
        if not isinstance(val_str, str): return val_str
        pattern = r"\$\{(\w+)\}"
        matches = list(re.finditer(pattern, val_str))
        if not matches: return val_str
            
        if len(matches) == 1 and matches[0].group(0) == val_str:
            return context.get(matches[0].group(1), val_str)

        new_val = val_str
        for match in matches:
            var_name = match.group(1)
            if var_name in context:
                val = context[var_name]
                if isinstance(val, str) and "${" in val: continue
                new_val = new_val.replace(match.group(0), str(val))
                
        if "${" not in new_val:
            try:
                return eval(new_val, scope)
            except (SyntaxError, NameError, TypeError):
                return new_val
        return new_val

    def _recursive_resolve(self, data: Any, context: Dict[str, Any], scope: Dict[str, Any]) -> Any:
        if isinstance(data, dict):
            return {k: self._recursive_resolve(v, context, scope) for k, v in data.items()}
        elif isinstance(data, list):
            return [self._recursive_resolve(v, context, scope) for v in data]
        elif isinstance(data, str) and "${" in data:
            return self._substitute_and_eval(data, context, scope)
        else:
            return data
            
    def _register_materials(self):
        """Keep material properties and any generated IDs local to this scenario."""
        registry = MaterialRegistry.get()
        self.local_materials = {}
        next_id = max([99, *registry.solver_id_map,
                       *(m.solver_id for m in self.model.materials if m.solver_id is not None)]) + 1
        for mat in self.model.materials:
            if mat.solver_id is None:
                mat.solver_id = getattr(MaterialID, mat.id, None)
            if mat.solver_id is None:
                mat.solver_id = next_id
                next_id += 1
            self.local_materials[mat.id] = mat

    def material_id(self, name):
        """Look up measurement filters without silently substituting WALL."""
        if isinstance(name, int):
            return name
        prop = self.local_materials.get(name) or MaterialRegistry.get().get_by_id(name)
        return prop.solver_id if prop else getattr(MaterialID, name.upper(), None)

    def material_name(self, solver_id):
        """Return the scenario's own label for a measured face."""
        for material in self.local_materials.values():
            if material.solver_id == solver_id:
                return material.id
        prop = MaterialRegistry.get().solver_id_map.get(solver_id)
        if prop is not None:
            return prop.id
        return next((name for name, mid in vars(MaterialID).items() if mid == solver_id),
                    str(solver_id))

    def _storage_property(self, mid, key, fallback):
        name = self.material_name(mid)
        local = self.local_materials.get(name)
        value = getattr(local, key, None)
        if value is not None:
            return value
        prop = MaterialRegistry.get().get_by_id(name)
        if prop is not None:
            return getattr(prop, key)
        legacy_id = getattr(MaterialID, name, None)
        if legacy_id is not None:
            return fallback(legacy_id)
        raise ValueError(f"Transient simulation requires {key} for material {name!r}")

    def get_material_density(self, material_id):
        return self._storage_property(material_id, "density", super().get_material_density)

    def get_material_heat_capacity(self, material_id):
        return self._storage_property(material_id, "heat_capacity", super().get_material_heat_capacity)

    def _setup_canvas(self):
        self.set_canvas(
            x_min=self.model.canvas.x_min,
            x_max=self.model.canvas.x_max,
            y_min=self.model.canvas.y_min,
            y_max=self.model.canvas.y_max,
            grid_mm=self.model.canvas.grid
        )
        
    def _define_points(self):
        for name, coords in self.model.points.items():
            self.add_point(name, float(coords[0]), float(coords[1]))

    def _resolve_material(self, mat_val: Union[str, int]) -> tuple[int, float]:
        """Resolve material ID/Lambda from string or int."""
        
        # 1. Direct Integer (Legacy or Solver ID)
        if isinstance(mat_val, int):
            name = self.material_name(mat_val)
            if name == str(mat_val):
                raise ValueError(f"Unknown numeric material ID {mat_val}")
            mat_val = name
            
        # 2. String Lookup
        prop = self.local_materials.get(mat_val) or MaterialRegistry.get().get_by_id(mat_val)
        if prop:
            return (prop.solver_id, prop.lambda_val)
            
        # 3. Fallback (Global Defaults / Legacy Map)
        # We keep the legacy map for backward compatibility with 'WALL' etc not defined in YAML
        from backend.core.config import (
            MAT_WALL, MAT_INSULATION, MAT_REVEAL_INSULATION, MAT_FRAME_EQ, MAT_GLASS_UG11,
            MAT_STYRODUR, MAT_ALUMINUM, MAT_CAVITY_ISO
        )
        MAT_MAP = {
            "WALL": (MaterialID.WALL, MAT_WALL),
            "INSULATION": (MaterialID.INSULATION, MAT_INSULATION),
            "REVEAL_INS": (MaterialID.REVEAL_INS, MAT_REVEAL_INSULATION),
            "STYRODUR": (MaterialID.STYRODUR, MAT_STYRODUR),
            "CONCRETE": (MaterialID.CONCRETE, 1.15),
            "WOOD": (MaterialID.WOOD, 0.12),
            "FRAME": (MaterialID.FRAME, MAT_FRAME_EQ),
            "SPACER": (MaterialID.SPACER, 0.14),
            "GLASS": (MaterialID.GLASS, MAT_GLASS_UG11),
            "ALUMINUM": (MaterialID.ALUMINUM, MAT_ALUMINUM),
            "AIR_INT": (MaterialID.AIR_INT, 0.025),
            "AIR_EXT": (MaterialID.AIR_EXT, 0.025),
            "CAVITY": (MaterialID.CAVITY, MAT_CAVITY_ISO)
        }

        
        # Case-insensitive lookup for legacy map
        mat_upper = str(mat_val).upper()
        if mat_upper in MAT_MAP:
            return MAT_MAP[mat_upper]
            
        if self.strict:
            raise ValueError(f"Unknown material '{mat_val}'")
        print(f"[WARNING] Unknown material '{mat_val}', defaulting to WALL")
        return (MaterialID.WALL, MAT_WALL)

    def _build_elements(self):
        for el_dict in self.model.elements:
            self._instantiate_element(el_dict)
            
    def _instantiate_element(self, el_dict: Dict[str, Any], offset_x: float = 0, offset_y: float = 0):
        # 1. Check if it's a Component Definition
        el_type = el_dict.get('type')
        if el_type in self.model.definitions:
            self._instantiate_component(el_type, el_dict.get('params', {}), offset_x, offset_y)
            return

        # 2. Regular Element Construction
        # Prepare Params
        p = el_dict.get('params', {}).copy()
        
        # Merge top-level keys into params (legacy support + convenience)
        for k,v in el_dict.items():
            if k not in ['type', 'params', 'material', 'lambda', 'name', 'points']:
                p[k] = v
        
        # Apply Offsets (for recursive components)
        if offset_x != 0 or offset_y != 0:
            if 'x' in p: p['x'] = float(p['x']) + offset_x
            if 'y' in p: p['y'] = float(p['y']) + offset_y
            if 'x_base' in p: p['x_base'] = float(p['x_base']) + offset_x
            # Add more coord shifts if needed (e.g. polygon points? complex)
            
        # Common Props
        name = el_dict.get('name', f"{el_type}")
        mat_raw = el_dict.get('material', 'WALL')
        
        mat_id, mat_lambda = self._resolve_material(mat_raw)
        if 'lambda' in el_dict and el_dict['lambda'] is not None:
            mat_lambda = float(el_dict['lambda'])
            
        if el_type == "window_detail":
            for key, material in (("mat_frame_lambda", "FRAME"), ("mat_glass_lambda", "GLASS")):
                if material in self.local_materials:
                    p.setdefault(key, self.local_materials[material].lambda_val)
        if p.get("cavity_emissivity") is not None:
            from backend.core.cavity import calculate_lambda_eq
            if el_type != "rect" or mat_id != MaterialID.CAVITY:
                raise ValueError("cavity_emissivity requires a rectangular CAVITY")
            # Horizontal heat flow, reference mean temperature 10 °C and 10 K difference.
            eps = float(p.pop("cavity_emissivity"))
            mat_lambda = calculate_lambda_eq(float(p["width"]) / 1000, 15, 5, eps, eps,
                                            b=float(p["height"]) / 1000)
        if not (0 < mat_lambda < math.inf):
            raise ValueError(f"Invalid conductivity for {name}")
        p['name'] = name
        p['material_id'] = mat_id
        p['lambda_val'] = mat_lambda
        
        # Special Types
        if el_type == 'polygon':
            pt_names = el_dict.get('points', [])
            if self.strict and len(pt_names) < 3:
                raise ValueError(f"Polygon '{name}' needs at least three points")
            if pt_names:
                self.add_shape(pt_names, mat_id, mat_lambda, name)
            return
            
        # Factory
        try:
            elements.Factory.create(el_type, self, allow_fallback=not self.strict, **p).build()
        except Exception as e:
            if self.strict:
                raise ValueError(f"Cannot build '{name}' ({el_type}): {e}") from e
            print(f"[ERROR] Build failed for '{name}' ({el_type}): {e}")

    def _instantiate_component(self, comp_name: str, params: Dict[str, Any], off_x: float, off_y: float):
        definition = self.model.definitions[comp_name]
        
        # TODO: Parameter substitution within component definition?
        # The variables logic handled top-level substitution.
        # But if a component has params like {x: "$x_base"}, we need to substitute using the *call time* params.
        # This is essentially a micro-scope resolution.
        
        # For simplicity, let's assume component geometry is defined relative to 0,0 
        # or uses explicit offset logic. 
        # But wait, usually components need parameter passing.
        
        # Let's perform a mini-substitution on the definition's elements using `params`
        scope = {"__builtins__": None, "math": math}
        
        # We need to deep copy the definition elements to avoid mutating the template
        import copy
        def_elements = copy.deepcopy(definition.elements)
        
        # Resolve 'params' inside the definition elements using the provided 'params'
        # Convert Pydantic models to dicts for our resolver
        # Actually `definition.elements` are `ElementBase` models.
        
        context = params.copy() # The values passed from caller
        
        # Add basic offsets to context if helpful? No, keep pure.
        
        for sub_el in def_elements:
            # sub_el is ElementBase
            sub_dict = sub_el.model_dump()
            
            # Resolve Only Params? Or everything?
            resolved_sub = self._recursive_resolve(sub_dict, context, scope)
            
            # Instantiate (recursive)
            # We pass off_x/off_y to shift the result
            self._instantiate_element(resolved_sub, offset_x=off_x, offset_y=off_y)

    def get_refinement_zones(self):
        """
        Return refinement zones parsed from YAML configuration,
        plus auto-generated zones at material boundaries.
        """
        from backend.core.geometry import RefinementZone
        zones = []
        
        # 1. Parse explicit zones from YAML (high priority)
        for z in self.model.refinement_zones:
            zones.append(RefinementZone(
                x_min=z.x_min,
                x_max=z.x_max,
                y_min=z.y_min,
                y_max=z.y_max,
                target_dx=z.target_dx,
                target_dy=z.target_dy if z.target_dy is not None else z.target_dx,
                priority=z.priority,
                grading=z.grading
            ))
        
        # Geometric grading starts at each critical material coordinate.
        # This avoids refining the entire bounding box of a long wall.
        config = self.get_canvas_config()
        dh = config.default_dx_mm
        if dh > 0.25 and len(self.get_regions()) > 1:
            zones.append(RefinementZone(
                config.x_min_mm, config.x_max_mm, config.y_min_mm, config.y_max_mm,
                max(0.25, dh / 4), priority=-1, grading=1.25,
            ))
        return zones

    def get_boundary_conditions(self) -> dict:
        # Convert Pydantic BC model to dict format expected by Solver
        return self.model.boundary_conditions.model_dump()
