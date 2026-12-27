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
Simulation API Routes.

Provides endpoints for running simulations and parameter sweeps.
"""

import asyncio
import time
from fastapi import APIRouter, HTTPException, BackgroundTasks

from backend.app.models import (
    SimulationRequest,
    SimulationResult,
    SimulationMetrics,
    TemperatureData,
    OptimizationRequest,
    OptimizationResult,
    OptimizationPoint,
    JobCreatedResponse,
)
from backend.app.jobs import job_manager
import numpy as np

router = APIRouter()

def compress_temperature_data(temp_array: np.ndarray, canvas_width: float, 
                               canvas_height: float, max_resolution: int = 200, *,
                               mesh=None) -> TemperatureData:
    """
    Downsample and compress temperature array for frontend rendering.
    
    Args:
        temp_array: 2D numpy array of temperatures
        canvas_width: Canvas width in mm
        canvas_height: Canvas height in mm
        max_resolution: Maximum grid dimension (larger grids are downsampled)
    
    Returns:
        TemperatureData model ready for JSON serialization
    """
    rows, cols = temp_array.shape
    
    # The canvas expects equally spaced pixels. Sample the containing cell
    # at each pixel centre in physical coordinates, without blending across air films.
    def indices(axis, count):
        n = min(count, max_resolution)
        edges = np.asarray(mesh[axis]) if mesh else np.arange(count + 1)
        centres = edges[0] + (np.arange(n) + 0.5) * (edges[-1] - edges[0]) / n
        return np.searchsorted(edges, centres, side="right") - 1

    downsampled = temp_array[np.ix_(indices("y_coords", rows), indices("x_coords", cols))]

    # Round to 2 decimal places to reduce JSON size
    data = np.round(downsampled, 2).tolist()
    
    return TemperatureData(
        data=data,
        width=float(canvas_width),
        height=float(canvas_height),
        temp_min=float(np.min(temp_array)),
        temp_max=float(np.max(temp_array)),
        rows=len(data),
        cols=len(data[0]) if data else 0
    )


def _simulate(request: SimulationRequest, progress_callback=None) -> SimulationResult:
    """The HTTP and WebSocket endpoints expose the same solver results."""
    from backend.core.simulation_engine import solve_scenario

    start = time.perf_counter()
    scenario = request.scenario.copy()
    if request.override_grid_size and request.override_grid_size > 0 and "canvas" in scenario:
        scenario["canvas"] = {**scenario["canvas"], "grid": request.override_grid_size}
    if request.transient_enabled:
        scenario["transient"] = {**scenario.get("transient", {}), "enabled": True}

    results = solve_scenario(
        {"name": scenario.get("name", "simulation"), "cfg": scenario},
        use_adaptive_mesh=request.use_adaptive_mesh,
        progress_callback=progress_callback,
        render_plot=False,
    )
    metrics = SimulationMetrics(
        psi_value=results.get("psi_value"),
        frsi_factor=results.get("frsi_factor"),
        temp_min=results.get("temp_min"),
        cold_spot=results.get("cold_spot"),
        temp_max=results.get("temp_max"),
        heat_flux_interior=results.get("flux_int"),
        heat_flux_exterior=results.get("flux_ext"),
        heat_flux_fixed=results.get("flux_fixed"),
        l2d=results.get("l2d"),
        reference_conductance=results.get("reference_conductance"),
        solver_iterations=results.get("iterations"),
        computation_time_ms=(time.perf_counter() - start) * 1000,
    )
    return SimulationResult(
        success=True,
        metrics=metrics,
        temperature_data=compress_temperature_data(
            results["temp"], results["canvas_width"], results["canvas_height"], mesh=results.get("mesh")
        ),
        measurements=results["measurements"],
    )


@router.post("/run", response_model=SimulationResult)
async def run_simulation(request: SimulationRequest):
    """Run a thermal bridge simulation."""
    try:
        return await asyncio.to_thread(_simulate, request)
    except Exception as exc:
        return SimulationResult(success=False, error=str(exc))


@router.post("/optimize", response_model=OptimizationResult)
async def run_optimization(request: OptimizationRequest):
    """Run parameter sweep optimization."""
    from backend.core.batch_simulator import BatchSimulator
    
    try:
        simulator = BatchSimulator(request.scenario)
        
        # Run sweep
        results_df = await asyncio.to_thread(
            simulator.run_sweep, param_path=request.variable,
            start=request.start,
            end=request.end,
            step=request.step
        )
        
        # Convert to response format
        points = []
        for row in results_df.astype(object).where(results_df.notna(), None).to_dict("records"):
            points.append(OptimizationPoint(
                variable_value=row["value"],
                psi_value=row.get('psi_value'),
                frsi_factor=row.get("fRsi"),
                success=not row.get('error')
            ))
        
        # Find optimal
        valid_points = [p for p in points if p.success and p.psi_value is not None]
        if valid_points:
            best = min(valid_points, key=lambda p: p.psi_value)
            optimal_value = best.variable_value
            optimal_psi = best.psi_value
        else:
            optimal_value = None
            optimal_psi = None
        
        return OptimizationResult(
            success=True,
            variable=request.variable,
            points=points,
            optimal_value=optimal_value,
            optimal_psi=optimal_psi
        )
        
    except Exception as e:
        return OptimizationResult(
            success=False,
            variable=request.variable,
            error=str(e)
        )


@router.get("/results/{result_id}")
async def get_result(result_id: str):
    """Get a stored simulation result."""
    # TODO: Implement result storage and retrieval
    raise HTTPException(status_code=501, detail="Result storage not yet implemented")


# --- Async / WebSocket Support ---


async def _run_simulation_task(job_id: str, request: SimulationRequest):
    """
    Background task to run simulation (in thread pool) and push updates.
    """
    loop = asyncio.get_running_loop()

    def progress_handler(phase, step, total, delta):
        coro = job_manager.set_progress(job_id, phase, step, total)
        asyncio.run_coroutine_threadsafe(coro, loop)

    try:
        result = await asyncio.to_thread(_simulate, request, progress_handler)
        await job_manager.set_complete(job_id, result)
    except Exception as exc:
        await job_manager.set_error(job_id, str(exc))


@router.post("/run-async", response_model=JobCreatedResponse)
async def run_simulation_async(request: SimulationRequest, background_tasks: BackgroundTasks):
    """
    Start simulation job asynchronously. 
    Returns job_id to subscribe via WebSocket /api/ws/simulation/{job_id}.
    """
    job_id = job_manager.create_job()
    
    # Add to background tasks (FastAPI runs these ensuring event loop is not blocked)
    # But since _run_simulation_task manages the thread pool execution, 
    # we can just schedule it as a coroutine.
    background_tasks.add_task(_run_simulation_task, job_id, request)
    
    return JobCreatedResponse(
        job_id=job_id,
        ws_url=f"/api/ws/simulation/{job_id}"
    )
