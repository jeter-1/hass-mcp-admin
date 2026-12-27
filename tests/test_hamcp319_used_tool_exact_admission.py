"""HAMCP-319: every upstream tool Engineering uses is admitted only exactly.

Josh decision relayed by the architect, 2026-11-07: on each admitted ha-mcp
release (9.2.0 since HAMCP-437 I2c-2 retired the 8.5.0 and 9.1 cases) each upstream tool Engineering dispatches must match its reviewed release
descriptor field by field (name, title, description, inputSchema,
outputSchema, annotations and _meta). A missing, changed or duplicated used
tool fails closed (not admitted, not exposed, no dispatch). Extra unused
upstream tools are tolerated and never exposed.

The comparison is the release's runtime model,
``ha-mcp-operational-tool-descriptor-v2``: the whole descriptor is hashed
verbatim except that the four dynamic ``_meta.ha_mcp.policy`` values
(deployment, enabled, live, rules) are projected to a validity bit, because
they vary with the deployment and the operator's live policy state. 9.2.0
publishes no ``_meta.ha_mcp`` at all, so a 9.2.0 descriptor that gains one is
a change.

Families: the dashboard provider (getter read path, best-practices guide and
setter). The read gateway's routes and the YAML reader were families until
HAMCP-652 removed the gateway. The typed power/fan/helper providers
were a family until HAMCP-638: they now dispatch natively to Core and use no
ha-mcp tool, so their exact-admission cases are gone and one test pins that
they declare no used upstream tool.
Descriptors are the committed 9.2.0 captures under docs/evidence; nothing is
contacted.
"""
from copy import deepcopy
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'hass_mcp_engineering_beta'), str(ROOT / 'tests')]

from ha_mcp_engineering.errors import DashboardProviderError
from ha_mcp_engineering.providers.upstream_dashboard import EXACT_GETTER_RELEASES
from ha_mcp_engineering.providers.upstream_yaml_reader import TOOL_NAME as YAML_TOOL
from ha_mcp_engineering.upstream_tool_policy import (
    load_reviewed_upstream_release_registry,
)
from test_hamcp319_dashboard import (
    GETTER, GUIDE, SETTER, DashboardPeer, Harness as DashboardHarness,
)
from test_hamcp319_typed_writes import FAMILIES
from ha_mcp_engineering.ha_core_readmission.routes import RETIRED_DELEGATED_READS


# HAMCP-371 (SB used-tool ruling): every case also runs on exact 9.2.0, against
# the committed 9.2.0 standalone filesystem-on tools/list (WIRE_920).
# HAMCP-437 I2c-2: the 8.5.0, 9.1.0 and 9.1.2 cases are retired with those
# admissions (D1); every case runs on exact 9.2.0.
VERSIONS = ('9.2.0',)
# I2a-D removes the 8.5.0, 9.1.0 and 9.1.2 rows; EXACT_GETTER_RELEASES keeps
# their keys as listed dead branches (ANSWER 0305-01 B), so the scope test pins
# the source set and checks only the reviewed rows.
SHIPPED_EXACT_RELEASES = frozenset({'8.5.0', '9.1.0', '9.1.2', '9.2.0'})
REGISTRY = load_reviewed_upstream_release_registry()
EXTRA = 'ha_synthetic_unreviewed_extra'


def policy_read_routes(version):
    policy = REGISTRY.by_version[version].policy
    return sorted(entry.upstream_name for entry in policy.tools if entry.is_read_route)


def used_reads(version):
    """Every read route of this release that is not retired (HAMCP-897: none).

    HAMCP-290: a retired delegated read (ha_get_hacs_info) is never exposed or
    dispatched, so it is not used.
    """
    return sorted(set(policy_read_routes(version)) - RETIRED_DELEGATED_READS)


def _set_title(tool):
    tool['title'] = str(tool.get('title', '')) + ' (synthetic change)'


def _set_description(tool):
    tool['description'] = tool['description'] + ' Synthetic change.'


def _set_input(tool):
    tool['inputSchema'].setdefault('properties', {})['synthetic_extra'] = {'type': 'string'}


def _set_output(tool):
    if 'outputSchema' in tool:
        tool['outputSchema'] = dict(tool['outputSchema'], description='Synthetic change.')
    else:
        tool['outputSchema'] = {'type': 'object'}


def _set_annotations(tool):
    tool['annotations'] = dict(tool['annotations'], title='Synthetic change')


def _set_static_meta(tool):
    tool['_meta']['fastmcp']['tags'] = list(tool['_meta']['fastmcp']['tags']) + ['Synthetic']


def _set_dynamic_policy(tool):
    # 9.2.0 publishes no _meta.ha_mcp, so adding one is a change. The dict
    # branch makes an existing policy value invalid (outside the projection).
    ha_mcp = tool['_meta'].get('ha_mcp')
    if isinstance(ha_mcp, dict):
        ha_mcp['policy'] = dict(ha_mcp['policy'], rules=-1)
    else:
        tool['_meta']['ha_mcp'] = {'policy': {
            'deployment': 'standalone', 'enabled': False, 'live': False, 'rules': 0}}


# One mutation per reviewed field class. ``name`` is covered by the missing
# case: a renamed used tool is a missing used tool plus an extra unused one.
FIELD_CHANGES = {
    'title': _set_title,
    'description': _set_description,
    'inputSchema': _set_input,
    'outputSchema': _set_output,
    'annotations': _set_annotations,
    '_meta_static': _set_static_meta,
    '_meta_ha_mcp_policy': _set_dynamic_policy,
}



def changed(tools, name, change):
    tools = deepcopy(list(tools))
    change(next(tool for tool in tools if tool['name'] == name))
    return tools


def without(tools, name):
    return [deepcopy(tool) for tool in tools if tool['name'] != name]


def duplicated(tools, name):
    tools = deepcopy(list(tools))
    index = next(i for i, tool in enumerate(tools) if tool['name'] == name)
    tools.insert(index + 1, deepcopy(tools[index]))
    return tools


def with_extra(tools, template='ha_get_system_health'):
    tools = deepcopy(list(tools))
    extra = deepcopy(next(tool for tool in tools if tool['name'] == template))
    extra['name'] = EXTRA
    tools.append(extra)
    return tools


class Scope(unittest.TestCase):
    def test_exact_used_tool_releases(self):
        self.assertEqual(EXACT_GETTER_RELEASES, SHIPPED_EXACT_RELEASES)
        # HAMCP-437 I2a-D: the retired getter keys stay in source as dead
        # branches (ANSWER 0305-01 B); only the reviewed 9.2.0 row is checked.
        reviewed = SHIPPED_EXACT_RELEASES & set(REGISTRY.by_version)
        self.assertEqual(reviewed, {'9.2.0'})
        for version in sorted(reviewed):
            release = REGISTRY.by_version[version]
            self.assertEqual(release.runtime_contract_fingerprint_model,
                             'ha-mcp-operational-tool-descriptor-v2')
            self.assertEqual(len(release.tool_contracts_by_name), 77)

    def test_used_tool_inventory(self):
        """The complete used set per release (listed in the PR body)."""
        # HAMCP-652: the nine matched reads whose native twin is equal or better
        # are retired and no longer used. HAMCP-730: the 11 delegated reads
        # retired in 2.17 (D10), ha_eval_template (eval gate), ha_get_overview
        # (HAMCP-684) and ha_get_integration (HAMCP-685/669) are no longer used
        # either. HAMCP-860: nor is ha_get_app (served natively).
        # HAMCP-897: the last three (ha_get_system_health, ha_manage_blueprints
        # and ha_search) are retired too, so no delegated read is used any more.
        self.assertEqual(used_reads('9.2.0'), [])
        # HAMCP-290: ha_get_hacs_info is retired (never exposed or
        # dispatched); 9.2.0 classifies it unsupported.
        self.assertEqual(RETIRED_DELEGATED_READS, frozenset({
            'ha_get_hacs_info', 'ha_config_get_category', 'ha_config_get_label',
            'ha_config_get_yaml', 'ha_config_list_groups',
            'ha_get_automation_traces', 'ha_get_entity', 'ha_get_history',
            'ha_get_skill_guide', 'ha_get_zone',
            'ha_list_floors_areas', 'ha_get_operation_status',  # HAMCP-652; HAMCP-690
            'ha_config_get_automation', 'ha_config_get_calendar_events',
            'ha_config_get_scene', 'ha_config_list_helpers', 'ha_get_device',
            'ha_get_entity_exposure', 'ha_get_todo', 'ha_config_get_script',
            'ha_get_state', 'ha_list_services',
            'ha_config_list_dashboard_resources',  # HAMCP-730 (D10)
            'ha_eval_template',  # HAMCP-730 (eval gate)
            'ha_get_overview',  # HAMCP-730 (HAMCP-684)
            'ha_get_integration',  # HAMCP-730 (HAMCP-685/669)
            'ha_get_app',  # HAMCP-860 (native ha_get_app)
            'ha_get_blueprint', 'ha_get_system_health',
            'ha_manage_blueprints', 'ha_search'}))  # HAMCP-897
        # HAMCP-652: the policy still lists the retired reads as routes.
        self.assertEqual(len(set(policy_read_routes('9.2.0')) & RETIRED_DELEGATED_READS), 27)  # HAMCP-897: 24 -> 27; HAMCP-860: 23 -> 24 (ha_get_app); HAMCP-730: 9 -> 23 (the 11 gap-row reads, ha_eval_template, ha_get_overview and ha_get_integration)
        self.assertEqual((GETTER, GUIDE, SETTER), (
            'ha_config_get_dashboard', 'ha_get_skill_guide', 'ha_config_set_dashboard'))
        self.assertEqual(YAML_TOOL, 'ha_config_get_yaml')


# ---------------------------------------------------------------------------
# Typed control: power, fan and helper providers (HAMCP-638).
# ---------------------------------------------------------------------------
class NativeControlsUseNoUpstreamTool(unittest.TestCase):
    """The three controls no longer use ha_list_services, ha_get_state or ha_call_service.

    Removed with the mechanism (HAMCP-638): the exact-catalog admission cases
    for the three typed providers (exact catalog admits, each field class
    change of each used tool fails closed, missing or duplicate used tool
    fails closed, extra or changed unused tool tolerated, extra tool never
    dispatched). The providers no longer read a catalog or name an upstream
    tool, so there is no used descriptor to compare; the same checks still run
    for the dashboard provider below.
    """

    def test_providers_declare_no_upstream_tool_catalog_or_authority(self):
        for kind, family in FAMILIES.items():
            for attribute in ('REQUIRED_TOOLS', 'validate_catalog', '_call', 'releases'):
                with self.subTest(kind=kind, attribute=attribute):
                    self.assertFalse(hasattr(family.provider, attribute), attribute)
            self.assertFalse(hasattr(family.provider, 'authority_token'))
            self.assertNotIn('ha-mcp', family.native)


# ---------------------------------------------------------------------------
# Dashboard provider: getter read path, guide and setter.
# ---------------------------------------------------------------------------
class DashboardExactAdmission(DashboardHarness):
    async def assert_read_refused(self, peer):
        provider = self.provider(peer)
        with self.assertRaises(DashboardProviderError):
            await provider.refresh_capabilities()
        with self.assertRaises(DashboardProviderError):
            await provider.list_dashboards(limit=10, response_limit=60_000)
        with self.assertRaises(DashboardProviderError):
            await provider.get_dashboard_config(
                url_path='operations', force_reload=False, response_limit=60_000)
        self.assertEqual(peer.calls, [])
        self.balanced()

    async def assert_read_admitted(self, peer):
        provider = self.provider(peer)
        await provider.refresh_capabilities()
        result = await provider.list_dashboards(limit=10, response_limit=60_000)
        self.assertIsNotNone(result)
        self.assertEqual(peer.names(), [GETTER])

    async def test_exact_catalog_admits_read(self):
        for version in VERSIONS:
            with self.subTest(version=version):
                await self.assert_read_admitted(DashboardPeer(version))

    async def test_each_field_class_change_of_the_getter_fails_closed(self):
        for version in VERSIONS:
            for field, change in FIELD_CHANGES.items():
                with self.subTest(version=version, field=field):
                    peer = DashboardPeer(version)
                    peer.tools = changed(peer.tools, GETTER, change)
                    await self.assert_read_refused(peer)

    async def test_each_field_class_change_of_guide_or_setter_no_longer_matters(self):
        # HAMCP-641: the dashboard write is the native Core save, so the
        # ha-mcp guide and setter descriptors are no longer used tools. A
        # change to either neither refuses the read nor reaches either tool.
        for version in VERSIONS:
            for name in (GUIDE, SETTER):
                for field, change in FIELD_CHANGES.items():
                    with self.subTest(version=version, tool=name, field=field):
                        peer = DashboardPeer(version)
                        peer.tools = changed(peer.tools, name, change)
                        await self.assert_read_admitted(peer)
                        self.assertNotIn(GUIDE, peer.names())
                        self.assertNotIn(SETTER, peer.names())

    async def test_missing_or_duplicate_getter_fails_closed(self):
        for version in VERSIONS:
            for label, edit in (('missing', without), ('duplicate', duplicated)):
                with self.subTest(version=version, case=label):
                    peer = DashboardPeer(version)
                    peer.tools = edit(peer.tools, GETTER)
                    await self.assert_read_refused(peer)

    async def test_missing_or_duplicate_guide_or_setter_no_longer_matters(self):
        for version in VERSIONS:
            for name in (GUIDE, SETTER):
                for label, edit in (('missing', without), ('duplicate', duplicated)):
                    with self.subTest(version=version, tool=name, case=label):
                        peer = DashboardPeer(version)
                        peer.tools = edit(peer.tools, name)
                        await self.assert_read_admitted(peer)
                        self.assertNotIn(SETTER, peer.names())

    async def test_extra_or_changed_unused_tool_is_tolerated(self):
        for version in VERSIONS:
            for label in ('extra', 'changed_unused'):
                with self.subTest(version=version, case=label):
                    peer = DashboardPeer(version)
                    peer.tools = (with_extra(peer.tools) if label == 'extra'
                                  else changed(peer.tools, 'ha_call_service', _set_title))
                    await self.assert_read_admitted(peer)
                    self.assertNotIn(EXTRA, peer.names())


if __name__ == '__main__':
    unittest.main()
