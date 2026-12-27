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
Mesh Module for Thermal Bridge Calculations

Provides adaptive mesh generation based on geometry hints:
- AdaptiveMesh: Non-uniform rectilinear mesh with refinement zones
- UniformMesh: Simple uniform grid for simpler cases
"""

import numpy as np
from typing import List, Tuple, TYPE_CHECKING

if TYPE_CHECKING:
    from backend.core.geometry import GeometryBuilder


class AdaptiveMesh:
    """
    Generates non-uniform rectilinear mesh from backend.core.geometry hints.
    
    The mesh is constructed by:
    1. Collecting critical X/Y points from backend.core.geometry (material boundaries)
    2. Filling intervals between critical points with appropriate resolution
    3. Applying refinement zones for higher density in detail areas
    
    Attributes:
        x_coords: 1D array of cell face X coordinates (mm)
        y_coords: 1D array of cell face Y coordinates (mm)
        xc: 1D array of cell center X coordinates (mm)
        yc: 1D array of cell center Y coordinates (mm)
        dx_array: 1D array of cell widths (mm)
        dy_array: 1D array of cell heights (mm)
        nx: Number of cells in X direction
        ny: Number of cells in Y direction
    """
    
    def __init__(self, geometry: 'GeometryBuilder'):
        self.geometry = geometry
        self.x_coords = None
        self.y_coords = None
        self.xc = None
        self.yc = None
        self.dx_array = None
        self.dy_array = None
        self.nx = 0
        self.ny = 0
        self._generated = False
        
    def generate(self):
        """Build the mesh based on geometry configuration."""
        if self._generated:
            return
            
        config = self.geometry.get_canvas_config()
        crit_x = self.geometry.get_critical_x_points()
        crit_y = self.geometry.get_critical_y_points()
        refine_zones = self.geometry.get_refinement_zones()
        
        # Build X coordinates
        self.x_coords = self._build_coords_1d(
            crit_x, 
            config.x_min_mm, 
            config.x_max_mm,
            config.default_dx_mm,
            [(z.x_min, z.x_max, z.target_dx, z.priority, z.grading) for z in refine_zones]
        )
        
        # Build Y coordinates
        self.y_coords = self._build_coords_1d(
            crit_y,
            config.y_min_mm,
            config.y_max_mm,
            config.default_dy_mm,
            [(z.y_min, z.y_max, z.target_dy, z.priority, z.grading) for z in refine_zones]
        )
        
        # Compute cell properties
        self.dx_array = np.diff(self.x_coords)
        self.dy_array = np.diff(self.y_coords)
        self.xc = (self.x_coords[:-1] + self.x_coords[1:]) / 2.0
        self.yc = (self.y_coords[:-1] + self.y_coords[1:]) / 2.0
        self.nx = len(self.xc)
        self.ny = len(self.yc)
        
        self._generated = True
        
    def _build_coords_1d(self, 
                         critical_points: List[float],
                         coord_min: float,
                         coord_max: float,
                         default_dh: float,
                         refinement_1d: List[Tuple[float, float, float, int, float]]
                        ) -> np.ndarray:
        """
        Build 1D coordinate array with refinement and grading.
        
        Args:
            critical_points: Points where mesh nodes should align
            coord_min, coord_max: Domain bounds
            default_dh: Default cell size
            refinement_1d: List of (min, max, target_dh, priority, grading) tuples
            
        Returns:
            1D numpy array of face coordinates
        """
        if not (np.isfinite(default_dh) and default_dh > 0 and coord_max > coord_min):
            raise ValueError("A positive grid spacing and increasing mesh bounds are required")
        crit = {coord_min, coord_max, *critical_points}
        for start, end, size, _, grading in refinement_1d:
            if not (0 < size < np.inf and 1 <= grading < np.inf):
                raise ValueError("Refinement spacing must be positive and grading at least one")
            crit.update((start, end))
        crit = sorted(p for p in crit if coord_min <= p <= coord_max)
        coords = [coord_min]
        for end in crit[1:]:
            start = coords[-1]
            dist = end - start
            if dist < 1e-9:
                coords[-1] = end
                continue
            mid = (start + end) / 2
            active = (zone for zone in refinement_1d if zone[0] <= mid <= zone[1])
            zone = max(active, key=lambda z: z[3], default=None)
            target, grading = (zone[2], zone[4]) if zone else (default_dh, 1.0)
            target = min(default_dh, target)
            if grading == 1 or target == default_dh or dist <= 2 * target:
                count = int(np.ceil(dist / target))
                coords.extend(np.linspace(start, end, count + 1)[1:])
                continue

            # Grow symmetrically away from both interfaces. Scale all widths
            # together so an arbitrary remainder cannot create a sliver cell.
            widths = []
            remaining = dist
            step = target
            while remaining > 2 * step:
                widths.append(step)
                remaining -= 2 * step
                step = min(step * grading, default_dh)
            centre = [step] * (1 if remaining <= step else 2)
            cumulative = np.cumsum(widths + centre + widths[::-1])
            coords.extend(start + dist * cumulative[:-1] / cumulative[-1])
            coords.append(end)
        return np.array(coords)

    @property
    def width_mm(self) -> float:
        """Total domain width in mm."""
        return self.x_coords[-1] - self.x_coords[0]
    
    @property
    def height_mm(self) -> float:
        """Total domain height in mm."""
        return self.y_coords[-1] - self.y_coords[0]
    
    def get_meshgrid(self) -> Tuple[np.ndarray, np.ndarray]:
        """Return 2D arrays of cell center coordinates (X, Y)."""
        return np.meshgrid(self.xc, self.yc)
    
    def info(self) -> str:
        """Return summary string of mesh properties."""
        if not self._generated:
            return "Mesh not generated"
        return (f"AdaptiveMesh: {self.nx} x {self.ny} cells "
                f"({self.width_mm:.1f} x {self.height_mm:.1f} mm)")


class UniformMesh:
    """
    Simple uniform rectilinear mesh.
    
    Use for simple geometries or when adaptive meshing is not needed.
    """
    
    def __init__(self, geometry: 'GeometryBuilder', grid_size_mm: float = None):
        self.geometry = geometry
        self.grid_size_mm = grid_size_mm
        self.x_coords = None
        self.y_coords = None
        self.xc = None
        self.yc = None
        self.dx_array = None
        self.dy_array = None
        self.nx = 0
        self.ny = 0
        self._generated = False
        
    def generate(self):
        """Build uniform mesh from canvas bounds."""
        if self._generated:
            return
            
        config = self.geometry.get_canvas_config()
        
        # Use provided grid size or default from canvas
        dh = self.grid_size_mm if self.grid_size_mm is not None else config.default_dx_mm

        if not (0 < dh < np.inf and config.width_mm > 0 and config.height_mm > 0):
            raise ValueError("A positive grid spacing and increasing mesh bounds are required")
        self.nx = int(np.ceil(config.width_mm / dh))
        self.ny = int(np.ceil(config.height_mm / dh))
        self.x_coords = np.linspace(config.x_min_mm, config.x_max_mm, self.nx + 1)
        self.y_coords = np.linspace(config.y_min_mm, config.y_max_mm, self.ny + 1)
        self.dx_array = np.diff(self.x_coords)
        self.dy_array = np.diff(self.y_coords)

        self.xc = (self.x_coords[:-1] + self.x_coords[1:]) / 2.0
        self.yc = (self.y_coords[:-1] + self.y_coords[1:]) / 2.0
        
        self._generated = True
        
    @property
    def width_mm(self) -> float:
        return self.x_coords[-1] - self.x_coords[0]
    
    @property
    def height_mm(self) -> float:
        return self.y_coords[-1] - self.y_coords[0]
    
    def get_meshgrid(self) -> Tuple[np.ndarray, np.ndarray]:
        return np.meshgrid(self.xc, self.yc)
    
    def info(self) -> str:
        if not self._generated:
            return "Mesh not generated"
        return (f"UniformMesh: {self.nx} x {self.ny} cells "
                f"({self.width_mm:.1f} x {self.height_mm:.1f} mm), "
                f"dx={self.dx_array[0]:.3f}mm, dy={self.dy_array[0]:.3f}mm")
