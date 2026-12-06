from datetime import datetime

from .invariants import axis_for_direction
from .models import (
    Axis,
    Direction,
    JunctionConfig,
    JunctionState,
    VehicleStatus,
    VehicleType,
)

PRIORITY_WEIGHT = {
    VehicleType.EMERGENCY: 100.0,
    VehicleType.TRUCK: 6.0,
    VehicleType.FORKLIFT: 3.0,
    VehicleType.EMPLOYEE_VEHICLE: 1.0,
}
AXIS_DIRECTIONS = {
    Axis.NS: (Direction.N, Direction.S),
    Axis.EW: (Direction.E, Direction.W),
}


def direction_score(
    state: JunctionState, direction: Direction, now: datetime, config: JunctionConfig
) -> float:
    vehicles = [
        vehicle
        for vehicle in state.vehicles.values()
        if vehicle.status == VehicleStatus.PRESENT and vehicle.direction == direction
    ]
    if not vehicles:
        return 0.0
    oldest_wait = max(
        0.0,
        (now - min(vehicle.arrived_at for vehicle in vehicles if vehicle.arrived_at)).total_seconds(),
    )
    top_priority = max(PRIORITY_WEIGHT[vehicle.vehicle_type] for vehicle in vehicles)
    return (
        config.weight_queue * len(vehicles)
        + config.weight_priority * top_priority
        + config.weight_wait * oldest_wait
    )


def axis_score(state: JunctionState, axis: Axis, now: datetime, config: JunctionConfig) -> float:
    vehicles = [
        vehicle
        for vehicle in state.vehicles.values()
        if vehicle.status == VehicleStatus.PRESENT and axis_for_direction(vehicle.direction) == axis
    ]
    score = sum(direction_score(state, direction, now, config) for direction in AXIS_DIRECTIONS[axis])
    if vehicles:
        oldest_wait = max(
            0.0,
            (now - min(vehicle.arrived_at for vehicle in vehicles if vehicle.arrived_at)).total_seconds(),
        )
        if oldest_wait > config.starvation_threshold_seconds:
            score += 100.0 + 5.0 * (oldest_wait - config.starvation_threshold_seconds)
    return score


def choose_axis(state: JunctionState, now: datetime, config: JunctionConfig) -> Axis:
    ns = axis_score(state, Axis.NS, now, config)
    ew = axis_score(state, Axis.EW, now, config)
    return Axis.EW if ew > ns else Axis.NS


def has_present_vehicle(state: JunctionState, axis: Axis) -> bool:
    return any(
        vehicle.status == VehicleStatus.PRESENT
        and axis_for_direction(vehicle.direction) == axis
        for vehicle in state.vehicles.values()
    )


def earliest_emergency_axis(state: JunctionState) -> Axis | None:
    emergencies = [
        vehicle
        for vehicle in state.vehicles.values()
        if vehicle.status == VehicleStatus.PRESENT
        and vehicle.vehicle_type == VehicleType.EMERGENCY
        and vehicle.arrived_at is not None
    ]
    if not emergencies:
        return None
    earliest = min(emergencies, key=lambda vehicle: (vehicle.arrived_at, vehicle.vehicle_id))
    return axis_for_direction(earliest.direction)
