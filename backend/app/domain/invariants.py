from .models import Axis, Direction, InvariantViolation, JunctionState, Mode, Phase, Signal

NS_DIRECTIONS = {Direction.N, Direction.S}
EW_DIRECTIONS = {Direction.E, Direction.W}


def axis_for_direction(direction: Direction) -> Axis:
    return Axis.NS if direction in NS_DIRECTIONS else Axis.EW


def assert_invariants(state: JunctionState) -> None:
    for signals_name, signals in (
        ("desired_signals", state.desired_signals),
        ("actual_signals", state.actual_signals),
    ):
        ns_green = any(signals.get(direction) == Signal.GREEN for direction in NS_DIRECTIONS)
        ew_green = any(signals.get(direction) == Signal.GREEN for direction in EW_DIRECTIONS)
        if ns_green and ew_green:
            raise InvariantViolation(f"{signals_name} contains conflicting greens")

    for signals_name, signals in (
        ("desired_signals", state.desired_signals),
        ("actual_signals", state.actual_signals),
    ):
        ns_values = {signals.get(direction) for direction in NS_DIRECTIONS}
        ew_values = {signals.get(direction) for direction in EW_DIRECTIONS}
        if len(ns_values) > 1 or len(ew_values) > 1:
            raise InvariantViolation(f"{signals_name} differs within a signal axis")

    if (state.pending_command is None) != (state.phase_status.value != "PENDING_ACK"):
        raise InvariantViolation("pending phase has no pending controller command")

    if any(vehicle.last_seq < 0 for vehicle in state.vehicles.values()):
        raise InvariantViolation("vehicle sequence number is negative")

    if state.mode != Mode.DEGRADED:
        expected = {
            Phase.ALL_RED: {direction: Signal.RED for direction in Direction},
            Phase.GREEN_NS: {
                Direction.N: Signal.GREEN,
                Direction.S: Signal.GREEN,
                Direction.E: Signal.RED,
                Direction.W: Signal.RED,
            },
            Phase.GREEN_EW: {
                Direction.N: Signal.RED,
                Direction.S: Signal.RED,
                Direction.E: Signal.GREEN,
                Direction.W: Signal.GREEN,
            },
            Phase.YELLOW_NS: {
                Direction.N: Signal.YELLOW,
                Direction.S: Signal.YELLOW,
                Direction.E: Signal.RED,
                Direction.W: Signal.RED,
            },
            Phase.YELLOW_EW: {
                Direction.N: Signal.RED,
                Direction.S: Signal.RED,
                Direction.E: Signal.YELLOW,
                Direction.W: Signal.YELLOW,
            },
        }[state.phase]
        if state.desired_signals != expected:
            raise InvariantViolation("desired signals do not match the active phase")
