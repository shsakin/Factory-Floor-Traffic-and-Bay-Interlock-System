from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any


class Direction(StrEnum):
    N = "N"
    S = "S"
    E = "E"
    W = "W"


class Axis(StrEnum):
    NS = "NS"
    EW = "EW"


class Signal(StrEnum):
    RED = "RED"
    YELLOW = "YELLOW"
    GREEN = "GREEN"


class Phase(StrEnum):
    ALL_RED = "ALL_RED"
    GREEN_NS = "GREEN_NS"
    YELLOW_NS = "YELLOW_NS"
    GREEN_EW = "GREEN_EW"
    YELLOW_EW = "YELLOW_EW"


class PhaseStatus(StrEnum):
    ACTIVE = "ACTIVE"
    PENDING_ACK = "PENDING_ACK"


class Mode(StrEnum):
    AUTOMATIC = "AUTOMATIC"
    MANUAL = "MANUAL"
    EMERGENCY = "EMERGENCY"
    DEGRADED = "DEGRADED"


class VehicleType(StrEnum):
    EMERGENCY = "EMERGENCY"
    TRUCK = "TRUCK"
    FORKLIFT = "FORKLIFT"
    EMPLOYEE_VEHICLE = "EMPLOYEE_VEHICLE"


class VehicleStatus(StrEnum):
    PRESENT = "PRESENT"
    CLEARED = "CLEARED"


class ControllerStatus(StrEnum):
    ONLINE = "ONLINE"
    OFFLINE = "OFFLINE"


class ControllerResponseType(StrEnum):
    ACK = "ACK"
    NACK = "NACK"
    OFFLINE = "OFFLINE"


class CommandType(StrEnum):
    MANUAL_GREEN_REQUEST = "MANUAL_GREEN_REQUEST"
    RETURN_TO_AUTOMATIC = "RETURN_TO_AUTOMATIC"


class InvariantViolation(RuntimeError):
    pass


@dataclass(frozen=True)
class Vehicle:
    vehicle_id: str
    vehicle_type: VehicleType
    direction: Direction
    status: VehicleStatus
    last_seq: int
    arrived_at: datetime | None = None
    updated_at: datetime | None = None


@dataclass(frozen=True)
class PendingCommand:
    command_id: str
    deadline: datetime
    kind: str


@dataclass(frozen=True)
class ManualControl:
    operator_id: str
    target_axis: Axis
    expires_at: datetime


@dataclass
class JunctionState:
    junction_id: str
    mode: Mode = Mode.AUTOMATIC
    phase: Phase = Phase.ALL_RED
    phase_status: PhaseStatus = PhaseStatus.ACTIVE
    current_axis: Axis | None = None
    next_axis: Axis | None = Axis.NS
    phase_started_at: datetime | None = None
    phase_deadline: datetime | None = None
    desired_signals: dict[Direction, Signal] = field(
        default_factory=lambda: {direction: Signal.RED for direction in Direction}
    )
    actual_signals: dict[Direction, Signal | None] = field(
        default_factory=lambda: {direction: Signal.RED for direction in Direction}
    )
    pending_command: PendingCommand | None = None
    controller_status: ControllerStatus = ControllerStatus.ONLINE
    manual: ManualControl | None = None
    degraded_reason: str | None = None
    vehicles: dict[str, Vehicle] = field(default_factory=dict)
    processed_events: dict[str, str] = field(default_factory=dict)
    version: int = 0


@dataclass(frozen=True)
class JunctionConfig:
    yellow_seconds: float = 5.0
    all_red_seconds: float = 2.0
    min_green_seconds: float = 10.0
    max_green_seconds: float = 30.0
    ack_timeout_seconds: float = 3.0
    manual_default_seconds: float = 60.0
    manual_max_seconds: float = 300.0
    switch_margin: float = 2.0
    starvation_threshold_seconds: float = 45.0
    weight_queue: float = 1.0
    weight_priority: float = 2.0
    weight_wait: float = 0.5


@dataclass(frozen=True)
class TelemetryEvent:
    event_id: str
    event_type: str
    vehicle_id: str
    vehicle_type: VehicleType
    direction: Direction
    sequence_no: int
    timestamp: datetime
    junction_id: str


@dataclass(frozen=True)
class OperatorCommand:
    command_type: CommandType
    operator_id: str
    direction: Direction | None = None
    duration_seconds: float | None = None


@dataclass(frozen=True)
class ControllerResponse:
    command_id: str
    response: ControllerResponseType


@dataclass(frozen=True)
class Tick:
    pass


@dataclass(frozen=True)
class Startup:
    pass


Input = TelemetryEvent | OperatorCommand | ControllerResponse | Tick | Startup


@dataclass(frozen=True)
class SendControllerCommand:
    command_id: str
    desired_signals: dict[Direction, Signal]


Effect = SendControllerCommand


@dataclass(frozen=True)
class AuditEntry:
    event_type: str
    occurred_at: datetime
    direction: Direction | None = None
    actor: str = "system"
    details: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class StepResult:
    new_state: JunctionState
    audit: list[AuditEntry]
    effects: list[Effect]
    response: dict[str, Any]
