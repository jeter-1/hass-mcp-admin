"""HAMCP-528 (PC-1 adoption): two more cursor tools and one audit rule.

search_services pages its whole match set in ``domain.service`` order;
get_unregistered_entities pages its unregistered entity ids in entity_id
order. Both reuse ``paging.py`` unchanged apart from the additive ``extra``
hook. Every registered tool with a ``cursor`` or ``*_cursor`` argument
records ``<name>_present`` in its audit, never the cursor. All rows,
identifiers and secrets are synthetic; nothing touches Home Assistant.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
import inspect
import json
from pathlib import Path
import re
import sys
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT / "tests"), str(ROOT)]

import httpx  # noqa: E402

import test_hamcp132_unregistered_entities as u132  # noqa: E402
from ha_mcp_engineering import paging, routing  # noqa: E402
from ha_mcp_engineering.audit import AuditLogger  # noqa: E402
from ha_mcp_engineering.configuration import Settings  # noqa: E402
from ha_mcp_engineering.entity_reconciliation import contracts as c  # noqa: E402
from ha_mcp_engineering.entity_reconciliation import service as reconciliation  # noqa: E402
from ha_mcp_engineering.errors import ErrorCode, GovernanceError  # noqa: E402
from ha_mcp_engineering.incident_logs.cursor import CURSOR_TTL_SECONDS, CursorCodec  # noqa: E402
from ha_mcp_engineering.request_context import end_request  # noqa: E402
from ha_mcp_engineering.routing import AuthenticatedMcpGateway  # noqa: E402
from ha_mcp_engineering.sanitization import sanitize_untrusted_data  # noqa: E402
from ha_mcp_engineering.tools import compatibility, registry  # noqa: E402
from tests.random_run_support import masked  # noqa: E402

SEARCH = inspect.unwrap(compatibility.search_services)
SERVICES_CODEC = "SEARCH_SERVICES_CURSORS"
ENTITIES_CODEC = "UNREGISTERED_ENTITY_CURSORS"


# A walk that has not ended by now never will (a mutant guard).
MAX_WALK_PAGES = 1000


def compact(value):
    return json.dumps(value, separators=(",", ":"), default=str)


# --------------------------------------------------------------- search_services


def catalog(count, *, domains=("synthetic_c", "synthetic_a", "synthetic_b"), fields=2):
    """``count`` synthetic services, served in an order that is not sorted."""

    grouped = {domain: {} for domain in domains}
    for index in range(count):
        grouped[domains[index % len(domains)]][f"svc_{count - index:04d}"] = {
            "name": f"Synthetic service {index}",
            "description": f"Synthetic description {index}",
            "fields": {f"synthetic_field_{n:04d}": {} for n in range(fields)},
        }
    return [{"domain": domain, "services": services} for domain, services in grouped.items()]


def service_keys(source, query="synthetic"):
    q = query.lower()
    return sorted(
        f"{item['domain']}.{name}" for item in source for name, meta in item["services"].items()
        if q in f"{item['domain']}.{name} {meta.get('name') or ''} {meta.get('description') or ''}".lower()
    )


def legacy_search_services(services, query, limit=30):
    """search_services as base 0d322932 built its reply, before HAMCP-528.

    The match loop and the reply keys are the base source's, line for line,
    with ``dump`` left out so the dict can be compared.
    """

    requested_limit = int(limit)
    effective_limit = max(1, min(requested_limit, 100))
    q = query.lower()
    out = []
    for dom in services:
        domain = dom.get("domain", "")
        for svc, meta in (dom.get("services") or {}).items():
            meta = meta or {}
            key = f"{domain}.{svc}"
            blob = f"{key} {meta.get('name') or ''} {meta.get('description') or ''}".lower()
            if q not in blob:
                continue
            out.append({
                "service": key,
                "description": (meta.get("description") or meta.get("name") or "")[:160],
                "fields": sorted((meta.get("fields") or {}).keys()),
            })
            if len(out) >= effective_limit:
                return {"count": len(out), "results": out, "requested_limit": requested_limit,
                        "effective_limit": effective_limit, "maximum_limit": 100, "truncated": True}
    return {"count": len(out), "results": out, "requested_limit": requested_limit,
            "effective_limit": effective_limit, "maximum_limit": 100, "truncated": False}


class ServicesHarness(unittest.IsolatedAsyncioTestCase):
    def codec(self):
        return getattr(compatibility, SERVICES_CODEC)

    async def page(self, source, *, size_limit=None, **arguments):
        arguments.setdefault("query", "synthetic")
        mock = AsyncMock(return_value=deepcopy(source))
        settings = compatibility.SETTINGS
        if size_limit is not None:
            settings = replace(settings, response_size_limit=size_limit)
        with patch.object(compatibility, "rest", new=mock), patch.object(compatibility, "SETTINGS", settings):
            text = await SEARCH(**arguments)
        self.assertLessEqual(len(text), settings.response_size_limit)
        return json.loads(text), mock

    async def refused(self, source, code, reason, **arguments):
        arguments.setdefault("query", "synthetic")
        mock = AsyncMock(return_value=deepcopy(source))
        with patch.object(compatibility, "rest", new=mock):
            with self.assertRaises(GovernanceError) as caught:
                await SEARCH(**arguments)
        self.assertEqual(caught.exception.code, code)
        self.assertEqual(caught.exception.details, {"feature": "search_services", "reason": reason})
        return mock

    async def walk(self, source, *, limits=(100,), size_limit=None, **arguments):
        pages, cursor = [], ""
        while True:
            limit = limits[len(pages) % len(limits)]
            page, mock = await self.page(source, size_limit=size_limit, limit=limit, cursor=cursor, **arguments)
            self.assertEqual(mock.await_count, 1)
            pages.append(page)
            self.assertLess(len(pages), MAX_WALK_PAGES, "the walk did not end")
            if not page["has_more"]:
                return pages
            cursor = page["next_cursor"]
            self.assertLess(len(pages), 1000)

    @staticmethod
    def ids(pages):
        return [row["service"] for page in pages for row in page["results"]]

    async def first_cursor(self, source, **arguments):
        page, _ = await self.page(source, limit=3, **arguments)
        self.assertTrue(page["has_more"])
        return page["next_cursor"]


class ServicesWalkTests(ServicesHarness):
    async def test_every_match_appears_once_in_service_order(self):
        source = catalog(250)
        for limits in ((100,), (7, 30), (1,)):
            with self.subTest(limits=limits):
                pages = await self.walk(source, limits=limits)
                self.assertEqual(self.ids(pages), service_keys(source))
                for page in pages:
                    self.assertEqual(page["count"], page["returned"])
                    self.assertEqual(page["count"], len(page["results"]))
                    self.assertEqual(page["truncated"], page["has_more"])
                    self.assertEqual(page["total"], 250)
                    self.assertEqual(page["maximum_limit"], 100)
                    self.assertEqual(page["page_limit_reason"], "limit" if page["has_more"] else None)
                self.assertIsNone(pages[-1]["next_cursor"])

    async def test_the_query_holds_across_the_walk_and_a_case_change_continues(self):
        source = catalog(120)
        expected = service_keys(source, "svc_00")
        self.assertGreater(len(expected), 10)
        pages = await self.walk(source, limits=(4,), query="SVC_00")
        self.assertEqual(self.ids(pages), expected)
        cursor = await self.first_cursor(source, query="svc_00")
        page, _ = await self.page(source, limit=3, cursor=cursor, query="Svc_00")
        self.assertEqual([row["service"] for row in page["results"]], expected[3:6])

    async def test_no_match_is_one_final_page(self):
        page, mock = await self.page(catalog(10), query="no_such_synthetic_service")
        self.assertEqual(mock.await_count, 1)
        self.assertEqual((page["results"], page["total"], page["has_more"], page["next_cursor"],
                          page["truncated"]), ([], 0, False, None, False))

    async def test_a_corpus_beyond_both_the_limit_and_the_budget(self):
        size_limit = 8192
        budget = size_limit - paging.ENVELOPE_RESERVE_CHARS
        source = catalog(400, fields=12)
        pages = await self.walk(source, limits=(100,), size_limit=size_limit)
        self.assertEqual(self.ids(pages), service_keys(source))
        self.assertGreater(len(pages), 4)
        for page in pages[:-1]:
            self.assertEqual(page["page_limit_reason"], "response_size_limit")
            self.assertLess(page["returned"], 100)
            self.assertLessEqual(len(compact(page)), budget)
            self.assertTrue(page["truncated"])

    async def test_an_oversize_row_is_named_the_walk_continues_and_truncated_says_so(self):
        size_limit = 8192
        source = catalog(40)
        source[0]["services"]["svc_0040"]["fields"] = {f"synthetic_field_{n:04d}": {} for n in range(600)}
        pages = await self.walk(source, limits=(10,), size_limit=size_limit)
        omitted = [ident for page in pages for ident in page.get("omitted_ids", [])]
        self.assertEqual(omitted, ["synthetic_c.svc_0040"])
        carrier = next(page for page in pages if "omitted_ids" in page)
        self.assertEqual(carrier["omitted_oversized"], 1)
        self.assertTrue(carrier["truncated"])
        self.assertEqual(sorted(self.ids(pages) + omitted), service_keys(source))

    async def test_an_oversize_last_row_makes_a_final_page_truncated(self):
        # D6: truncated is "more pages or omitted rows", so a final page that
        # omits a row still says so although has_more is false.
        source = catalog(6, domains=("synthetic_a", "synthetic_z"))
        source[1]["services"]["svc_0005"]["fields"] = {f"synthetic_field_{n:04d}": {} for n in range(600)}
        self.assertEqual(service_keys(source)[-1], "synthetic_z.svc_0005")
        page, _ = await self.page(source, limit=10, size_limit=8192)
        self.assertFalse(page["has_more"])
        self.assertEqual(page["omitted_ids"], ["synthetic_z.svc_0005"])
        self.assertTrue(page["truncated"])

    async def test_a_limit_too_small_for_any_page_refuses(self):
        settings = replace(compatibility.SETTINGS, response_size_limit=paging.ENVELOPE_RESERVE_CHARS + 100)
        with patch.object(compatibility, "rest", new=AsyncMock(return_value=catalog(5))), \
                patch.object(compatibility, "SETTINGS", settings):
            with self.assertRaises(GovernanceError) as caught:
                await SEARCH(query="synthetic", limit=3)
        self.assertEqual(caught.exception.details,
                         {"feature": "search_services", "reason": "page_exceeds_response_limit"})


class ServicesFirstPageTests(ServicesHarness):
    """The first page is the base reply apart from the disclosed changes."""

    KEYS = ["count", "results", "requested_limit", "effective_limit", "maximum_limit", "returned", "total",
            "truncated", "has_more", "next_cursor", "page_limit_reason"]

    async def test_first_page_matches_the_legacy_reply(self):
        for count, limit in ((0, 30), (5, 30), (29, 30), (30, 30), (31, 30), (250, 30), (250, 500), (250, 0),
                             (250, -4), (3, 1)):
            with self.subTest(count=count, limit=limit):
                source = catalog(count)
                legacy = legacy_search_services(deepcopy(source), "synthetic", limit)
                page, _ = await self.page(source, limit=limit)
                self.assertEqual(list(page), self.KEYS)
                for key in ("requested_limit", "effective_limit", "maximum_limit"):
                    self.assertEqual(page[key], legacy[key])
                effective = legacy["effective_limit"]
                matches = sorted(
                    legacy_search_services(deepcopy(source), "synthetic", 10_000 if count else 1)["results"]
                    if count <= 100 else [], key=lambda row: row["service"])
                # Disclosed: rows are the first ``effective`` in service order.
                self.assertEqual([row["service"] for row in page["results"]], service_keys(source)[:effective])
                if count <= effective:
                    # Same rows as before, only reordered.
                    self.assertEqual(page["results"], sorted(legacy["results"], key=lambda row: row["service"]))
                    self.assertEqual(page["results"], matches)
                self.assertEqual(page["count"], min(count, effective))
                self.assertEqual(page["count"], legacy["count"])
                # Disclosed D6: a match set of exactly ``limit`` rows is no
                # longer truncated; otherwise the value is unchanged.
                self.assertEqual(page["truncated"], count > effective)
                self.assertEqual(legacy["truncated"], count >= effective and count > 0)
                if count != effective:
                    self.assertEqual(page["truncated"], legacy["truncated"])

    async def test_each_page_is_one_read_of_the_services_endpoint(self):
        source = catalog(20)
        cursor = await self.first_cursor(source)
        page, mock = await self.page(source, limit=3, cursor=cursor)
        mock.assert_awaited_once_with("GET", compatibility.rest_path("/services"))
        self.assertEqual(page["returned"], 3)


class ServicesRefusalTests(ServicesHarness):
    async def test_a_damaged_or_foreign_cursor_refuses_before_the_read(self):
        source = catalog(20)
        cursor = await self.first_cursor(source)
        body, signature = cursor.split(".")
        payload = self.codec().decode(cursor)
        foreign = compatibility.LIST_AUTOMATIONS_CURSORS.encode(payload)
        same_key_other_feature = CursorCodec("search_entities", key=self.codec()._key).encode(payload)
        for damaged in (
            body + "." + signature[:-2] + ("AA" if signature[-2:] != "AA" else "BB"),
            body[:-2] + "." + signature,
            body,
            foreign,
            same_key_other_feature,
            "x" * (paging.MAX_CURSOR_CHARS + 1),
            5,
            None,
            ["synthetic"],
        ):
            mock = await self.refused(source, ErrorCode.INVALID_CURSOR, "integrity_or_format_invalid",
                                      cursor=damaged)
            mock.assert_not_awaited()

    async def test_an_expired_cursor_is_stale_before_the_query_check(self):
        source = catalog(20)
        cursor = await self.first_cursor(source)
        later = time.time() + CURSOR_TTL_SECONDS + 5
        with patch.object(self.codec(), "_clock", lambda: later):
            mock = await self.refused(source, ErrorCode.STALE_CURSOR, "cursor_expired", cursor=cursor,
                                      query="a different synthetic query")
        mock.assert_not_awaited()

    async def test_a_forged_payload_signed_with_the_real_key_refuses(self):
        codec = self.codec()
        good = {"v": 1, "q": codec.fingerprint({"query": "synthetic"}), "o": 1, "s": "0" * 32}
        for forged in (
            {key: value for key, value in good.items() if key != "s"},
            {key: value for key, value in good.items() if key != "o"},
            {**good, "z": 1}, {**good, "v": 2}, {**good, "v": True}, {**good, "o": -1}, {**good, "o": "3"},
            {**good, "o": True}, {**good, "o": 1.0}, {**good, "q": "g" * 32}, {**good, "q": 5},
            {**good, "s": "0" * 31},
        ):
            mock = await self.refused(catalog(5), ErrorCode.INVALID_CURSOR, "integrity_or_format_invalid",
                                      cursor=codec.encode(forged))
            mock.assert_not_awaited()

    async def test_a_restart_key_refuses(self):
        source = catalog(20)
        cursor = await self.first_cursor(source)
        with patch.object(compatibility, SERVICES_CODEC, CursorCodec("search_services")):
            mock = await self.refused(source, ErrorCode.INVALID_CURSOR, "integrity_or_format_invalid",
                                      cursor=cursor)
        mock.assert_not_awaited()

    async def test_a_changed_query_refuses_before_the_read(self):
        source = catalog(20)
        cursor = await self.first_cursor(source)
        mock = await self.refused(source, ErrorCode.INVALID_CURSOR, "query_mismatch", cursor=cursor,
                                  query="synthetic_a")
        mock.assert_not_awaited()

    async def test_an_offset_at_or_past_the_end_refuses_after_the_read(self):
        codec = self.codec()
        source = catalog(6)
        digest = paging.set_digest(codec, service_keys(source))
        for offset in (6, 7):
            forged = codec.encode({"v": 1, "q": codec.fingerprint({"query": "synthetic"}), "o": offset,
                                   "s": digest})
            mock = await self.refused(source, ErrorCode.INVALID_CURSOR, "integrity_or_format_invalid",
                                      cursor=forged)
            self.assertEqual(mock.await_count, 1)

    async def test_a_membership_change_breaks_the_walk(self):
        source = catalog(20)
        cursor = await self.first_cursor(source)
        added = deepcopy(source)
        added[0]["services"]["svc_9999"] = {"name": "Synthetic added", "description": "", "fields": {}}
        removed = deepcopy(source)
        removed[1]["services"].pop(next(iter(removed[1]["services"])))
        renamed = deepcopy(source)
        renamed[2]["domain"] = "synthetic_renamed"
        for changed in (added, removed, renamed):
            mock = await self.refused(changed, ErrorCode.STALE_CURSOR, "list_continuity_broken", cursor=cursor)
            self.assertEqual(mock.await_count, 1)
        # A row that stops matching the query leaves the match set too.
        by_description = await self.first_cursor(source, query="description")
        unmatched = deepcopy(source)
        unmatched[0]["services"]["svc_0020"].update(name="Renamed", description="Renamed")
        mock = await self.refused(unmatched, ErrorCode.STALE_CURSOR, "list_continuity_broken",
                                  cursor=by_description, query="description")
        self.assertEqual(mock.await_count, 1)

    async def test_a_value_only_change_continues_with_the_new_value(self):
        source = catalog(20)
        cursor = await self.first_cursor(source)
        changed = deepcopy(source)
        target = service_keys(source)[4]
        domain, name = target.split(".")
        next(item for item in changed if item["domain"] == domain)["services"][name]["description"] = (
            "Synthetic description changed")
        page, _ = await self.page(changed, limit=3, cursor=cursor)
        rows = {row["service"]: row for row in page["results"]}
        self.assertEqual(rows[target]["description"], "Synthetic description changed")

    async def test_the_cursor_binds_the_lowercased_query(self):
        codec = self.codec()
        source = catalog(20)
        cursor = await self.first_cursor(source, query="SyNtHeTiC")
        self.assertEqual(codec.decode(cursor)["q"], codec.fingerprint({"query": "synthetic"}))
        self.assertNotEqual(codec.decode(cursor)["q"], codec.fingerprint({"query": "synthetic_a"}))


# ------------------------------------------------------ get_unregistered_entities


def unregistered(count, pad=0, domain="sensor"):
    return [f"{domain}.synthetic_{index:04d}" + "x" * pad for index in range(count)]


def corpus(*entity_ids, related=True):
    """States with no registry entry; every platform a template."""

    return {"states": u132.states(*entity_ids), "config/entity_registry/list": u132.registry(*u132.REGISTERED),
            "entity/source": {entity_id: {"domain": "template"} for entity_id in entity_ids},
            "search/related": {entity_id: (True, {"config_entry": [u132.ENTRY]}) for entity_id in entity_ids}
            if related else {}}


# The base 0d322932 report for ``u132.healthy()`` with limit 2, captured from
# the base source with the same synthetic fixture (HAMCP-528 build).
BASE_FIRST_PAGE = {
    "complete": False, "completeness": "partial",
    "counts": {"directly_written_states": 0, "listed": 2, "registry_entries": 2, "states": 6, "unregistered": 4,
               "unregistered_in_scope": 4},
    "coverage": {"candidate_definitions": "not offered in this release",
                 "definition_location": "Core records no file or package for an entity without a registry entry"},
    "entities": [
        {"config_entry_id": u132.ENTRY, "config_entry_status": "resolved",
         "definition_location": "not_determinable", "entity_id": "binary_sensor.yaml_door", "platform": "template",
         "platform_status": "entity_source", "registry_present": False, "state_present": True},
        {"config_entry_id": None, "config_entry_status": "none_related", "definition_location": "not_determinable",
         "entity_id": "light.yaml_group", "platform": "group", "platform_status": "entity_source",
         "registry_present": False, "state_present": True}],
    "observed_at": "2026-10-20T12:00:00Z", "omissions": ["entities_not_listed_limit"],
    "schema": "unregistered-entities-v1", "scope": {"domains": None, "limit": 2},
    "sources": [{"observed_at": "2026-10-20T12:00:00Z", "reason": None, "source": source, "status": "complete"}
                for source in ("states", "config/entity_registry/list", "entity/source", "search/related")],
    "truncated": True,
}


async def entities_through_gateway(arguments, values):
    """One tools/call through the gateway; returns the raw response and audit.

    Unlike the HAMCP-132 helper this neither requires a Core dispatch nor a
    plain JSON body: a refused argument never reaches Core, and the reply
    may be an event stream.
    """

    service, _rest, _socket, core, _telemetry, token, _calls = u132.setup(
        values, known_secrets=(u132.HA_TOKEN, u132.ACCESS_SECRET))
    end_request(token)
    for name, value in (("acquire", object()), ("consume", ()), ("revalidate", True), ("finish", True),
                        ("release", True)):
        setattr(core, name, Mock(return_value=value))

    async def app(scope, receive, send):
        rpc = json.loads((await receive())["body"])
        tool = u132.registered_tools(u132.get_registered_server())["get_unregistered_entities"]
        rendered = await tool.run(rpc["params"]["arguments"])
        result = {"jsonrpc": "2.0", "id": rpc["id"],
                  "result": {"content": [{"type": "text", "text": rendered}], "isError": False}}
        await send({"type": "http.response.start", "status": 200,
                    "headers": [(b"content-type", b"application/json")]})
        await send({"type": "http.response.body", "body": json.dumps(result).encode()})

    with tempfile.TemporaryDirectory() as directory:
        audit_path = Path(directory) / "audit.jsonl"
        config = u132.settings(audit_path=str(audit_path), access_secret=u132.ACCESS_SECRET)
        gateway = AuthenticatedMcpGateway(app, config, AuditLogger(str(audit_path), config.access_secret),
                                          core_runtime=core)
        with patch.object(u132.ENTITY_RECONCILIATION, "service", service), \
                patch.object(u132.public, "SETTINGS", config):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=gateway),
                                         base_url="http://127.0.0.1:8100") as http:
                response = await http.post(f"/{config.access_secret}/mcp", json={
                    "jsonrpc": "2.0", "id": "synthetic-request", "method": "tools/call",
                    "params": {"name": "get_unregistered_entities", "arguments": arguments}})
        audit = audit_path.read_text() if audit_path.exists() else ""
    return response.text, audit


class EntitiesHarness(unittest.IsolatedAsyncioTestCase):
    def codec(self):
        return getattr(reconciliation, ENTITIES_CODEC)

    async def report(self, values=None, domains=None, limit=c.DEFAULT_LIMIT, cursor=""):
        service, rest, socket, core, telemetry, token, calls = u132.setup(values)
        self.addCleanup(end_request, token)
        core.route_status = Mock(wraps=core.route_status)
        self.socket, self.core, self.calls = socket, core, calls
        result = await service.report(domains, limit, cursor)
        text = json.dumps(result)
        for value in u132.NEEDLES:
            self.assertNotIn(value, text)
        return result

    async def refused(self, values, code, reason, *, reads=(), **arguments):
        with self.assertRaises(GovernanceError) as caught:
            await self.report(values, **arguments)
        self.assertEqual(caught.exception.code, code)
        self.assertEqual(caught.exception.details, {"feature": "get_unregistered_entities", "reason": reason})
        self.assertEqual(self.calls, list(reads))
        if not reads:
            # Refused before Core dispatch as well as before any read.
            self.core.route_status.assert_not_called()

    async def walk(self, values, *, limit, domains=None, budget=None):
        pages, cursor = [], ""
        with patch.object(c, "RESPONSE_BUDGET", budget or c.RESPONSE_BUDGET):
            while True:
                page = await self.report(values, domains=domains, limit=limit, cursor=cursor)
                pages.append((page, list(self.calls), deepcopy(self.socket.batches)))
                self.assertLess(len(pages), MAX_WALK_PAGES, "the walk did not end")
                if not page["has_more"]:
                    return pages
                cursor = page["next_cursor"]
                self.assertLess(len(pages), 1000)

    async def first_cursor(self, values, **arguments):
        page = await self.report(values, limit=2, **arguments)
        self.assertTrue(page["has_more"])
        return page["next_cursor"]


class EntitiesWalkTests(EntitiesHarness):
    async def test_every_unregistered_entity_appears_once_in_entity_id_order(self):
        ids = unregistered(23)
        for limit in (1, 5, 23, 500):
            with self.subTest(limit=limit):
                pages = await self.walk(corpus(*ids), limit=limit)
                seen = [row["entity_id"] for page, *_ in pages for row in page["entities"]]
                self.assertEqual(seen, sorted(ids))
                for page, *_ in pages:
                    self.assertEqual(page["returned"], len(page["entities"]))
                    self.assertEqual(page["returned"], page["counts"]["listed"])
                    self.assertEqual(page["total"], 23)
                    self.assertEqual(page["truncated"], page["has_more"])
                    self.assertEqual(page["page_limit_reason"], "limit" if page["has_more"] else None)
                    self.assertEqual("entities_not_listed_limit" in page["omissions"], page["has_more"])
                    self.assertEqual(page["complete"], not page["has_more"])
                self.assertIsNone(pages[-1][0]["next_cursor"])

    async def test_the_domain_filter_holds_and_its_order_does_not_matter(self):
        ids = unregistered(6) + unregistered(5, domain="binary_sensor") + unregistered(4, domain="light")
        pages = await self.walk(corpus(*ids), limit=3, domains=["sensor", "light"])
        seen = [row["entity_id"] for page, *_ in pages for row in page["entities"]]
        self.assertEqual(seen, sorted(i for i in ids if not i.startswith("binary_sensor.")))
        cursor = await self.first_cursor(corpus(*ids), domains=["sensor", "light"])
        page = await self.report(corpus(*ids), domains=("light", "sensor"), limit=2, cursor=cursor)
        self.assertEqual([row["entity_id"] for row in page["entities"]], sorted(seen)[2:4])

    async def test_enrichment_reads_only_the_page_rows(self):
        ids = unregistered(9)
        pages = await self.walk(corpus(*ids), limit=4)
        for page, calls, batches in pages:
            self.assertEqual(calls, ["states", "config/entity_registry/list", "entity/source", "search/related"])
            self.assertEqual(batches, [[c.search_payload(row["entity_id"]) for row in page["entities"]]])
            for row in page["entities"]:
                self.assertEqual((row["platform"], row["config_entry_id"]), ("template", u132.ENTRY))

    async def test_a_corpus_beyond_both_the_limit_and_the_byte_budget(self):
        ids = unregistered(1200, pad=200)
        pages = await self.walk(corpus(*ids, related=False), limit=c.MAX_LIMIT)
        seen = [row["entity_id"] for page, *_ in pages for row in page["entities"]]
        self.assertEqual(seen, sorted(ids))
        self.assertEqual(len(seen), len(set(seen)))
        offset = 0
        for page, *_ in pages:
            self.assertLessEqual(len(compact(page)), c.RESPONSE_BUDGET)
            if page["has_more"]:
                # Each page is cut by bytes, well under the 500-row limit, and
                # the cursor resumes at the first row the budget dropped.
                self.assertLess(page["returned"], c.MAX_LIMIT)
                self.assertEqual(page["page_limit_reason"], "response_size_limit")
                self.assertIn("entities_not_listed_response_bytes", page["omissions"])
                self.assertTrue(page["truncated"])
                position = self.codec().decode(page["next_cursor"])["o"]
                self.assertEqual(position, offset + page["returned"])
            offset += page["returned"]
        self.assertGreater(len(pages), 5)

    async def test_a_trim_engages_on_a_later_page_too(self):
        ids = unregistered(60, pad=200)
        pages = await self.walk(corpus(*ids, related=False), limit=25, budget=12_000)
        reasons = [page["page_limit_reason"] for page, *_ in pages]
        self.assertIn("response_size_limit", reasons)
        seen = [row["entity_id"] for page, *_ in pages for row in page["entities"]]
        self.assertEqual(seen, sorted(ids))

    async def test_a_row_too_large_for_any_page_refuses_rather_than_listing_nothing(self):
        # An entity row is bounded (the id is at most 255 characters), so
        # only a budget below one row reaches this; it never returns an
        # empty page with a cursor that does not advance.
        with patch.object(c, "RESPONSE_BUDGET", 1500):
            with self.assertRaises(GovernanceError) as caught:
                await self.report(corpus(*unregistered(3, pad=200), related=False), limit=3)
        self.assertEqual(caught.exception.details,
                         {"feature": "get_unregistered_entities", "reason": "page_exceeds_response_limit"})

    async def test_later_pages_describe_the_rows_after_them(self):
        values = u132.healthy()
        first = await self.report(values, limit=2)
        second = await self.report(values, limit=2, cursor=first["next_cursor"])
        self.assertEqual([row["entity_id"] for row in second["entities"]],
                         ["sensor.directly_written", "sensor.yaml_template"])
        self.assertEqual((second["truncated"], second["has_more"], second["complete"]), (False, False, True))
        self.assertEqual(second["counts"]["listed"], 2)
        self.assertEqual(second["counts"]["directly_written_states"], 1)
        self.assertEqual(second["counts"]["unregistered_in_scope"], 4)
        self.assertNotIn("entities_not_listed_limit", second["omissions"])


class EntitiesFirstPageTests(EntitiesHarness):
    async def test_the_first_page_is_the_base_report_plus_the_page_keys(self):
        for cursor in ("", None):
            with self.subTest(cursor=cursor):
                service, _rest, _socket, _core, _telemetry, token, _calls = u132.setup()
                self.addCleanup(end_request, token)
                report = await (service.report(None, 2) if cursor is None else service.report(None, 2, cursor))
                base = {key: value for key, value in report.items() if key not in reconciliation.PAGE_KEYS}
                self.assertEqual(base, BASE_FIRST_PAGE)
                self.assertEqual(list(report)[-len(reconciliation.PAGE_KEYS):], list(reconciliation.PAGE_KEYS))
                self.assertEqual((report["returned"], report["total"], report["has_more"],
                                  report["page_limit_reason"]), (2, 4, True, "limit"))
                self.assertIsInstance(report["next_cursor"], str)

    async def test_an_unpaged_report_has_no_cursor(self):
        report = await self.report(u132.healthy())
        self.assertEqual((report["returned"], report["total"], report["has_more"], report["next_cursor"],
                          report["page_limit_reason"]), (4, 4, False, None, None))
        self.assertTrue(report["complete"])


class EntitiesRefusalTests(EntitiesHarness):
    async def test_a_damaged_or_foreign_cursor_refuses_before_any_read(self):
        values = corpus(*unregistered(10))
        cursor = await self.first_cursor(values)
        body, signature = cursor.split(".")
        payload = self.codec().decode(cursor)
        foreign = compatibility.SEARCH_SERVICES_CURSORS.encode(payload)
        same_key_other_feature = CursorCodec("search_services", key=self.codec()._key).encode(payload)
        for damaged in (
            body + "." + signature[:-2] + ("AA" if signature[-2:] != "AA" else "BB"),
            body[:-2] + "." + signature,
            body,
            foreign,
            same_key_other_feature,
        ):
            await self.refused(values, ErrorCode.INVALID_CURSOR, "integrity_or_format_invalid", cursor=damaged,
                               limit=2)

    async def test_a_wrong_type_or_over_length_cursor_refuses_without_echo(self):
        values = corpus(*unregistered(10))
        for bad in ("SyntheticEcho528" * 200, 5, None, ["SyntheticEcho528"], {"SyntheticEcho528": 1}):
            with self.subTest(bad=type(bad).__name__):
                with self.assertRaises(ValueError) as caught:
                    await self.report(values, cursor=bad)
                self.assertEqual(str(caught.exception), "Invalid unregistered entity arguments.")
                self.assertEqual(self.calls, [])
                text, audit = await entities_through_gateway({"cursor": bad}, values)
                self.assertIn('invalid_request', text)
                self.assertIn("Invalid unregistered entity arguments.", text)
                self.assertNotIn("SyntheticEcho528", text + audit)
                self.assertIn('"get_unregistered_entities"', audit)

    async def test_an_expired_cursor_is_stale_before_the_filter_check(self):
        values = corpus(*unregistered(10))
        cursor = await self.first_cursor(values)
        later = time.time() + CURSOR_TTL_SECONDS + 5
        with patch.object(self.codec(), "_clock", lambda: later):
            await self.refused(values, ErrorCode.STALE_CURSOR, "cursor_expired", cursor=cursor, limit=2,
                               domains=["light"])

    async def test_a_forged_payload_signed_with_the_real_key_refuses(self):
        codec = self.codec()
        good = {"v": 1, "q": codec.fingerprint({"domains": None}), "o": 1, "s": "0" * 32}
        for forged in (
            {key: value for key, value in good.items() if key != "s"},
            {**good, "z": 1}, {**good, "v": 2}, {**good, "o": -1}, {**good, "o": "1"}, {**good, "o": True},
            {**good, "q": "g" * 32}, {**good, "s": "0" * 33},
        ):
            await self.refused(corpus(*unregistered(5)), ErrorCode.INVALID_CURSOR, "integrity_or_format_invalid",
                               cursor=codec.encode(forged))

    async def test_a_restart_key_refuses(self):
        values = corpus(*unregistered(10))
        cursor = await self.first_cursor(values)
        with patch.object(reconciliation, ENTITIES_CODEC, CursorCodec("get_unregistered_entities")):
            await self.refused(values, ErrorCode.INVALID_CURSOR, "integrity_or_format_invalid", cursor=cursor,
                               limit=2)

    async def test_a_changed_domain_filter_refuses_before_any_read(self):
        values = corpus(*unregistered(10))
        cursor = await self.first_cursor(values, domains=["sensor"])
        for domains in (None, ["sensor", "light"], ["light"]):
            await self.refused(values, ErrorCode.INVALID_CURSOR, "query_mismatch", cursor=cursor, limit=2,
                               domains=domains)

    async def test_an_offset_at_or_past_the_end_refuses_after_the_read(self):
        codec = self.codec()
        ids = unregistered(6)
        digest = paging.set_digest(codec, sorted(ids))
        for offset in (6, 7):
            forged = codec.encode({"v": 1, "q": codec.fingerprint({"domains": None}), "o": offset, "s": digest})
            await self.refused(corpus(*ids), ErrorCode.INVALID_CURSOR, "integrity_or_format_invalid",
                               cursor=forged, reads=("states", "config/entity_registry/list"))

    async def test_a_membership_change_breaks_the_walk_before_enrichment(self):
        ids = unregistered(10)
        cursor = await self.first_cursor(corpus(*ids))
        added = corpus(*ids, "sensor.synthetic_added")
        removed = corpus(*ids[:4], *ids[5:])
        now_registered = corpus(*ids)
        now_registered["config/entity_registry/list"] += u132.registry(ids[7])
        for changed in (added, removed, now_registered):
            await self.refused(changed, ErrorCode.STALE_CURSOR, "list_continuity_broken", cursor=cursor, limit=2,
                               reads=("states", "config/entity_registry/list"))

    async def test_a_platform_only_change_continues(self):
        ids = unregistered(10)
        cursor = await self.first_cursor(corpus(*ids))
        changed = corpus(*ids)
        changed["entity/source"][sorted(ids)[2]] = {"domain": "group"}
        page = await self.report(changed, limit=2, cursor=cursor)
        self.assertEqual(page["entities"][0]["platform"], "group")

    async def test_the_cursor_binds_the_normalized_domains(self):
        codec = self.codec()
        cursor = await self.first_cursor(corpus(*unregistered(10)), domains=("sensor", "binary_sensor"))
        self.assertEqual(codec.decode(cursor)["q"], codec.fingerprint({"domains": ["binary_sensor", "sensor"]}))


class SanitizerMarginTests(EntitiesHarness):
    """The report's strict sanitizer bounds strings at 255 characters."""

    MAX_STRING = 255

    def test_the_cursor_at_the_largest_offset_passes_the_sanitizer_unaltered(self):
        codec = self.codec()
        for domains in (None, sorted(f"synthetic_{n:02d}" for n in range(c.MAX_DOMAINS))):
            with self.subTest(domains=domains is not None):
                cursor = codec.encode({"v": paging.CURSOR_VERSION, "q": codec.fingerprint({"domains": domains}),
                                       "o": sys.maxsize, "s": "f" * 32})
                self.assertLess(len(cursor), self.MAX_STRING)
                result = sanitize_untrusted_data({"next_cursor": cursor},
                                                 known_secrets=(u132.HA_TOKEN, u132.ACCESS_SECRET),
                                                 max_string=self.MAX_STRING)
                self.assertFalse(result.failed_closed)
                self.assertEqual((result.redacted_field_count, result.truncated_field_count), (0, 0))
                self.assertEqual(result.value, {"next_cursor": cursor})

    def test_the_report_sanitizer_bound_is_the_pinned_one(self):
        # The pin above is only meaningful while the report uses this bound.
        source = inspect.getsource(reconciliation.EntityReconciliationService._finish)
        self.assertEqual(re.findall(r"max_string=(\d+)", source), [str(self.MAX_STRING)])

    async def test_every_issued_cursor_comes_back_unaltered(self):
        ids = unregistered(30)
        pages = await self.walk(corpus(*ids), limit=4)
        for page, *_ in pages[:-1]:
            self.assertEqual(self.codec().decode(page["next_cursor"])["f"], "get_unregistered_entities")
            self.assertNotIn("redacted_by_policy", page["omissions"])


# ------------------------------------------------------------- paging extras hook


class ExtrasHookTests(unittest.TestCase):
    def setUp(self):
        self.codec = CursorCodec("synthetic_paging", key=b"k" * 32, clock=lambda: 1_800_000_000)
        self.rows = [{"id": f"synthetic_{n:03d}", "name": "n" * 40} for n in range(30)]

    def fill(self, window, budget, **kwargs):
        return paging.fill_page(window, codec=self.codec, query="0" * 32, digest="1" * 32, offset=0, total=30,
                                row_key="rows", identity="id", budget=budget, **kwargs)

    def test_no_extra_is_byte_identical(self):
        for budget in (None, 2500, 900):
            for legacy in (True, False):
                with self.subTest(budget=budget, legacy=legacy):
                    flags = {"legacy_count": legacy, "legacy_truncated": legacy}
                    plain = compact(self.fill(self.rows[:20], budget, **flags))
                    self.assertEqual(compact(self.fill(self.rows[:20], budget, extra=None, **flags)), plain)
                    self.assertEqual(compact(self.fill(self.rows[:20], budget, extra={}, **flags)), plain)

    def test_extra_keys_follow_the_rows_and_count_in_the_budget(self):
        budget = len(compact(self.fill(self.rows[:20], None))) + 50
        plain = self.fill(self.rows[:20], budget)
        self.assertEqual(plain["returned"], 20)
        extra = {"synthetic_note": "e" * 400, "synthetic_limit": 20}
        value = self.fill(self.rows[:20], budget, extra=extra)
        self.assertEqual(list(value)[:4], ["count", "rows", "synthetic_note", "synthetic_limit"])
        self.assertLess(value["returned"], plain["returned"])
        self.assertLessEqual(len(compact(value)), budget)
        self.assertLessEqual(len(compact(plain)), budget)

    def test_an_extra_too_large_for_any_page_refuses(self):
        with self.assertRaises(GovernanceError) as caught:
            self.fill(self.rows[:5], 900, extra={"synthetic_note": "e" * 1000})
        self.assertEqual(caught.exception.details["reason"], "page_exceeds_response_limit")

    def test_an_extra_key_that_collides_is_refused(self):
        for key in ("count", "rows", "returned", "total", "truncated", "has_more", "next_cursor",
                    "page_limit_reason", "omitted_oversized", "omitted_ids"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.fill(self.rows[:3], None, extra={key: 1})


# --------------------------------------------------------------- the audit class


AUDIT_SECRET = "synthetic-hamcp528-audit-secret"
CURSOR_VALUE = "SyntheticCursorBody528.SyntheticSignature528"
CURSOR_ARGUMENT = re.compile(r"(?:[A-Za-z0-9_]+_)?cursor")
# Arguments that pass the gateway's own validation, so the cursor is recorded.
VALID_ARGUMENTS = {
    "get_history_slices": {"entity_id": "sensor.synthetic_temperature", "start": "2026-11-28T00:00:00Z"},
    "get_incident_logs": {"sources": ["core"], "start": "2026-11-28T00:00:00Z"},
}


def registered_cursor_arguments():
    found = {}
    for name, tool in registry._SDK_TOOLS.snapshot().items():
        names = tuple(sorted(key for key in (tool.parameters or {}).get("properties", {})
                             if CURSOR_ARGUMENT.fullmatch(key)))
        if names:
            found[name] = names
    return found


def sample(prop):
    kind = prop.get("type")
    if "anyOf" in prop:
        kind = next((item.get("type") for item in prop["anyOf"] if item.get("type") != "null"), None)
    if "enum" in prop:
        return prop["enum"][0]
    return {"string": "synthetic_value", "integer": 1, "boolean": False, "array": ["synthetic_value"],
            "number": 1, "object": {}}.get(kind, "synthetic_value")


class AuditClassTests(unittest.IsolatedAsyncioTestCase):
    def test_the_audit_map_is_every_registered_cursor_argument(self):
        found = registered_cursor_arguments()
        self.assertIn("search_services", found)
        self.assertIn("get_unregistered_entities", found)
        self.assertEqual({name: tuple(sorted(args)) for name, args in
                          routing.CONTINUATION_CURSOR_ARGUMENTS.items()}, found)

    def test_cursor_named_keys_never_keep_a_value(self):
        audit = routing._cursor_audit_parameters(
            "search_services", {"cursor": CURSOR_VALUE},
            {"cursor": CURSOR_VALUE, "page_cursor": CURSOR_VALUE, "Detail_cursor": CURSOR_VALUE,
             "query": "synthetic", "cursor_present": True, "cursors": 1})
        self.assertEqual(audit, {"query": "synthetic", "cursor_present": True, "cursors": 1})
        unmapped = routing._cursor_audit_parameters("synthetic_unmapped_tool", {"cursor": CURSOR_VALUE},
                                                    {"cursor": CURSOR_VALUE, "x": 1})
        self.assertEqual(unmapped, {"x": 1})
        # A tool's own presence flag is kept, not recomputed.
        kept = routing._cursor_audit_parameters("get_incident_logs", {"cursor": CURSOR_VALUE},
                                                {"cursor_present": False})
        self.assertEqual(kept, {"cursor_present": False})

    async def audit_of(self, name, arguments):
        text, records, _, _ = await gateway_call(name, arguments)
        return text, records

    async def test_every_cursor_tool_audits_presence_never_the_value(self):
        tools = registry._SDK_TOOLS.snapshot()
        for name, arguments in sorted(registered_cursor_arguments().items()):
            schema = tools[name].parameters
            base = {key: sample(schema["properties"][key]) for key in schema.get("required", [])}
            base.update(VALID_ARGUMENTS.get(name, {}))
            for mode, value in (("given", CURSOR_VALUE), ("empty", ""), ("omitted", None)):
                with self.subTest(tool=name, mode=mode):
                    call = dict(base)
                    if value is not None:
                        call.update({argument: value for argument in arguments})
                    text, records = await self.audit_of(name, call)
                    self.assertEqual(len(records), 1, text)
                    self.assertNotIn(CURSOR_VALUE, text)
                    parameters = records[0]["parameters"]
                    for argument in arguments:
                        self.assertNotIn(argument, parameters)
                        self.assertIs(parameters[f"{argument}_present"], mode == "given")

    async def test_a_rejected_request_keeps_field_names_only(self):
        text, records = await self.audit_of("list_devices", {"cursor": CURSOR_VALUE, "limit": "not-a-number"})
        self.assertNotIn(CURSOR_VALUE, text)
        for record in records:
            self.assertNotIn("cursor", {key for key in record["parameters"] if key != "argument_fields"})


async def gateway_call(name, arguments):
    """One ``tools/call`` through the gateway.

    Returns the audit text, the tool's audit records, the reply body, and how
    many times the request reached the delegated app or the Core lease.
    """

    core = Mock()
    core.acquire = Mock(return_value=object())
    core.consume = Mock(return_value=())
    core.revalidate = Mock(return_value=True)
    core.finish = Mock(return_value=True)
    core.release = Mock(return_value=True)
    core.route_status = Mock(return_value={"available": True, "generation": 1})
    app_calls = []

    async def app(scope, receive, send):
        app_calls.append(scope.get("path"))
        await receive()
        result = {"jsonrpc": "2.0", "id": "synthetic", "result": {
            "content": [{"type": "text", "text": json.dumps({"success": True, "data": {}})}],
            "isError": False}}
        await send({"type": "http.response.start", "status": 200,
                    "headers": [(b"content-type", b"application/json")]})
        await send({"type": "http.response.body", "body": json.dumps(result).encode()})

    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "audit.jsonl"
        config = Settings(ha_url="http://synthetic.invalid", ha_token="synthetic-ha-token",
                          access_secret=AUDIT_SECRET, port=8100, audit_path=str(path),
                          rate_limit_per_minute=1000, rate_limit_burst=1000, destructive_services=frozenset())
        gateway = AuthenticatedMcpGateway(app, config, AuditLogger(str(path), AUDIT_SECRET), core_runtime=core)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=gateway),
                                     base_url="http://127.0.0.1:8100") as client:
            response = await client.post(f"/{AUDIT_SECRET}/mcp", json={
                "jsonrpc": "2.0", "id": "synthetic", "method": "tools/call",
                "params": {"name": name, "arguments": arguments}})
        text = path.read_text() if path.exists() else ""
    records = [record for record in map(json.loads, text.splitlines()) if record.get("tool_name") == name]
    return text, records, response.text, len(app_calls) + core.acquire.call_count


def rendered_reply(body):
    """The tool reply inside the gateway's own event-stream answer, or None."""

    for line in body.splitlines():
        if line.startswith("data: "):
            return json.loads(json.loads(line[len("data: "):])["result"]["content"][0]["text"])
    return None


# ------------------------------------------------------- the cursor pre-check


NEEDLE = "SyntheticNeedle528"
# Tools whose own pre-validation runs first and keeps its reply.
OWN_REFUSALS = {
    "capture_automation_baseline": "InvalidBaselineRequest",
    "compare_automation_baselines": "InvalidBaselineRequest",
    "dashboard_integrity_analysis": "InvalidDashboardAnalysisRequest",
    "get_backup_inventory": "InvalidBackupInventoryRequest",
    "get_integration_inspection": "InvalidInspectionRequest",
    "get_trace_snapshot": "InvalidTraceSnapshotRequest",
    "get_unregistered_entities": "InvalidUnregisteredEntitiesRequest",
    "list_trace_snapshots": "InvalidTraceSnapshotRequest",
}


def cursor_schema(prop):
    """(string branches, other branches, whether null is admitted)."""

    branches = prop.get("anyOf", [prop])
    strings = [branch for branch in branches if branch.get("type") == "string"]
    others = [branch for branch in branches if branch.get("type") not in ("string", "null")]
    return strings, others, any(branch.get("type") == "null" for branch in branches)


def base_arguments(name):
    schema = registry._SDK_TOOLS.snapshot()[name].parameters
    base = {key: sample(schema["properties"][key]) for key in schema.get("required", [])}
    base.update(VALID_ARGUMENTS.get(name, {}))
    return base


def rejected_values(name):
    values = {"int": 528528, "bool": True, "float": 1.5, "dict": {"synthetic": NEEDLE}, "list": [NEEDLE]}
    if name not in routing.NULLABLE_CONTINUATION_CURSOR_TOOLS:
        values["null"] = None
    limit = routing.CONTINUATION_CURSOR_MAX_CHARS.get(name)
    if limit is not None:
        values["over_cap"] = NEEDLE + "A" * (limit + 1 - len(NEEDLE))
    return values


class CursorPreCheckTests(unittest.IsolatedAsyncioTestCase):
    """HAMCP-528: a cursor the registered schema would refuse never reaches
    the SDK, whose argument error quotes the value back to the caller."""

    def test_the_caps_and_nullable_set_are_the_registered_schemas(self):
        tools = registry._SDK_TOOLS.snapshot()
        caps, nullable = {}, set()
        for name, arguments in routing.CONTINUATION_CURSOR_ARGUMENTS.items():
            for argument in arguments:
                strings, others, admits_null = cursor_schema(tools[name].parameters["properties"][argument])
                with self.subTest(tool=name):
                    # A string, or null where named: the type check is exact.
                    self.assertEqual(len(strings), 1)
                    self.assertEqual(others, [])
                if "maxLength" in strings[0]:
                    caps[name] = strings[0]["maxLength"]
                if admits_null:
                    nullable.add(name)
        self.assertEqual(routing.CONTINUATION_CURSOR_MAX_CHARS, caps)
        self.assertEqual(routing.NULLABLE_CONTINUATION_CURSOR_TOOLS, nullable)

    def test_the_predicate_admits_exactly_what_the_schema_admits(self):
        admitted = routing._cursor_arguments_admitted
        for name, arguments in routing.CONTINUATION_CURSOR_ARGUMENTS.items():
            argument = arguments[0]
            limit = routing.CONTINUATION_CURSOR_MAX_CHARS.get(name)
            with self.subTest(tool=name):
                self.assertTrue(admitted(name, {}))
                self.assertTrue(admitted(name, {argument: ""}))
                self.assertTrue(admitted(name, {argument: "A" * (limit or 100_000)}))
                self.assertIs(admitted(name, {argument: None}),
                              name in routing.NULLABLE_CONTINUATION_CURSOR_TOOLS)
                for label, value in rejected_values(name).items():
                    with self.subTest(value=label):
                        self.assertFalse(admitted(name, {argument: value}))
        # A tool with no cursor argument, and a cursor-named key a tool does
        # not declare, are left to the tool.
        self.assertTrue(admitted("synthetic_unmapped_tool", {"cursor": 7}))
        self.assertTrue(admitted("list_devices", {"detail_cursor": 7}))

    async def test_every_rejected_cursor_gets_a_fixed_reply_before_dispatch(self):
        for name, arguments in sorted(routing.CONTINUATION_CURSOR_ARGUMENTS.items()):
            for label, value in rejected_values(name).items():
                with self.subTest(tool=name, value=label):
                    call = dict(base_arguments(name), **{arguments[0]: value})
                    text, records, body, dispatched = await gateway_call(name, call)
                    reply = rendered_reply(body)
                    self.assertIsNotNone(reply, body)
                    self.assertEqual(reply["error"], OWN_REFUSALS.get(name, "InvalidCursorRequest"))
                    self.assertEqual(reply["error_code"], ErrorCode.INVALID_REQUEST.value)
                    self.assertEqual(dispatched, 0)
                    for where in (body, text):
                        self.assertNotIn(NEEDLE, where)
                        # The reply can carry random ids and digests (HAMCP-661).
                        self.assertNotIn("528528", masked(where))
                    self.assertEqual(len(records), 1, text)
                    if name not in OWN_REFUSALS:
                        self.assertEqual(reply["message"], "Invalid cursor argument.")

    async def test_an_admitted_cursor_is_not_refused_by_the_pre_check(self):
        for name, arguments in sorted(routing.CONTINUATION_CURSOR_ARGUMENTS.items()):
            if name in OWN_REFUSALS:
                continue
            limit = routing.CONTINUATION_CURSOR_MAX_CHARS.get(name)
            cases = {"omitted": {}, "empty": {arguments[0]: ""},
                     "at_cap": {arguments[0]: "A" * (limit or 4096)}}
            if name in routing.NULLABLE_CONTINUATION_CURSOR_TOOLS:
                cases["null"] = {arguments[0]: None}
            for label, extra in cases.items():
                with self.subTest(tool=name, value=label):
                    _, _, body, _ = await gateway_call(name, {**base_arguments(name), **extra})
                    self.assertNotEqual((rendered_reply(body) or {}).get("error"), "InvalidCursorRequest")

    async def test_the_trace_tools_audit_one_presence_flag_and_refuse_an_over_long_cursor(self):
        # HAMCP-446 gave both tools a cursor and its own audit branch; 528's
        # map must agree with that branch and add no second flag.
        for name in ("get_automation_trace", "get_script_trace"):
            limit = routing.CONTINUATION_CURSOR_MAX_CHARS[name]
            for label, extra, present in (("given", {"cursor": CURSOR_VALUE}, True),
                                          ("empty", {"cursor": ""}, False),
                                          ("omitted", {}, False)):
                with self.subTest(tool=name, mode=label):
                    text, records, body, _ = await gateway_call(name, {**base_arguments(name), **extra})
                    self.assertNotEqual((rendered_reply(body) or {}).get("error"), "InvalidCursorRequest")
                    self.assertNotIn(CURSOR_VALUE, text)
                    self.assertEqual(len(records), 1, text)
                    parameters = records[0]["parameters"]
                    self.assertEqual([key for key in parameters if "cursor" in key], ["cursor_present"])
                    self.assertIs(parameters["cursor_present"], present)
                    # 528's rule alone gives the value 446's branch gives.
                    self.assertEqual(routing._cursor_audit_parameters(name, extra, {}),
                                     {"cursor_present": present})
            with self.subTest(tool=name, mode="over_cap"):
                value = NEEDLE + "A" * (limit + 1 - len(NEEDLE))
                text, records, body, dispatched = await gateway_call(
                    name, {**base_arguments(name), "cursor": value})
                reply = rendered_reply(body)
                self.assertIsNotNone(reply, body)
                self.assertEqual(reply["error"], "InvalidCursorRequest")
                self.assertEqual(reply["message"], "Invalid cursor argument.")
                self.assertEqual(dispatched, 0)
                for where in (body, text):
                    self.assertNotIn(NEEDLE, where)
                # A refusal keeps the shared rejected shape: field names only.
                self.assertEqual(len(records), 1, text)
                self.assertEqual(records[0]["parameters"],
                                 {"argument_fields": sorted({*base_arguments(name), "cursor"}),
                                  "validation": "rejected"})

    async def test_the_sdk_would_quote_the_rejected_value(self):
        # Why the pre-check exists: the SDK's own validation error names it.
        tool = registry._SDK_TOOLS.snapshot()["list_devices"]
        with self.assertRaises(Exception) as caught:
            await tool.run({"cursor": {"synthetic": NEEDLE}})
        self.assertIn(NEEDLE, str(caught.exception))


if __name__ == "__main__":
    unittest.main()
