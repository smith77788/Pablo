"""Synthetic operation receipts only; no job runner, I/O or production records."""
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
import json
import unittest

from services.operation_timing_inventory import (
    METADATA_COLUMNS, PHASE_NOTES, ReceiptTiming, build_inventory,
)


T0 = datetime(2026, 1, 1, 12, tzinfo=UTC)
AS_OF = T0 + timedelta(hours=1)
FAMILY = ("deploy_network", "contacts_sync", "mass_publish")


def inventory(*rows, **opts):
    return build_inventory(rows, as_of=AS_OF, registered_types=FAMILY, **opts)


def report(result, name):
    return next(t for t in result.operation_types if t.op_type == name)


class TimingInventoryTests(unittest.TestCase):
    def test_all_real_operation_registry_types_are_present_even_without_any_receipt(self):
        from services.operation_bus import OP_REGISTRY

        result = build_inventory([], as_of=AS_OF)
        self.assertEqual([s.op_type for s in result.operation_types], sorted(OP_REGISTRY))
        self.assertGreater(len(OP_REGISTRY), 70)
        type_report = report(result, "contacts_sync")
        self.assertEqual(type_report.samples, 0)
        self.assertEqual(set(type_report.phases), set(PHASE_NOTES))
        self.assertTrue(all(p.p50_ms is None and p.p95_ms is None
                            for p in type_report.phases.values()))

    def test_all_registered_types_share_projection_without_special_cases(self):
        from services.operation_bus import OP_REGISTRY

        rows = [ReceiptTiming(kind, "done", T0, T0 + timedelta(seconds=1),
                              T0 + timedelta(seconds=2), T0 + timedelta(seconds=4))
                for kind in OP_REGISTRY]
        measured = build_inventory(rows, as_of=AS_OF)
        self.assertEqual(measured.inspected_rows, len(OP_REGISTRY))
        self.assertEqual(measured.unregistered_or_invalid_rows, 0)
        for family in measured.operation_types:
            with self.subTest(kind=family.op_type):
                self.assertEqual(family.samples, 1)
                self.assertEqual(family.phases["enqueue_to_claim"].p50_ms, 2_000)
                self.assertEqual(family.phases["recorded_schedule_to_claim"].p50_ms, 1_000)
                self.assertEqual(family.phases["claim_to_terminal"].p50_ms, 2_000)
                self.assertEqual(family.phases["enqueue_to_terminal"].p50_ms, 4_000)
                self.assertEqual(family.phases["telegram"].unobserved, 1)

    def test_real_sample_keys_and_percentile_populations_stay_separate(self):
        rows = [
            ReceiptTiming("deploy_network", "done", T0, started_at=T0 + timedelta(milliseconds=i),
                          finished_at=T0 + timedelta(seconds=30))
            for i in range(1, 21)
        ]
        rows += [ReceiptTiming("mass_publish", "done", T0, started_at=T0 + timedelta(minutes=3),
                               finished_at=T0 + timedelta(minutes=20))]
        result = inventory(*rows)
        phase = report(result, "deploy_network").phases["enqueue_to_claim"]
        self.assertEqual((phase.observed, phase.unobserved, phase.p50_ms, phase.p95_ms,
                          phase.min_ms, phase.max_ms), (20, 0, 10, 19, 1, 20))
        self.assertEqual(report(result, "mass_publish").phases["enqueue_to_claim"].p95_ms, 180_000)

    def test_scheduling_claim_and_terminal_receipt_not_telegram_execution(self):
        row = ReceiptTiming("deploy_network", "partial", T0, T0 + timedelta(minutes=12),
                            T0 + timedelta(minutes=15), T0 + timedelta(minutes=22))
        type_report = report(inventory(row), "deploy_network")
        phases = type_report.phases
        self.assertEqual(phases["enqueue_to_claim"].p50_ms, 900_000)
        self.assertEqual(phases["recorded_schedule_to_claim"].p50_ms, 180_000)
        self.assertEqual(phases["claim_to_terminal"].p50_ms, 420_000)
        self.assertEqual(phases["enqueue_to_terminal"].p50_ms, 1_320_000)
        for key in ("active_handler", "telegram", "terminal_persistence"):
            self.assertEqual((phases[key].observed, phases[key].unobserved), (0, 1))
            self.assertIsNone(phases[key].p95_ms)

    def test_nonterminal_and_cancelled_before_claim_do_not_create_fake_timing(self):
        cancelled = ReceiptTiming("contacts_sync", "cancelled", T0,
                                  finished_at=T0 + timedelta(seconds=15))
        running = ReceiptTiming("contacts_sync", "running", T0,
                                started_at=T0 + timedelta(seconds=2))
        pending = ReceiptTiming("contacts_sync", "waiting_approval", T0)
        t = report(inventory(cancelled, running, pending), "contacts_sync")
        self.assertEqual(t.phases["enqueue_to_claim"].reasons, {"claim_not_recorded": 2})
        self.assertEqual(t.phases["claim_to_terminal"].reasons,
                         {"cancellation_closure_not_recorded": 1, "claim_not_recorded": 1, "operation_not_terminal": 1})
        self.assertIsNone(t.phases["enqueue_to_terminal"].p50_ms)
        self.assertEqual(t.phases["enqueue_to_terminal"].reasons,
                         {"cancellation_closure_not_recorded": 1, "operation_not_terminal": 2})
        self.assertEqual(t.phases["enqueue_to_recorded_cancellation"].p50_ms, 15_000)
        self.assertEqual(t.phases["enqueue_to_recorded_cancellation"].reasons,
                         {"operation_not_cancelled": 2})
        self.assertEqual(t.phases["recorded_schedule_to_claim"].reasons,
                         {"schedule_not_recorded": 3})

    def test_bad_clocks_and_status_are_unknown_not_zero(self):
        row = ReceiptTiming("deploy_network", "failed", T0, started_at=T0 - timedelta(seconds=2),
                            finished_at=T0 + timedelta(minutes=5))
        future_end = ReceiptTiming("deploy_network", "done", T0, started_at=T0,
                                   finished_at=AS_OF + timedelta(seconds=1))
        naive = replace(row, created_at=T0.replace(tzinfo=None),
                        started_at=T0, scheduled_for=T0)
        older_schedule = replace(row, started_at=T0, scheduled_for=T0 - timedelta(minutes=5))
        unknown_status = replace(row, status="unknown_fixture_status")
        phases = report(inventory(row, future_end, naive, older_schedule, unknown_status),
                        "deploy_network").phases
        self.assertEqual(phases["enqueue_to_claim"].reasons, {
            "timestamps_reversed": 1, "enqueue_invalid": 1, "status_unrecognized": 1,
        })
        self.assertEqual(phases["recorded_schedule_to_claim"].reasons, {
            "schedule_not_recorded": 2, "schedule_precedes_enqueue": 1, "status_unrecognized": 1,
        })
        self.assertEqual(phases["claim_to_terminal"].reasons, {
            "timestamps_reversed": 1, "terminal_after_cutoff": 1, "status_unrecognized": 1,
        })
        self.assertEqual(phases["enqueue_to_terminal"].reasons, {
            "terminal_after_cutoff": 1, "enqueue_invalid": 1, "status_unrecognized": 1,
        })

    def test_claim_after_finish_or_cancel_marker_is_not_counted(self):
        before = T0 + timedelta(seconds=1)
        end = T0 + timedelta(seconds=2)
        after = T0 + timedelta(seconds=3)
        for status in ("done", "partial", "failed", "cancelled"):
            with self.subTest(status=status):
                row = ReceiptTiming("deploy_network", status, T0, before, after, end)
                phase = report(inventory(row), "deploy_network").phases
                for key in ("enqueue_to_claim", "recorded_schedule_to_claim"):
                    self.assertIsNone(phase[key].p50_ms)
                    self.assertEqual(phase[key].reasons, {"timestamps_reversed": 1})
                if status == "cancelled":
                    self.assertEqual(phase["enqueue_to_recorded_cancellation"].p50_ms, 2_000)
                    self.assertEqual(phase["claim_to_terminal"].reasons,
                                     {"cancellation_closure_not_recorded": 1})
                else:
                    self.assertEqual(phase["enqueue_to_terminal"].p50_ms, 2_000)
                    self.assertEqual(phase["claim_to_terminal"].reasons, {"timestamps_reversed": 1})
                # PostgreSQL can legitimately give adjacent edges equal timestamps.
                equal = report(inventory(replace(row, started_at=end)), "deploy_network").phases
                self.assertEqual(equal["enqueue_to_claim"].p50_ms, 2_000)

    def test_read_projection_excludes_payload_owner_and_unknown_type(self):
        raw = dict(op_type="mass_publish", status="done", created_at=T0,
                   started_at=T0, finished_at=T0, owner_id=555, id=432, params="untrusted",
                   result={"duration_ms": 825}, telegram_ms=1)
        receipt = ReceiptTiming.from_metadata(raw)
        self.assertEqual(tuple(asdict(receipt)), METADATA_COLUMNS)
        unknown = ReceiptTiming("raw-unregistered-name-should-not-appear", "done", T0)
        result = inventory(receipt, unknown, None)
        report_json = json.dumps(asdict(result), default=str)
        self.assertEqual((result.inspected_rows, result.unregistered_or_invalid_rows), (3, 2))
        for raw_text in ("raw-unregistered", "owner_id", "untrusted", "telegram_ms", "825"):
            self.assertNotIn(raw_text, report_json)

    def test_bounded_prefix_and_validated_cutoff(self):
        consumed = []

        def rows():
            for i in range(100):
                consumed.append(i)
                yield ReceiptTiming("contacts_sync", "pending", T0)

        result = build_inventory(rows(), as_of=AS_OF, registered_types=FAMILY, limit=3)
        self.assertEqual(consumed, [0, 1, 2, 3])
        self.assertEqual(result.inspected_rows, 3)
        self.assertTrue(result.sampled_prefix_truncated)
        with self.assertRaises(ValueError):
            build_inventory([], as_of=T0.replace(tzinfo=None), registered_types=FAMILY)
        with self.assertRaises(ValueError):
            build_inventory([], as_of=AS_OF, registered_types=FAMILY, limit=0)

    def test_report_keeps_cancel_marker_and_persisted_receipt_distinct(self):
        row = ReceiptTiming(
            "contacts_sync", "cancelled", T0, finished_at=T0 + timedelta(seconds=3),
            cancel_receipt_confirmed_at=T0 + timedelta(seconds=40),
        )
        legacy = replace(row, cancel_receipt_confirmed_at=None)
        reversed_receipt = replace(row, cancel_receipt_confirmed_at=T0 + timedelta(seconds=2))
        after_cutoff = replace(row, cancel_receipt_confirmed_at=AS_OF + timedelta(seconds=1))
        bad_marker = replace(row, finished_at=T0 - timedelta(seconds=1))
        no_marker = replace(row, finished_at=None)
        not_cancelled = replace(row, status="done")
        phases = report(inventory(row, legacy, reversed_receipt, after_cutoff, bad_marker,
                                  no_marker, not_cancelled), "contacts_sync").phases
        self.assertEqual(phases["enqueue_to_cancel_receipt"].p50_ms, 40_000)
        self.assertEqual(phases["cancel_marker_to_receipt"].p50_ms, 37_000)
        self.assertEqual(phases["enqueue_to_cancel_receipt"].observed, 1)
        self.assertEqual(phases["enqueue_to_cancel_receipt"].reasons, {
            "cancel_receipt_not_recorded": 1, "timestamps_reversed": 2,
            "cancel_receipt_after_cutoff": 1, "cancellation_not_recorded": 1,
            "operation_not_cancelled": 1,
        })
        self.assertEqual(phases["cancel_marker_to_receipt"].reasons,
                         phases["enqueue_to_cancel_receipt"].reasons)
        self.assertEqual(phases["enqueue_to_terminal"].observed, 1)
        self.assertEqual(phases["enqueue_to_terminal"].p50_ms, 3000)
