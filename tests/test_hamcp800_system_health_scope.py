"""HAMCP-800: the ``system_health_read_v2`` scope names every command ``include_radios`` sends.

``get_system_health`` with ``include_radios=true`` adds the radio reads of
``native_reads.service.RADIO_READS`` (and ``MATTER_NODE_READS`` for
``radio="matter"`` with ``detail="nodes"``). The policy scope in
``providers/routing.py`` named the three Thread commands only; Matter, Z-Wave
and Zigbee (HAMCP-747 A2, HAMCP-675 A3) were missing. The scope text is the
reviewed statement of what the tool may send, so every command the tool can
send must be in it, by its exact Core command name.
"""

from __future__ import annotations

from pathlib import Path
import re
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from ha_mcp_engineering.native_reads import contracts, service  # noqa: E402
from ha_mcp_engineering.providers import routing  # noqa: E402
from ha_mcp_engineering.search import core_contracts as core  # noqa: E402

SCOPE = routing.ANALYTICAL_PROVIDER_POLICIES["get_system_health"]["scope"]


def radio_read_names() -> tuple[str, ...]:
    names = [name for reads in service.RADIO_READS.values() for name in reads]
    names += list(service.MATTER_NODE_READS)
    return tuple(dict.fromkeys(names))


def named(command: str) -> bool:
    # The exact command, not a prefix of a longer one (``zha/devices`` must not
    # be satisfied by ``zha/devices/clusters``).
    return re.search(r"(?<![\w/])" + re.escape(command) + r"(?![\w/])", SCOPE) is not None


class RadioScopeTests(unittest.TestCase):
    def test_every_include_radios_command_is_named_in_the_scope(self):
        missing = [core.READS[name].command for name in radio_read_names()
                   if not named(core.READS[name].command)]
        self.assertEqual(missing, [])

    def test_the_commands_checked_are_the_four_radios(self):
        # A pin on the set checked above: a radio read added to the service
        # without its command in the scope fails the test before this one.
        self.assertEqual(
            sorted(core.READS[name].command for name in radio_read_names()),
            sorted(["thread/list_datasets", "otbr/info", "thread/discover_routers",
                    "matter/network_topology", "matter/node_diagnostics",
                    "config_entries/get", "zwave_js/network_status", "zha/devices"]))

    def test_every_radio_the_filter_admits_has_reads(self):
        (radio,) = [f for f in contracts.SYSTEM_HEALTH.filters if f.name == "radio"]
        alternation = re.fullmatch(r"\(\?:([\w|]+)\)\\Z", radio.pattern.pattern)
        self.assertIsNotNone(alternation, radio.pattern.pattern)
        admitted = set(alternation.group(1).split("|"))
        self.assertEqual(admitted, set(service.RADIO_READS))
        self.assertEqual(set(service.RADIO_DOMAINS), set(service.RADIO_READS))

    def test_every_radio_read_is_a_websocket_read_with_no_writes(self):
        for name in radio_read_names():
            with self.subTest(name=name):
                self.assertEqual(core.READS[name].transport, "websocket")
        policy = routing.ANALYTICAL_PROVIDER_POLICIES["get_system_health"]
        self.assertEqual((policy["writes_allowed"], policy["fallback_policy"]), ("none", "none"))

    def test_the_check_rejects_a_scope_without_the_command(self):
        # Negative control: the matcher is exact, so a missing command, a
        # longer one or the tail of one is not counted as named.
        self.assertTrue(named("thread/list_datasets"))
        self.assertFalse(named("zha/devices/clusters"))
        self.assertFalse(named("thread/list"))
        self.assertFalse(named("network_status"))  # only the tail of zwave_js/network_status


if __name__ == "__main__":
    unittest.main()
