from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta
from uuid import NAMESPACE_URL, uuid5

from .invariants import assert_invariants, axis_for_direction
from .models import (
    Axis,
    AuditEntry,
    CommandType,
    ControllerResponse,
    ControllerResponseType,
    ControllerStatus,
    Direction,
    Input,
    InvariantViolation,
    JunctionConfig,
    JunctionState,
    ManualControl,
    Mode,
    OperatorCommand,
    PendingCommand,
    Phase,
    PhaseStatus,
    SendControllerCommand,
    Signal,
    Startup,
    StepResult,
    TelemetryEvent,
    Tick,
    Vehicle,
    VehicleStatus,
)
from .scheduler import (
    choose_axis,
    earliest_emergency_axis,
    has_present_vehicle,
    axis_score,
)

NS = (Direction.N, Direction.S)
EW = (Direction.E, Direction.W)
ALL_DIRECTIONS = tuple(Direction)


def _signals(ns: Signal, ew: Signal) -> dict[Direction, Signal]:
    return {Direction.N: ns, Direction.S: ns, Direction.E: ew, Direction.W: ew}


def _axis_signal(axis: Axis) -> dict[Direction, Signal]:
    return _signals(Signal.GREEN, Signal.RED) if axis == Axis.NS else _signals(Signal.RED, Signal.GREEN)


def _yellow_signals(axis: Axis) -> dict[Direction, Signal]:
    return _signals(Signal.YELLOW, Signal.RED) if axis == Axis.NS else _signals(Signal.RED, Signal.YELLOW)


def _green_phase(axis: Axis) -> Phase:
    return Phase.GREEN_NS if axis == Axis.NS else Phase.GREEN_EW


def _yellow_phase(axis: Axis) -> Phase:
    return Phase.YELLOW_NS if axis == Axis.NS else Phase.YELLOW_EW


def _phase_axis(phase: Phase) -> Axis | None:
    if phase in (Phase.GREEN_NS, Phase.YELLOW_NS):
        return Axis.NS
    if phase in (Phase.GREEN_EW, Phase.YELLOW_EW):
        return Axis.EW
    return None


def _audit(
    entries: list[AuditEntry],
    event_type: str,
    now: datetime,
    *,
    direction: Direction | None = None,
    actor: str = "system",
    **details: object,
) -> None:
    entries.append(AuditEntry(event_type, now, direction, actor, details))


def _send(
    state: JunctionState,
    signals: dict[Direction, Signal],
    now: datetime,
    config: JunctionConfig,
    audit: list[AuditEntry],
    effects: list[SendControllerCommand],
    kind: str,
) -> None:
    command_id = str(
        uuid5(
            NAMESPACE_URL,
            f"{state.junction_id}:{state.version}:{now.isoformat()}:{kind}:{len(effects)}",
        )
    )
    state.desired_signals = dict(signals)
    state.pending_command = PendingCommand(
        command_id, now + timedelta(seconds=config.ack_timeout_seconds), kind
    )
    state.phase_status = PhaseStatus.PENDING_ACK
    effects.append(SendControllerCommand(command_id, dict(signals)))
    _audit(audit, "CONTROLLER_COMMAND_SENT", now, command_id=command_id, kind=kind)


def _set_degraded(
    state: JunctionState,
    now: datetime,
    config: JunctionConfig,
    audit: list[AuditEntry],
    effects: list[SendControllerCommand],
    reason: str,
) -> None:
    if state.mode != Mode.DEGRADED:
        _audit(audit, "DEGRADED_ENTERED", now, reason=reason)
    state.mode = Mode.DEGRADED
    state.degraded_reason = reason
    state.manual = None
    state.phase = Phase.ALL_RED
    state.current_axis = None
    state.next_axis = None
    state.phase_deadline = None
    state.actual_signals = {direction: None for direction in Direction}
    if state.pending_command is None or state.pending_command.kind != "FAIL_SAFE":
        state.pending_command = None
        _send(state, _signals(Signal.RED, Signal.RED), now, config, audit, effects, "FAIL_SAFE")


def _start_green(
    state: JunctionState,
    axis: Axis,
    now: datetime,
    config: JunctionConfig,
    audit: list[AuditEntry],
    effects: list[SendControllerCommand],
) -> None:
    state.phase = _green_phase(axis)
    state.current_axis = axis
    state.next_axis = None
    state.phase_started_at = now
    state.phase_deadline = None
    _send(state, _axis_signal(axis), now, config, audit, effects, "GREEN")
    _audit(audit, "PHASE_CHANGED", now, phase=state.phase.value)


def _start_yellow(
    state: JunctionState,
    axis: Axis,
    next_axis: Axis,
    now: datetime,
    config: JunctionConfig,
    audit: list[AuditEntry],
    effects: list[SendControllerCommand],
) -> None:
    state.phase = _yellow_phase(axis)
    state.current_axis = axis
    state.next_axis = next_axis
    state.phase_started_at = now
    state.phase_deadline = None
    _send(state, _yellow_signals(axis), now, config, audit, effects, "YELLOW")
    _audit(audit, "PHASE_CHANGED", now, phase=state.phase.value, next_axis=next_axis.value)


def _start_all_red(
    state: JunctionState,
    next_axis: Axis | None,
    now: datetime,
    config: JunctionConfig,
    audit: list[AuditEntry],
    effects: list[SendControllerCommand],
) -> None:
    state.phase = Phase.ALL_RED
    state.current_axis = None
    state.next_axis = next_axis
    state.phase_started_at = now
    state.phase_deadline = None
    _send(state, _signals(Signal.RED, Signal.RED), now, config, audit, effects, "ALL_RED")
    _audit(audit, "PHASE_CHANGED", now, phase=state.phase.value)


def _telemetry(
    state: JunctionState,
    event: TelemetryEvent,
    now: datetime,
    audit: list[AuditEntry],
) -> dict[str, object]:
    if event.event_id in state.processed_events:
        _audit(audit, "DUPLICATE_EVENT_IGNORED", now, actor=event.vehicle_id, event_id=event.event_id)
        return {"status": "DUPLICATE"}

    vehicle = state.vehicles.get(event.vehicle_id)
    if vehicle is not None and event.sequence_no <= vehicle.last_seq:
        state.processed_events[event.event_id] = "STALE"
        _audit(
            audit,
            "STALE_EVENT_IGNORED",
            now,
            direction=event.direction,
            actor=event.vehicle_id,
            event_id=event.event_id,
            sequence_no=event.sequence_no,
        )
        return {"status": "STALE"}

    if event.event_type == "VEHICLE_ARRIVED":
        arrived_at = now
        if vehicle is not None and vehicle.status == VehicleStatus.PRESENT:
            arrived_at = vehicle.arrived_at or now
        state.vehicles[event.vehicle_id] = Vehicle(
            event.vehicle_id,
            event.vehicle_type,
            event.direction,
            VehicleStatus.PRESENT,
            event.sequence_no,
            arrived_at,
            now,
        )
        event_type = "VEHICLE_ARRIVED"
    elif event.event_type == "VEHICLE_CLEARED":
        state.vehicles[event.vehicle_id] = Vehicle(
            event.vehicle_id,
            event.vehicle_type,
            event.direction,
            VehicleStatus.CLEARED,
            event.sequence_no,
            vehicle.arrived_at if vehicle else None,
            now,
        )
        event_type = "VEHICLE_CLEARED"
    else:
        raise ValueError(f"Unsupported telemetry event type: {event.event_type}")

    state.processed_events[event.event_id] = "ACCEPTED"
    _audit(
        audit,
        event_type,
        now,
        direction=event.direction,
        actor=event.vehicle_id,
        event_id=event.event_id,
        vehicle_type=event.vehicle_type.value,
        sequence_no=event.sequence_no,
        client_timestamp=event.timestamp.isoformat(),
    )
    return {"status": "ACCEPTED"}


def _command(
    state: JunctionState,
    command: OperatorCommand,
    now: datetime,
    config: JunctionConfig,
    audit: list[AuditEntry],
    effects: list[SendControllerCommand],
) -> dict[str, object]:
    if command.command_type == CommandType.RETURN_TO_AUTOMATIC:
        previous_mode = state.mode
        if state.mode == Mode.DEGRADED:
            state.degraded_reason = "RECOVERY_PENDING"
            state.pending_command = None
            _send(
                state,
                _signals(Signal.RED, Signal.RED),
                now,
                config,
                audit,
                effects,
                "RECOVERY",
            )
        else:
            state.manual = None
            if not any(
                vehicle.status == VehicleStatus.PRESENT
                and vehicle.vehicle_type.value == "EMERGENCY"
                for vehicle in state.vehicles.values()
            ):
                state.mode = Mode.AUTOMATIC
                if state.phase in (
                    Phase.YELLOW_NS,
                    Phase.YELLOW_EW,
                    Phase.ALL_RED,
                ):
                    state.next_axis = choose_axis(state, now, config)
        if state.mode != previous_mode:
            _audit(audit, "MODE_CHANGED", now, actor=command.operator_id, mode=state.mode.value)
        _audit(audit, "COMMAND_ACCEPTED", now, actor=command.operator_id, command=command.command_type.value)
        return {"accepted": True, "mode": state.mode.value}

    if command.direction is None:
        raise ValueError("MANUAL_GREEN_REQUEST requires a direction")
    if state.mode == Mode.DEGRADED:
        _audit(audit, "COMMAND_REJECTED", now, actor=command.operator_id, reason="JUNCTION_DEGRADED")
        return {"accepted": False, "code": "JUNCTION_DEGRADED"}
    if state.mode == Mode.EMERGENCY:
        _audit(audit, "COMMAND_REJECTED", now, actor=command.operator_id, reason="EMERGENCY_ACTIVE")
        return {"accepted": False, "code": "EMERGENCY_ACTIVE"}
    if state.mode == Mode.MANUAL and state.manual and state.manual.operator_id != command.operator_id:
        _audit(audit, "COMMAND_REJECTED", now, actor=command.operator_id, reason="MANUAL_LOCKED")
        return {"accepted": False, "code": "MANUAL_LOCKED"}

    previous_mode = state.mode
    duration = command.duration_seconds or config.manual_default_seconds
    duration = min(duration, config.manual_max_seconds)
    target = axis_for_direction(command.direction)
    state.mode = Mode.MANUAL
    state.manual = ManualControl(command.operator_id, target, now + timedelta(seconds=duration))
    if state.mode != previous_mode:
        _audit(audit, "MODE_CHANGED", now, actor=command.operator_id, mode=state.mode.value)
    if state.phase in (Phase.GREEN_NS, Phase.GREEN_EW) and state.current_axis != target:
        if state.phase_status == PhaseStatus.ACTIVE:
            _start_yellow(state, state.current_axis, target, now, config, audit, effects)
        else:
            state.next_axis = target
    elif state.phase in (Phase.YELLOW_NS, Phase.YELLOW_EW, Phase.ALL_RED):
        state.next_axis = target
    _audit(
        audit,
        "COMMAND_ACCEPTED",
        now,
        direction=command.direction,
        actor=command.operator_id,
        command=command.command_type.value,
        duration_seconds=duration,
    )
    return {"accepted": True, "mode": state.mode.value}


def _controller_response(
    state: JunctionState,
    response: ControllerResponse,
    now: datetime,
    config: JunctionConfig,
    audit: list[AuditEntry],
    effects: list[SendControllerCommand],
) -> dict[str, object]:
    pending = state.pending_command
    if pending is None or pending.command_id != response.command_id:
        _audit(audit, "LATE_ACK_IGNORED", now, command_id=response.command_id)
        return {"applied": False, "reason": "LATE_ACK_IGNORED"}
    if now >= pending.deadline:
        _audit(audit, "CONTROLLER_TIMEOUT", now, command_id=response.command_id)
        if pending.kind in ("FAIL_SAFE", "RECOVERY"):
            state.pending_command = None
            state.phase_status = PhaseStatus.ACTIVE
            state.mode = Mode.DEGRADED
            state.degraded_reason = "ACK_TIMEOUT"
        else:
            _set_degraded(state, now, config, audit, effects, "ACK_TIMEOUT")
        _audit(audit, "LATE_ACK_IGNORED", now, command_id=response.command_id)
        return {"applied": False, "reason": "ACK_TIMEOUT"}

    state.pending_command = None
    if response.response == ControllerResponseType.ACK:
        state.actual_signals = dict(state.desired_signals)
        state.controller_status = ControllerStatus.ONLINE
        _audit(audit, "CONTROLLER_ACK", now, command_id=response.command_id)
        if pending.kind in ("FAIL_SAFE", "RECOVERY"):
            state.phase = Phase.ALL_RED
            state.phase_status = PhaseStatus.ACTIVE
            state.phase_started_at = now
            state.phase_deadline = now + timedelta(seconds=config.all_red_seconds)
            if pending.kind == "RECOVERY":
                state.mode = Mode.AUTOMATIC
                state.degraded_reason = None
                _audit(audit, "DEGRADED_RECOVERED", now)
        else:
            state.phase_status = PhaseStatus.ACTIVE
            state.phase_started_at = now
            duration = (
                config.yellow_seconds
                if state.phase in (Phase.YELLOW_NS, Phase.YELLOW_EW)
                else config.all_red_seconds
                if state.phase == Phase.ALL_RED
                else None
            )
            state.phase_deadline = now + timedelta(seconds=duration) if duration else None
            if pending.kind == "GREEN" and state.phase in (Phase.GREEN_NS, Phase.GREEN_EW):
                target_axis = (
                    earliest_emergency_axis(state)
                    if state.mode == Mode.EMERGENCY
                    else state.manual.target_axis
                    if state.mode == Mode.MANUAL and state.manual
                    else None
                )
                if target_axis is not None and target_axis != state.current_axis:
                    _start_yellow(
                        state,
                        state.current_axis,
                        target_axis,
                        now,
                        config,
                        audit,
                        effects,
                    )
        return {"applied": True}

    state.controller_status = (
        ControllerStatus.OFFLINE
        if response.response == ControllerResponseType.OFFLINE
        else ControllerStatus.ONLINE
    )
    event_type = "CONTROLLER_OFFLINE" if response.response == ControllerResponseType.OFFLINE else "CONTROLLER_NACK"
    _audit(audit, event_type, now, command_id=response.command_id)
    if pending.kind in ("FAIL_SAFE", "RECOVERY"):
        state.phase_status = PhaseStatus.ACTIVE
        state.mode = Mode.DEGRADED
        state.degraded_reason = response.response.value
        _audit(audit, "FAIL_SAFE_COMMAND_FAILED", now, command_id=response.command_id)
        return {"applied": True}
    _set_degraded(state, now, config, audit, effects, response.response.value)
    return {"applied": True}


def _tick(
    state: JunctionState,
    now: datetime,
    config: JunctionConfig,
    audit: list[AuditEntry],
    effects: list[SendControllerCommand],
) -> None:
    if state.pending_command and now >= state.pending_command.deadline:
        pending = state.pending_command
        _audit(audit, "CONTROLLER_TIMEOUT", now, command_id=pending.command_id)
        if pending.kind in ("FAIL_SAFE", "RECOVERY"):
            state.pending_command = None
            state.phase_status = PhaseStatus.ACTIVE
            state.mode = Mode.DEGRADED
            state.degraded_reason = "ACK_TIMEOUT"
            _audit(audit, "FAIL_SAFE_COMMAND_FAILED", now, command_id=pending.command_id)
            return
        _set_degraded(state, now, config, audit, effects, "ACK_TIMEOUT")
        return
    if (
        state.mode != Mode.DEGRADED
        and state.pending_command is None
        and state.desired_signals != state.actual_signals
    ):
        _set_degraded(state, now, config, audit, effects, "STATE_DIVERGENCE")
        return
    if state.mode == Mode.DEGRADED:
        return

    for vehicle_id, vehicle in list(state.vehicles.items()):
        if vehicle.status == VehicleStatus.CLEARED and vehicle.updated_at and now - vehicle.updated_at > timedelta(minutes=10):
            del state.vehicles[vehicle_id]

    emergency_axis = earliest_emergency_axis(state)
    if emergency_axis is not None:
        if state.mode == Mode.MANUAL:
            _audit(audit, "MANUAL_CANCELLED_BY_EMERGENCY", now, actor=state.manual.operator_id if state.manual else "system")
            state.manual = None
        previous_mode = state.mode
        state.mode = Mode.EMERGENCY
        if previous_mode != state.mode:
            _audit(audit, "MODE_CHANGED", now, mode=state.mode.value)
        if state.phase in (Phase.GREEN_NS, Phase.GREEN_EW) and state.phase_status == PhaseStatus.ACTIVE:
            if state.current_axis != emergency_axis:
                _start_yellow(state, state.current_axis, emergency_axis, now, config, audit, effects)
                return
            return
        if (
            state.phase in (Phase.GREEN_NS, Phase.GREEN_EW)
            and state.phase_status == PhaseStatus.PENDING_ACK
            and state.current_axis != emergency_axis
        ):
            state.next_axis = emergency_axis
        if state.phase in (Phase.YELLOW_NS, Phase.YELLOW_EW, Phase.ALL_RED):
            state.next_axis = emergency_axis
    if emergency_axis is None and state.mode == Mode.EMERGENCY:
        state.mode = Mode.AUTOMATIC
        state.next_axis = choose_axis(state, now, config)
        _audit(audit, "MODE_CHANGED", now, mode=state.mode.value)

    if state.mode == Mode.MANUAL and state.manual and now >= state.manual.expires_at:
        state.manual = None
        state.mode = Mode.AUTOMATIC
        if state.phase in (Phase.YELLOW_NS, Phase.YELLOW_EW, Phase.ALL_RED):
            state.next_axis = choose_axis(state, now, config)
        _audit(audit, "MANUAL_EXPIRED", now)
        _audit(audit, "MODE_CHANGED", now, mode=state.mode.value)

    if state.phase_status != PhaseStatus.ACTIVE:
        return
    if state.phase_deadline and now >= state.phase_deadline:
        if state.phase in (Phase.YELLOW_NS, Phase.YELLOW_EW):
            next_axis = state.next_axis or (Axis.EW if state.current_axis == Axis.NS else Axis.NS)
            _start_all_red(state, next_axis, now, config, audit, effects)
            return
        if state.phase == Phase.ALL_RED:
            next_axis = state.next_axis or (
                state.manual.target_axis if state.manual else choose_axis(state, now, config)
            )
            _start_green(state, next_axis, now, config, audit, effects)
            return

    if state.mode != Mode.AUTOMATIC or state.phase not in (Phase.GREEN_NS, Phase.GREEN_EW):
        return
    if state.current_axis is None or state.phase_started_at is None:
        return
    elapsed = (now - state.phase_started_at).total_seconds()
    opposite = Axis.EW if state.current_axis == Axis.NS else Axis.NS
    if elapsed < config.min_green_seconds or not has_present_vehicle(state, opposite):
        return
    switch = (
        elapsed >= config.max_green_seconds
        or not has_present_vehicle(state, state.current_axis)
        or axis_score(state, opposite, now, config)
        > axis_score(state, state.current_axis, now, config) + config.switch_margin
    )
    if switch:
        _start_yellow(state, state.current_axis, opposite, now, config, audit, effects)


def step(
    state: JunctionState,
    inp: Input,
    now: datetime,
    config: JunctionConfig = JunctionConfig(),
) -> StepResult:
    new_state = deepcopy(state)
    audit: list[AuditEntry] = []
    effects: list[SendControllerCommand] = []

    if isinstance(inp, TelemetryEvent):
        if inp.junction_id != new_state.junction_id:
            raise ValueError("Telemetry junction_id does not match state")
        response = _telemetry(new_state, inp, now, audit)
        emergency_axis = earliest_emergency_axis(new_state)
        if (
            response["status"] != "DUPLICATE"
            and emergency_axis is not None
            and new_state.mode != Mode.DEGRADED
        ):
            if new_state.mode == Mode.MANUAL:
                _audit(audit, "MANUAL_CANCELLED_BY_EMERGENCY", now, actor=new_state.manual.operator_id if new_state.manual else "system")
                new_state.manual = None
            previous_mode = new_state.mode
            new_state.mode = Mode.EMERGENCY
            if previous_mode != new_state.mode:
                _audit(audit, "MODE_CHANGED", now, mode=new_state.mode.value)
            if new_state.phase in (Phase.GREEN_NS, Phase.GREEN_EW) and new_state.phase_status == PhaseStatus.ACTIVE and new_state.current_axis != emergency_axis:
                _start_yellow(new_state, new_state.current_axis, emergency_axis, now, config, audit, effects)
            elif (
                new_state.phase in (Phase.GREEN_NS, Phase.GREEN_EW)
                and new_state.phase_status == PhaseStatus.PENDING_ACK
                and new_state.current_axis != emergency_axis
            ):
                new_state.next_axis = emergency_axis
            elif new_state.phase in (Phase.YELLOW_NS, Phase.YELLOW_EW, Phase.ALL_RED):
                new_state.next_axis = emergency_axis
            _audit(audit, "EMERGENCY_PREEMPTION", now, direction=inp.direction, vehicle_id=inp.vehicle_id)
    elif isinstance(inp, OperatorCommand):
        response = _command(new_state, inp, now, config, audit, effects)
    elif isinstance(inp, ControllerResponse):
        response = _controller_response(new_state, inp, now, config, audit, effects)
    elif isinstance(inp, Tick):
        _tick(new_state, now, config, audit, effects)
        response = {"status": "TICK"}
    elif isinstance(inp, Startup):
        previous_phase = new_state.phase.value
        previous_mode = new_state.mode.value
        new_state.manual = None
        new_state.pending_command = None
        new_state.actual_signals = {direction: None for direction in Direction}
        new_state.mode = Mode.AUTOMATIC
        new_state.phase = Phase.ALL_RED
        new_state.phase_status = PhaseStatus.PENDING_ACK
        new_state.current_axis = None
        new_state.next_axis = None
        new_state.phase_deadline = None
        _send(new_state, _signals(Signal.RED, Signal.RED), now, config, audit, effects, "STARTUP")
        _audit(audit, "CRASH_RECOVERY", now, previous_phase=previous_phase, previous_mode=previous_mode)
        response = {"status": "RECOVERING"}
    else:
        raise TypeError(f"Unsupported input: {type(inp).__name__}")

    try:
        assert_invariants(new_state)
    except InvariantViolation as error:
        new_state = deepcopy(state)
        audit = []
        effects = []
        _audit(audit, "INVARIANT_VIOLATION", now, reason=str(error))
        _set_degraded(new_state, now, config, audit, effects, "INVARIANT_VIOLATION")
        assert_invariants(new_state)
        response = {"status": "DEGRADED", "code": "INVARIANT_VIOLATION"}
    if audit or effects or new_state != state:
        new_state.version += 1
    queues = {
        direction.value: sum(
            vehicle.status == VehicleStatus.PRESENT and vehicle.direction == direction
            for vehicle in new_state.vehicles.values()
        )
        for direction in Direction
    }
    response = {**response, "queues": queues}
    return StepResult(new_state, audit, effects, response)
