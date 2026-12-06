"""Runtime-state readback after an input_text settings update (HAMCP-603 row 12).

Core re-validates the current value of an input_text against its new settings
(Core 2026.12.0 ``input_text/entity.py`` ``async_update_config``): a value that
no longer fits is replaced by the new ``initial`` when that is valid, else
cleared.  The configuration readback cannot see that, so verification reads
the entity state through the fixed ``GET /states/<id>`` and keeps only a status
category and a length.

Offline: synthetic gateways, no Home Assistant.
"""
from __future__ import annotations

import asyncio
import contextlib
import io
import logging
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))

from f3_configuration_fixtures import (  # noqa: E402
    FIXED_DEADLINE,
    FIXED_NOW,
    SyntheticConfigurationGateway,
)
from ha_mcp_engineering.clients.rest import ExpectedHttpStatus  # noqa: E402
from ha_mcp_engineering.f3.contracts import NormalizedOperationOutcome  # noqa: E402
from ha_mcp_engineering.f3_configuration.adapter import (  # noqa: E402
    ConfigurationOperationAdapter,
)
from ha_mcp_engineering.f3_configuration.gateway import (  # noqa: E402
    ExistingConfigurationGatewayBridge,
)
from ha_mcp_engineering.f3_runtime.runtime import _AuditedConfigurationGateway  # noqa: E402
from ha_mcp_engineering.f3_configuration.models import (  # noqa: E402
    ConfigurationOperationProposal,
)
from ha_mcp_engineering.f3_configuration.strategies import (  # noqa: E402
    StateReadbackIncomplete,
    strategy_for,
)
from ha_mcp_engineering.governance import resources  # noqa: E402
from ha_mcp_engineering.governance.normalize import stable_hash  # noqa: E402

ITEM = "synthetic_text"
TARGET = f"input_text.{ITEM}"
# A value no test may ever see in evidence, logs or errors.
SECRET_STATE = "synthetic-secret-state-value"


def _config(**changes):
    config = {"name": "Synthetic Text", "min": 0, "max": 100, "mode": "text"}
    config.update(changes)
    return config


class StateGateway(SyntheticConfigurationGateway):
    """Configuration gateway plus the one fixed state read."""

    def __init__(self, stored, shape):
        super().__init__({("input_text", TARGET): {"id": ITEM, **stored}})
        self.shape = shape
        self.state_reads = []

    async def read_entity_state(self, entity_id):
        self.state_reads.append(entity_id)
        if isinstance(self.shape, BaseException):
            raise self.shape
        return self.shape


def _present(length):
    return {"status": "present", "length": length}


UNKNOWN = {"status": "unknown", "length": None}


async def _observe(proposed, shape, *, stored=None):
    """Observe an update whose stored item already equals ``proposed``."""

    gateway = StateGateway(proposed if stored is None else stored, shape)
    adapter = ConfigurationOperationAdapter(
        "input_text", "update", gateway, now=lambda: FIXED_NOW
    )
    strategy = strategy_for("input_text", "update")
    current = _config(name="Before")
    current["id"] = ITEM
    normalized = strategy.normalize(proposed)
    proposal = ConfigurationOperationProposal.from_configs(
        plan_id="a" * 32,
        plan_hash="1" * 64,
        plan_contract_version=2,
        task_id="b" * 32,
        operation_id="step_1",
        order=0,
        depends_on=(),
        resource_type="input_text",
        action="update",
        target_id=TARGET,
        current_config=current,
        proposed_config=proposed,
        current_state_fingerprint=strategy.fingerprint(current),
        proposed_config_hash=stable_hash(normalized),
        normalization_version=1,
        risk_level="medium",
        risk_evidence_hash="2" * 64,
        policy_class="standard_admin",
        policy_decision_hash="3" * 64,
        approval_bundle_hash="4" * 64,
        plan_expires_at=FIXED_DEADLINE,
        policy_snapshot_valid=True,
        provider_admitted=True,
        rollback_available=strategy.rollback_available(2),
    )
    operation = await adapter.prepare(proposal)
    observation = await adapter._observe(operation, attempt_count=1)
    verification = await adapter.verify(operation, observation)
    return gateway, observation, verification


def run(coro):
    return asyncio.run(coro)


class StateReadbackRuleTests(unittest.TestCase):
    def verdict(self, proposed, shape):
        gateway, observation, verification = run(_observe(proposed, shape))
        self.assertEqual([TARGET], gateway.state_reads)
        return observation, verification

    def assert_verified(self, proposed, shape, *codes):
        observation, verification = self.verdict(proposed, shape)
        self.assertTrue(observation.observation_complete)
        self.assertIs(True, verification.verified)
        self.assertEqual(
            NormalizedOperationOutcome.SUCCEEDED_VERIFIED, verification.outcome
        )
        for code in codes:
            self.assertIn(code, observation.diagnostic_codes)
        return observation

    def assert_mismatch(self, proposed, shape, category):
        observation, verification = self.verdict(proposed, shape)
        self.assertIs(False, verification.verified)
        self.assertEqual(
            NormalizedOperationOutcome.VERIFICATION_MISMATCH, verification.outcome
        )
        self.assertIn(category, verification.mismatch_fields)
        self.assertIs(False, observation.semantic_match)
        self.assertIs(False, observation.intended_result_observed)

    def assert_incomplete(self, proposed, shape):
        observation, verification = self.verdict(proposed, shape)
        self.assertFalse(observation.observation_complete)
        self.assertIn("readback_incomplete", observation.diagnostic_codes)
        self.assertIsNone(verification.verified)
        self.assertEqual(
            NormalizedOperationOutcome.OBSERVING, verification.outcome
        )

    # A value that fits the new settings stays: nothing to disclose.
    def test_a_value_inside_the_new_range_passes(self):
        self.assert_verified(_config(min=2, max=9), _present(5))

    def test_the_range_bounds_are_inclusive(self):
        for length in (2, 9):
            with self.subTest(length=length):
                self.assert_verified(_config(min=2, max=9), _present(length))

    def test_a_state_shorter_than_the_new_min_is_a_mismatch(self):
        self.assert_mismatch(
            _config(min=3, max=9), _present(2), "input_text_state_length"
        )

    def test_a_state_longer_than_the_new_max_is_a_mismatch(self):
        self.assert_mismatch(
            _config(min=0, max=9), _present(10), "input_text_state_length"
        )

    def test_omitted_min_and_max_use_the_core_defaults(self):
        # A governed proposal must state both (validation refuses otherwise);
        # the hook still applies Core's defaults, 0 and 100, if it is given one.
        strategy = strategy_for("input_text", "update")
        for length, mismatches in (
            (0, ()),
            (100, ()),
            (101, ("input_text_state_length",)),
        ):
            with self.subTest(length=length):
                effect = run(
                    strategy.observe_state(
                        StateGateway(_config(), _present(length)),
                        TARGET,
                        {"name": "Synthetic Text"},
                        {"id": ITEM},
                    )
                )
                self.assertEqual(mismatches, effect.mismatches)

    # Core replaced an invalid value by the new initial; unknown means it did not.
    def test_unknown_while_a_fitting_initial_is_set_is_a_mismatch(self):
        self.assert_mismatch(
            _config(min=1, max=9, initial="abc"),
            UNKNOWN,
            "input_text_state_initial_unapplied",
        )

    def test_unknown_with_an_initial_at_each_bound_is_a_mismatch(self):
        for initial in ("a", "abcdefghi"):
            with self.subTest(initial=initial):
                self.assert_mismatch(
                    _config(min=1, max=9, initial=initial),
                    UNKNOWN,
                    "input_text_state_initial_unapplied",
                )

    def test_unknown_without_an_initial_passes_as_a_disclosed_clear(self):
        observation = self.assert_verified(
            _config(min=1, max=9), UNKNOWN, "runtime_value_cleared"
        )
        self.assertIn("exact_readback_completed", observation.diagnostic_codes)

    def test_unknown_with_an_initial_that_does_not_fit_is_a_disclosed_clear(self):
        # Core's ``_valid_initial`` returns None for an initial outside the range,
        # so the cleared value is what Core does.  (Configuration validation
        # refuses such a proposal earlier; the rule is pinned at the hook.)
        strategy = strategy_for("input_text", "update")
        for initial in ("", "x" * 20):
            with self.subTest(hook=initial):
                effect = run(
                    strategy.observe_state(
                        StateGateway(_config(), UNKNOWN),
                        TARGET,
                        _config(min=1, max=9, initial=initial),
                        {"id": ITEM},
                    )
                )
                self.assertEqual((), effect.mismatches)
                self.assertEqual(("runtime_value_cleared",), effect.codes)

    def test_a_present_state_is_not_a_disclosed_clear(self):
        observation = self.assert_verified(_config(min=1, max=9), _present(4))
        self.assertNotIn("runtime_value_cleared", observation.diagnostic_codes)

    # Unreadable is never a pass.
    def test_every_unreadable_state_is_readback_incomplete(self):
        for shape in (
            {"status": "absent", "length": None},
            {"status": "unreadable", "length": None},
            {"status": "unavailable", "length": None},
            {"status": "present", "length": None},
            {"status": "present", "length": True},
            {"status": "present", "length": "3"},
            {"status": "other", "length": 3},
            {},
            None,
            "present",
            RuntimeError(SECRET_STATE),
        ):
            with self.subTest(shape=repr(shape)[:40]):
                self.assert_incomplete(_config(min=1, max=9), shape)

    def test_a_missing_state_reader_is_readback_incomplete(self):
        class NoReader(SyntheticConfigurationGateway):
            pass

        gateway = NoReader({("input_text", TARGET): {"id": ITEM, **_config()}})
        strategy = strategy_for("input_text", "update")
        with self.assertRaises(StateReadbackIncomplete):
            run(strategy.observe_state(gateway, TARGET, _config(), {"id": ITEM}))

    def test_unreadable_settings_are_readback_incomplete(self):
        strategy = strategy_for("input_text", "update")
        for changes in ({"min": True}, {"max": "9"}, {"min": 9, "max": 1}):
            with self.subTest(changes=changes):
                with self.assertRaises(StateReadbackIncomplete):
                    run(
                        strategy.observe_state(
                            StateGateway(_config(), _present(3)),
                            TARGET,
                            _config(**changes),
                            {"id": ITEM},
                        )
                    )

    def test_no_state_is_read_when_the_item_is_missing(self):
        gateway = StateGateway(_config(), _present(3))
        strategy = strategy_for("input_text", "update")
        effect = run(strategy.observe_state(gateway, TARGET, _config(), None))
        self.assertEqual(((), ()), (effect.mismatches, effect.codes))
        self.assertEqual([], gateway.state_reads)

    def test_a_state_mismatch_alone_blocks_verification(self):
        # The configuration matches exactly; only the state disagrees.
        observation, verification = self.verdict(
            _config(min=0, max=3), _present(4)
        )
        self.assertTrue(observation.identity_match)
        self.assertTrue(observation.normalization_valid)
        self.assertIs(False, verification.verified)

    def test_the_state_value_never_reaches_evidence_or_errors(self):
        for shape in (
            {"status": "present", "length": 3, "state": SECRET_STATE},
            RuntimeError(SECRET_STATE),
        ):
            with self.subTest(shape=type(shape).__name__):
                _gateway, observation, verification = run(
                    _observe(_config(min=1, max=9), shape)
                )
                self.assertNotIn(SECRET_STATE, repr(observation))
                self.assertNotIn(SECRET_STATE, repr(verification))


class OtherTypesReadNoStateTests(unittest.TestCase):
    def test_no_other_strategy_reads_runtime_state(self):
        class Boom(SyntheticConfigurationGateway):
            async def read_entity_state(self, entity_id):
                raise AssertionError("state must not be read")

        for resource_type, action in (
            ("input_boolean", "update"),
            ("input_number", "update"),
            ("input_select", "update"),
            ("counter", "update"),
            ("timer", "update"),
            ("automation", "update"),
            ("script", "update"),
        ):
            with self.subTest(resource_type=resource_type):
                strategy = strategy_for(resource_type, action)
                effect = run(strategy.observe_state(Boom(), "x.y", {}, {"id": "y"}))
                self.assertEqual(((), ()), (effect.mismatches, effect.codes))


class _Rest:
    def __init__(self, answer):
        self.answer = answer
        self.calls = []

    async def request(self, method, path, **kwargs):
        self.calls.append((method, path, kwargs))
        if isinstance(self.answer, BaseException):
            raise self.answer
        return self.answer


class _WebSocket:
    async def send_command(self, *args, **kwargs):  # pragma: no cover
        raise AssertionError("the state read never uses the WebSocket")


class GatewayStateReadTests(unittest.TestCase):
    def read(self, answer, entity_id=TARGET):
        rest = _Rest(answer)
        bridge = ExistingConfigurationGatewayBridge(
            resources.ConfigurationResourceGateway(rest, _WebSocket())
        )
        return rest, run(bridge.read_entity_state(entity_id))

    def test_the_read_is_one_fixed_get_of_the_entity(self):
        rest, shape = self.read({"state": "hello"})
        self.assertEqual(1, len(rest.calls))
        method, path, kwargs = rest.calls[0]
        self.assertEqual("GET", method)
        self.assertTrue(str(path).endswith(f"/states/{TARGET}"), path)
        self.assertEqual(frozenset({404}), kwargs["expected_statuses"])
        self.assertEqual({"expected_statuses"}, set(kwargs))

    def test_only_a_status_and_a_length_leave_the_gateway(self):
        _rest, shape = self.read(
            {"state": SECRET_STATE, "attributes": {"secret": SECRET_STATE}}
        )
        self.assertEqual(
            {"status": "present", "length": len(SECRET_STATE)}, shape
        )
        self.assertNotIn(SECRET_STATE, repr(shape))

    def test_each_state_category(self):
        cases = (
            ({"state": ""}, {"status": "present", "length": 0}),
            ({"state": "unknown"}, {"status": "unknown", "length": None}),
            ({"state": "unavailable"}, {"status": "unavailable", "length": None}),
            ({"state": 3}, {"status": "unreadable", "length": None}),
            ({}, {"status": "unreadable", "length": None}),
            ([], {"status": "unreadable", "length": None}),
            (
                ExpectedHttpStatus(404),
                {"status": "absent", "length": None},
            ),
        )
        for answer, expected in cases:
            with self.subTest(answer=repr(answer)[:30]):
                self.assertEqual(expected, self.read(answer)[1])

    def test_an_unsafe_entity_id_is_refused_before_any_request(self):
        for entity_id in ("../states", "input_text.a/b", "INPUT_TEXT.A", ""):
            with self.subTest(entity_id=entity_id):
                rest = _Rest({"state": "x"})
                bridge = ExistingConfigurationGatewayBridge(
                    resources.ConfigurationResourceGateway(rest, _WebSocket())
                )
                with self.assertRaises(Exception):
                    run(bridge.read_entity_state(entity_id))
                self.assertEqual([], rest.calls)

    def test_a_transport_failure_propagates_without_a_value(self):
        rest = _Rest(RuntimeError("synthetic transport failure"))
        bridge = ExistingConfigurationGatewayBridge(
            resources.ConfigurationResourceGateway(rest, _WebSocket())
        )
        with self.assertRaises(RuntimeError):
            run(bridge.read_entity_state(TARGET))


class StateValueNeverLoggedTests(unittest.TestCase):
    """No log record or console write may carry the state value (HAMCP603-R1-01)."""

    def capture(self, action):
        records = []

        class Handler(logging.Handler):
            def emit(self, record):
                # The rendered record, so exception text and tracebacks count.
                records.append(self.format(record))

        handler = Handler(level=logging.NOTSET)
        root = logging.getLogger()
        previous = root.level
        root.addHandler(handler)
        root.setLevel(logging.NOTSET)
        out, err = io.StringIO(), io.StringIO()
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                action()
        finally:
            root.removeHandler(handler)
            root.setLevel(previous)
        return "\n".join(records) + out.getvalue() + err.getvalue()

    def test_the_gateway_read_of_a_secret_state_logs_nothing_with_the_value(self):
        for answer in ({"state": SECRET_STATE, "attributes": {"k": SECRET_STATE}},
                       {"state": "unknown"}, {"state": 3}):
            with self.subTest(answer=repr(answer)[:30]):
                rest = _Rest(answer)
                bridge = ExistingConfigurationGatewayBridge(
                    resources.ConfigurationResourceGateway(rest, _WebSocket())
                )
                logged = self.capture(lambda: run(bridge.read_entity_state(TARGET)))
                self.assertNotIn(SECRET_STATE, logged)

    def test_the_observe_path_logs_nothing_with_the_value_when_the_reader_raises(self):
        for shape in (RuntimeError(SECRET_STATE),
                      {"status": "present", "length": 3, "state": SECRET_STATE}):
            with self.subTest(shape=type(shape).__name__):
                logged = self.capture(
                    lambda: run(_observe(_config(min=1, max=9), shape))
                )
                self.assertNotIn(SECRET_STATE, logged)

    def test_the_capture_sees_a_log_record_and_a_console_write(self):
        # Proves the harness: a leak through either channel would be caught.
        self.assertIn(SECRET_STATE, self.capture(
            lambda: logging.getLogger("synthetic").warning("v=%s", SECRET_STATE)))
        self.assertIn(SECRET_STATE, self.capture(lambda: print(SECRET_STATE)))

        def raised():
            try:
                raise RuntimeError(SECRET_STATE)
            except RuntimeError:
                logging.getLogger("synthetic").exception("state read failed")

        self.assertIn(SECRET_STATE, self.capture(raised))


class _RecordingDelegate:
    """Records every attribute the wrapper reaches for; any call returns a fixed shape."""

    provider_admitted = True

    def __init__(self):
        self.reached = []
        self.shape = {"status": "present", "length": 3}

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)

        async def call(*args, **kwargs):
            self.reached.append((name, args, kwargs))
            return self.shape

        return call


class AuditedGatewayStateReadTests(unittest.TestCase):
    """D19: ``_AuditedConfigurationGateway`` passes the one state read through, nothing more."""

    def wrapper(self, delegate):
        self.audited = []
        self.sent = []
        return _AuditedConfigurationGateway(
            delegate, self.audited.append, lambda: self.sent.append(True)
        )

    def test_the_read_is_delegated_and_returns_the_shape_unchanged(self):
        delegate = _RecordingDelegate()
        shape = run(self.wrapper(delegate).read_entity_state(TARGET))
        self.assertIs(delegate.shape, shape)
        self.assertEqual([("read_entity_state", (TARGET,), {})], delegate.reached)

    def test_the_read_reaches_no_write_method_and_no_audit_or_send_hook(self):
        delegate = _RecordingDelegate()
        run(self.wrapper(delegate).read_entity_state(TARGET))
        self.assertEqual(["read_entity_state"], [name for name, *_ in delegate.reached])
        self.assertEqual([], self.audited)
        self.assertEqual([], self.sent)

    def test_the_real_bridge_behind_the_wrapper_reads_one_get_and_nothing_else(self):
        rest = _Rest({"state": SECRET_STATE})
        bridge = ExistingConfigurationGatewayBridge(
            resources.ConfigurationResourceGateway(rest, _WebSocket())
        )
        shape = run(self.wrapper(bridge).read_entity_state(TARGET))
        self.assertEqual({"status": "present", "length": len(SECRET_STATE)}, shape)
        self.assertEqual(["GET"], [call[0] for call in rest.calls])
        self.assertNotIn(SECRET_STATE, repr((shape, self.audited, self.sent)))

    def test_the_strategy_reaches_the_read_through_the_production_composition(self):
        rest = _Rest({"state": "abc"})
        bridge = ExistingConfigurationGatewayBridge(
            resources.ConfigurationResourceGateway(rest, _WebSocket())
        )
        config = _config(min=0, max=9)
        effect = run(
            strategy_for("input_text", "update").observe_state(
                self.wrapper(bridge), TARGET, config, {"id": ITEM, **config}
            )
        )
        self.assertEqual(((), ()), (effect.mismatches, effect.codes))
        self.assertEqual(1, len(rest.calls))


if __name__ == "__main__":
    unittest.main()
