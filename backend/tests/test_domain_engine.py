import unittest
from datetime import datetime, timedelta, timezone

from app.domain.engine import step
from app.domain.models import (
    Axis,
    CommandType,
    ControllerResponse,
    ControllerResponseType,
    Direction,
    JunctionState,
    ManualControl,
    Mode,
    OperatorCommand,
    Phase,
    PhaseStatus,
    PendingCommand,
    Signal,
    TelemetryEvent,
    Tick,
    VehicleType,
)


class JunctionEngineTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 1, 1, tzinfo=timezone.utc)
        self.state = JunctionState("test-junction")

    def telemetry(
        self,
        event_id,
        event_type,
        vehicle_id="vehicle-1",
        sequence_no=1,
        direction=Direction.N,
        vehicle_type=VehicleType.TRUCK,
    ):
        return TelemetryEvent(
            event_id=event_id,
            event_type=event_type,
            vehicle_id=vehicle_id,
            vehicle_type=vehicle_type,
            direction=direction,
            sequence_no=sequence_no,
            timestamp=self.now,
            junction_id="test-junction",
        )

    def test_duplicate_and_stale_events_do_not_change_vehicle_state(self):
        arrival = self.telemetry("event-1", "VEHICLE_ARRIVED")
        accepted = step(self.state, arrival, self.now)
        duplicate = step(accepted.new_state, arrival, self.now + timedelta(seconds=1))
        stale = step(
            duplicate.new_state,
            self.telemetry("event-2", "VEHICLE_CLEARED", sequence_no=1),
            self.now + timedelta(seconds=2),
        )

        self.assertEqual(duplicate.response["status"], "DUPLICATE")
        self.assertEqual(stale.response["status"], "STALE")
        self.assertEqual(stale.response["queues"]["N"], 1)

    def test_early_clear_tombstone_rejects_late_arrival(self):
        cleared = step(
            self.state,
            self.telemetry("clear", "VEHICLE_CLEARED", sequence_no=2),
            self.now,
        )
        arrived = step(
            cleared.new_state,
            self.telemetry("arrive", "VEHICLE_ARRIVED", sequence_no=1),
            self.now + timedelta(seconds=1),
        )

        self.assertEqual(arrived.response["status"], "STALE")
        self.assertEqual(arrived.response["queues"]["N"], 0)

    def test_signal_switch_waits_for_acknowledged_clearance(self):
        state = self.state
        state.phase_deadline = self.now
        started = step(state, Tick(), self.now)
        self.assertEqual(started.new_state.phase, Phase.GREEN_NS)
        green_ack = step(
            started.new_state,
            ControllerResponse(started.effects[0].command_id, ControllerResponseType.ACK),
            self.now + timedelta(milliseconds=200),
        )
        arrived = step(
            green_ack.new_state,
            self.telemetry(
                "east-arrival",
                "VEHICLE_ARRIVED",
                direction=Direction.E,
                vehicle_id="east-truck",
            ),
            self.now + timedelta(seconds=1),
        )
        yellow = step(arrived.new_state, Tick(), self.now + timedelta(seconds=11))
        self.assertEqual(yellow.new_state.phase, Phase.YELLOW_NS)
        yellow_ack = step(
            yellow.new_state,
            ControllerResponse(yellow.effects[0].command_id, ControllerResponseType.ACK),
            self.now + timedelta(seconds=11, milliseconds=200),
        )
        self.assertEqual(yellow_ack.new_state.phase_deadline, self.now + timedelta(seconds=16, milliseconds=200))

        all_red = step(
            yellow_ack.new_state,
            Tick(),
            self.now + timedelta(seconds=16, milliseconds=200),
        )
        self.assertEqual(all_red.new_state.phase, Phase.ALL_RED)
        red_ack = step(
            all_red.new_state,
            ControllerResponse(all_red.effects[0].command_id, ControllerResponseType.ACK),
            self.now + timedelta(seconds=16, milliseconds=400),
        )
        green_ew = step(
            red_ack.new_state,
            Tick(),
            self.now + timedelta(seconds=18, milliseconds=400),
        )
        self.assertEqual(green_ew.new_state.phase, Phase.GREEN_EW)
        self.assertFalse(
            green_ew.new_state.desired_signals[Direction.N] == Signal.GREEN
            and green_ew.new_state.desired_signals[Direction.E] == Signal.GREEN
        )

    def test_emergency_cancels_manual_and_targets_its_axis(self):
        state = self.state
        state.phase = Phase.GREEN_NS
        state.phase_status = PhaseStatus.ACTIVE
        state.current_axis = Axis.NS
        state.actual_signals = {
            Direction.N: Signal.GREEN,
            Direction.S: Signal.GREEN,
            Direction.E: Signal.RED,
            Direction.W: Signal.RED,
        }
        state.desired_signals = dict(state.actual_signals)
        manual = step(
            state,
            OperatorCommand(CommandType.MANUAL_GREEN_REQUEST, "operator-1", Direction.N),
            self.now,
        )
        self.assertEqual(manual.new_state.mode, Mode.MANUAL)

        emergency = step(
            manual.new_state,
            self.telemetry(
                "emergency",
                "VEHICLE_ARRIVED",
                vehicle_id="ambulance",
                direction=Direction.E,
                vehicle_type=VehicleType.EMERGENCY,
            ),
            self.now + timedelta(seconds=1),
        )
        self.assertEqual(emergency.new_state.mode, Mode.EMERGENCY)
        self.assertIsNone(emergency.new_state.manual)
        self.assertEqual(emergency.new_state.next_axis, Axis.EW)
        self.assertEqual(emergency.new_state.phase, Phase.YELLOW_NS)

    def test_emergency_keeps_mode_and_respects_clearance_deadlines(self):
        state = self.state
        state.phase = Phase.GREEN_NS
        state.current_axis = Axis.NS
        state.phase_status = PhaseStatus.ACTIVE
        state.actual_signals = {
            Direction.N: Signal.GREEN,
            Direction.S: Signal.GREEN,
            Direction.E: Signal.RED,
            Direction.W: Signal.RED,
        }
        state.desired_signals = dict(state.actual_signals)
        emergency = step(
            state,
            self.telemetry(
                "emergency",
                "VEHICLE_ARRIVED",
                vehicle_id="ambulance",
                direction=Direction.E,
                vehicle_type=VehicleType.EMERGENCY,
            ),
            self.now,
        )
        yellow_ack = step(
            emergency.new_state,
            ControllerResponse(emergency.effects[0].command_id, ControllerResponseType.ACK),
            self.now + timedelta(milliseconds=200),
        )
        while_yellow = step(
            yellow_ack.new_state,
            Tick(),
            self.now + timedelta(seconds=1),
        )
        self.assertEqual(while_yellow.new_state.mode, Mode.EMERGENCY)
        self.assertEqual(while_yellow.new_state.phase, Phase.YELLOW_NS)

        all_red = step(
            while_yellow.new_state,
            Tick(),
            self.now + timedelta(seconds=5, milliseconds=200),
        )
        self.assertEqual(all_red.new_state.phase, Phase.ALL_RED)
        red_ack = step(
            all_red.new_state,
            ControllerResponse(all_red.effects[0].command_id, ControllerResponseType.ACK),
            self.now + timedelta(seconds=5, milliseconds=400),
        )
        green = step(
            red_ack.new_state,
            Tick(),
            self.now + timedelta(seconds=7, milliseconds=400),
        )
        self.assertEqual(green.new_state.phase, Phase.GREEN_EW)
        self.assertEqual(green.new_state.mode, Mode.EMERGENCY)

    def test_manual_request_during_pending_green_waits_for_ack(self):
        self.state.phase_deadline = self.now
        green = step(self.state, Tick(), self.now)
        manual = step(
            green.new_state,
            OperatorCommand(CommandType.MANUAL_GREEN_REQUEST, "operator-1", Direction.E),
            self.now + timedelta(milliseconds=100),
        )
        self.assertEqual(manual.new_state.phase, Phase.GREEN_NS)
        self.assertEqual(manual.new_state.pending_command.command_id, green.effects[0].command_id)
        self.assertEqual(manual.new_state.next_axis, Axis.EW)
        self.assertEqual(manual.effects, [])

        acknowledged = step(
            manual.new_state,
            ControllerResponse(green.effects[0].command_id, ControllerResponseType.ACK),
            self.now + timedelta(milliseconds=200),
        )
        self.assertEqual(acknowledged.new_state.phase, Phase.YELLOW_NS)
        self.assertEqual(acknowledged.new_state.mode, Mode.MANUAL)
        self.assertNotEqual(acknowledged.new_state.pending_command.command_id, green.effects[0].command_id)

    def test_manual_expiry_retargets_clearance_to_automatic_scheduler(self):
        state = self.state
        state.mode = Mode.MANUAL
        state.manual = ManualControl("operator-1", Axis.EW, self.now)
        state.phase = Phase.YELLOW_NS
        state.current_axis = Axis.NS
        state.next_axis = Axis.EW
        state.phase_status = PhaseStatus.ACTIVE
        state.phase_deadline = self.now + timedelta(seconds=5)
        state.desired_signals = {
            Direction.N: Signal.YELLOW,
            Direction.S: Signal.YELLOW,
            Direction.E: Signal.RED,
            Direction.W: Signal.RED,
        }
        state.actual_signals = dict(state.desired_signals)

        result = step(state, Tick(), self.now)
        self.assertEqual(result.new_state.mode, Mode.AUTOMATIC)
        self.assertEqual(result.new_state.next_axis, Axis.NS)
    def test_controller_timeout_enters_degraded_and_does_not_retry_failed_failsafe(self):
        self.state.phase_deadline = self.now
        started = step(self.state, Tick(), self.now)
        timed_out = step(
            started.new_state,
            Tick(),
            self.now + timedelta(seconds=4),
        )
        self.assertEqual(timed_out.new_state.mode, Mode.DEGRADED)
        self.assertEqual(timed_out.effects[0].desired_signals[Direction.N], Signal.RED)

        rejected = step(
            timed_out.new_state,
            ControllerResponse(timed_out.effects[0].command_id, ControllerResponseType.NACK),
            self.now + timedelta(seconds=5),
        )
        self.assertEqual(rejected.new_state.mode, Mode.DEGRADED)
        self.assertEqual(rejected.effects, [])
        self.assertIsNone(rejected.new_state.pending_command)

    def test_ack_received_after_deadline_is_ignored_and_fails_safe(self):
        self.state.phase_deadline = self.now
        started = step(self.state, Tick(), self.now)
        late = step(
            started.new_state,
            ControllerResponse(started.effects[0].command_id, ControllerResponseType.ACK),
            self.now + timedelta(seconds=4),
        )
        self.assertEqual(late.new_state.mode, Mode.DEGRADED)
        self.assertEqual(late.response["reason"], "ACK_TIMEOUT")
        self.assertEqual(late.effects[0].desired_signals[Direction.E], Signal.RED)

    def test_timed_out_failsafe_is_audited_once_without_retry(self):
        self.state.mode = Mode.DEGRADED
        self.state.phase_status = PhaseStatus.PENDING_ACK
        self.state.pending_command = PendingCommand(
            "failsafe-1", self.now - timedelta(seconds=1), "FAIL_SAFE"
        )
        self.state.actual_signals = {direction: None for direction in Direction}
        self.state.degraded_reason = "NACK"
        result = step(self.state, Tick(), self.now)

        self.assertIsNone(result.new_state.pending_command)
        self.assertEqual(result.new_state.phase_status, PhaseStatus.ACTIVE)
        self.assertEqual(result.effects, [])
        self.assertEqual(
            [entry.event_type for entry in result.audit],
            ["CONTROLLER_TIMEOUT", "FAIL_SAFE_COMMAND_FAILED"],
        )
        second_tick = step(result.new_state, Tick(), self.now + timedelta(seconds=1))
        self.assertEqual(second_tick.audit, [])

    def test_same_input_and_clock_produce_same_controller_command_id(self):
        self.state.phase_deadline = self.now
        first = step(self.state, Tick(), self.now)
        second = step(self.state, Tick(), self.now)
        self.assertEqual(first.effects[0].command_id, second.effects[0].command_id)

    def test_invariant_violation_discards_transition_and_fails_safe(self):
        self.state.desired_signals[Direction.N] = Signal.GREEN
        self.state.desired_signals[Direction.S] = Signal.GREEN
        self.state.desired_signals[Direction.E] = Signal.GREEN
        self.state.desired_signals[Direction.W] = Signal.GREEN
        result = step(
            self.state,
            self.telemetry("probe", "VEHICLE_ARRIVED"),
            self.now,
        )

        self.assertEqual(result.new_state.mode, Mode.DEGRADED)
        self.assertEqual(result.new_state.desired_signals[Direction.N], Signal.RED)
        self.assertEqual(result.response["code"], "INVARIANT_VIOLATION")
        self.assertEqual(result.audit[0].event_type, "INVARIANT_VIOLATION")

    def test_state_divergence_enters_degraded(self):
        self.state.actual_signals[Direction.N] = Signal.GREEN
        self.state.actual_signals[Direction.S] = Signal.GREEN
        result = step(self.state, Tick(), self.now)
        self.assertEqual(result.new_state.mode, Mode.DEGRADED)
        self.assertEqual(result.new_state.degraded_reason, "STATE_DIVERGENCE")


if __name__ == "__main__":
    unittest.main()
