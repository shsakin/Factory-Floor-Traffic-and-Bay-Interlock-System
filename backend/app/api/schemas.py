from datetime import datetime
from enum import StrEnum
import math

from pydantic import BaseModel, ConfigDict, Field

from app.domain.models import JunctionConfig


class TelemetryType(StrEnum):
    VEHICLE_ARRIVED = "VEHICLE_ARRIVED"
    VEHICLE_CLEARED = "VEHICLE_CLEARED"


class CommandTypeSchema(StrEnum):
    MANUAL_GREEN_REQUEST = "MANUAL_GREEN_REQUEST"
    RETURN_TO_AUTOMATIC = "RETURN_TO_AUTOMATIC"


class ControllerModeSchema(StrEnum):
    ACK = "ACK"
    NACK = "NACK"
    OFFLINE = "OFFLINE"
    DELAYED_ACK = "DELAYED_ACK"


class StrictRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class TelemetryRequest(StrictRequest):
    event_id: str = Field(min_length=1, max_length=128)
    junction_id: str = Field(min_length=1, max_length=64)
    event_type: TelemetryType
    vehicle_id: str = Field(min_length=1, max_length=128)
    vehicle_type: str = Field(pattern="^(EMERGENCY|TRUCK|FORKLIFT|EMPLOYEE_VEHICLE)$")
    direction: str = Field(pattern="^(N|S|E|W)$")
    sequence_no: int = Field(ge=0)
    timestamp: datetime


class CommandRequest(StrictRequest):
    command_type: CommandTypeSchema
    direction: str | None = Field(default=None, pattern="^(N|S|E|W)$")
    operator_id: str = Field(min_length=1, max_length=128)
    duration_seconds: float | None = Field(default=None, gt=0, le=300)


class CreateJunctionRequest(StrictRequest):
    id: str = Field(min_length=1, max_length=64, pattern="^[a-zA-Z0-9][a-zA-Z0-9_-]*$")
    name: str = Field(min_length=1, max_length=128)
    config: dict[str, float] | None = None

    def junction_config(self) -> JunctionConfig:
        if not self.config:
            return JunctionConfig()
        defaults = JunctionConfig()
        fields = defaults.__dataclass_fields__
        unknown = set(self.config) - set(fields)
        if unknown:
            raise ValueError(f"Unknown junction config keys: {', '.join(sorted(unknown))}")
        values = {**{key: getattr(defaults, key) for key in fields}, **self.config}
        config = JunctionConfig(**values)
        if config.yellow_seconds != 5 or config.all_red_seconds != 2:
            raise ValueError("yellow_seconds and all_red_seconds are fixed at 5 and 2")
        if not all(math.isfinite(value) for value in values.values()):
            raise ValueError("Configuration values must be finite numbers")
        if config.min_green_seconds <= 0 or config.max_green_seconds < config.min_green_seconds:
            raise ValueError("Green durations must be positive and max_green >= min_green")
        if (
            config.ack_timeout_seconds <= 0
            or config.manual_default_seconds <= 0
            or config.manual_max_seconds < config.manual_default_seconds
            or config.starvation_threshold_seconds < 0
            or config.switch_margin < 0
            or min(config.weight_queue, config.weight_priority, config.weight_wait) < 0
        ):
            raise ValueError("Config durations, margins, and weights must be in valid non-negative ranges")
        return config


class ControllerRequest(StrictRequest):
    junction_id: str = Field(min_length=1, max_length=64)
    response: ControllerModeSchema
    delay_ms: int = Field(default=200, ge=0, le=60000)
