"""HAMCP-537 (design 9.3): the differential goldens against the ha-mcp sub-call.

Each synthetic configuration tree is loaded by the pinned Home Assistant Core
2026.11.3 (its package merge, its ``!secret`` and ``!env_var`` resolution
through annotatedyaml 1.0.2, and its automation, script and scene setup), so
every loaded entity carries Core's own ``raw_config`` or ``scene_config``.
Pinned ha-mcp 9.2.0's ``_search_config_surface`` then scores those entities
with its own secret scrub, for every query, exact and fuzzy. The golden records
the tree's files and environment, the loaded states and registry rows, and the
component's records. ``tests/test_hamcp537_differential.py`` writes each tree
to a temporary mount, runs native search over it with the recorded states and
registry rows, and asserts that the difference from the component's records is
exactly the declared list. It runs no upstream code.

The expected differences are declared by construction, never read off a
result: every query is a token the generator placed, and its kind names the
design 7.3 row that decides it (``KIND_ROWS``). ``native_only``: a ``!secret``
or ``!env_var`` reference name (D-1). ``upstream_only``: a resolved secret the
component does not scrub (a numeric value, or a value from a nested
``secrets.yaml``), an ``!env_var`` value or default, a credential literal
(rule K), an id-less alias-less automation's body, and an item read from a
non-``.yaml`` include. ``neither``: a string secret from the root
``secrets.yaml``, which the component scrubs. ``both``: everything else. The
generator stops when the component's own result contradicts a declared kind,
and when two placed tokens are close enough for one to fuzzy-match the other.

Executed, after a SHA-256 check (component files are under
``custom_components/ha_mcp_tools/websocket_api/``):

- ``search_score.py``, loaded by path: ``_config_score``;
- ``secrets.py``, loaded by path: ``_load_secret_values`` (the scrub set);
- five functions of ``search_config.py``, taken by AST and nothing else of
  that module: ``_search_config_surface``, ``_extract_config``,
  ``_scene_match_corpus``, ``_classify_source`` and ``_too_large``.

Read as data by AST: ``constants.py`` (the names in ``CONSTANT_NAMES``).

Core runs in its own image (Python 3.14; the release needs it), with no
network. Every input is synthetic and defined below: no value is a credential,
an address or a house identifier. Generated, never hand-edited.

Usage (the source tree of ha-mcp at commit 51e3aac7 mounted at ``/upstream``,
this worktree at ``/work``, an output directory at ``/out``)::

    docker run --rm --network none --memory 2g --read-only --tmpfs /tmp \\
        -v <worktree>:/work:ro -v <ha-mcp-51e3aac7>:/upstream:ro -v <out>:/out \\
        --entrypoint python3 ghcr.io/home-assistant/home-assistant@sha256:24e541dd... \\
        -I /work/docs/evidence/hamcp537/generate_differential_fixtures.py \\
        --upstream /upstream --output-dir /out

``--check`` regenerates in memory and fails when a committed file differs.
"""

from __future__ import annotations

import __future__
import argparse
import ast
import asyncio
import hashlib
import importlib.metadata
import importlib.util
import json
import logging
import os
from pathlib import Path
import random
import re
import sys
import tempfile
from types import ModuleType, SimpleNamespace

SOURCE_REPOSITORY = "https://github.com/homeassistant-ai/ha-mcp"
SOURCE_VERSION = "9.2.0"
SOURCE_COMMIT = "51e3aac788482a081807591cd5d58d07dc4e540b"
COMPONENT = "custom_components/ha_mcp_tools/websocket_api"
SCORE_PATH = f"{COMPONENT}/search_score.py"
SECRETS_PATH = f"{COMPONENT}/secrets.py"
CONFIG_PATH = f"{COMPONENT}/search_config.py"
CONSTANTS_PATH = f"{COMPONENT}/constants.py"
SOURCE_SHA256 = {
    SCORE_PATH: "ba034030b149091fba1e2777ac6c0c4d9c442fa33148b7d92441cba3feca43de",
    SECRETS_PATH: "9f4b00dc2dfc2d1d3167e70dc6793b58e5d58065d1203c283813e34b616a7958",
    CONFIG_PATH: "ac721b8106bb8e7013de51a371615eb05ad01d282fd65d9ff2dd0908476614bc",
    CONSTANTS_PATH: "672c13bb636c77c549cb27a72cf27c304d8ac1a61cc833348e4531ad40cbfa71",
}
CONSTANT_NAMES = ("FUZZY_THRESHOLD", "HIDDEN_SCORE_PENALTY", "_SPLIT_RE", "MAX_BODY_BYTES",
                  "SEARCH_TYPE_SCENE")
CONFIG_FUNCTIONS = ("_search_config_surface", "_extract_config", "_scene_match_corpus",
                    "_classify_source", "_too_large")
CORE = {"version": "2026.11.3",
        "image": "ghcr.io/home-assistant/home-assistant@sha256:"
                 "24e541ddae5818bf8eb27898b9ba00d0c344a655aa5097e9e9bd4b19356be847"}
DOMAINS = ("automation", "script", "scene")
GOLDEN_NAME = "differential-golden.json"
PROVENANCE_NAME = "provenance.json"
COMMAND = (
    "docker run --rm --network none --memory 2g --read-only --tmpfs /tmp"
    " -v <worktree>:/work:ro -v <ha-mcp-51e3aac7>:/upstream:ro -v <out>:/out"
    " --entrypoint python3 " + CORE["image"]
    + " -I /work/docs/evidence/hamcp537/generate_differential_fixtures.py"
    " --upstream /upstream --output-dir /out"
)
SEEDS = tuple(range(5370, 5378))

# The design 7.3 row (or 7.2 sameness) behind each query kind's expectation.
KIND_ROWS = {
    "plain": ("both", "7.2: author text is body-matched by both"),
    "numeric": ("both", "7.2: numeric queries are body-matched (D-2)"),
    "alias": ("both", "7.2: names are matched by both"),
    "item_id": ("both", "7.2: the item id is in both corpora"),
    "scene": ("both", "7.2: a scene's id, name, icon and entities (3.8)"),
    "secret_name": ("native_only", "7.3: reference names match where a read shows them (D-1)"),
    "env_name": ("native_only", "7.3: reference names match where a read shows them (D-1)"),
    "root_secret_string": ("neither", "7.3: secret values never match; the component scrubs"
                                      " root string secrets"),
    "root_secret_number": ("upstream_only", "7.3: secret values never match; the component"
                                            " scrubs no numeric leaf"),
    "nested_secret": ("upstream_only", "7.3: secret values never match; the component scrubs"
                                       " the root secrets.yaml only"),
    "env_value": ("upstream_only", "7.3: !env_var values never match"),
    "env_default": ("upstream_only", "7.3: the !env_var default never matches"),
    "credential_literal": ("upstream_only", "7.3: credential-keyed literals never match (rule K)"),
    "name_only_alias": ("name_only_alias", "7.3: a refused-include item is name-only: its"
                                           " alias matches by name, a near miss by its body"
                                           " only"),
    "idless_body": ("upstream_only", "7.3: id-less, alias-less automations are name-only"),
    "odd_include_body": ("upstream_only", "7.3: a non-.yaml include is refused; its items are"
                                          " name-only"),
}
# Entities native search scores by name only (design 7.3): where a query
# matches both their name and their body, both return the row, and the
# component alone flags the body and may score it higher.
NAME_ONLY_ROW = "7.3: id-less, alias-less automations and refused-include items are name-only"
# Words of the generated YAML that are not placed tokens: a placed token must
# stay clear of them too.
STRUCTURE = (
    "action", "actions", "alias", "automation", "conditions", "data", "entities", "extra",
    "homeassistant", "icon", "id", "light", "mdi", "message", "mode", "name", "note", "notify",
    "off", "on", "packages", "password", "scene", "script", "sequence", "single", "title",
    "triggers", "turn", "value", "brightness", "api", "key", "odd", "items", "txt", "yaml",
)
CONSONANTS = "bdfgklmnprstvz"
VOWELS = "aeiou"
NUMBER_DIGITS = "23456789"


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _tree(root: Path, relative: str) -> ast.Module:
    return ast.parse((root / relative).read_text(encoding="utf-8"), filename=relative)


def _load(path: Path, name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def load_upstream(root: Path) -> SimpleNamespace:
    for relative, expected in SOURCE_SHA256.items():
        if sha256_bytes((root / relative).read_bytes()) != expected:
            raise SystemExit(f"sha256 mismatch: {relative}")
    for name in ("ha_mcp_tools", "ha_mcp_tools.websocket_api"):
        placeholder = ModuleType(name)
        placeholder.__path__ = []
        sys.modules[name] = placeholder
    nodes = [node for node in _tree(root, CONSTANTS_PATH).body
             if isinstance(node, ast.Assign) and len(node.targets) == 1
             and isinstance(node.targets[0], ast.Name) and node.targets[0].id in CONSTANT_NAMES]
    if sorted(node.targets[0].id for node in nodes) != sorted(CONSTANT_NAMES):
        raise SystemExit("constants not found exactly once")
    constants = ModuleType("ha_mcp_tools.websocket_api.constants")
    constants.__dict__["re"] = re
    exec(compile(ast.Module(body=nodes, type_ignores=[]), CONSTANTS_PATH, "exec"),
         constants.__dict__)
    del constants.__dict__["re"]
    sys.modules[constants.__name__] = constants
    score = _load(root / SCORE_PATH, "ha_mcp_tools.websocket_api.search_score")
    secrets = _load(root / SECRETS_PATH, "ha_mcp_tools.websocket_api.secrets")
    from collections.abc import Mapping
    from typing import Any

    from homeassistant.core import HomeAssistant

    namespace = {"Any": Any, "Mapping": Mapping, "HomeAssistant": HomeAssistant,
                 "MAX_BODY_BYTES": constants.MAX_BODY_BYTES,
                 "SEARCH_TYPE_SCENE": constants.SEARCH_TYPE_SCENE,
                 "_config_score": score._config_score}
    found = [node for node in _tree(root, CONFIG_PATH).body
             if isinstance(node, ast.FunctionDef) and node.name in CONFIG_FUNCTIONS]
    if sorted(node.name for node in found) != sorted(CONFIG_FUNCTIONS):
        raise SystemExit("search_config.py functions not found exactly once")
    exec(compile(ast.Module(body=found, type_ignores=[]), CONFIG_PATH, "exec",
                 flags=__future__.annotations.compiler_flag, dont_inherit=True), namespace)
    return SimpleNamespace(constants=constants, score=score, secrets=secrets,
                           surface=namespace["_search_config_surface"])


# ---------------------------------------------------------------------------
# Synthetic trees.


class Tokens:
    """Placed tokens, pairwise apart: no token is a substring of another or
    of a structure word, and no two are within the fuzzy reach of a one-letter
    near miss (their ratio stays under ``FAR``)."""

    FAR = 56

    def __init__(self, rng: random.Random, ratio) -> None:
        self.rng = rng
        self.ratio = ratio
        self.taken: list[str] = []

    def _apart(self, token: str) -> bool:
        for other in (*self.taken, *STRUCTURE):
            if token in other or other in token:
                return False
            if self.ratio(token, other) >= self.FAR:
                return False
        return True

    def _draw(self, make) -> str:
        for _ in range(10_000):
            token = make()
            if self._apart(token):
                self.taken.append(token)
                return token
        raise SystemExit("no separated token found")

    def word(self) -> str:
        rng = self.rng
        return self._draw(lambda: "".join(rng.choice(CONSONANTS) + rng.choice(VOWELS)
                                          for _ in range(4)))

    def number(self, digits: int = 7) -> str:
        rng = self.rng
        return self._draw(lambda: "".join(rng.choice(NUMBER_DIGITS) for _ in range(digits)))


def near(token: str) -> str:
    """A one-letter near miss inside the fuzzy threshold of ``token``."""

    index = len(token) // 2
    pool = NUMBER_DIGITS if token.isdigit() else CONSONANTS + VOWELS
    replacement = next(char for char in pool if char != token[index]
                       and (char in VOWELS) == (token[index] in VOWELS))
    return token[:index] + replacement + token[index + 1:]


def build_tree(seed: int, ratio) -> dict:
    """One synthetic tree: its files, environment and placed tokens.

    ``placed`` maps each token to ``(kind, entity_ids)``: the entities whose
    configuration holds it, as Core loads them.
    """

    rng = random.Random(seed)
    t = Tokens(rng, ratio)
    placed: dict[str, tuple[str, list[str]]] = {}

    def place(kind: str, token: str, *entity_ids: str) -> str:
        if token in placed:
            raise SystemExit("token placed twice")
        placed[token] = (kind, list(entity_ids))
        return token

    def alias() -> tuple[str, str]:
        first, second = t.word(), t.word()
        return f"{first.title()} {second.title()}", f"{first}_{second}"

    def item_id() -> str:
        # Apart from every other token, so a fuzzy query for one id reaches
        # no other item.
        return t.number(12)

    env = {}
    secrets_root: dict[str, str | int] = {}
    secrets_nested: dict[str, str | int] = {}

    # automations.yaml: an anchor, a merge key and a bare alias.
    a1_alias, a1_slug = alias()
    a2_alias, a2_slug = alias()
    a3_alias, a3_slug = alias()
    a1, a2, a3 = (f"automation.{slug}" for slug in (a1_slug, a2_slug, a3_slug))
    a1_id, a2_id, a3_id = item_id(), item_id(), item_id()
    for name, entity in ((a1_alias, a1), (a2_alias, a2), (a3_alias, a3)):
        for part in name.lower().split():
            place("alias", part, entity)
    for value, entity in ((a1_id, a1), (a2_id, a2), (a3_id, a3)):
        place("item_id", value, entity)
    shared_plain = place("plain", t.word(), a1, a2, a3)
    shared_number = place("numeric", t.number(), a1, a2, a3)
    merged_plain = place("plain", t.word(), a2)
    root_string = t.word()
    root_string_name = place("secret_name", t.word(), a1)
    place("root_secret_string", root_string, a1)
    secrets_root[root_string_name] = root_string
    root_number = t.number()
    root_number_name = place("secret_name", t.word(), a2)
    place("root_secret_number", root_number, a2)
    secrets_root[root_number_name] = int(root_number)
    override_name = t.word()
    override_root = t.word()
    secrets_root[override_name] = override_root
    env_set_name = t.word().upper()
    env_set_value = t.word()
    env[env_set_name] = env_set_value
    place("env_name", env_set_name.lower(), a2)
    place("env_value", env_set_value, a2)
    env_unset_name = t.word().upper()
    env_default = t.word()
    place("env_name", env_unset_name.lower(), a3)
    place("env_default", env_default, a3)
    credential = place("credential_literal", t.word(), a3)
    anchor = f"shared_{seed}"
    automations_yaml = (
        f"- id: '{a1_id}'\n"
        f"  alias: {a1_alias}\n"
        "  triggers: []\n"
        "  actions:\n"
        "    - action: notify.notify\n"
        f"      data: &{anchor}\n"
        f"        message: {shared_plain}\n"
        f"        title: {shared_number}\n"
        "    - action: notify.notify\n"
        "      data:\n"
        f"        message: !secret {root_string_name}\n"
        f"        note: !secret {override_name}\n"
        f"- id: '{a2_id}'\n"
        f"  alias: {a2_alias}\n"
        "  triggers: []\n"
        "  actions:\n"
        "    - action: notify.notify\n"
        "      data:\n"
        f"        <<: *{anchor}\n"
        f"        extra: {merged_plain}\n"
        "    - action: notify.notify\n"
        "      data:\n"
        f"        value: !secret {root_number_name}\n"
        f"        message: !env_var {env_set_name}\n"
        f"- id: '{a3_id}'\n"
        f"  alias: {a3_alias}\n"
        "  triggers: []\n"
        "  actions:\n"
        "    - action: notify.notify\n"
        f"      data: *{anchor}\n"
        "    - action: notify.notify\n"
        "      data:\n"
        f"        message: !env_var {env_unset_name} {env_default}\n"
        f"        password: {credential}\n"
    )

    # A labelled key: an id-less, alias-less item and an ordinary one.
    l1_alias, l1_slug = alias()
    l1 = f"automation.{l1_slug}"
    l1_id = item_id()
    for part in l1_alias.lower().split():
        place("alias", part, l1)
    place("item_id", l1_id, l1)
    l1_plain = place("plain", t.word(), l1)
    # Core names the id-less, alias-less item ``automation <n>`` by its
    # position among the loaded automations; the entity id is set after load.
    idless_plain = place("idless_body", t.word(), "<idless>")
    labelled = (
        "automation extra:\n"
        "  - triggers: []\n"
        "    actions:\n"
        "      - action: notify.notify\n"
        "        data:\n"
        f"          message: {idless_plain}\n"
        f"  - id: '{l1_id}'\n"
        f"    alias: {l1_alias}\n"
        "    triggers: []\n"
        "    actions:\n"
        "      - action: notify.notify\n"
        "        data:\n"
        f"          message: {l1_plain}\n"
    )

    # Scripts, inline or included.
    s1_slug = t.word()
    s1 = f"script.{s1_slug}"
    s1_alias, _ = alias()
    for part in s1_alias.lower().split():
        place("alias", part, s1)
    s1_plain = place("plain", t.word(), s1)
    s1_number = place("numeric", t.number(), s1)
    password_string = t.word()
    password_name = place("secret_name", t.word(), s1)
    place("root_secret_string", password_string, s1)
    secrets_root[password_name] = password_string
    s2_slug = t.word()
    s2 = f"script.{s2_slug}"
    s2_alias, _ = alias()
    for part in s2_alias.lower().split():
        place("alias", part, s2)
    env_two_name = t.word().upper()
    env_two_value = t.word()
    env[env_two_name] = env_two_value
    place("env_name", env_two_name.lower(), s2)
    place("env_value", env_two_value, s2)
    scripts_body = (
        f"{s1_slug}:\n"
        f"  alias: {s1_alias}\n"
        "  sequence:\n"
        "    - action: light.turn_on\n"
        "      data:\n"
        f"        message: {s1_plain}\n"
        f"        brightness: {s1_number}\n"
        "    - action: notify.notify\n"
        "      data:\n"
        f"        password: !secret {password_name}\n"
        f"{s2_slug}:\n"
        f"  alias: {s2_alias}\n"
        "  sequence:\n"
        "    - action: notify.notify\n"
        "      data:\n"
        f"        message: !env_var {env_two_name}\n"
    )
    inline_scripts = rng.random() < 0.5

    # A package: an automation with nested and overridden secrets, a script.
    p1_alias, p1_slug = alias()
    p1 = f"automation.{p1_slug}"
    p1_id = item_id()
    for part in p1_alias.lower().split():
        place("alias", part, p1)
    place("item_id", p1_id, p1)
    nested_name = place("secret_name", t.word(), p1)
    nested_value = place("nested_secret", t.word(), p1)
    secrets_nested[nested_name] = nested_value
    override_nested = place("nested_secret", t.word(), p1)
    secrets_nested[override_name] = override_nested
    place("secret_name", override_name, a1, p1)
    place("root_secret_string", override_root, a1)
    p1_plain = place("plain", t.word(), p1)
    ps_slug = t.word()
    ps = f"script.{ps_slug}"
    ps_alias, _ = alias()
    for part in ps_alias.lower().split():
        place("alias", part, ps)
    ps_plain = place("plain", t.word(), ps)
    package_yaml = (
        "automation:\n"
        f"  - id: '{p1_id}'\n"
        f"    alias: {p1_alias}\n"
        "    triggers: []\n"
        "    actions:\n"
        "      - action: notify.notify\n"
        "        data:\n"
        f"          message: !secret {nested_name}\n"
        f"          note: !secret {override_name}\n"
        f"          extra: {p1_plain}\n"
        "script:\n"
        f"  {ps_slug}:\n"
        f"    alias: {ps_alias}\n"
        "    sequence:\n"
        "      - action: notify.notify\n"
        "        data:\n"
        f"          message: {ps_plain}\n"
    )
    package_name = t.word()
    dir_named = rng.random() < 0.5

    # A non-.yaml include, in half the trees.
    odd = rng.random() < 0.5
    odd_section = ""
    odd_files = {}
    name_only = ["<idless>"]
    if odd:
        o1_alias, o1_slug = alias()
        o1 = f"automation.{o1_slug}"
        o1_id = item_id()
        name_only.append(o1)
        for part in o1_alias.lower().split():
            place("name_only_alias", part, o1)
        # A refused item is name-only: its id is body text to the component.
        place("odd_include_body", o1_id, o1)
        o1_plain = place("odd_include_body", t.word(), o1)
        odd_section = "automation odd: !include odd_items.txt\n"
        odd_files["odd_items.txt"] = (
            f"- id: '{o1_id}'\n"
            f"  alias: {o1_alias}\n"
            "  triggers: []\n"
            "  actions:\n"
            "    - action: notify.notify\n"
            "      data:\n"
            f"        message: {o1_plain}\n"
        )

    # A scene; its corpus is its id, name, icon and entities.
    sc_name_a, sc_name_b = t.word(), t.word()
    sc_slug = f"{sc_name_a}_{sc_name_b}"
    sc = f"scene.{sc_slug}"
    sc_id = place("scene", t.word(), sc)
    sc_icon = place("scene", t.word(), sc)
    sc_light = place("scene", t.word(), sc)
    place("scene", sc_name_a, sc)
    place("scene", sc_name_b, sc)

    packages = ("  packages: !include_dir_named packages\n" if dir_named else
                f"  packages:\n    {package_name}: !include packages/{package_name}.yaml\n")
    configuration = (
        "homeassistant:\n"
        + packages
        + "automation: !include automations.yaml\n"
        + labelled
        + odd_section
        + ("script:\n" + "".join(f"  {line}\n" for line in scripts_body.splitlines())
           if inline_scripts else "script: !include scripts.yaml\n")
        + "scene:\n"
        f"  - id: {sc_id}\n"
        f"    name: {sc_name_a.title()} {sc_name_b.title()}\n"
        f"    icon: mdi:{sc_icon}\n"
        "    entities:\n"
        f"      light.{sc_light}: 'on'\n"
    )
    files = {
        "configuration.yaml": configuration,
        "automations.yaml": automations_yaml,
        "secrets.yaml": "".join(f"{key}: {value}\n" for key, value in secrets_root.items()),
        f"packages/{package_name}.yaml": package_yaml,
        "packages/secrets.yaml": "".join(f"{key}: {value}\n"
                                         for key, value in secrets_nested.items()),
        **odd_files,
    }
    if not inline_scripts:
        files["scripts.yaml"] = scripts_body
    return {"seed": seed, "files": dict(sorted(files.items())), "env": env, "placed": placed,
            "name_only": name_only,
            "variant": {"inline_scripts": inline_scripts, "packages_dir_named": dir_named,
                        "odd_include": odd}}


# ---------------------------------------------------------------------------
# Core load and the component's records.


def _plain(value):
    if isinstance(value, dict):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    if value is None or type(value) in (bool, int, float):
        return value
    return str(value)


async def _load_core(directory: str):
    from homeassistant import bootstrap, config as conf_util, config_entries, core, loader
    from homeassistant.core_config import async_process_ha_core_config
    from homeassistant.setup import async_setup_component

    hass = core.HomeAssistant(directory)
    loader.async_setup(hass)
    hass.config.skip_pip = True
    config = await conf_util.async_hass_config_yaml(hass)
    hass.config_entries = config_entries.ConfigEntries(hass, config)
    await loader.async_get_custom_components(hass)
    if not await bootstrap.async_load_base_functionality(hass):
        raise SystemExit("Core base functionality did not load")
    for domain in bootstrap.CORE_INTEGRATIONS:
        if not await async_setup_component(hass, domain, config):
            raise SystemExit(f"Core did not set up {domain}")
    await async_process_ha_core_config(hass, config.get("homeassistant", {}))
    for domain in DOMAINS:
        if not await async_setup_component(hass, domain, config):
            raise SystemExit(f"Core did not set up {domain}")
    await hass.async_block_till_done()
    return hass


def expected(side: str, is_near: bool, exact: bool, targets: set, matched: set,
             where: str) -> tuple:
    """The declared difference side for one query, after checking the
    component's own result against the kind's row; stops on a contradiction.

    A near miss reaches nothing in exact mode. In fuzzy mode it reaches what
    the token reaches, except that a name-only entity's alias word is then
    reached through its body alone, which native search does not score.
    """

    def must(condition: bool, message: str) -> None:
        if not condition:
            raise SystemExit(f"{where}: {message}")

    if is_near and exact:
        must(not targets & matched, "an exact near miss matched a target")
        return ()
    if side == "both":
        must(is_near or targets <= matched, "the component missed a target")
        return ()
    if side == "neither":
        must(not targets & matched, "the component matched a target")
        return ()
    if side == "native_only":
        must(not targets & matched, "the component matched a target")
        return ("native_only",)
    if side == "upstream_only":
        must(targets <= matched, "the component missed a target")
        return ("upstream_only",)
    if side == "name_only_alias":
        must(targets <= matched, "the component missed a target")
        return ("upstream_only",) if is_near else ()
    raise SystemExit(f"{where}: unknown side {side}")


def _queries(placed: dict) -> list[tuple[str, str, bool, list[str]]]:
    """``(query, kind, near, targets)``: every placed token, and a one-letter
    near miss of each."""

    out = []
    for token, (kind, targets) in sorted(placed.items()):
        out.append((token, kind, False, targets))
        out.append((near(token), kind, True, targets))
    return out


async def _run_tree(spec: dict, upstream: SimpleNamespace) -> dict:
    from homeassistant.helpers import entity_registry as er

    with tempfile.TemporaryDirectory() as directory:
        for relative, text in spec["files"].items():
            path = Path(directory, relative)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        for name in spec["env"]:
            if name in os.environ:
                raise SystemExit("a synthetic environment name is already set")
        os.environ.update(spec["env"])
        try:
            hass = await _load_core(directory)
        finally:
            for name in spec["env"]:
                del os.environ[name]
        try:
            secret_values = await hass.async_add_executor_job(
                upstream.secrets._load_secret_values, hass)
            components = {domain: hass.data.get(domain) for domain in DOMAINS}
            loaded = {domain: sorted(entity.entity_id for entity in component.entities)
                      for domain, component in components.items()}
            idless = [entity.entity_id for entity in components["automation"].entities
                      if getattr(entity, "unique_id", None) is None
                      and "alias" not in (getattr(entity, "raw_config", None) or {})]
            if len(idless) != 1:
                raise SystemExit("expected one id-less, alias-less automation")
            placed = {token: (kind, [idless[0] if target == "<idless>" else target
                                     for target in targets])
                      for token, (kind, targets) in spec["placed"].items()}
            name_only = sorted(idless[0] if entity_id == "<idless>" else entity_id
                               for entity_id in spec["name_only"])
            every = {entity_id for ids in loaded.values() for entity_id in ids}
            for kind, targets in placed.values():
                if not set(targets) <= every:
                    raise SystemExit(f"a placed target is not loaded: {sorted(targets)}")
            states = [{"entity_id": state.entity_id, "state": state.state,
                       "attributes": _plain(dict(state.attributes))}
                      for state in sorted(hass.states.async_all(), key=lambda s: s.entity_id)
                      if state.domain in DOMAINS]
            registry = [{"entity_id": entry.entity_id, "platform": entry.platform,
                         "unique_id": entry.unique_id, "original_name": entry.original_name,
                         "name": entry.name}
                        for entry in sorted(er.async_get(hass).entities.values(),
                                            key=lambda e: e.entity_id)
                        if entry.domain in DOMAINS]
            queries, differences = [], []
            for query, kind, is_near, targets in _queries(placed):
                for exact in (True, False):
                    diagnostics: dict = {}
                    records = []
                    for domain in DOMAINS:
                        for record in upstream.surface(
                                hass, None, domain, query.strip().lower(), match_all=False,
                                exact=exact, include_config=False, partial_reasons=[],
                                diagnostics=diagnostics, secret_values=secret_values):
                            records.append({"type": domain, "entity_id": record["entity_id"],
                                            "score": record["score"],
                                            "match_in_name": record["match_in_name"],
                                            "match_in_config": record["match_in_config"]})
                    if diagnostics:
                        raise SystemExit(f"component diagnostics: {diagnostics}")
                    records.sort(key=lambda r: (r["type"], r["entity_id"]))
                    matched = {record["entity_id"] for record in records}
                    side, row = KIND_ROWS[kind]
                    for side_found in expected(side, is_near, exact, set(targets), matched,
                                               f"{kind} {query!r} exact={exact}"):
                        for target in targets:
                            differences.append({"query": query, "exact": exact,
                                                "entity_id": target, "side": side_found,
                                                "row": row})
                    queries.append({"query": query, "kind": kind, "near": is_near,
                                    "exact": exact, "targets": targets, "records": records})
            return {"seed": spec["seed"], "variant": spec["variant"], "files": spec["files"],
                    "env": spec["env"], "loaded": loaded, "states": states,
                    "registry": registry, "scrub_size": len(secret_values),
                    "name_only": name_only,
                    "queries": queries, "differences": differences}
        finally:
            await hass.async_stop(force=True)


def build(root: Path) -> dict:
    upstream = load_upstream(root)
    logging.disable(logging.CRITICAL)
    ratio = upstream.score._calc_ratio
    trees = []
    for seed in SEEDS:
        spec = build_tree(seed, ratio)
        trees.append(asyncio.run(_run_tree(spec, upstream)))
    return {
        "schema": "hamcp537-differential-golden-v1",
        "source": {"repository": SOURCE_REPOSITORY, "version": SOURCE_VERSION,
                   "commit": SOURCE_COMMIT, "sha256": SOURCE_SHA256},
        "core": CORE,
        "kind_rows": {kind: list(value) for kind, value in KIND_ROWS.items()},
        "name_only_row": NAME_ONLY_ROW,
        "trees": trees,
    }


def render(document: dict) -> bytes:
    """The header keys, then one tree per line: small, stable diffs."""

    lines = ["{"]
    keys = sorted(document)
    for index, key in enumerate(keys):
        value = document[key]
        comma = "," if index < len(keys) - 1 else ""
        if key == "trees":
            lines.append(f"{json.dumps(key)}: [")
            for item_index, item in enumerate(value):
                item_comma = "," if item_index < len(value) - 1 else ""
                lines.append(json.dumps(item, sort_keys=True, ensure_ascii=True) + item_comma)
            lines.append("]" + comma)
        else:
            lines.append(f"{json.dumps(key)}: "
                         f"{json.dumps(value, sort_keys=True, ensure_ascii=True)}{comma}")
    lines.append("}")
    return ("\n".join(lines) + "\n").encode("utf-8")


def provenance(golden: bytes) -> bytes:
    generator = Path(__file__).read_bytes()
    document = {
        "schema": "hamcp537-differential-provenance-v1",
        "command": COMMAND,
        "generator": {"path": "docs/evidence/hamcp537/generate_differential_fixtures.py",
                      "sha256": sha256_bytes(generator)},
        "golden": {"path": f"docs/evidence/hamcp537/{GOLDEN_NAME}",
                   "sha256": sha256_bytes(golden)},
        "inputs": "synthetic, defined in the generator; no value is a credential",
        "isolation": "the pinned Core image, --network none, read-only root, python -I",
        "runtime": {"python": sys.version.split()[0],
                    "homeassistant": importlib.metadata.version("homeassistant"),
                    "annotatedyaml": importlib.metadata.version("annotatedyaml"),
                    "pyyaml": importlib.metadata.version("PyYAML")},
        "core": CORE,
        "source": {"repository": SOURCE_REPOSITORY, "version": SOURCE_VERSION,
                   "commit": SOURCE_COMMIT,
                   "executed": [SCORE_PATH, SECRETS_PATH,
                                *(f"{CONFIG_PATH}::{name}" for name in CONFIG_FUNCTIONS)],
                   "read_as_data": [CONSTANTS_PATH],
                   "files": SOURCE_SHA256},
        "rule": "generated, never hand-edited",
    }
    return (json.dumps(document, indent=2, sort_keys=True) + "\n").encode("utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--upstream", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    golden = render(build(args.upstream))
    outputs = {GOLDEN_NAME: golden, PROVENANCE_NAME: provenance(golden)}
    if args.check:
        stale = [name for name, data in outputs.items()
                 if not (args.output_dir / name).is_file()
                 or (args.output_dir / name).read_bytes() != data]
        if stale:
            print("stale: " + ", ".join(stale))
            return 1
        print("up to date")
        return 0
    for name, data in outputs.items():
        (args.output_dir / name).write_bytes(data)
    print("written")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
