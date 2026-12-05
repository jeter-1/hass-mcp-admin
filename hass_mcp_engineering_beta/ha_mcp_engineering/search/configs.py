"""The configuration surface of native ``ha_search`` (HAMCP-481 W3, design
sections 2.4 to 2.6, 3.5, 3.6 and 6.1; HAMCP-501 W6 S1; HAMCP-537).

Storage helpers are searched natively, over the inventories the engine
already read, and so are dashboards (HAMCP-447, :mod:`.dashboards`).
Automations, scripts and scenes are native too (HAMCP-537, design revision 3
sections 3.8 to 3.10): the universe is the loaded entities of each type (the
state rows of its domain). An automation's or script's body comes from the
mounted configuration files as saved (:mod:`.config_files`, read once per
search by the engine), tied to its entity by id, alias or key; a scene's
corpus comes from its state attributes. Flow helpers come from the delegated
helper sub-call (:mod:`.subcalls`). The one injected reader (a
``CoreReadSession``) serves the reference graph and dashboards. Nothing here
falls back to the delegated route for a native bucket (D-7).

Sources. The entity registry is required for automation, script, scene and
helper search: an unusable registry fails the search. A helper list that
cannot be read, its dropped rows and its rows with an invalid field are
counted as ``read_failed``. The reference graph is read once, for an
``entity_id``-shaped query with automations, scripts or scenes requested; a
failed or unreadable graph is counted as ``not_searched``
``graph_unavailable``. A helper sub-call that is not admitted or did not
finish is ``source_unavailable``, and an upstream ``partial`` page is
``not_searched`` ``upstream_partial``; the other buckets are unaffected. The
dashboard reads are counted by :mod:`.dashboards`.

Body matching. A configuration files read that failed as a whole leaves
every automation and script row name-only, ``not_searched``
``body_source_failed`` with a null count; a loaded automation, script or
scene that has no single readable body is name-only and counted as
``not_searched`` ``body_not_read``; a file item whose id, key or alias was
withheld is tied to its loaded entity by a keyed digest of the withheld value,
which is never shown or compared as text, when exactly one item carries that
value (HAMCP-598); every such item is counted, in file items, as
``not_searched`` ``body_id_withheld`` (HAMCP-596), tied or not, and
``body_not_read`` counts the entities no shown item names, so no count changes
with whether a withheld value equals another value; a file item that maps to no loaded entity
raises the closed ``config_files_differ`` warning (HAMCP-501 W6 F1 for the
helper sub-call: a query the A'+ trigger names, :func:`.subcalls.body_match_unsafe`,
or a scan whose pages are not ``clean``, keeps only the component name tier
of each helper row, and the bucket is ``not_searched`` with
``body_numeric_query``, ``body_scrub_degraded`` or ``body_scrub_unverified``).
Native automation, script and scene bodies are secret-safe by construction,
so the A'+ trigger does not apply to them (design section 4.6).

Ported from ha-mcp 9.2.0, commit 51e3aac788482a081807591cd5d58d07dc4e540b:

- ``src/ha_mcp/tools/smart_search/_deep.py`` (sha256
  10c57f9fd6186deb31d88329f3d61bdd63bf6cb525fafbf455eda0bfd44482ff): the
  storage-helper candidates, scoring and records, the helper registry map,
  and the category-ordered merge and slice;
- ``src/ha_mcp/tools/smart_search/_scenes.py`` (sha256
  3b587de45f4954b779e064bbbb19087d0266d2a069db9c6ac3c055c2844154fa): the
  scene registry walk and the storage-key resolution;
- ``src/ha_mcp/tools/smart_search/_graph.py`` (sha256
  39580945a782d6b7007d523d05450568d10daa115496a321232e4713a936259b): when the
  graph applies, the graph record and the graph-hit merge;
- ``custom_components/ha_mcp_tools/websocket_api/search_config.py``
  (``_search_config_surface``, ``_extract_config`` and
  ``_scene_match_corpus``): the automation, script and scene records and the
  scene match corpus.

Changes from the source:

- automation and script bodies are the configuration files as saved, not
  the loaded ``raw_config``, and are mapped to loaded entities by id, alias
  or key (design section 3.9); the name is the registry's ``original_name``,
  else the state's ``friendly_name``;
- a scene's corpus is its state attributes ``id``, ``icon`` and
  ``entity_id`` and its name (design section 3.8);
- ``config_time_budget`` is validated but not forwarded: the configuration
  files read and the helper scan have their own deadlines;
- an unusable entity registry fails automation, script, scene and helper
  search instead of degrading;
- the helper registry map is keyed by platform and unique id;
- a helper row without a valid ``name`` is ``read_failed`` instead of using
  its id;
- a graph answer with any unreadable bucket, or an id outside its bucket's
  domain, is unavailable; a query the strict entity-id pattern refuses is not
  sent and the graph is unavailable;
- graph references on surfaces the call excluded, and the group and person
  consumers, are not reported;
- flow-helper rows come from the delegated sub-call, and dashboards from
  :mod:`.dashboards`.

The ported code carries the source's license notice:

    MIT License

    Copyright (c) 2024 Julien

    Permission is hereby granted, free of charge, to any person obtaining a copy
    of this software and associated documentation files (the "Software"), to deal
    in the Software without restriction, including without limitation the rights
    to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
    copies of the Software, and to permit persons to whom the Software is
    furnished to do so, subject to the following conditions:

    The above copyright notice and this permission notice shall be included in all
    copies or substantial portions of the Software.

    THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
    IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
    FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
    AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
    LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
    OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
    SOFTWARE.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import math
import re
import time
from types import MappingProxyType
from typing import Any, Callable, Mapping

from ..entity_ids import STRICT_ENTITY_ID
from . import config_files
from . import core_contracts as c
from . import dashboards
from . import scoring
from . import subcalls
from .core_reads import INVALID, ReadResult
from .entities import StateRows, required_rows, source_result
from .reply import Reasons, SearchError, Surface

CONFIG_TYPES = ("automation", "script", "scene", "helper", "dashboard")
# ``_deep.py`` ``deep_search``: the types searched when none are given.
DEFAULT_SEARCH_TYPES = CONFIG_TYPES[:4]
BUCKET_OF = MappingProxyType({
    "automation": "automations", "script": "scripts", "scene": "scenes",
    "helper": "helpers", "dashboard": "dashboards",
})
# The types the reference graph speaks to (``_graph.py``).
GRAPH_TYPES = ("automation", "script", "scene")
# ``fetch_related_buckets``'s timeout.
GRAPH_TIMEOUT_SECONDS = 5.0
# ``config_time_budget``'s public schema range. The value is validated, not
# forwarded (S1).
TIME_BUDGET_RANGE = (0.001, 300.0)

# ``_graph.py`` ``_VALID_ENTITY_ID``, unanchored for ``fullmatch``; no
# ``re.ASCII``, as in the source.
_GRAPH_SHAPED = re.compile(r"(?!.+__)(?!_)[\da-z_]+(?<!_)\.(?!_)[\da-z_]+(?<!_)")
_HELPER_LISTS = tuple(f"{domain}_list" for domain in c.INPUT_DOMAINS)


@dataclass(frozen=True, slots=True)
class ConfigRequest:
    """The configuration-search arguments, as the engine normalized them.

    ``query`` is stripped and non-empty; ``search_types`` is the effective
    tuple, unique and in the caller's order.
    """

    query: str
    exact_match: bool
    search_types: tuple
    limit: int
    offset: int
    config_time_budget: float | None = None

    def __post_init__(self) -> None:
        budget = self.config_time_budget
        if (type(self.query) is not str or not self.query or self.query != self.query.strip()
                or type(self.exact_match) is not bool
                or type(self.search_types) is not tuple or not self.search_types
                or len(set(self.search_types)) != len(self.search_types)
                or not set(self.search_types) <= set(CONFIG_TYPES)
                or type(self.limit) is not int or self.limit < 1
                or type(self.offset) is not int or self.offset < 0
                or not (budget is None or (type(budget) in (int, float) and math.isfinite(budget)
                                           and TIME_BUDGET_RANGE[0] <= budget <= TIME_BUDGET_RANGE[1]))):
            raise ValueError("invalid config search")

    @property
    def query_lower(self) -> str:
        # ``deep_search``'s ``query.lower().strip()``.
        return self.query.lower().strip()


# HAMCP-537: the types whose bodies the configuration files hold.
FILE_TYPES = ("automation", "script")
# The configuration files read's outcomes, as the audit records them: the
# helper's two, and ``not_read`` when no reader was given.
FILES_OUTCOMES = ("read", "source_failed", "not_read")


@dataclass(frozen=True, slots=True)
class ConfigOutcome:
    """A finished configuration search.

    ``config_bodies`` is True when an automation or script body was searched
    from the configuration files; ``files_differ`` when a file item maps to
    no loaded entity; ``files_audit`` is the closed audit summary of the
    files read, or None when no automation or script was requested.
    """

    surface: Surface
    bucket_withheld: Mapping
    dashboards: bool
    config_bodies: bool = False
    files_differ: bool = False
    files_audit: Mapping | None = None


def graph_applies(request: ConfigRequest) -> bool:
    """``_graph.py`` ``_graph_applies``."""

    return (_GRAPH_SHAPED.fullmatch(request.query_lower) is not None
            and any(search_type in request.search_types for search_type in GRAPH_TYPES))


def reads_for(request: ConfigRequest) -> tuple:
    """The reads one configuration search needs, in a fixed order. The
    ``rows`` reads are inventories the engine reads first; the others go
    through the reader."""

    types = set(request.search_types)
    names = {"states"}
    if types & {"automation", "script", "scene", "helper"}:
        names.add("entity_registry")
    if graph_applies(request):
        names.add("search_related")
    if "helper" in types:
        names.update(_HELPER_LISTS)
    if "dashboard" in types:
        names.update(("dashboards", "dashboard_config"))
    order = ("states", "entity_registry", "search_related", *_HELPER_LISTS,
             "dashboards", "dashboard_config")
    return tuple(name for name in order if name in names)


def _score(entity_id: str, name: str, domain: str, body: Any, request: ConfigRequest,
           name_score: int | None = None) -> tuple | None:
    """``_score_config_entries``: ``(score, match_in_name, match_in_config)``,
    or None when the item does not match."""

    query = request.query_lower
    if name_score is None:
        name_score = scoring.entity_name_score(entity_id, name, domain, query)
    config_score = scoring.config_match_score(body, query, request.exact_match) if body else 0
    total, threshold, in_name = scoring.deep_match_score(
        entity_id, name, name_score, config_score, query, request.exact_match)
    if total < threshold:
        return None
    return total, in_name, config_score >= threshold


async def _graph(request: ConfigRequest, reader: Any, reasons: Reasons) -> Mapping | None:
    """The reference-graph hits by graph type, or None when the graph does
    not apply or could not be read."""

    if not graph_applies(request):
        return None
    query = request.query_lower
    item = None
    if STRICT_ENTITY_ID.fullmatch(query) is not None:
        try:
            result = await asyncio.wait_for(reader.batch("search_related", (query,)),
                                            GRAPH_TIMEOUT_SECONDS)
        except (asyncio.TimeoutError, TimeoutError):
            result = None
        if type(result) is ReadResult and result.status != c.UNAVAILABLE:
            item = result.items.get(query)
    hits: dict[str, frozenset] = {}
    if (type(item) is ReadResult and item.status in (c.COMPLETE, c.PARTIAL)
            and isinstance(item.value, Mapping)
            and all(ids is not INVALID for ids in item.value.values())):
        for search_type in GRAPH_TYPES:
            ids = item.value.get(search_type, ())
            if not all(STRICT_ENTITY_ID.fullmatch(entity_id) and entity_id.startswith(f"{search_type}.")
                       for entity_id in ids):
                break
            hits[search_type] = frozenset(ids)
        else:
            return MappingProxyType(hits)
    reasons.add("not_searched", "config", "graph_unavailable", None)
    return None


def _scene_registry(registry: Mapping) -> dict:
    """``_scenes.py``'s registry walk: slug to storage key."""

    slug_map: dict[str, str] = {}
    for entity_id, row in registry.items():
        unique_id = row["unique_id"]
        if not entity_id.startswith("scene.") or not unique_id:
            continue
        slug_map[entity_id.removeprefix("scene.")] = unique_id
    return slug_map


def _loaded(states: StateRows, search_type: str) -> list:
    """The loaded entities of one type, in Core's order."""

    prefix = f"{search_type}."
    return [entity_id for entity_id in states.rows if entity_id.startswith(prefix)]


def _name(entity_id: str, registry: Mapping, states: StateRows) -> str:
    """The name the component scores (design section 3.9): the registry's
    ``original_name`` when a registry row has one, else the state's
    ``friendly_name``."""

    row = registry.get(entity_id)
    if row is not None:
        original_name = row.get("original_name")
        if original_name is INVALID:
            raise SearchError("source_unavailable", source="entity_registry")
        if original_name:
            return original_name
    return states.rows[entity_id].friendly_name or entity_id


def _native_record(search_type: str, entity_id: str, name: str, body: Any,
                   request: ConfigRequest, extra: Mapping) -> dict | None:
    """One automation, script or scene record, or None when it does not
    match; a None body is scored by name only."""

    scored = _score(entity_id, name, search_type, body, request)
    if scored is None:
        return None
    return {"entity_id": entity_id, **extra, "friendly_name": name, "score": scored[0],
            "match_in_name": scored[1], "match_in_config": scored[2],
            "match_in_references": False}


class _FileMap:
    """The configuration file items of one type tied to loaded entities
    (design section 3.9).

    ``bodies`` maps each loaded entity that exactly one readable file item
    names to that item's corpus; ``differ`` is True when a shown file item
    maps to no loaded entity; ``mapped`` counts the shown items tied to a
    loaded entity.

    HAMCP-598: ``bodies`` also holds the entities tied through a withheld id,
    key or alias, and drops a shown item that a withheld one duplicates. That
    is what is searched. Every count the reply and the audit report is taken
    from ``shown_bodies``, ``mapped`` and ``differ`` instead, which are those
    of the shown items alone: no diagnostic changes with whether a withheld
    value equals another value.
    """

    __slots__ = ("bodies", "differ", "mapped", "shown_bodies")

    def __init__(self) -> None:
        self.bodies: dict[str, Any] = {}
        self.differ = False
        self.mapped = 0
        self.shown_bodies: frozenset[str] = frozenset()


def _bodies(pairs: list) -> dict[str, Any]:
    """``pairs`` are ``(entity_id, item)`` for every item that maps to a
    loaded entity. An entity named by two or more items, or by an item that
    was not read, has no body."""

    by_entity: dict[str, list] = {}
    for entity_id, item in pairs:
        by_entity.setdefault(entity_id, []).append(item)
    return {entity_id: items[0].corpus for entity_id, items in by_entity.items()
            if len(items) == 1 and items[0].not_read is None}


def _automation_map(items: tuple, loaded: list, registry: Mapping,
                    states: StateRows) -> _FileMap:
    by_unique_id = {row["unique_id"]: entity_id for entity_id, row in registry.items()
                    if row["platform"] == "automation" and row["unique_id"]}
    by_id_attribute: dict[str, list] = {}
    id_less: dict[str, list] = {}
    for entity_id in loaded:
        attributes = states.rows[entity_id].attributes
        if "id" not in attributes:
            id_less.setdefault(states.rows[entity_id].friendly_name, []).append(entity_id)
        elif type(attributes["id"]) is str:
            by_id_attribute.setdefault(attributes["id"], []).append(entity_id)
        # A drifted ``id`` attribute ties no item; the entity is name-only.
    loaded_set = set(loaded)
    shown_ids: dict[str, int] = {}
    shown_aliases: dict[str, int] = {}
    for item in items:
        if item.id_state == "shown":
            shown_ids[item.item_id] = shown_ids.get(item.item_id, 0) + 1
        elif item.id_state == "absent" and item.alias_state == "shown":
            shown_aliases[item.alias] = shown_aliases.get(item.alias, 0) + 1
    result = _FileMap()
    pairs = []
    for item in items:
        if item.id_state == "shown":
            if shown_ids[item.item_id] > 1:
                # Core loads one of them at most; none is tied (3.9).
                result.differ = True
                continue
            entity_id = by_unique_id.get(item.item_id)
            if entity_id is not None:
                if entity_id in loaded_set:
                    pairs.append((entity_id, item))
                # A registry entity with no state (disabled) is not loaded.
                continue
            candidates = by_id_attribute.get(item.item_id, ())
            if len(candidates) == 1:
                pairs.append((candidates[0], item))
            else:
                result.differ = True
        elif (item.id_state == "absent" and item.alias_state == "shown"
              and shown_aliases[item.alias] == 1):
            candidates = id_less.get(item.alias, ())
            if len(candidates) == 1:
                pairs.append((candidates[0], item))
            elif not candidates:
                result.differ = True
        # A duplicate or absent alias, or a withheld id or alias: the item is
        # not tied by value, and its entity, if any, is name-only.
    result.mapped = len(pairs)
    result.bodies = _bodies(pairs)
    result.shown_bodies = frozenset(result.bodies)
    # HAMCP-598: an item whose id or alias was withheld is tied by keyed digest
    # only, and only when exactly one item in the file carries that value,
    # shown or withheld. The digests are built when such an item exists. It
    # raises no ``differ`` and changes no count: the diagnostics above are
    # those of the shown items alone.
    tie = config_files.tie_digest
    if not any(item.id_tie is not None or item.alias_tie is not None for item in items):
        return result
    unique_by_tie = {tie(row["unique_id"]): entity_id for entity_id, row in registry.items()
                     if row["platform"] == "automation" and row["unique_id"]}
    id_attribute_by_tie: dict[bytes, list] = {}
    for value, candidates in by_id_attribute.items():
        id_attribute_by_tie.setdefault(tie(value), []).extend(candidates)
    id_less_by_tie: dict[bytes, list] = {}
    for value, candidates in id_less.items():
        id_less_by_tie.setdefault(tie(value), []).extend(candidates)
    id_ties: dict[bytes, int] = {}
    alias_ties: dict[bytes, int] = {}
    for item in items:
        if item.id_state == "shown":
            key = tie(item.item_id)
            id_ties[key] = id_ties.get(key, 0) + 1
        elif item.id_state == "withheld" and item.id_tie is not None:
            id_ties[item.id_tie] = id_ties.get(item.id_tie, 0) + 1
        elif item.id_state == "absent" and item.alias_state == "shown":
            key = tie(item.alias)
            alias_ties[key] = alias_ties.get(key, 0) + 1
        elif item.id_state == "absent" and item.alias_tie is not None:
            alias_ties[item.alias_tie] = alias_ties.get(item.alias_tie, 0) + 1
    # A shown item that a withheld one duplicates is refused with it.
    final = [(entity_id, item) for entity_id, item in pairs
             if (id_ties[tie(item.item_id)] if item.id_state == "shown"
                 else alias_ties[tie(item.alias)]) == 1]
    for item in items:
        if item.id_state == "withheld" and item.id_tie is not None:
            if id_ties[item.id_tie] == 1:
                entity_id = unique_by_tie.get(item.id_tie)
                if entity_id is None:
                    candidates = id_attribute_by_tie.get(item.id_tie, ())
                    entity_id = candidates[0] if len(candidates) == 1 else None
                if entity_id in loaded_set:
                    final.append((entity_id, item))
        elif (item.id_state == "absent" and item.alias_state == "withheld"
              and item.alias_tie is not None):
            candidates = id_less_by_tie.get(item.alias_tie, ())
            if alias_ties[item.alias_tie] == 1 and len(candidates) == 1:
                final.append((candidates[0], item))
    result.bodies = _bodies(final)
    return result


def _script_map(items: tuple, loaded: list, registry: Mapping) -> _FileMap:
    by_unique_id = {row["unique_id"]: entity_id for entity_id, row in registry.items()
                    if row["platform"] == "script" and row["unique_id"]}
    loaded_set = set(loaded)
    result = _FileMap()
    pairs = []
    for item in items:
        if item.key_state != "shown":
            continue
        entity_id = by_unique_id.get(item.key)
        if entity_id is not None:
            if entity_id in loaded_set:
                pairs.append((entity_id, item))
            continue
        entity_id = f"script.{item.key}"
        if entity_id in loaded_set:
            pairs.append((entity_id, item))
        else:
            result.differ = True
    result.mapped = len(pairs)
    result.bodies = _bodies(pairs)
    result.shown_bodies = frozenset(result.bodies)
    # HAMCP-598: a withheld key is tied by keyed digest only, to the same
    # entities a shown key would be, and only when exactly one item carries
    # that value. It raises no ``differ`` and changes no count.
    tie = config_files.tie_digest
    if not any(item.key_tie is not None for item in items):
        return result
    unique_by_tie = {tie(unique_id): entity_id for unique_id, entity_id in by_unique_id.items()}
    slug_by_tie = {tie(entity_id.removeprefix("script.")): entity_id for entity_id in loaded}
    key_ties: dict[bytes, int] = {}
    for item in items:
        digest = tie(item.key) if item.key_state == "shown" else item.key_tie
        if digest is not None:
            key_ties[digest] = key_ties.get(digest, 0) + 1
    final = [(entity_id, item) for entity_id, item in pairs
             if key_ties[tie(item.key)] == 1]
    for item in items:
        if item.key_state == "withheld" and item.key_tie is not None and key_ties[item.key_tie] == 1:
            entity_id = unique_by_tie.get(item.key_tie, slug_by_tie.get(item.key_tie))
            if entity_id in loaded_set:
                final.append((entity_id, item))
    result.bodies = _bodies(final)
    return result


def _file_entities(search_type: str, request: ConfigRequest, states: StateRows,
                   registry: Mapping, files: config_files.ConfigFilesResult | None,
                   reasons: Reasons) -> tuple:
    """The records of one file type, whether its bodies were searched, and
    the file map (None when the files were not read)."""

    loaded = _loaded(states, search_type)
    read = files is not None and files.outcome == "read"
    mapped = None
    if read:
        if search_type == "automation":
            mapped = _automation_map(files.automations, loaded, registry, states)
        else:
            mapped = _script_map(files.scripts, loaded, registry)
    else:
        reasons.add("not_searched", search_type, "body_source_failed", None)
    records = []
    name_only = 0
    for entity_id in loaded:
        body = mapped.bodies.get(entity_id) if mapped is not None else None
        if mapped is None or entity_id not in mapped.shown_bodies:
            name_only += 1
        extra = {}
        if search_type == "script":
            row = registry.get(entity_id)
            unique_id = row["unique_id"] if row is not None and row["platform"] == "script" else None
            extra = {"script_id": unique_id or entity_id.removeprefix("script.")}
        record = _native_record(search_type, entity_id, _name(entity_id, registry, states),
                                body, request, extra)
        if record is not None:
            records.append((record, True))
    if read:
        reasons.add("not_searched", search_type, "body_not_read", name_only)
        # HAMCP-596: file items whose id or key was withheld, counted in
        # items (body_not_read counts entities). HAMCP-598: all of them, tied
        # or not, and body_not_read counts the entities no shown item names,
        # so neither count tells whether a withheld value equals another.
        if search_type == "automation":
            withheld = sum(item.id_state == "withheld" for item in files.automations)
        else:
            withheld = sum(item.key_state == "withheld" for item in files.scripts)
        reasons.add("not_searched", search_type, "body_id_withheld", withheld)
    return records, read, mapped


def _scenes(request: ConfigRequest, states: StateRows, registry: Mapping, slug_map: Mapping,
            reasons: Reasons) -> list:
    """The scene records (design section 3.8): a ``HomeAssistantScene``'s
    corpus mirrors ``_scene_match_corpus`` from its state attributes."""

    records = []
    malformed = 0
    for entity_id in _loaded(states, "scene"):
        attributes = states.rows[entity_id].attributes
        row = registry.get(entity_id)
        members = attributes.get("entity_id")
        listed = type(members) is list and all(type(member) is str for member in members)
        qualifies = (row["platform"] == "homeassistant") if row is not None else listed
        name = _name(entity_id, registry, states)
        slug = entity_id.removeprefix("scene.")
        scene_id = slug_map.get(slug) or slug
        body = None
        if qualifies:
            scene_config_id, icon = attributes.get("id"), attributes.get("icon")
            if type(scene_config_id) is str:
                # The component route's id: the scene's unique id.
                scene_id = scene_config_id
            if (not listed or not (scene_config_id is None or type(scene_config_id) is str)
                    or not (icon is None or type(icon) is str)):
                malformed += 1
            else:
                body = {"name": name}
                if scene_config_id is not None:
                    body["id"] = scene_config_id
                if icon is not None:
                    body["icon"] = icon
                if members:
                    body["entities"] = sorted(set(members))
        record = _native_record("scene", entity_id, name, body, request, {"scene_id": scene_id})
        if record is not None:
            records.append((record, True))
    reasons.add("not_searched", "scene", "body_not_read", malformed)
    return records


def _files_audit(files: config_files.ConfigFilesResult | None, maps: Mapping) -> dict:
    """The closed audit summary of the configuration files read (design
    section 6.4): no path, name or content."""

    if files is None:
        return {"outcome": "not_read"}
    audit = files.audit
    summary: dict[str, Any] = {
        "outcome": files.outcome, "basis": files.basis, "files_read": audit.files_read,
        "bytes_read": audit.bytes_read,
        "skipped": {cause: count for cause, count in audit.skipped if count},
        "duration_ms": audit.duration_ms, "items": audit.kept, "items_not_read": audit.not_read,
        "mapped": {search_type: maps[search_type].mapped for search_type in FILE_TYPES
                   if maps.get(search_type) is not None},
    }
    if files.cause is not None:
        summary["cause"] = files.cause
    return summary


def _storage_helpers(request: ConfigRequest, sources: Mapping, reasons: Reasons) -> list:
    """``_deep_search_helpers``'s storage branch, over the read helper lists."""

    registry = required_rows(sources, "entity_registry", ("platform", "unique_id"))
    by_unique_id: dict[tuple, tuple] = {}
    for entity_id, row in registry.items():
        platform, unique_id = row["platform"], row["unique_id"]
        if platform not in c.INPUT_DOMAINS or not unique_id:
            continue
        name, original_name = row.get("name"), row.get("original_name")
        if name is INVALID or original_name is INVALID:
            raise SearchError("source_unavailable", source="entity_registry")
        by_unique_id[(platform, unique_id)] = (entity_id, name or original_name)
    query = request.query_lower
    records = []
    for domain in c.INPUT_DOMAINS:
        result = source_result(sources, f"{domain}_list")
        if result.status not in (c.COMPLETE, c.PARTIAL) or not isinstance(result.value, Mapping):
            reasons.add("not_searched", "helper", "read_failed", None)
            continue
        reasons.add("not_searched", "helper", "read_failed", result.dropped)
        for helper_id, helper in result.value.items():
            if any(value is INVALID for value in helper.values()):
                reasons.add("not_searched", "helper", "read_failed", 1)
                continue
            storage_name = helper["name"]
            registry_id, registry_name = by_unique_id.get((domain, helper_id), (None, None))
            entity_id = registry_id or f"{domain}.{helper_id}"
            display_name = registry_name or storage_name
            name_score = max(scoring.entity_name_score(entity_id, candidate, domain, query)
                             for candidate in {display_name, storage_name})
            # The source scores every storage body, even an empty one.
            scored = _score(entity_id, display_name, domain, helper, request, name_score)
            if scored is None:
                continue
            records.append(({"entity_id": entity_id, "helper_type": domain, "name": display_name,
                             "score": scored[0], "match_in_name": scored[1],
                             "match_in_config": scored[2], "match_in_references": False}, True))
    return records


def _merge_graph(results: dict, hits: Mapping, request: ConfigRequest, states: StateRows,
                 slug_map: Mapping) -> None:
    """``_graph.py`` ``_merge_graph_hits``, in place."""

    for search_type in GRAPH_TYPES:
        if search_type not in request.search_types or not hits.get(search_type):
            continue
        records = results[search_type]
        by_entity_id = {record["entity_id"]: record for record, _ in records}
        for entity_id in sorted(hits[search_type]):
            existing = by_entity_id.get(entity_id)
            if existing is not None:
                existing["match_in_references"] = True
                continue
            state = states.rows.get(entity_id)
            record = {"entity_id": entity_id,
                      "friendly_name": (state.friendly_name if state else None) or entity_id,
                      "score": scoring.GRAPH_HIT_SCORE, "match_in_name": False,
                      "match_in_config": False, "match_in_references": True}
            if search_type == "script":
                record["script_id"] = entity_id.removeprefix("script.")
            elif search_type == "scene":
                slug = entity_id.removeprefix("scene.")
                record["scene_id"] = slug_map.get(slug) or slug
            records.append((record, False))


# The names Row 25 withholds from a reviewed flow-helper row (HAMCP-447
# admits its ``entry_id``); a collection helper row withholds none.
_FLOW_HELPER_WITHHELD = frozenset({"options_withheld"})


def _name_only(row: dict, request: ConfigRequest) -> dict | None:
    """A helper sub-call row with the route's body match removed: the name tier's
    score, or None when the row's entity id and name do not match. The graph
    merge may add a dropped row back as a reference."""

    # The component name tier over the entity id and name only (HAMCP-520:
    # the one implementation, beside the entity scorer's).
    score = scoring.name_tier(request.query_lower, (row.get("entity_id"), row.get("name")),
                              exact=request.exact_match)
    if score is None:
        return None
    return {**row, "score": score, "match_in_name": True, "match_in_config": False}


def _kept_withheld(search_type: str, rows: tuple) -> frozenset:
    """The withheld names a bucket discloses under a body code: its kept rows'
    only, so a dropped row leaves no trace (``options_withheld`` is counted
    for any kept flow-helper row)."""

    if search_type == "helper" and any("entity_id" not in row for row in rows):
        return _FLOW_HELPER_WITHHELD
    return frozenset()


def _body_code(unsafe_query: bool, scrub: str) -> str | None:
    if unsafe_query:
        return "body_numeric_query"
    if scrub == subcalls.SCRUB_DEGRADED:
        return "body_scrub_degraded"
    if scrub != subcalls.SCRUB_CLEAN:
        return "body_scrub_unverified"
    return None


def _disclose(outcome: subcalls.SubcallOutcome, reasons: Reasons) -> None:
    search_type = outcome.search_type
    if outcome.status == subcalls.NOT_ADMITTED:
        reasons.add("source_unavailable", search_type, "subcall_not_admitted", None)
    elif outcome.status == subcalls.INCOMPLETE:
        reasons.add("source_unavailable", search_type, f"{search_type}_subcall_incomplete", None)
    if outcome.upstream_partial:
        reasons.add("not_searched", search_type, "upstream_partial", None)


async def search_configs(request: ConfigRequest, *, states: StateRows, sources: Mapping,
                         reader: Any, subcall_readers: Mapping, reasons: Reasons,
                         files: config_files.ConfigFilesResult | None = None,
                         monotonic: Callable[[], float] = time.monotonic) -> ConfigOutcome:
    """Search the requested configuration types and page them as one surface
    (design section 3.6). ``files`` is the configuration files read the
    engine made for an automation or script search; None searches no body
    from the files (``body_source_failed``)."""

    if (type(request) is not ConfigRequest or type(states) is not StateRows
            or type(reasons) is not Reasons or not isinstance(subcall_readers, Mapping)
            or not (files is None or type(files) is config_files.ConfigFilesResult)):
        raise ValueError("invalid config search")
    types = request.search_types
    for name in reads_for(request):
        if c.READS[name].shape == "rows":
            source_result(sources, name)
    registry: Mapping = {}
    if any(search_type in types for search_type in (*FILE_TYPES, "scene")):
        registry = required_rows(sources, "entity_registry", ("platform", "unique_id"))
    slug_map = _scene_registry(registry) if "scene" in types else {}
    hits = await _graph(request, reader, reasons)
    results: dict[str, list] = {search_type: [] for search_type in CONFIG_TYPES}
    bucket_withheld: dict[str, frozenset] = {}
    config_bodies = False
    differ = False
    maps: dict[str, Any] = {}
    for search_type in FILE_TYPES:
        if search_type in types:
            results[search_type], read, maps[search_type] = _file_entities(
                search_type, request, states, registry, files, reasons)
            config_bodies = config_bodies or read
            differ = differ or (maps[search_type] is not None and maps[search_type].differ)
    if "scene" in types:
        results["scene"] = _scenes(request, states, registry, slug_map, reasons)
    outcome = None
    if "helper" in types:
        results["helper"] = _storage_helpers(request, sources, reasons)
        # The helper sub-call scan has its own deadline. Under the A'+
        # trigger, or a scan whose pages are not ``clean``, its rows keep
        # only the name tier (HAMCP-501 W6 F1).
        outcome = await subcalls.scan("helper", subcall_readers.get("helper"),
                                      query=request.query, exact_match=request.exact_match,
                                      monotonic=monotonic)
        _disclose(outcome, reasons)
    if "dashboard" in types:
        # HAMCP-447: over the list the engine read (``source_result`` checked
        # it above) and the reader's configuration reads.
        results["dashboard"] = await dashboards.search_dashboards(
            request.query_lower, request.exact_match, sources["dashboards"], reader,
            reasons, monotonic=monotonic)
    if outcome is not None:
        rows, withheld = outcome.rows, outcome.withheld_names
        code = _body_code(subcalls.body_match_unsafe(request.query, request.exact_match),
                          outcome.scrub)
        if code is not None and outcome.status != subcalls.NOT_ADMITTED:
            reasons.add("not_searched", "helper", code, None)
            rows = tuple(kept for kept in (_name_only(row, request) for row in rows)
                         if kept is not None)
            withheld = _kept_withheld("helper", rows)
        if withheld:
            bucket_withheld[BUCKET_OF["helper"]] = withheld
        results["helper"].extend((row, False) for row in rows)
    if hits:
        _merge_graph(results, hits, request, states, slug_map)
    # ``_paginate_and_build_response``: category order, then a stable sort by
    # score, descending.
    tagged = [(BUCKET_OF[search_type], record, body_read)
              for search_type in CONFIG_TYPES for record, body_read in results[search_type]]
    tagged.sort(key=lambda item: -item[1]["score"])
    total = len(tagged)
    window = tagged[request.offset:request.offset + request.limit]
    surface = Surface("config", tuple(window),
                      tuple(request.offset + index for index in range(len(window))),
                      total, request.offset + len(window))
    files_audit = (MappingProxyType(_files_audit(files, maps))
                   if any(search_type in types for search_type in FILE_TYPES) else None)
    return ConfigOutcome(surface, MappingProxyType(bucket_withheld), "dashboard" in types,
                         config_bodies, differ, files_audit)
