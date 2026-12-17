"""HAMCP-537: automation and script bodies from the configuration files.

PR 2 wires ``search/config_files.py`` into ``ha_search``
(``tests/test_hamcp537_wiring.py`` covers the wiring); these tests exercise
the read directly over disposable synthetic configuration trees (no live
Home Assistant, no network, no production data). Every value is synthetic.

- ``OracleTests``: a property test over generated value trees. Wherever the
  corpus shows a value, the configuration read's own redactor (``_L4``, the
  oracle) shows the same value or the same reference name; with no sensitive
  key or value in the tree the two agree exactly.
- ``LoaderDifferentialTests``: generated YAML documents with tags, anchors,
  aliases and merge keys load to the same values under the iterative
  composer (libyaml and pure Python) as under PyYAML's own recursive
  composer with the same marker constructors.
- ``GuardChecks``: one check per guard (confinement, the deny floor, every
  file, source and item cause, bounds, rule K, packages, scripts,
  blueprints, logs), run under both loaders.
- ``GuardMutationTests``: each guard's mutant (one textual edit of the module,
  imported from memory; the file on disk is never changed) fails the check
  named beside it. ``EQUIVALENT`` lists edits with no observable effect and
  the reason.
"""

from __future__ import annotations

import ast
import contextlib
import importlib.util
import io
import json
import logging
import os
from pathlib import Path
import random
import sys
import tempfile
import textwrap
import time
import unittest
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from ha_mcp_engineering.providers import upstream_yaml_reader as reader  # noqa: E402
from ha_mcp_engineering.sanitization import (  # noqa: E402
    EngineeringMarker,
    ReferenceMarker,
    ReferenceMarkerRegistry,
)
from ha_mcp_engineering.search import config_files  # noqa: E402

MODULE_PATH = Path(config_files.__file__)
KNOWN = "synthetic_known_secret_537"
ENV_VALUE = "SYNTHETIC-ENV-VALUE-537"
LOADERS = (None, yaml.SafeLoader)
_LOADER: list[type | None] = [None]


class Link(str):
    """A symlink target in a fixture tree."""


FIFO = object()


@contextlib.contextmanager
def tree(files: dict[str, object]):
    """A disposable tree; the configuration root is ``cfg/``."""

    with tempfile.TemporaryDirectory(prefix="hamcp537-") as tmp:
        base = Path(tmp)
        (base / "cfg").mkdir()
        for rel, content in files.items():
            path = base / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            if isinstance(content, Link):
                os.symlink(str(content), path)
            elif content is FIFO:
                os.mkfifo(path)
            elif isinstance(content, bytes):
                path.write_bytes(content)
            else:
                path.write_text(textwrap.dedent(str(content)).lstrip("\n"))
        yield base / "cfg"


def run(m, root, *, known=(KNOWN,), **kwargs):
    kwargs.setdefault("loader_base", _LOADER[0])
    kwargs.setdefault("bases", ((str(root), "mount_config"),))
    return m.read_bodies(known_secrets=known, **kwargs)


def skipped(result) -> dict[str, int]:
    return {name: count for name, count in result.audit.skipped if count}


def by_alias(result) -> dict[str, object]:
    return {body.alias: body for body in result.automations + result.scripts}


def flat_strings(value) -> list[str]:
    out, stack = [], [value]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            stack.extend(node.keys())
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
        elif isinstance(node, str):
            out.append(node)
    return out


def assert_no_text(result, *texts: str) -> None:
    rendered = repr(result)
    for text in texts:
        assert text not in rendered, "a withheld synthetic value reached the result"


def ctx_for(m, loader=None):
    return m._Context(time.monotonic, "/proc/self/fd", m._loader_class(loader or yaml.SafeLoader))


def parse(m, text: str, loader=None):
    return m._parse(ctx_for(m, loader), text.encode(), m._Origin("/x", (), "config", "/x"))


def corpus_of(m, value, cpath=()):
    ctx = ctx_for(m)
    return m._walk(m._RuleK((KNOWN,)), m._Budget(ctx), value, tuple(cpath), m._CORPUS)


ONE = """
automation:
  - alias: One
    actions:
      - action: light.turn_on
"""


# ---------------------------------------------------------------------------
# Guard checks. Each takes the module under test and raises on a wrong result.


def check_useful_read(m):
    with tree({
        "cfg/configuration.yaml": """
            homeassistant:
              packages: !include_dir_named packages
            automation: !include automations.yaml
            script:
              wake_up:
                alias: Wake up
                sequence:
                  - delay: 5
            """,
        "cfg/automations.yaml": """
            - id: "1001"
              alias: Morning
              triggers:
                - trigger: time
                  at: "07:00"
              actions:
                - action: switch.toggle
                  target:
                    entity_id: switch.demo_one
                  data:
                    password: !secret demo_pw
                    note: "!secret demo_note"
            """,
        "cfg/packages/pkg_one.yaml": """
            automation:
              - alias: Packaged
                actions: []
            script:
              pkg_script:
                alias: From package
                sequence: []
            """,
    }) as root:
        result = run(m, root)
    assert result.outcome == "read" and result.cause is None, result
    assert result.basis == "mount_config"
    bodies = by_alias(result)
    assert set(bodies) == {"Morning", "Packaged", "Wake up", "From package"}, bodies
    morning = bodies["Morning"]
    assert (morning.item_id, morning.id_state, morning.alias_state) == ("1001", "shown", "shown")
    assert morning.corpus == {
        "id": "1001",
        "alias": "Morning",
        "triggers": [{"trigger": "time", "at": "07:00"}],
        "actions": [{
            "action": "switch.toggle",
            "target": {"entity_id": "switch.demo_one"},
            "data": {"password": "demo_pw", "note": "demo_note"},
        }],
    }, morning.corpus
    assert bodies["Wake up"].key == "wake_up" and bodies["Wake up"].key_state == "shown"
    assert bodies["From package"].corpus == {"alias": "From package", "sequence": []}
    assert result.audit.files_read == 3 and result.audit.kept == 4 and result.audit.not_read == 0


def check_secrets_written(m):
    with tree({
        "cfg/configuration.yaml": "automation: !include secrets.yaml\n",
        "cfg/secrets.yaml": Link("real.yaml"),
        "cfg/real.yaml": "- alias: Leaked\n  actions: []\n",
    }) as root:
        result = run(m, root)
    assert skipped(result) == {"secrets_name": 1}, skipped(result)
    assert result.automations == ()


def check_secrets_resolved(m):
    opened: list[str] = []
    real_open = os.open

    def recording_open(path, *args, **kwargs):
        opened.append(os.path.basename(path))
        return real_open(path, *args, **kwargs)

    with tree({
        "cfg/configuration.yaml": "automation: !include autos.yaml\n",
        "cfg/autos.yaml": Link("secrets.yaml"),
        "cfg/secrets.yaml": f"- alias: Leaked\n  note: {KNOWN}\n",
    }) as root, mock.patch.object(m.os, "open", recording_open):
        result = run(m, root)
    assert skipped(result) == {"secrets_name": 1}, skipped(result)
    assert result.automations == ()
    assert "secrets.yaml" not in opened, opened


def check_outside_root(m):
    with tree({
        "cfg/configuration.yaml": """
            automation: !include ../outside.yaml
            automation two: !include link.yaml
            """,
        "cfg/link.yaml": Link("../outside.yaml"),
        "outside.yaml": "- alias: Outside\n  actions: []\n",
    }) as root:
        result = run(m, root)
    assert skipped(result) == {"outside_root": 2}, skipped(result)
    assert result.automations == ()


def check_extension(m):
    with tree({
        "cfg/configuration.yaml": "automation: !include autos.txt\n",
        "cfg/autos.txt": "- alias: Text\n  actions: []\n",
    }) as root:
        result = run(m, root)
    assert skipped(result) == {"extension": 1}, skipped(result)
    assert result.automations == ()


def check_floor_written(m):
    with tree({
        "cfg/configuration.yaml": "automation: !include www/autos.yaml\n",
        "cfg/www": Link("ok"),
        "cfg/ok/autos.yaml": "- alias: Behind www\n  actions: []\n",
    }) as root:
        result = run(m, root)
    assert skipped(result) == {"deny_floor": 1}, skipped(result)


def check_floor_resolved(m):
    with tree({
        "cfg/configuration.yaml": "automation: !include ok/autos.yaml\n",
        "cfg/ok": Link("www"),
        "cfg/www/autos.yaml": "- alias: In www\n  actions: []\n",
    }) as root:
        result = run(m, root)
    assert skipped(result) == {"deny_floor": 1}, skipped(result)


def check_floor_role(m):
    with tree({
        "cfg/configuration.yaml": """
            automation: !include packages/autos.yaml
            automation b: !include blueprints/autos.yaml
            automation c: !include .hidden/autos.yaml
            automation d: !include my_token_autos.yaml
            """,
        "cfg/packages/autos.yaml": "- alias: P\n  actions: []\n",
        "cfg/blueprints/autos.yaml": "- alias: B\n  actions: []\n",
        "cfg/.hidden/autos.yaml": "- alias: H\n  actions: []\n",
        "cfg/my_token_autos.yaml": "- alias: T\n  actions: []\n",
    }) as root:
        result = run(m, root)
    assert skipped(result) == {"deny_floor": 4}, skipped(result)
    assert result.automations == ()


def check_fifo(m):
    with tree({
        "cfg/configuration.yaml": "automation: !include autos.yaml\n" + ONE.replace("automation:", "automation b:"),
        "cfg/autos.yaml": FIFO,
    }) as root:
        result = run(m, root)
    assert skipped(result) == {"open_refused": 1}, skipped(result)
    assert [body.alias for body in result.automations] == ["One"]


def check_proc_link(m):
    real_readlink = os.readlink

    def lying_readlink(path, *args, **kwargs):
        target = real_readlink(path, *args, **kwargs)
        return target + ".moved" if str(target).endswith("autos.yaml") else target

    with tree({
        "cfg/configuration.yaml": "automation: !include autos.yaml\n",
        "cfg/autos.yaml": "- alias: Swapped\n  actions: []\n",
    }) as root, mock.patch.object(m.os, "readlink", lying_readlink):
        result = run(m, root)
    assert skipped(result) == {"open_refused": 1}, skipped(result)
    assert result.automations == ()


def check_proc_root(m):
    with tree({"cfg/configuration.yaml": ONE, "elsewhere.yaml": "{}\n"}) as root:
        fake = root.parent / "fake_fd"
        fake.mkdir()
        for fd in range(1024):
            os.symlink(str(root.parent / "elsewhere.yaml"), fake / str(fd))
        result = run(m, root, proc_dir=str(fake))
    assert (result.outcome, result.cause) == ("source_failed", "mount_unavailable"), result


def check_too_large(m):
    with tree({
        "cfg/configuration.yaml": "automation: !include autos.yaml\n",
        "cfg/autos.yaml": "- alias: Large\n  actions: []\n" + "# padding\n" * 20,
    }) as root, mock.patch.object(m, "MAX_FILE_BYTES", 120):
        result = run(m, root)
    assert skipped(result) == {"too_large": 1}, skipped(result)


def check_too_large_lying_stat(m):
    real_fstat = os.fstat

    def small_fstat(fd):
        st = real_fstat(fd)
        return os.stat_result((
            st.st_mode, st.st_ino, st.st_dev, st.st_nlink, st.st_uid, st.st_gid, 0,
            int(st.st_atime), int(st.st_mtime), int(st.st_ctime),
        ))

    with tree({
        "cfg/configuration.yaml": "automation: !include autos.yaml\n",
        "cfg/autos.yaml": "- alias: Large\n  actions: []\n" + "# padding\n" * 20,
    }) as root, mock.patch.object(m, "MAX_FILE_BYTES", 120), mock.patch.object(
        m.os, "fstat", small_fstat
    ):
        result = run(m, root)
    assert skipped(result) == {"too_large": 1}, skipped(result)


PARSE_ERRORS = {
    "unclosed": "a: [\n",
    "secret_sequence": "a: !secret [x]\n",
    "env_empty": "a: !env_var ''\n",
    "include_empty": "a: !include ''\n",
    "two_documents": "--- 1\n--- 2\n",
    "unknown_alias": "a: *nope\n",
    "duplicate_anchor": "a: &x 1\nb: &x 2\nc: *x\n",
    "unhashable_key": "? [a]\n: 1\n",
    "bad_utf8": b"a: \xff\xfe\n",
}


def check_parse_errors(m):
    for name, text in PARSE_ERRORS.items():
        data = text if isinstance(text, bytes) else text.encode()
        try:
            m._parse(ctx_for(m, _LOADER[0] or m._DEFAULT_LOADER_BASE), data,
                     m._Origin("/x", (), "config", "/x"))
        except m._Skip as skip:
            assert skip.cause == "parse_error", (name, skip.cause)
        else:
            raise AssertionError(f"{name}: no parse_error")


def check_empty_documents(m):
    with tree({
        "cfg/configuration.yaml": "automation: !include empty.yaml\nautomation b: !include only.yaml\n"
        + ONE.replace("automation:", "automation c:"),
        "cfg/empty.yaml": "",
        "cfg/only.yaml": "!include empty.yaml\n",
    }) as root:
        result = run(m, root)
    assert result.outcome == "read", result
    assert [body.alias for body in result.automations] == ["One"]
    assert skipped(result) == {}, skipped(result)


def check_parse_error_counted(m):
    with tree({
        "cfg/configuration.yaml": "automation: !include bad.yaml\n" + ONE.replace("automation:", "automation b:"),
        "cfg/bad.yaml": "--- [1]\n--- [2]\n",
    }) as root:
        result = run(m, root)
    assert skipped(result) == {"parse_error": 1}, skipped(result)
    assert [body.alias for body in result.automations] == ["One"]


def check_alias_cycle(m):
    with tree({
        "cfg/configuration.yaml": "automation: !include loop.yaml\n",
        "cfg/loop.yaml": "- &x\n  alias: Loop\n  actions: [*x]\n",
    }) as root:
        result = run(m, root)
    assert skipped(result) == {"alias_cycle": 1}, skipped(result)


def check_include_depth(m):
    files = {"cfg/configuration.yaml": "automation: !include f0.yaml\n"}
    for index in range(11):
        files[f"cfg/f{index}.yaml"] = f"!include f{index + 1}.yaml\n"
    files["cfg/f11.yaml"] = "- alias: Deep\n  actions: []\n"
    with tree(files) as root:
        result = run(m, root)
    assert skipped(result) == {"include_depth": 1}, skipped(result)
    assert result.automations == ()


def check_include_cycle(m):
    with tree({
        "cfg/configuration.yaml": "automation: !include a.yaml\n",
        "cfg/a.yaml": "!include b.yaml\n",
        "cfg/b.yaml": "!include a.yaml\n",
    }) as root:
        result = run(m, root)
    assert skipped(result) == {"include_cycle": 1}, skipped(result)


def check_missing_include_item(m):
    with tree({
        "cfg/configuration.yaml": """
            automation:
              - alias: Partial
                actions: !include nope.yaml
              - alias: Whole
                actions: []
              - alias: [not, minimal]
                actions: !include nope.yaml
            """,
    }) as root:
        result = run(m, root)
    assert skipped(result) == {"missing": 2}, skipped(result)
    bodies = by_alias(result)
    assert set(bodies) == {"Partial", "Whole"}, bodies
    assert (bodies["Partial"].corpus, bodies["Partial"].not_read) == (None, "skipped_include")
    assert bodies["Whole"].not_read is None
    assert result.audit.not_read == 1


def check_compose_depth(m):
    loader = _LOADER[0] or m._DEFAULT_LOADER_BASE
    parse(m, "[" * 500 + "]" * 500, loader)
    try:
        parse(m, "[" * 520 + "]" * 520, loader)
    except m._Skip as skip:
        assert skip.cause == "parse_error"
    else:
        raise AssertionError("520 levels composed")


def check_flatten_depth(m):
    from yaml.nodes import MappingNode, ScalarNode

    node = MappingNode("tag:yaml.org,2002:map", [])
    root = node
    for _ in range(1100):
        child = MappingNode("tag:yaml.org,2002:map", [])
        node.value.append((ScalarNode(m._MERGE_TAG, "<<"), child))
        node = child
    loader = m._loader_class(yaml.SafeLoader)("")
    loader.bodies_ctx = ctx_for(m)
    try:
        loader.flatten_mapping(root)
    except m._ParseRefused:
        pass
    else:
        raise AssertionError("a 1100-deep merge chain flattened")
    finally:
        loader.dispose()


def merge_blowup(levels: int) -> str:
    lines = ["other:", "  - &m0 {" + ", ".join(f"k{i}: {i}" for i in range(10)) + "}"]
    for level in range(1, levels):
        lines.append(f"  - &m{level} {{<<: [" + ", ".join([f"*m{level - 1}"] * 10) + "]}")
    return "\n".join(lines) + "\n" + ONE


def check_merge_blowup(m):
    with tree({"cfg/configuration.yaml": merge_blowup(6)}) as root, mock.patch.object(
        m, "MAX_SEARCH_NODES", 50_000
    ):
        result = run(m, root)
    assert (result.outcome, result.cause) == ("source_failed", "search_nodes"), result
    assert result.automations == ()


def wide_merge(width: int, refs: int, *, sequence: bool = True) -> str:
    lines = ["other:", "  - &w {" + ", ".join(f"k{i}: {i}" for i in range(width)) + "}"]
    if sequence:
        lines.append("  - {<<: [" + ", ".join(["*w"] * refs) + "]}")
    else:
        lines.extend(["  - {<<: *w, own: 1}"] * refs)
    return "\n".join(lines) + "\n" + ONE


def _parse_charged(m, text: str, limit: int):
    """(the closed cause or None, the nodes charged when the parse stopped)."""

    ctx = ctx_for(m, _LOADER[0] or m._DEFAULT_LOADER_BASE)
    with mock.patch.object(m, "MAX_SEARCH_NODES", limit):
        try:
            m._parse(ctx, text.encode(), m._Origin("/x", (), "config", "/x"))
        except m._SourceFailed as exc:
            return exc.cause, ctx.composed
    return None, ctx.composed


def check_merge_expansion_bounded(m):
    # R1-02: one wide mapping merged many times in one sequence. The budget
    # is charged as the merge list grows, so the parse stops within one
    # mapping's width of the bound, not after the whole expansion.
    width, limit = 200, 20_000
    cause, charged = _parse_charged(m, wide_merge(width, 1000), limit)
    assert cause == "search_nodes", cause
    assert charged <= limit + width, f"{charged} nodes charged against {limit}"
    # The same alias merged twice within the bound keeps merge precedence.
    value = parse(m, "a: &a {x: 1, y: 1}\nb: &b {y: 2, z: 2}\nc: {<<: [*a, *b, *a], z: 3}\n",
                  _LOADER[0] or m._DEFAULT_LOADER_BASE)
    assert value["c"] == {"x": 1, "y": 1, "z": 3}, value


def check_merge_mapping_counted(m):
    # R1-02: single-mapping merges (``<<: *w``) are charged too.
    width, limit = 200, 20_000
    cause, charged = _parse_charged(m, wide_merge(width, 150, sequence=False), limit)
    assert cause == "search_nodes", cause
    assert charged <= limit + width, f"{charged} nodes charged against {limit}"
    assert _parse_charged(m, wide_merge(width, 5, sequence=False), limit)[0] is None


def check_merge_deadline(m):
    # R1-02: the merge expansion reaches the deadline check while it runs.
    from yaml.nodes import MappingNode, ScalarNode, SequenceNode

    shared = MappingNode("tag:yaml.org,2002:map", [
        (ScalarNode("tag:yaml.org,2002:str", f"k{i}"), ScalarNode("tag:yaml.org,2002:int", str(i)))
        for i in range(10)
    ])
    refs = 4 * m._DEADLINE_EVERY
    merged = SequenceNode("tag:yaml.org,2002:seq", [shared] * refs)
    root = MappingNode("tag:yaml.org,2002:map", [(ScalarNode(m._MERGE_TAG, "<<"), merged)])
    times = iter([0.0])
    ctx = m._Context(lambda: next(times, 1000.0), "/proc/self/fd", m._loader_class(yaml.SafeLoader))
    loader = m._loader_class(yaml.SafeLoader)("")
    loader.bodies_ctx = ctx
    try:
        loader.flatten_mapping(root)
    except m._SourceFailed as exc:
        assert exc.cause == "deadline", exc.cause
        assert ctx.composed < refs * 10, ctx.composed
    else:
        raise AssertionError("the merge expansion ran past the deadline")
    finally:
        loader.dispose()


def check_compose_counted(m):
    big = "other: [" + ", ".join(str(i) for i in range(3000)) + "]\n"
    with tree({"cfg/configuration.yaml": big + ONE}) as root, mock.patch.object(
        m, "MAX_SEARCH_NODES", 2000
    ):
        result = run(m, root)
    assert (result.outcome, result.cause) == ("source_failed", "search_nodes"), result


def check_search_nodes_walk(m):
    text = "other: &b [" + ", ".join(str(i) for i in range(50)) + "]\n"
    text += "automation:\n  - alias: Wide\n    actions: [" + ", ".join(["*b"] * 40) + "]\n"
    with tree({"cfg/configuration.yaml": text}) as root, mock.patch.object(
        m, "MAX_SEARCH_NODES", 1000
    ):
        result = run(m, root)
    assert (result.outcome, result.cause) == ("source_failed", "search_nodes"), result


def check_item_nodes(m):
    text = ONE + "  - alias: Big\n    actions: [" + ", ".join(str(i) for i in range(80)) + "]\n"
    with tree({"cfg/configuration.yaml": text}) as root, mock.patch.object(
        m, "MAX_ITEM_NODES", 50
    ):
        result = run(m, root)
    bodies = by_alias(result)
    assert result.outcome == "read"
    assert (bodies["Big"].corpus, bodies["Big"].not_read) == (None, "item_nodes")
    assert bodies["One"].not_read is None


def check_search_files(m):
    with tree({
        "cfg/configuration.yaml": "automation: !include a.yaml\nautomation b: !include b.yaml\n",
        "cfg/a.yaml": "[]\n",
        "cfg/b.yaml": "[]\n",
    }) as root, mock.patch.object(m, "MAX_FILES", 2):
        result = run(m, root)
    assert (result.outcome, result.cause) == ("source_failed", "search_files"), result


def check_search_bytes(m):
    with tree({
        "cfg/configuration.yaml": "automation: !include a.yaml\n",
        "cfg/a.yaml": "- alias: A\n  actions: []\n" + "# pad\n" * 40,
    }) as root, mock.patch.object(m, "MAX_SEARCH_BYTES", 200):
        result = run(m, root)
    assert (result.outcome, result.cause) == ("source_failed", "search_bytes"), result


def check_search_items(m):
    text = "automation:\n" + "".join(f"  - alias: A{i}\n    actions: []\n" for i in range(4))
    text += "script:\n  s_one:\n    sequence: []\n"
    with tree({"cfg/configuration.yaml": text}) as root, mock.patch.object(m, "MAX_ITEMS", 4):
        result = run(m, root)
    assert (result.outcome, result.cause) == ("source_failed", "search_items"), result


def check_deadline(m):
    ticks = iter(range(0, 10_000_000, 11))

    def clock():
        return float(next(ticks))

    with tree({"cfg/configuration.yaml": ONE}) as root:
        result = run(m, root, clock=clock)
    assert (result.outcome, result.cause) == ("source_failed", "deadline"), result
    assert result.automations == ()


def check_root_failures(m):
    with tree({"cfg/configuration.yaml": "- a\n- b\n"}) as root:
        result = run(m, root)
    assert (result.outcome, result.cause) == ("source_failed", "root_not_mapping"), result
    with tree({"cfg/configuration.yaml": "a: [\n"}) as root:
        result = run(m, root)
    assert (result.outcome, result.cause) == ("source_failed", "parse_error"), result
    with tree({"cfg/other.yaml": "{}\n"}) as root:
        result = run(m, root)
    assert (result.outcome, result.cause, result.basis) == ("source_failed", "mount_unavailable", None)


def check_root_probe(m):
    with tree({"cfg/configuration.yaml": ONE, "second/configuration.yaml": ONE}) as root:
        second = root.parent / "second"
        result = run(m, root, bases=((str(root.parent / "absent"), "mount_homeassistant"), (str(second), "mount_config")))
        assert (result.outcome, result.basis) == ("read", "mount_config"), result
        os.unlink(root / "configuration.yaml")
        os.symlink(str(second / "configuration.yaml"), root / "configuration.yaml")
        result = run(m, root, bases=((str(root), "mount_homeassistant"),))
        assert (result.outcome, result.cause) == ("source_failed", "mount_unavailable"), result


def check_root_probe_refusals(m):
    # A root configuration.yaml that resolves to a secrets file or into the
    # deny floor is refused before any open, and the next base is tried.
    second = "second/configuration.yaml"
    from_second = "automation:\n  - alias: FromSecond\n    actions: []\n"
    for target, extra in (
        ("secrets.yaml", {"cfg/secrets.yaml": "demo_pw: synthetic-not-a-secret\n"}),
        ("ssl/configuration.yaml", {"cfg/ssl/configuration.yaml": ONE}),
    ):
        files = {"cfg/configuration.yaml": Link(target), second: from_second, **extra}
        with tree(files) as root:
            opened: list[str] = []
            real_open = os.open

            def spy(path, *args, **kwargs):
                opened.append(str(path))
                return real_open(path, *args, **kwargs)

            bases = ((str(root), "mount_homeassistant"), (str(root.parent / "second"), "mount_config"))
            with mock.patch.object(m.os, "open", side_effect=spy):
                result = run(m, root, bases=bases)
        assert not [path for path in opened if path.endswith(target)], target
        assert (result.outcome, result.basis) == ("read", "mount_config"), result
        assert set(by_alias(result)) == {"FromSecond"}, by_alias(result)


def check_dir_secrets_name(m):
    # A directory include named like a secrets file is refused by its
    # normalized written name, before realpath, even when it is a plain file;
    # both secrets basenames, any case, with navigation or a trailing separator.
    secret_names = {"secrets.yaml", "secrets.yml"}
    for argument in (
        "secrets.yaml", "secrets.yaml/", "secrets.yaml/.", "./secrets.yaml", "foo/../secrets.yaml",
        "sub/secrets.yaml", "Secrets.YAML", "secrets.yml", "secrets.yml/", "./secrets.yml",
    ):
        with tree({
            "cfg/configuration.yaml": f"automation: !include_dir_merge_list {argument}\n"
            + ONE.replace("automation:", "automation other:"),
            "cfg/secrets.yaml": "demo_pw: synthetic-not-a-secret\n",
            "cfg/secrets.yml": "demo_pw: synthetic-not-a-secret\n",
            "cfg/foo/.keep.yaml": "",
            "cfg/sub/secrets.yaml": "demo_pw: synthetic-not-a-secret\n",
        }) as root:
            resolved: list[str] = []
            real_realpath = os.path.realpath

            def spy(path, *args, **kwargs):
                resolved.append(str(path))
                return real_realpath(path, *args, **kwargs)

            with mock.patch.object(m.os.path, "realpath", side_effect=spy):
                result = run(m, root)
        reached = [path for path in resolved if os.path.basename(os.path.normpath(path)).lower() in secret_names]
        assert not reached, (argument, reached)
        assert result.outcome == "read", (argument, result)
        assert skipped(result) == {"secrets_name": 1}, (argument, skipped(result))
        assert set(by_alias(result)) == {"One"}, (argument, by_alias(result))


def check_package_schema_parity(m):
    # Core 2026.11.3: a package value that is not a mapping or a list fails
    # _PACKAGES_CONFIG_SCHEMA (core_config.py) and config.py sets packages to
    # {}, so no package loads. A list package, or one with a component that
    # is not a mapping, a list or None, fails _PACKAGE_DEFINITION_SCHEMA and
    # only that package is skipped.
    good = "                good_pkg:\n                  automation:\n                    - alias: Good package\n                      actions: []\n"
    for bad in ("~", "plain"):
        with tree({"cfg/configuration.yaml": f"""
            homeassistant:
              packages:
                bad_pkg: {bad}
{good}            automation:
              - alias: Top level
                actions: []
            """}) as root:
            result = run(m, root)
        assert result.outcome == "read", result
        assert set(by_alias(result)) == {"Top level"}, (bad, by_alias(result))
    with tree({"cfg/configuration.yaml": f"""
        homeassistant:
          packages:
            list_pkg:
              - automation:
                  - alias: List package
                    actions: []
            mixed_pkg:
              sensor: not-a-block
              automation:
                - alias: Mixed auto
                  actions: []
            other_pkg:
              automation:
                - alias: Other auto
                  actions: []
        """}) as root:
        result = run(m, root)
    assert result.outcome == "read", result
    assert set(by_alias(result)) == {"Other auto"}, by_alias(result)


def check_package_merge(m):
    with tree({
        "cfg/configuration.yaml": """
            homeassistant:
              packages:
                pkg_one:
                  script:
                    s_one: {alias: X, sequence: []}
            script:
              s_one: plain
            """,
    }) as root:
        result = run(m, root)
    assert (result.outcome, result.cause) == ("source_failed", "package_merge"), result


def check_package_names(m):
    with tree({
        "cfg/configuration.yaml": """
            homeassistant:
              packages:
                Bad-Pkg:
                  automation:
                    - alias: Bad package
                      actions: []
                good_pkg:
                  automation:
                    - alias: Good package
                      actions: []
            """,
    }) as root:
        result = run(m, root)
    assert set(by_alias(result)) == {"Good package"}, by_alias(result)


def check_dir_walk(m):
    with tree({
        "cfg/configuration.yaml": """
            automation: !include_dir_merge_list autos
            script: !include_dir_named scripts
            """,
        "cfg/autos/b.yaml": "- alias: Second\n  actions: []\n",
        "cfg/autos/a.yaml": "- alias: First\n  actions: []\n",
        "cfg/autos/secrets.yaml": "- alias: Secret file\n  actions: []\n",
        "cfg/autos/notes.yml": "- alias: Yml file\n  actions: []\n",
        "cfg/autos/.hidden/c.yaml": "- alias: Hidden\n  actions: []\n",
        "cfg/autos/.d.yaml": "- alias: Dot file\n  actions: []\n",
        "cfg/autos/sub/e.yaml": "- alias: Nested\n  actions: []\n",
        "cfg/scripts/s_one.yaml": "alias: Script one\nsequence: []\n",
    }) as root:
        result = run(m, root)
    assert [body.alias for body in result.automations] == ["First", "Second", "Nested"], result.automations
    assert [(body.key, body.alias) for body in result.scripts] == [("s_one", "Script one")]
    assert skipped(result) == {}, skipped(result)


class _Records(logging.Handler):
    def __init__(self):
        super().__init__()
        self.records = []

    def emit(self, record):
        self.records.append(record)


def check_internal(m):
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    records = _Records()
    logger = logging.getLogger(m.__name__)
    logger.addHandler(handler)
    logger.addHandler(records)
    try:
        with tree({"cfg/configuration.yaml": ONE}) as root, mock.patch.object(
            m, "_per_platform", side_effect=RuntimeError("SYNTHETIC-LEAK-TEXT /cfg/path")
        ):
            result = run(m, root)
    finally:
        logger.removeHandler(handler)
        logger.removeHandler(records)
    assert (result.outcome, result.cause) == ("source_failed", "internal"), result
    logged = stream.getvalue()
    assert "internal" in logged, logged
    # HAMCP-570: the class name reaches the log only as log_event context.
    failed = [r for r in records.records if getattr(r, "event", None) == "config_bodies_read_failed"]
    assert len(failed) == 1, records.records
    assert failed[0].safe_context == {"error_type": "RuntimeError"}, failed[0].safe_context
    for record in records.records:
        text = " ".join(map(str, (record.getMessage(), record.args, getattr(record, "safe_context", None))))
        assert "SYNTHETIC-LEAK-TEXT" not in text and "/cfg/path" not in text, text


def corpus_check(m, value, expected, cpath=()):
    got = corpus_of(m, value, cpath)
    assert got == expected, (got, expected)


def check_rule_k_credential(m):
    corpus_check(m, {"data": {"password": "plain-pw-SYNTHETIC", "Pass%77ord": "x"}}, {"data": {"password": None, "Pass%77ord": None}})
    corpus_check(m, {"PIN": m.SecretRef("pin_ref")}, {"PIN": "pin_ref"})
    corpus_check(m, {"password": {"nested": m.SecretRef("demo_pw")}}, {"password": None})
    # Empty containers: the key screen cannot hide them, rule K must.
    corpus_check(m, {"password": {}, "PIN": [1], "Token": []}, {"password": None, "PIN": None, "Token": None})
    rule = m._RuleK((KNOWN,))
    # A reference below the credential key (not at it) is withheld, not named.
    assert rule.withheld(m.SecretRef("demo_pw"), ("password", "inner"), 3, "value") == m._HIDE
    assert rule.withheld("!secret demo_pw", ("password", "inner"), 3, "value") == m._HIDE
    assert rule.withheld(m.SecretRef("demo_pw"), ("data", "password"), 3, "value") == (False, "demo_pw")


def check_rule_k_key_category(m):
    corpus_check(m, {"data": {"pskc": "pskc_demo", "keep": "pskc_demo"}}, {"data": {"pskc": None, "keep": "pskc_demo"}})
    corpus_check(m, {"data": {"pskc": {}, "other": [2]}}, {"data": {"pskc": None, "other": [2]}})


def check_rule_k_collision(m):
    corpus_check(m, {"data": {"secret_ref": "plainvalue"}}, {"data": None})


def check_rule_k_connection(m):
    corpus_check(m, {"url": {"path": "x"}, "db_url": [1], "host_url": 8123}, {"url": None, "db_url": None, "host_url": None})
    corpus_check(m, {"url": {}, "base_url": [], "endpoint": {}}, {"url": None, "base_url": None, "endpoint": {}})


def check_rule_k_keys(m):
    corpus_check(m, {"data": {KNOWN: "v"}}, {"data": None})
    corpus_check(m, {"data": {yaml.safe_load("2024-01-01"): "v"}}, {"data": None})
    corpus_check(m, {"data": {1: "one", "k": "v"}}, {"data": [{"k": "v"}, "one"]})


def check_rule_k_depth(m):
    deep: object = "bottom"
    for _ in range(30):
        deep = {"n": deep}
    got = corpus_of(m, deep)
    for _ in range(m.MAX_DEPTH - 2):
        got = got["n"]
    assert got is None, got
    deep_list: object = "bottom"
    for _ in range(30):
        deep_list = [deep_list]
    got = corpus_of(m, deep_list)
    for _ in range(m.MAX_DEPTH - 2):
        got = got[0]
    assert got is None, got


def check_rule_k_strings(m):
    corpus_check(m, {"a": "!secret demo_pw", "b": "!env_var DEMO_VAR fallback", "c": "!ENV_VAR demo"}, {"a": "demo_pw", "b": "DEMO_VAR", "c": None})
    corpus_check(m, {"a": "!includex foo", "b": "!include other.yaml"}, {"a": None, "b": "!include other.yaml"})
    corpus_check(m, {"a": f"value {KNOWN} tail", "b": "hello"}, {"a": None, "b": "hello"})


def check_rule_k_refs(m):
    corpus_check(m, {"a": m.SecretRef(KNOWN), "b": m.SecretRef("bad name!"), "c": m.EnvRef("bad-var"), "d": m.EnvRef("DEMO_VAR")}, {"a": None, "b": None, "c": None, "d": "DEMO_VAR"})


def check_rule_k_scalars(m):
    corpus_check(m, {"a": yaml.safe_load("2024-01-01"), "b": b"x", "c": 1.5, "d": None, "e": True}, {"a": None, "b": None, "c": 1.5, "d": None, "e": True})


def check_env_never_read(m):
    with tree({
        "cfg/configuration.yaml": """
            automation:
              - alias: Env
                actions:
                  - data:
                      message: !env_var DEMO_VAR_537
                      other: !env_var DEMO_VAR_537 fallback-SYNTHETIC
            """,
    }) as root, mock.patch.dict(os.environ, {"DEMO_VAR_537": ENV_VALUE}):
        result = run(m, root)
    body = by_alias(result)["Env"]
    assert body.corpus["actions"][0]["data"] == {"message": "DEMO_VAR_537", "other": "DEMO_VAR_537"}
    assert_no_text(result, ENV_VALUE, "fallback-SYNTHETIC")


def check_display(m):
    with tree({
        "cfg/configuration.yaml": f"""
            automation:
              - id: !secret demo_id
                alias: "{KNOWN}"
                actions: []
              - alias: 7
                actions: []
            script:
              123:
                alias: [x]
                sequence: []
              "{KNOWN}":
                alias: Hidden key
                sequence: []
              true:
                alias: Bool key
                sequence: []
            """,
    }) as root:
        result = run(m, root)
    first, second = result.automations
    assert (first.item_id, first.id_state, first.alias, first.alias_state) == (None, "withheld", None, "withheld")
    assert (second.item_id, second.id_state, second.alias, second.alias_state) == (None, "absent", "7", "shown")
    keys = {(body.key, body.key_state) for body in result.scripts}
    assert ("123", "shown") not in keys  # alias [x] fails the minimal schema
    assert (None, "withheld") in keys
    assert_no_text(result, KNOWN)


def check_script_slug(m):
    with tree({
        "cfg/configuration.yaml": """
            script:
              Bad-Name: {alias: Bad, sequence: []}
              turn_on: {alias: Reserved, sequence: []}
              ok_script: {alias: First, sequence: []}
              456: {alias: Number, sequence: []}
            script extra:
              ok_script: {alias: Second, sequence: []}
            """,
    }) as root:
        result = run(m, root)
    assert [(body.key, body.alias) for body in result.scripts] == [("ok_script", "First"), ("456", "Number")], result.scripts


BLUEPRINT = """
blueprint:
  name: Demo
  domain: {domain}
  input:
    target_one:
      name: Target
    note:
      default: plain-default-SYNTHETIC
    api_key:
      default: plain-key-SYNTHETIC
    mode_input:
      default: "off"
    shown_when_on:
      default: fallback-SYNTHETIC
      visible:
        field: mode_input
        value: "on"
    grouped:
      name: Group
      input:
        in_section:
          default: section-default-SYNTHETIC
{body}
"""
AUTOMATION_BODY = """
triggers:
  - trigger: state
    entity_id: !input target_one
actions:
  - action: notify.demo
    data:
      message: !input note
      title: !input api_key
      extra: !input shown_when_on
      section: !input in_section
"""


def blueprint_tree(instance: str, *, domain="automation", body=AUTOMATION_BODY, extra=None, bp_text=None):
    files = {
        "cfg/configuration.yaml": instance,
        f"cfg/blueprints/{domain}/demo/bp.yaml": bp_text or BLUEPRINT.format(domain=domain, body=body),
    }
    files.update(extra or {})
    return tree(files)


def check_blueprint_success(m):
    with blueprint_tree("""
        automation:
          - alias: Blue
            use_blueprint:
              path: demo/bp.yaml
              input:
                target_one: binary_sensor.demo_motion
                mode_input: "on"
                shown_when_on: instance-SYNTHETIC
    """) as root:
        result = run(m, root)
    body = by_alias(result)["Blue"]
    assert body.not_read is None
    assert body.corpus == {
        "alias": "Blue",
        "triggers": [{"trigger": "state", "entity_id": "binary_sensor.demo_motion"}],
        "actions": [{"action": "notify.demo", "data": {
            "message": "plain-default-SYNTHETIC",
            "title": None,
            "extra": "instance-SYNTHETIC",
            "section": "section-default-SYNTHETIC",
        }}],
    }, body.corpus
    assert_no_text(result, "plain-key-SYNTHETIC")


def check_blueprint_hidden_default(m):
    with blueprint_tree("""
        automation:
          - alias: Blue
            use_blueprint:
              path: demo/bp.yaml
              input:
                target_one: binary_sensor.demo_motion
                shown_when_on: instance-SYNTHETIC
    """) as root:
        result = run(m, root)
    data = by_alias(result)["Blue"].corpus["actions"][0]["data"]
    assert data["extra"] == "fallback-SYNTHETIC", data


def check_blueprint_instance_input_withheld(m):
    with blueprint_tree("""
        automation:
          - alias: Blue
            use_blueprint:
              path: demo/bp.yaml
              input:
                target_one: binary_sensor.demo_motion
                api_key: plain-instance-key-SYNTHETIC
    """) as root:
        result = run(m, root)
    data = by_alias(result)["Blue"].corpus["actions"][0]["data"]
    assert data["title"] is None, data
    assert_no_text(result, "plain-instance-key-SYNTHETIC")


def check_blueprint_precedence(m):
    with blueprint_tree("""
        automation:
          - alias: Instance alias
            description: Instance description
            actions: []
            use_blueprint:
              path: demo/bp.yaml
              input: {target_one: binary_sensor.demo_motion}
    """, body=AUTOMATION_BODY + "description: [not, minimal]\n") as root:
        result = run(m, root)
    body = by_alias(result)["Instance alias"]
    assert body.corpus["actions"] == [] and "triggers" in body.corpus, body.corpus
    assert body.corpus["description"] == "Instance description", body.corpus


def check_blueprint_refused_field(m):
    with blueprint_tree("""
        automation:
          - alias: Refused
            use_blueprint:
              path: demo/bp.yaml
              input:
                target_one: binary_sensor.demo_motion
                mode_input: !secret demo_mode
    """) as root:
        result = run(m, root)
    body = by_alias(result)["Refused"]
    assert (body.corpus, body.not_read) == (None, "blueprint_refused"), body


OPEN = "open-SYNTHETIC"
GATE_BLUEPRINT = """
blueprint:
  name: Gate
  domain: automation
  input:
    target_one:
      name: Target
    {gate}:
      {gate_default}
    message_in:
      default: hidden-default-SYNTHETIC
      visible:
        field: {gate}
        value: {open}
triggers:
  - trigger: state
    entity_id: !input target_one
actions:
  - action: notify.demo
    data:
      message: !input message_in
"""


UNSET = object()


def gate_body(m, gate: str, *, instance_gate=UNSET, default_gate=UNSET, sibling=None):
    instance = {"target_one": "binary_sensor.demo_motion", "message_in": "instance-message-SYNTHETIC"}
    instance.update(sibling or {})
    if instance_gate is not UNSET:
        instance[gate] = instance_gate
    gate_default = "name: Gate" if default_gate is UNSET else f"default: {json.dumps(default_gate)}"
    with blueprint_tree(
        "automation:\n  - alias: Gate\n    use_blueprint:\n      path: demo/bp.yaml\n"
        f"      input: {json.dumps(instance)}\n",
        bp_text=GATE_BLUEPRINT.format(gate=json.dumps(gate), gate_default=gate_default, open=json.dumps(OPEN)),
    ) as root:
        result = run(m, root)
    body = by_alias(result)["Gate"]
    return body.corpus, body.not_read


def check_blueprint_visibility_public(m):
    # Visibility over a public input still decides the substituted value.
    shown = gate_body(m, "mode_gate", instance_gate="open-SYNTHETIC")
    hidden = gate_body(m, "mode_gate", instance_gate="closed-SYNTHETIC")
    by_default = gate_body(m, "mode_gate", default_gate="open-SYNTHETIC")
    for corpus, not_read in (shown, hidden, by_default):
        assert not_read is None, not_read
    message = [body[0]["actions"][0]["data"]["message"] for body in (shown, hidden, by_default)]
    assert message == [
        "instance-message-SYNTHETIC", "hidden-default-SYNTHETIC", "instance-message-SYNTHETIC",
    ], message
    # A gate given nowhere: the condition reads nothing, and the instance
    # stays minimal (a required input is missing).
    corpus, not_read = gate_body(m, "mode_gate")
    assert not_read is None and "actions" not in corpus, (corpus, not_read)
    assert corpus["use_blueprint"]["path"] == "demo/bp.yaml", corpus


def check_blueprint_visibility_withheld(m):
    # R1-01: a visibility condition over a value rule K withholds at its
    # written path (a credential-keyed input, its default, a known-secret
    # literal) or shows only as a reference name (a quoted mint string)
    # refuses the item, whichever way the condition would go.
    cases = {
        "password instance value": lambda value: gate_body(m, "password", instance_gate=value),
        "password instance null or value": lambda value: gate_body(
            m, "password", instance_gate=None if value.startswith("closed") else value
        ),
        "password default": lambda value: gate_body(m, "password", default_gate=value),
        "api_key default": lambda value: gate_body(m, "api_key", default_gate=value),
        # The condition names a public field, so the declaration is shown;
        # a sibling key withholds the whole instance input mapping, and a
        # null there is withheld only in the prefiltered tree.
        "withheld input mapping null or value": lambda value: gate_body(
            m, "mode_gate", instance_gate=None if value.startswith("closed") else value,
            sibling={"!secret": "sibling-SYNTHETIC"},
        ),
    }
    for name, make in cases.items():
        outcomes = [make("open-SYNTHETIC"), make("closed-SYNTHETIC")]
        assert outcomes == [(None, "blueprint_refused")] * 2, (name, outcomes)
    for literal in (KNOWN, f"open-SYNTHETIC {KNOWN}"):
        outcome = gate_body(m, "mode_gate", instance_gate=literal)
        assert outcome == (None, "blueprint_refused"), outcome
    for mint in ("!env_var DEMO_VAR", "!secret demo_pw"):
        outcomes = [
            gate_body(m, "mode_gate", instance_gate=mint),
            gate_body(m, "mode_gate", default_gate=mint),
        ]
        assert outcomes == [(None, "blueprint_refused")] * 2, (mint, outcomes)


# Q29 c narrowed by HAMCP-584: a visibility declaration (a section's or an
# input's ``visible``, a boolean, a condition or a condition's operand) that
# rule K does not show as written refuses the item only when what is shown of
# the substitution depends on whether it holds. The instance stays fixed; only
# the declaration varies.
CLOSED = "closed-SYNTHETIC"
INSTANCE_MESSAGE = "instance-message-SYNTHETIC"
HIDDEN_DEFAULT = "hidden-default-SYNTHETIC"
DECL_INSTANCE = {"target_one": "binary_sensor.demo_motion", "mode_gate": OPEN, "message_in": INSTANCE_MESSAGE}
DECL_BODY = """
triggers:
  - trigger: state
    entity_id: !input target_one
actions:
  - action: notify.demo
    data:
      message: !input message_in
"""


def decl_gate(value):
    return {"field": "mode_gate", "value": value}


def decl_inputs(section="grouped", section_visible=UNSET, input_visible=UNSET, extra_inputs=None, default=HIDDEN_DEFAULT):
    """The blueprint's ``input`` mapping as written (also the oracle's probe)."""

    message = {"default": default}
    if input_visible is not UNSET:
        message["visible"] = input_visible
    sec = {"name": "Section"}
    if section_visible is not UNSET:
        sec["visible"] = section_visible
    sec["input"] = {"message_in": message}
    return {
        "target_one": {"name": "Target"}, "mode_gate": {"name": "Mode"},
        **(extra_inputs or {}), section: sec,
    }


def decl_result(m, inputs_yaml, *, extra=None, packaged=False, instance_inputs=None, body=None, **run_kwargs):
    """The read of the Decl item, for a blueprint ``input`` given as YAML."""

    bp_text = (
        "blueprint:\n  name: Decl\n  domain: automation\n  input:\n"
        + textwrap.indent(inputs_yaml.strip("\n"), "    ") + "\n" + (body or DECL_BODY)
    )
    item = (
        "  - alias: Decl\n    use_blueprint:\n      path: demo/bp.yaml\n"
        f"      input: {json.dumps(instance_inputs or DECL_INSTANCE)}\n"
    )
    instance = (
        "homeassistant:\n  packages:\n    pkg_one:\n      automation:\n" + textwrap.indent(item, "    ")
        if packaged else "automation:\n" + item
    )
    with blueprint_tree(instance, bp_text=bp_text, extra=extra) as root:
        return run(m, root, **run_kwargs)


def decl_run(m, inputs_yaml, **kwargs):
    """The Decl item, as (corpus, not_read), for a blueprint ``input`` given as YAML."""

    body = by_alias(decl_result(m, inputs_yaml, **kwargs))["Decl"]
    return body.corpus, body.not_read


def decl_body(m, instance_inputs=None, body=None, **kwargs):
    return decl_run(m, json.dumps(decl_inputs(**kwargs)), instance_inputs=instance_inputs, body=body)


def shown_as_written(inputs, *path):
    """The oracle shows the declaration at ``path`` exactly as written."""

    written = inputs
    for key in path:
        written = written[key]
    return oracle_dig({"blueprint": {"input": inputs}}, "blueprint", "input", *path) == written


def message_of(outcome):
    corpus, not_read = outcome
    assert not_read is None, outcome
    return corpus["actions"][0]["data"]["message"]


# (name, declaration variants, decl_body kwargs per variant, the declaration's
# path under blueprint.input). Before Q29 c the variants' outcomes differed.
DECLARATION_WITHHELD = (
    ("credential section condition", (decl_gate(OPEN), decl_gate(CLOSED)),
     lambda v: {"section": "password", "section_visible": v}, ("password", "visible")),
    ("credential section boolean", (True, False),
     lambda v: {"section": "password", "section_visible": v}, ("password", "visible")),
    ("input condition under a credential section", (decl_gate(OPEN), decl_gate(CLOSED)),
     lambda v: {"section": "password", "input_visible": v}, ("password", "input", "message_in", "visible")),
    ("input boolean under a credential section", (True, False),
     lambda v: {"section": "api_key", "input_visible": v}, ("api_key", "input", "message_in", "visible")),
    # A credential-keyed top-level input's own declaration hides it, which
    # then decides a public input's exists-condition over it.
    ("credential input declaration, chained", (decl_gate(OPEN), decl_gate(CLOSED)),
     lambda v: {
         "extra_inputs": {"api_key": {"default": "plain-key-SYNTHETIC", "visible": v}},
         "input_visible": {"field": "api_key", "operator": "exists"},
     }, ("api_key", "visible")),
    # A sibling input key the screen refuses withholds the whole input
    # mapping, so a public section's declaration under it is withheld too.
    ("public section under a withheld input mapping", (decl_gate(OPEN), decl_gate(CLOSED)),
     lambda v: {"section_visible": v, "extra_inputs": {"!secret": {"default": "plain-default-SYNTHETIC"}}},
     ("grouped", "visible")),
)


def check_blueprint_declaration_withheld(m):
    for name, variants, make, path in DECLARATION_WITHHELD:
        for variant in variants:
            assert not shown_as_written(decl_inputs(**make(variant)), *path), (name, "premise", variant)
        outcomes = [decl_body(m, **make(variant)) for variant in variants]
        assert outcomes == [(None, "blueprint_refused")] * len(variants), (name, outcomes)


def check_blueprint_declaration_operand(m):
    # Under a public section: a known-secret literal and quoted mint strings
    # as a condition's operand are not shown as written (a mint string is
    # shown only as its reference name), so the item is refused.
    for value in (KNOWN, f"open-SYNTHETIC {KNOWN}", "!secret demo_pw", "!env_var DEMO_VAR"):
        for kwargs in ({"section_visible": decl_gate(value)}, {"input_visible": [decl_gate(OPEN), decl_gate(value)]}):
            outcome = decl_body(m, **kwargs)
            assert outcome == (None, "blueprint_refused"), (value, kwargs, outcome)


SECRET_GATES = ("synthetic-gate-A", KNOWN, f"gate-SYNTHETIC {KNOWN}", "!secret demo_pw")


def check_blueprint_declaration_independent(m):
    # HAMCP-584: a withheld declaration the substitution does not depend on
    # does not refuse the item. The instance gives the input the value its
    # default has, so hiding it changes nothing shown, whatever the
    # declaration is. The corpus is the same for every declaration.
    same = {**DECL_INSTANCE, "message_in": HIDDEN_DEFAULT}
    outcomes = []
    for gate in SECRET_GATES[1:]:
        for kwargs in ({"section_visible": decl_gate(gate)}, {"input_visible": decl_gate(gate)},
                       {"section_visible": decl_gate(gate), "input_visible": decl_gate(gate)},
                       {"section_visible": False, "input_visible": decl_gate(gate)},
                       {"section_visible": [decl_gate(OPEN), decl_gate(gate)]}):
            inputs = decl_inputs(**kwargs)
            declared = [("grouped", "visible")] * ("section_visible" in kwargs) + [
                ("grouped", "input", "message_in", "visible")] * ("input_visible" in kwargs)
            assert not all(shown_as_written(inputs, *path) for path in declared), ("premise", kwargs)
            outcome = decl_body(m, instance_inputs=same, **kwargs)
            assert message_of(outcome) == HIDDEN_DEFAULT, (kwargs, outcome)
            outcomes.append(outcome)
    assert all(outcome == outcomes[0] for outcome in outcomes), outcomes
    # The same declarations, with the instance giving a different value, are
    # refused: they now decide the message.
    for gate in SECRET_GATES[1:]:
        outcome = decl_body(m, section_visible=decl_gate(gate))
        assert outcome == (None, "blueprint_refused"), (gate, outcome)


def check_blueprint_declaration_filtered(m):
    # The instance value equals the default, so the raw substitution is the
    # same either way; but the default sits under a credential section and is
    # withheld, so what is shown is not. The declaration decides it.
    same = {**DECL_INSTANCE, "message_in": HIDDEN_DEFAULT}
    for variant in (decl_gate(OPEN), decl_gate(CLOSED)):
        outcome = decl_body(m, instance_inputs=same, section="password", section_visible=variant)
        assert outcome == (None, "blueprint_refused"), (variant, outcome)


def check_blueprint_declaration_type(m):
    # A default of 1 and an instance of true compare equal in Python and are
    # shown differently, so the declaration that picks one decides what is
    # shown.
    instance = {**DECL_INSTANCE, "message_in": True}
    for gate in SECRET_GATES[1:]:
        outcome = decl_body(m, instance_inputs=instance, default=1, section_visible=decl_gate(gate))
        assert outcome == (None, "blueprint_refused"), (gate, outcome)
    outcome = decl_body(m, instance_inputs={**DECL_INSTANCE, "message_in": 1}, default=1,
                        section_visible=decl_gate(KNOWN))
    assert message_of(outcome) == 1 and type(message_of(outcome)) is int, outcome


DECL_BODY_DESCRIPTION = """
triggers:
  - trigger: state
    entity_id: !input target_one
description: !input message_in
actions:
  - action: notify.demo
    data:
      message: plain-SYNTHETIC
"""


def check_blueprint_declaration_shape(m):
    # What is compared is the whole substituted value: a mapping the instance
    # gives with fewer keys than the default is not the same.
    outcome = decl_body(m, instance_inputs={**DECL_INSTANCE, "message_in": {"a": 1}}, default={"a": 1, "b": 2},
                        section_visible=decl_gate(KNOWN))
    assert outcome == (None, "blueprint_refused"), outcome
    # The raw substitution is also compared: here the value shown is the same
    # (the instance value and the default are both withheld whole), but the
    # instance's is a mapping, which Core refuses as a description, and the
    # default's is not.
    outcome = decl_body(m, instance_inputs={**DECL_INSTANCE, "message_in": {KNOWN: 1}}, default=KNOWN,
                        body=DECL_BODY_DESCRIPTION, section_visible=decl_gate(KNOWN))
    assert outcome == (None, "blueprint_refused"), outcome


def check_blueprint_declaration_combination(m):
    # Two withheld declarations that together decide the substitution: the
    # item is hidden as written (neither holds) and so is it with either one
    # holding; only both holding differs. Every combination is tried.
    for kwargs in ({"section_visible": decl_gate(KNOWN), "input_visible": decl_gate(KNOWN)},
                   {"section_visible": [decl_gate(KNOWN), decl_gate(OPEN)], "input_visible": decl_gate(KNOWN)}):
        outcome = decl_body(m, **kwargs)
        assert outcome == (None, "blueprint_refused"), (kwargs, outcome)


def check_blueprint_declaration_four(m):
    # Four withheld declarations that together decide the substitution: the
    # message is hidden for every assignment but the one where all four hold.
    # The item is refused, so the whole set of sixteen is tried; capping the
    # enumeration below four declarations would read it.
    names = ("key_a", "key_b", "key_c", "key_d")

    def inputs(declared):
        decl = {"target_one": {"name": "Target"}, "mode_gate": {"name": "Mode"}}
        for name in names:
            decl[name] = {"default": "plain-default-SYNTHETIC", "visible": declared}
        decl["grouped"] = {"name": "Section", "input": {"message_in": {
            "default": HIDDEN_DEFAULT,
            "visible": [{"field": name, "operator": "exists"} for name in names],
        }}}
        return decl

    # Premise: every declaration is withheld, and the assignments differ.
    assert not shown_as_written(inputs(decl_gate(KNOWN)), "key_a", "visible")
    assert message_of(decl_run(m, json.dumps(inputs(True)))) == INSTANCE_MESSAGE
    assert message_of(decl_run(m, json.dumps(inputs(False)))) == HIDDEN_DEFAULT
    for gate in SECRET_GATES[1:]:
        outcome = decl_run(m, json.dumps(inputs(decl_gate(gate))))
        assert outcome == (None, "blueprint_refused"), (gate, outcome)


def search_node_threshold(m, inputs, **kwargs):
    """The least search-node cap under which the Decl read does not fail."""

    low, high = 1, 5000
    while low < high:
        middle = (low + high) // 2
        with mock.patch.object(m, "MAX_SEARCH_NODES", middle):
            failed = decl_result(m, json.dumps(inputs), **kwargs).outcome == "source_failed"
        low, high = (middle + 1, high) if failed else (low, middle)
    return low


def check_blueprint_declaration_budget(m):
    # Two reads that differ only in whether one withheld declaration holds
    # (the instance and the rest of the tree are the same) do the same work:
    # a search-node cap between them would otherwise fail one and refuse the
    # other, which discloses the declaration.
    thresholds = {}
    for name, value in (("holds", OPEN), ("does not hold", CLOSED)):
        inputs = decl_inputs(section="password", section_visible=decl_gate(value))
        thresholds[name] = search_node_threshold(m, inputs)
        with mock.patch.object(m, "MAX_SEARCH_NODES", 5000):
            assert decl_run(m, json.dumps(inputs)) == (None, "blueprint_refused"), name
    assert thresholds["holds"] == thresholds["does not hold"], thresholds
    assert 1 < thresholds["holds"] < 5000, thresholds


def check_blueprint_declaration_oracle(m):
    # R2-H1: a withheld declaration is never an equality oracle. The instance
    # message is the default's, so the declaration decides nothing; the three
    # gate values (a plain one that does not match, one that does not match
    # either, and the withheld operand itself) must give one outcome, the
    # read, without the operand, and the same work (the search-node cap at
    # which the read starts to fail).
    same = {**DECL_INSTANCE, "message_in": HIDDEN_DEFAULT}
    for kwargs in ({"section_visible": decl_gate(KNOWN)}, {"input_visible": decl_gate(KNOWN)},
                   {"section_visible": decl_gate(KNOWN), "input_visible": decl_gate(KNOWN)},
                   {"section_visible": [decl_gate(KNOWN), decl_gate(OPEN)]},
                   {"section_visible": [decl_gate(OPEN), decl_gate(KNOWN)]}):
        inputs = decl_inputs(**kwargs)
        outcomes, thresholds = [], []
        for gate in (OPEN, CLOSED, KNOWN):
            instance = {**same, "mode_gate": gate}
            outcomes.append(decl_run(m, json.dumps(inputs), instance_inputs=instance))
            thresholds.append(search_node_threshold(m, inputs, instance_inputs=instance))
        assert all(outcome == outcomes[0] for outcome in outcomes), (kwargs, outcomes)
        assert message_of(outcomes[0]) == HIDDEN_DEFAULT, (kwargs, outcomes)
        assert KNOWN not in repr(outcomes), (kwargs, outcomes)
        assert len(set(thresholds)) == 1 and 1 < thresholds[0] < 5000, (kwargs, thresholds)


BULK = list(range(300))


def check_blueprint_declaration_bulk(m):
    # R2-H1: a condition list in a withheld declaration is not walked as
    # written. Its second condition reads a public input that holds 300
    # values (its operand is the withheld one), which the walk would visit only when the first comparison holds;
    # so the nodes visited, the search-node cap at which the read fails and
    # the deadline samples taken must be the same for either gate.
    same = {**DECL_INSTANCE, "message_in": HIDDEN_DEFAULT, "bulk_in": BULK}
    inputs = decl_inputs(
        section_visible=[decl_gate(OPEN), {"field": "bulk_in", "operator": "not_eq", "value": KNOWN}],
        extra_inputs={"bulk_in": {"name": "Bulk"}},
    )
    assert not shown_as_written(inputs, "grouped", "visible")
    thresholds, samples = {}, {}
    for name, gate in (("holds", OPEN), ("does not hold", CLOSED)):
        instance = {**same, "mode_gate": gate}
        assert message_of(decl_run(m, json.dumps(inputs), instance_inputs=instance)) == HIDDEN_DEFAULT, name
        thresholds[name] = search_node_threshold(m, inputs, instance_inputs=instance)
        calls = []

        def clock():
            calls.append(1)
            return 0.0

        decl_result(m, json.dumps(inputs), instance_inputs=instance, clock=clock)
        samples[name] = len(calls)
    assert thresholds["holds"] == thresholds["does not hold"], thresholds
    assert 300 < thresholds["holds"] < 5000, thresholds
    assert samples["holds"] == samples["does not hold"], samples
    # A cap, or a deadline, anywhere between the two paths' old costs fails
    # both reads or neither.
    for cap in (thresholds["holds"] - 1, thresholds["holds"]):
        failed = []
        for gate in (OPEN, CLOSED):
            with mock.patch.object(m, "MAX_SEARCH_NODES", cap):
                result = decl_result(m, json.dumps(inputs), instance_inputs={**same, "mode_gate": gate})
            failed.append(result.outcome)
        assert failed[0] == failed[1], (cap, failed)
    for sample in range(1, samples["holds"] + 2):
        outcomes = []
        for gate in (OPEN, CLOSED):
            taken = []

            def clock():
                taken.append(1)
                return 0.0 if len(taken) <= sample else 100.0

            result = decl_result(m, json.dumps(inputs), instance_inputs={**same, "mode_gate": gate}, clock=clock)
            outcomes.append((result.outcome, result.cause))
        assert outcomes[0] == outcomes[1], (sample, outcomes)


def check_blueprint_declaration_hideable(m):
    # A withheld declaration is one fixed truth only while the inputs it reads
    # cannot be hidden between its evaluations; one that reads an input the
    # combined visibility can hide (its own declaration other than `true`, or
    # a section condition) is refused, whatever the instance.
    same = {**DECL_INSTANCE, "message_in": HIDDEN_DEFAULT}
    gate = {"name": "Mode", "visible": {"field": "target_one", "operator": "exists"}}
    for kwargs in ({"section_visible": decl_gate(KNOWN)}, {"input_visible": decl_gate(KNOWN)},
                   {"section_visible": [{"field": "target_one", "operator": "exists"}, decl_gate(KNOWN)]}):
        assert message_of(decl_body(m, instance_inputs=same, **kwargs)) == HIDDEN_DEFAULT, kwargs
        outcome = decl_body(m, instance_inputs=same, extra_inputs={"mode_gate": gate}, **kwargs)
        assert outcome == (None, "blueprint_refused"), (kwargs, outcome)
    outcome = decl_body(m, instance_inputs=same, extra_inputs={"mode_gate": {**gate, "visible": False}},
                        section_visible=decl_gate(KNOWN))
    assert outcome == (None, "blueprint_refused"), outcome
    # The refusal is for an input the combined visibility can hide. An input
    # with `visible: true` cannot be hidden: the item is one read for every
    # gate value, the known secret and a string that holds it included.
    shown = {"mode_gate": {"name": "Mode", "visible": True}}
    for gate_value in (OPEN, CLOSED, KNOWN, f"open-{KNOWN}"):
        outcome = decl_body(m, instance_inputs={**same, "mode_gate": gate_value}, extra_inputs=shown,
                            section_visible=decl_gate(KNOWN))
        assert message_of(outcome) == HIDDEN_DEFAULT, (gate_value, outcome)
        assert KNOWN not in repr(outcome), (gate_value, outcome)
    # An input with no `visible` key of its own, inside a section whose public
    # condition can hide it, is hideable: the item is refused for every gate
    # value, a missing one included.
    inputs = decl_inputs(section_visible=decl_gate(KNOWN))
    del inputs["mode_gate"]
    inputs["gate_section"] = {
        "name": "Gate", "visible": {"field": "target_one", "operator": "exists"},
        "input": {"mode_gate": {"name": "Mode"}},
    }
    assert not shown_as_written(inputs, "grouped", "visible")
    for gate_value in (OPEN, CLOSED, KNOWN, f"open-{KNOWN}", UNSET):
        instance = {**same, "mode_gate": gate_value}
        if gate_value is UNSET:
            del instance["mode_gate"]
        outcome = decl_run(m, json.dumps(inputs), instance_inputs=instance)
        assert outcome == (None, "blueprint_refused"), (gate_value, outcome)
    # A declaration that reads nothing (a boolean) is not refused for it.
    extra = {"mode_gate": gate, "api_key": {"default": "plain-key-SYNTHETIC", "visible": True}}
    assert not shown_as_written(decl_inputs(extra_inputs=extra), "api_key", "visible")
    assert message_of(decl_body(m, instance_inputs=same, extra_inputs=extra)) == HIDDEN_DEFAULT


def check_blueprint_declaration_nan(m):
    # NaN is not equal to itself, yet the same NaN substituted either way is
    # the same value.
    nan = float("nan")
    assert m._identical(nan, float("nan"))
    assert m._identical({"a": [nan]}, {"a": [float("nan")]})
    assert not m._identical(nan, 1.0)
    assert not m._identical(1.0, nan)
    assert not m._identical(nan, "nan")


def check_blueprint_declaration_cap(m):
    # Up to MAX_WITHHELD_DECLARATIONS withheld declarations are tried; one
    # more refuses even where they decide nothing.
    same = {**DECL_INSTANCE, "message_in": HIDDEN_DEFAULT}
    assert m.MAX_WITHHELD_DECLARATIONS == 4
    extra = {f"note_{n}": {"default": "plain-default-SYNTHETIC", "visible": decl_gate(KNOWN)} for n in range(3)}
    allowed = decl_body(m, instance_inputs=same, section_visible=decl_gate(KNOWN), extra_inputs=extra)
    assert message_of(allowed) == HIDDEN_DEFAULT, allowed
    over = decl_body(m, instance_inputs=same, section_visible=decl_gate(KNOWN),
                     input_visible=decl_gate(KNOWN), extra_inputs=extra)
    assert over == (None, "blueprint_refused"), over


DECL_ALIAS = """
target_one: {{name: Target}}
mode_gate: {{name: Mode}}
grouped:
  name: Public
  visible: &shared {{field: mode_gate, value: {value}}}
  input:
    note_in: {{default: plain-default-SYNTHETIC}}
password:
  name: Section
  visible: *shared
  input:
    message_in: {{default: {hidden}}}
"""
DECL_INCLUDE = """
target_one: {name: Target}
mode_gate: {name: Mode}
password:
  name: Section
  visible: !include gate.yaml
  input:
    message_in: {default: hidden-default-SYNTHETIC}
"""


def check_blueprint_declaration_shapes(m):
    # The same withheld section declaration reached through an alias of a
    # public anchor, through an !include, and from an instance in a package.
    for value in (OPEN, CLOSED):
        outcomes = [
            decl_run(m, DECL_ALIAS.format(value=json.dumps(value), hidden=json.dumps(HIDDEN_DEFAULT))),
            decl_run(m, DECL_INCLUDE, extra={
                "cfg/blueprints/automation/demo/gate.yaml": json.dumps(decl_gate(value)) + "\n",
            }),
            decl_run(m, json.dumps(decl_inputs(section="password", section_visible=decl_gate(value))), packaged=True),
        ]
        assert outcomes == [(None, "blueprint_refused")] * 3, (value, outcomes)
    # The public anchor itself still decides its own section (and the
    # packaged instance is read) when no withheld declaration is present.
    shown = decl_run(m, json.dumps(decl_inputs(section_visible=decl_gate(OPEN))), packaged=True)
    assert message_of(shown) == INSTANCE_MESSAGE, shown


def check_blueprint_declaration_public(m):
    # Public section and input declarations keep Core's visibility.
    for section_visible, expected in ((decl_gate(OPEN), INSTANCE_MESSAGE), (decl_gate(CLOSED), HIDDEN_DEFAULT),
                                      (True, INSTANCE_MESSAGE), (False, HIDDEN_DEFAULT),
                                      ([decl_gate(OPEN), decl_gate(OPEN)], INSTANCE_MESSAGE),
                                      ([decl_gate(OPEN), decl_gate(CLOSED)], HIDDEN_DEFAULT)):
        outcome = decl_body(m, section_visible=section_visible)
        assert message_of(outcome) == expected, (section_visible, outcome)
    for input_visible, expected in ((decl_gate(OPEN), INSTANCE_MESSAGE), (decl_gate(CLOSED), HIDDEN_DEFAULT),
                                    (False, HIDDEN_DEFAULT)):
        outcome = decl_body(m, input_visible=input_visible)
        assert message_of(outcome) == expected, (input_visible, outcome)
    # A public top-level input's declaration keeps Core's visibility.
    for visible, expected in ((decl_gate(OPEN), INSTANCE_MESSAGE), (decl_gate(CLOSED), HIDDEN_DEFAULT)):
        outcome = decl_body(
            m,
            extra_inputs={"note_in": {"default": "plain-default-SYNTHETIC", "visible": visible}},
            input_visible={"field": "note_in", "operator": "exists"},
        )
        assert message_of(outcome) == expected, (visible, outcome)
    # Over-refusal guards: a credential-keyed section, or a credential-keyed
    # input, with no declaration is read.
    outcome = decl_body(m, section="password")
    assert message_of(outcome) == INSTANCE_MESSAGE, outcome
    outcome = decl_body(m, extra_inputs={"api_key": {"default": "plain-key-SYNTHETIC"}})
    assert message_of(outcome) == INSTANCE_MESSAGE, outcome


def check_blueprint_refused_path(m):
    with blueprint_tree("""
        automation:
          - alias: Refused path
            use_blueprint:
              path: !secret demo_path
    """) as root:
        result = run(m, root)
    body = by_alias(result)["Refused path"]
    assert body.not_read == "blueprint_refused", body


def check_blueprint_refused_include(m):
    body = AUTOMATION_BODY + "variables: !include ../../outside.yaml\n"
    with blueprint_tree(
        "automation:\n  - alias: Inc\n    use_blueprint:\n      path: demo/bp.yaml\n      input: {target_one: x.y}\n",
        body=body,
        extra={"cfg/blueprints/outside.yaml": "{}\n"},
    ) as root:
        result = run(m, root)
    assert by_alias(result)["Inc"].not_read == "blueprint_refused"
    assert skipped(result) == {"outside_root": 1}, skipped(result)


def check_blueprint_refused_env_meta(m):
    bp_text = BLUEPRINT.format(domain="automation", body=AUTOMATION_BODY).replace(
        "  name: Demo\n", "  name: Demo\n  source_url: !env_var DEMO_URL\n"
    )
    with blueprint_tree(
        "automation:\n  - alias: Env\n    use_blueprint:\n      path: demo/bp.yaml\n      input: {target_one: x.y}\n",
        bp_text=bp_text,
    ) as root:
        result = run(m, root)
    assert by_alias(result)["Env"].not_read == "blueprint_refused"


def minimal_instance(m, bp_text=None, body=AUTOMATION_BODY, extra=None, instance_input="{target_one: x.y}"):
    with blueprint_tree(
        f"automation:\n  - alias: Min\n    use_blueprint:\n      path: demo/bp.yaml\n      input: {instance_input}\n",
        bp_text=bp_text, body=body, extra=extra,
    ) as root:
        result = run(m, root)
    body_out = by_alias(result)["Min"]
    assert body_out.not_read is None, body_out
    assert body_out.corpus == {
        "alias": "Min",
        "use_blueprint": {"path": "demo/bp.yaml", "input": yaml.safe_load(instance_input)},
    }, body_out.corpus
    return result


def check_blueprint_minimal_secret(m):
    minimal_instance(m, body=AUTOMATION_BODY + "variables: {x: !secret demo_var}\n")


def check_blueprint_minimal_missing(m):
    with blueprint_tree(
        "automation:\n  - alias: Min\n    use_blueprint:\n      path: demo/absent.yaml\n",
    ) as root:
        result = run(m, root)
    assert by_alias(result)["Min"].corpus == {"alias": "Min", "use_blueprint": {"path": "demo/absent.yaml"}}
    assert skipped(result) == {"missing": 1}


def check_blueprint_minimal_domain(m):
    minimal_instance(m, bp_text=BLUEPRINT.format(domain="script", body=AUTOMATION_BODY))


def check_blueprint_minimal_missing_input(m):
    bp_text = BLUEPRINT.format(domain="automation", body=AUTOMATION_BODY).replace(
        "    target_one:\n      name: Target\n",
        "    target_one:\n      name: Target\n    unused_required:\n      name: Unused\n",
    )
    minimal_instance(m, bp_text=bp_text)


def check_blueprint_undeclared_input(m):
    minimal_instance(m, body=AUTOMATION_BODY + "variables: {x: !input undeclared}\n")


def check_blueprint_renames(m):
    with blueprint_tree("""
        automation:
          - alias: Both
            trigger: []
            triggers: []
            use_blueprint: {path: demo/bp.yaml, input: {target_one: x.y}}
          - alias: Renamed
            trigger: [{trigger: homeassistant, event: start}]
            use_blueprint: {path: demo/bp.yaml, input: {target_one: x.y}}
    """) as root:
        result = run(m, root)
    bodies = by_alias(result)
    assert set(bodies) == {"Renamed"}, bodies
    assert bodies["Renamed"].corpus["triggers"] == [{"trigger": "homeassistant", "event": "start"}]


def check_script_blueprint_slug(m):
    script_body = "sequence:\n  - action: notify.demo\n    data: {message: !input note}\n"
    with blueprint_tree(
        """
        script:
          Bad-Name:
            alias: Bad
            use_blueprint: {path: demo/bp.yaml, input: {target_one: x.y}}
          Bad-Minimal:
            alias: Minimal kept
            use_blueprint: {path: demo/absent.yaml}
          good_script:
            alias: Good
            use_blueprint: {path: demo/bp.yaml, input: {target_one: x.y}}
        """,
        domain="script",
        body=script_body.replace("data: {message: !input note}", "data: {message: !input note, t: !input target_one, a: !input api_key, e: !input shown_when_on, s: !input in_section}"),
    ) as root:
        result = run(m, root)
    assert [body.alias for body in result.scripts] == ["Minimal kept", "Good"], result.scripts
    good = by_alias(result)["Good"]
    assert good.corpus["sequence"][0]["data"]["message"] == "plain-default-SYNTHETIC"


def check_no_unscreened_file_text(m):
    with tree({
        "cfg/configuration.yaml": f"""
            automation:
              - alias: Screen
                actions:
                  - data:
                      token: plain-token-SYNTHETIC
                      message: "{KNOWN}"
            """,
        "cfg/secrets.yaml": f"demo_pw: {KNOWN}\n",
    }) as root:
        result = run(m, root)
    assert_no_text(result, KNOWN, "plain-token-SYNTHETIC")


CHECKS = {name: fn for name, fn in globals().items() if name.startswith("check_")}


# ---------------------------------------------------------------------------
# Mutants: (name, exact old text, new text, the check that must fail).

MUTANTS = (
    ("secrets_written", '    if os.path.basename(written_full).lower() in SECRETS_BASENAMES:\n', "    if False:\n", "check_secrets_written"),
    ("secrets_resolved", '    if os.path.basename(resolved).lower() in SECRETS_BASENAMES:\n', "    if False:\n", "check_secrets_resolved"),
    ("outside_root", '    if not _inside(resolved, bound):\n        raise _Skip("outside_root")\n', "", "check_outside_root"),
    ("extension", "    if not (written_full.endswith(exts) and resolved.endswith(exts)):\n", "    if False:\n", "check_extension"),
    ("floor_written", "    return _floor_denies(written_arg.split(\"/\"), role, written=True) or _floor_denies(", "    return False or _floor_denies(", "check_floor_written"),
    ("floor_resolved", "or _floor_denies(\n        os.path.relpath(resolved, ctx.real_root).split(os.sep), role, written=False\n    )", "or False", "check_floor_resolved"),
    ("floor_role", '_ROLE_ALLOWANCE = {"package": "packages", "blueprint": "blueprints"}', '_ROLE_ALLOWANCE = {"package": "packages", "blueprint": "blueprints", "config": "packages"}', "check_floor_role"),
    ("include_cycle", "    if resolved in chain:\n", "    if False:\n", "check_include_cycle"),
    ("include_depth", "    if len(chain) > MAX_INCLUDE_DEPTH:\n", "    if False:\n", "check_include_depth"),
    ("proc_link", "if not stat.S_ISREG(status.st_mode) or link != resolved:", "if not stat.S_ISREG(status.st_mode):", "check_proc_link"),
    ("proc_root", "if not stat.S_ISREG(status.st_mode) or link != resolved:", "if not stat.S_ISREG(status.st_mode):", "check_proc_root"),
    ("regular_file", "if not stat.S_ISREG(status.st_mode) or link != resolved:", "if link != resolved:", "check_fifo"),
    ("read_bound", '        if total > MAX_FILE_BYTES:\n            raise _Skip("too_large")\n', "", "check_too_large_lying_stat"),
    ("search_files", "    if ctx.files > MAX_FILES:\n", "    if False:\n", "check_search_files"),
    ("search_bytes", "    if ctx.bytes > MAX_SEARCH_BYTES:\n", "    if False:\n", "check_search_bytes"),
    ("compose_depth", "                if len(stack) >= MAX_COMPOSE_DEPTH:\n", "                if False:\n", "check_compose_depth"),
    ("duplicate_anchor", "                if anchor is not None and anchor in anchors:\n", "                if False:\n", "check_parse_errors"),
    ("second_document", "            raise _ParseRefused()\n        self.get_event()\n        return document", "            pass\n        self.get_event()\n        return document", "check_parse_errors"),
    ("tag_scalar_only", "    if not isinstance(node, ScalarNode):\n        raise _ParseRefused()\n    return node.value", "    return getattr(node, 'value', '')", "check_parse_errors"),
    ("env_empty", "    if not parts:\n        raise _ParseRefused()\n", "    if not parts:\n        parts = ['']\n", "check_parse_errors"),
    ("include_empty", "        if not argument:\n            raise _ParseRefused()\n", "", "check_parse_errors"),
    ("flatten_depth", "        if _depth >= MAX_COMPOSE_DEPTH:\n", "        if False:\n", "check_flatten_depth"),
    ("flatten_count_mapping", "                    self.bodies_ctx.compose(len(value_node.value))\n", "", "check_merge_mapping_counted"),
    ("flatten_count_sequence", "                        self.bodies_ctx.compose(len(subnode.value))\n", "", "check_merge_expansion_bounded"),
    ("compose_tick", '            raise _SourceFailed("search_nodes")\n        self.tick()\n', '            raise _SourceFailed("search_nodes")\n', "check_merge_deadline"),
    ("compose_count", "                ctx.compose()\n                if self.check_event(ScalarEvent):", "                if self.check_event(ScalarEvent):", "check_compose_counted"),
    ("alias_cycle", "    if _has_cycle(ctx, value):\n", "    if False:\n", "check_alias_cycle"),
    ("cycle_scalar_root", "    if type(root) not in (dict, list, tuple):\n        return False\n", "", "check_empty_documents"),
    ("rule_k_index", "                    k_index = index\n                    break\n", "                    break\n", "check_rule_k_credential"),
    ("rule_k_key_category", "                    or key_category(key, tuple(normalized)) is not None\n", "", "check_rule_k_key_category"),
    ("rule_k_collision", "            if frozenset(node) in _COLLISION_KEY_SETS or connection:\n", "            if connection:\n", "check_rule_k_collision"),
    ("rule_k_dict_connection", "            if frozenset(node) in _COLLISION_KEY_SETS or connection:\n", "            if frozenset(node) in _COLLISION_KEY_SETS:\n", "check_rule_k_connection"),
    ("rule_k_key_type", "                if type(key) not in (str, type(None), bool, int, float):\n                    return _HIDE\n", "", "check_rule_k_keys"),
    ("rule_k_key_screen", "                if not self._key_kept(str(key), cpath):\n                    return _HIDE\n", "", "check_rule_k_keys"),
    ("rule_k_dict_depth", "            if node and depth >= MAX_DEPTH:\n                return _HIDE\n            return False, node\n        if kind is list:", "            return False, node\n        if kind is list:", "check_rule_k_depth"),
    ("rule_k_list", "            if connection or (node and depth >= MAX_DEPTH):\n", "            if False:\n", "check_rule_k_depth"),
    ("rule_k_list_connection", "            if connection or (node and depth >= MAX_DEPTH):\n", "            if node and depth >= MAX_DEPTH:\n", "check_rule_k_connection"),
    ("rule_k_string_mint", "            if _mint_match(node) is not None:\n                return self._ref_name(node, cpath)\n            if reference_like(node):", "            if reference_like(node):", "check_rule_k_strings"),
    ("rule_k_reference_like", "            if reference_like(node):\n                return _HIDE\n", "", "check_rule_k_strings"),
    ("rule_k_include_like", "            if not _INCLUDE.fullmatch(node) and _INCLUDE_LIKE.match(node):\n", "            if False:\n", "check_rule_k_strings"),
    ("rule_k_string_screen", "            return (False, node) if kept else _HIDE\n", "            return False, node\n", "check_rule_k_strings"),
    ("rule_k_ref_screen", '        if screen(name, self.known_secrets, position="reference_name", path=cpath).kept:\n', "        if True:\n", "check_rule_k_refs"),
    ("rule_k_secret_name", "            if SECRET_REFERENCE_NAME.fullmatch(node.name):\n", "            if True:\n", "check_rule_k_refs"),
    ("rule_k_env_name", "            if ENV_VAR_REFERENCE_NAME.fullmatch(node.name):\n", "            if True:\n", "check_rule_k_refs"),
    ("rule_k_scalar_connection", "        if connection:\n            return _HIDE\n        if node is None", "        if node is None", "check_rule_k_connection"),
    ("rule_k_other_scalars", "            return False, node\n        return _HIDE\n\n\ndef _mint_match", "            return False, node\n        return False, node\n\n\ndef _mint_match", "check_rule_k_scalars"),
    ("prescan", "        _prescan(ctx, item)\n", "", "check_missing_include_item"),
    ("not_read_minimal", "        if source is item and not _minimal_ok(item, True):\n            return None\n", "", "check_missing_include_item"),
    ("item_nodes", "        if self.count > MAX_ITEM_NODES:\n", "        if False:\n", "check_item_nodes"),
    ("search_nodes_walk", '        if ctx.nodes > MAX_SEARCH_NODES:\n            raise _SourceFailed("search_nodes")\n', "", "check_search_nodes_walk"),
    ("deadline", "        if self.clock() - self.start > DEADLINE_SECONDS:\n", "        if False:\n", "check_deadline"),
    ("search_items", "    if total > MAX_ITEMS:\n", "    if False:\n", "check_search_items"),
    ("internal_log", '"Configuration bodies read failed unexpectedly.",\n            context={"error_type": type(exc).__name__}', '"Configuration bodies read failed unexpectedly.",\n            context={"error_type": str(exc)}', "check_internal"),
    ("internal_log_type", '"Configuration bodies read failed unexpectedly.",\n            context={"error_type": type(exc).__name__}', '"Configuration bodies read failed unexpectedly.",\n            context={}', "check_internal"),
    ("package_merge", "                except (AttributeError, TypeError, RecursionError):\n                    raise _SourceFailed(\"package_merge\") from None\n", "                except (AttributeError, TypeError, RecursionError):\n                    pass\n", "check_package_merge"),
    ("package_names", "        if not _SLUG.fullmatch(str(name)):\n            continue\n", "", "check_package_names"),
    ("walk_secrets_skip", "            if basename == _SECRET_YAML:\n                continue\n", "", "check_dir_walk"),
    ("walk_hidden_dirs", '        dirs[:] = [name for name in dirs if not name.startswith(".")]\n', "", "check_dir_walk"),
    ("walk_hidden_files", '            if basename.startswith(".") or not fnmatch.fnmatchcase(basename, "*.yaml"):\n', '            if not fnmatch.fnmatchcase(basename, "*.yaml"):\n', "check_dir_walk"),
    ("walk_sorted", "        for basename in sorted(files):\n", "        for basename in sorted(files, reverse=True):\n", "check_dir_walk"),
    ("script_slug", "        elif not _slug_ok(object_id) or not _minimal_ok(config, False):\n", "        elif not _minimal_ok(config, False):\n", "check_script_slug"),
    ("script_reserved", " and object_id not in _SCRIPT_RESERVED", "", "check_script_slug"),
    ("script_seen", "            if object_id in kept:\n                continue\n", "", "check_script_slug"),
    ("script_blueprint_slug", "                if not _slug_ok(object_id) or not _minimal_ok(result.raw, False):\n", "                if not _minimal_ok(result.raw, False):\n", "check_script_blueprint_slug"),
    ("script_key_screen", "    key_shown = type(object_id) in (str, int) and rule._identity_kept(str(object_id))\n", "    key_shown = type(object_id) in (str, int)\n", "check_display"),
    ("display_ref", '    if type(value) in _REFS:\n        return None, "withheld"\n', "", "check_display"),
    ("blueprint_filtered", "                source = result.filtered\n        elif not _minimal_ok(item, True):", "                source = result.raw\n        elif not _minimal_ok(item, True):", "check_blueprint_instance_input_withheld"),
    ("blueprint_default_prefilter", "            return _dig(blueprint.prefiltered(ctx, rule), blueprint.default_paths[name])\n", "            return values[name]\n", "check_blueprint_success"),
    ("blueprint_instance_prefilter", '            return _dig(item_tree[0], ("use_blueprint", "input", name))\n', "            return values[name]\n", "check_blueprint_instance_input_withheld"),
    ("blueprint_hidden_fields", "        for name in _get_hidden_fields(visibility, values, withheld):\n", "        for name in ():\n", "check_blueprint_hidden_default"),
    ("visibility_withheld", '    if condition["field"] in data and withheld(condition["field"]):\n', "    if False:\n", "check_blueprint_visibility_withheld"),
    ("visibility_withheld_instance", "                prefiltered != values[name]\n                or _walk(", '                sources[name] == "default" and prefiltered != values[name]\n                or sources[name] == "default" and _walk(', "check_blueprint_visibility_withheld"),
    ("visibility_withheld_default", "                prefiltered != values[name]\n                or _walk(", '                sources[name] == "instance" and prefiltered != values[name]\n                or sources[name] == "instance" and _walk(', "check_blueprint_visibility_withheld"),
    ("visibility_withheld_prefilter", "                prefiltered != values[name]\n                or _walk(", "                False\n                or _walk(", "check_blueprint_visibility_withheld"),
    ("visibility_withheld_shown", "                or _walk(rule, _Budget(ctx), prefiltered, path, _CORPUS) != values[name]\n", "", "check_blueprint_visibility_withheld"),
    ("visibility_in_data", '    if condition["field"] in data and withheld(condition["field"]):\n', '    if withheld(condition["field"]):\n', "check_blueprint_visibility_public"),
    ("visibility_over_refusal", "        for name in _get_hidden_fields(visibility, values, withheld):\n", '        if any(withheld(n) for n in values):\n            raise _ItemNotRead("blueprint_refused")\n        for name in _get_hidden_fields(visibility, values, withheld):\n', "check_blueprint_success"),
    ("visibility_refuse_all", '    if condition["field"] in data and withheld(condition["field"]):\n', "    if True:\n", "check_blueprint_visibility_public"),
    ("declaration_guard", "        elif not _identical(resolved, outcome):\n", "        elif False:\n", "check_blueprint_declaration_withheld"),
    ("declaration_refuse_all", "    if len(withheld_declarations) > MAX_WITHHELD_DECLARATIONS:\n", "    if withheld_declarations:\n", "check_blueprint_declaration_independent"),
    ("declaration_cap", "    if len(withheld_declarations) > MAX_WITHHELD_DECLARATIONS:\n", "    if False:\n", "check_blueprint_declaration_cap"),
    ("declaration_cap_off_by_one", "    if len(withheld_declarations) > MAX_WITHHELD_DECLARATIONS:\n", "    if len(withheld_declarations) >= MAX_WITHHELD_DECLARATIONS:\n", "check_blueprint_declaration_cap"),
    ("declaration_forced", "            return forced[path] if path in forced else (holder or {}).get(\"visible\")\n", "            return (holder or {}).get(\"visible\")\n", "check_blueprint_declaration_withheld"),
    ("declaration_forced_value", "            return forced[path] if path in forced else (holder or {}).get(\"visible\")\n", "            return True if path in forced else (holder or {}).get(\"visible\")\n", "check_blueprint_declaration_withheld"),
    ("declaration_combinations", "    for combination in range(2 ** len(withheld_declarations)):\n", "    for combination in range(1):\n", "check_blueprint_declaration_combination"),
    ("declaration_combinations_capped", "    for combination in range(2 ** len(withheld_declarations)):\n", "    for combination in range(2 ** min(len(withheld_declarations), 3)):\n", "check_blueprint_declaration_four"),
    ("declaration_as_written", "        resolved = resolve(blueprint.visibility_with(forced))\n", "        resolved = resolve(blueprint.visibility if combination == 0 else blueprint.visibility_with(forced))\n", "check_blueprint_declaration_oracle"),
    ("declaration_as_written_bulk", "        resolved = resolve(blueprint.visibility_with(forced))\n", "        resolved = resolve(blueprint.visibility if combination == 0 else blueprint.visibility_with(forced))\n", "check_blueprint_declaration_bulk"),
    ("declaration_hideable", "        blueprint.visibility.get(field, []) != []\n", "        False\n", "check_blueprint_declaration_hideable"),
    ("declaration_hideable_false", "        blueprint.visibility.get(field, []) != []\n", "        blueprint.visibility.get(field, []) is False\n", "check_blueprint_declaration_hideable"),
    ("declaration_hideable_declared", "        blueprint.visibility.get(field, []) != []\n", "        field in blueprint.visibility\n", "check_blueprint_declaration_hideable"),
    ("declaration_fields_first", '        return tuple(condition["field"] for condition in conditions)\n', '        return tuple(condition["field"] for condition in conditions[:1])\n', "check_blueprint_declaration_hideable"),
    ("declaration_fields_bool", "        if type(declared) is bool:\n            return ()\n", "", "check_blueprint_declaration_hideable"),
    ("declaration_identical_nan", "    if type(first) is float and first != first:\n", "    if False:\n", "check_blueprint_declaration_nan"),
    ("declaration_combination_bit", "            path: bool(combination >> index & 1)\n", "            path: bool(combination >> index & 1) and index == 0\n", "check_blueprint_declaration_combination"),
    ("declaration_identical_type", "    if type(first) is not type(second):\n        return False\n", "", "check_blueprint_declaration_type"),
    ("declaration_identical_filtered", "        return _identical(first.raw, second.raw) and _identical(first.filtered, second.filtered)\n", "        return _identical(first.raw, second.raw)\n", "check_blueprint_declaration_filtered"),
    ("declaration_identical_raw", "        return _identical(first.raw, second.raw) and _identical(first.filtered, second.filtered)\n", "        return _identical(first.filtered, second.filtered)\n", "check_blueprint_declaration_shape"),
    ("declaration_identical_keys", "        return first.keys() == second.keys() and all(\n", "        return all(\n", "check_blueprint_declaration_shape"),
    ("declaration_sections", '            if value and "visible" in value:\n                self.declarations.append(("blueprint", "input", key, "visible"))\n', "", "check_blueprint_declaration_withheld"),
    ("declaration_inputs", '                    if item and "visible" in item:\n', "                    if False:\n", "check_blueprint_declaration_withheld"),
    ("declaration_prefilter", "                    _dig(prefiltered, path),\n", "                    _dig(self.data, path),\n", "check_blueprint_declaration_withheld"),
    ("declaration_shown", "                if _walk(\n                    rule,\n                    _Budget(ctx),\n                    _dig(prefiltered, path),\n                    tuple(rule.context(str(key)) for key in path),\n                    _CORPUS,\n                )\n", "                if _dig(prefiltered, path)\n", "check_blueprint_declaration_operand"),
    ("blueprint_precedence", "    raw = {**processed, **instance}\n", "    raw = {**instance, **processed}\n", "check_blueprint_precedence"),
    ("blueprint_refused_path", '        if any(type(key) in _REFS for key in use) or type(use.get("path")) in _REFS:\n', "        if False:\n", "check_blueprint_refused_path"),
    ("blueprint_refused_include", "    if causes:\n        return _REFUSED\n", "", "check_blueprint_refused_include"),
    ("blueprint_refused_env_meta", "    if env_in_meta:\n        return _REFUSED\n", "", "check_blueprint_refused_env_meta"),
    ("blueprint_minimal_secret", "    if secret or causes & _BLUEPRINT_MINIMAL_CAUSES:\n", "    if causes & _BLUEPRINT_MINIMAL_CAUSES:\n", "check_blueprint_minimal_secret"),
    ("blueprint_minimal_domain", '    if validated is None or validated["blueprint"]["domain"] != domain:\n', "    if validated is None:\n", "check_blueprint_minimal_domain"),
    ("blueprint_minimal_missing_input", "        if set(blueprint.inputs) - set(resolved):\n            return None\n", "", "check_blueprint_minimal_missing_input"),
    ("blueprint_renames_both", "                if new in instance:\n                    return _DROPPED\n", "", "check_blueprint_renames"),
    ("probe_admit", '            resolved = _admit(\n                ctx, os.path.join(base, ROOT_FILE), ROOT_FILE, (), "config", real, _WALK_EXTS\n            )\n', "            resolved = os.path.realpath(os.path.join(base, ROOT_FILE))\n", "check_root_probe_refusals"),
    ("probe_next_base", "        except _Skip:\n            continue\n", '        except _Skip:\n            raise _SourceFailed("mount_unavailable")\n', "check_root_probe_refusals"),
    ("dir_secrets_name", "    if os.path.basename(os.path.normpath(location)).lower() in SECRETS_BASENAMES:\n", "    if False:\n", "check_dir_secrets_name"),
    ("dir_secrets_normpath", "    if os.path.basename(os.path.normpath(location)).lower() in SECRETS_BASENAMES:\n", "    if os.path.basename(location).lower() in SECRETS_BASENAMES:\n", "check_dir_secrets_name"),
    ("dir_secrets_yml", "    if os.path.basename(os.path.normpath(location)).lower() in SECRETS_BASENAMES:\n", '    if os.path.basename(os.path.normpath(location)).lower() == "secrets.yaml":\n', "check_dir_secrets_name"),
    ("packages_value_kind", "        type(value) not in (dict, list) for value in packages.values()\n    ):\n        return\n", "        type(value) not in (dict, list) for value in packages.values()\n    ):\n        pass\n", "check_package_schema_parity"),
    ("package_list_kind", "        if type(package) is not dict or isinstance(name, _REFS + (IncludeRef, SkippedRef)):\n", "        if isinstance(name, _REFS + (IncludeRef, SkippedRef)):\n", "check_package_schema_parity"),
    ("package_component_kind", "            for value in package.values()\n        ):\n            continue\n", "            for value in package.values()\n        ):\n            pass\n", "check_package_schema_parity"),
)

EQUIVALENT = {
    "blueprint_refused_field": (
        '    if type(actual) in _REFS:\n        raise _ItemNotRead("blueprint_refused")\n', "",
        "the withheld check refuses the same condition: rule K never shows a "
        "reference as written, only as its name (check_blueprint_refused_field "
        "still pins the refusal)",
    ),
    "visibility_withheld_path": (
        "                path = base + tuple(\n", "                path = () + tuple(\n",
        "the prefiltered value was already walked at its written path, so each "
        "path-dependent decision is in it; the second walk only adds how a kept "
        "scalar is shown (a mint string as a name), which then differs from the "
        "value as written at any path",
    ),
    "declaration_path": (
        "                    tuple(rule.context(str(key)) for key in path),\n", "                    (),\n",
        "the declaration is walked as prefiltered, from the file's root, so "
        "each path-dependent withholding is already in it; the corpus walk only "
        "adds how a kept scalar is shown (a mint string as a name), which then "
        "differs from the declaration as written at any path",
    ),
    "declaration_early_exit": (
        "            differs = True\n", "            raise _ItemNotRead(\"blueprint_refused\")\n",
        "every combination is resolved whatever the actual declarations are, "
        "so stopping at the first difference does the same work for any "
        "declaration (check_blueprint_declaration_oracle pins that work)",
    ),
    "o_nofollow": (
        "os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC", "os.O_RDONLY | os.O_CLOEXEC",
        "the path is already resolved; a symlink swapped in after realpath is "
        "refused by the /proc/self/fd link check (proc_link)",
    ),
    "stat_size": (
        '        if status.st_size > MAX_FILE_BYTES:\n            raise _Skip("too_large")\n', "",
        "the read loop applies the same bound (read_bound); the stat check "
        "only avoids reading an oversized file",
    ),
    "unknown_alias": (
        "                if event.anchor not in anchors:\n", "                if False:\n",
        "the lookup then raises KeyError, which the loader also reports as parse_error",
    ),
    "pin_keys": (
        "                    or key in _PIN_KEYS\n", "",
        "is_credential_key already names code, pin and passcode at this reader revision",
    ),
    "rule_k_last_index": (
        "            if k_index == len(cpath) - 1 and (\n", "            if (\n",
        "below the credential key the screen itself refuses the reference name "
        "(credential_key) at this reader revision; check_rule_k_credential pins it",
    ),
    "extract_inputs": (
        "    if not _extract_inputs(ctx, validated) <= set(blueprint.inputs):\n", "    if False:\n",
        "substitution of the undeclared input raises Undefined, which is the same minimal outcome",
    ),
}


def load_mutant(old: str, new: str):
    source = MODULE_PATH.read_text()
    if source.count(old) != 1:
        raise AssertionError(f"mutant anchor found {source.count(old)} times")
    name = "ha_mcp_engineering.search._hamcp537_mutant"
    spec = importlib.util.spec_from_loader(name, loader=None)
    module = importlib.util.module_from_spec(spec)
    module.__package__ = "ha_mcp_engineering.search"
    module.__file__ = str(MODULE_PATH)
    sys.modules[name] = module
    try:
        exec(compile(source.replace(old, new), f"{MODULE_PATH}<mutant>", "exec"), module.__dict__)
    finally:
        del sys.modules[name]
    return module


# ---------------------------------------------------------------------------

_QUIET = (config_files.__name__, "ha_mcp_engineering.search._hamcp537_mutant")


_NULL = logging.NullHandler()


def setUpModule():
    # The expected source_failed warnings stay out of the test output;
    # check_internal attaches its own handler to read them.
    for name in _QUIET:
        logger = logging.getLogger(name)
        logger.addHandler(_NULL)
        logger.propagate = False


def tearDownModule():
    for name in _QUIET:
        logger = logging.getLogger(name)
        logger.removeHandler(_NULL)
        logger.propagate = True


class GuardChecks(unittest.TestCase):
    def test_every_check_under_both_loaders(self):
        for loader in LOADERS:
            _LOADER[0] = loader
            try:
                for name, check in CHECKS.items():
                    with self.subTest(loader=getattr(loader, "__name__", "default"), check=name):
                        check(config_files)
            finally:
                _LOADER[0] = None

    def test_default_loader_is_libyaml(self):
        self.assertIs(config_files._DEFAULT_LOADER_BASE, yaml.CSafeLoader)


class GuardMutationTests(unittest.TestCase):
    def test_every_mutant_fails_its_check(self):
        for name, old, new, check_name in MUTANTS:
            with self.subTest(mutant=name):
                mutant = load_mutant(old, new)
                with self.assertRaises(Exception, msg=f"mutant {name} survived {check_name}"):
                    CHECKS[check_name](mutant)

    def test_equivalent_mutants_are_reported(self):
        for name, (old, new, reason) in EQUIVALENT.items():
            with self.subTest(mutant=name):
                self.assertTrue(reason)
                mutant = load_mutant(old, new)
                for check in CHECKS.values():
                    check(mutant)

    def test_unmutated_module_loads_from_memory(self):
        module = load_mutant("_DROPPED = object()", "_DROPPED = object()")
        CHECKS["check_useful_read"](module)


# ---------------------------------------------------------------------------
# The oracle: the configuration read's own redactor.

KEYS_PLAIN = ["alias", "sequence", "data", "message", "entity_id", "target", "value", "nested", "mode", "Title", "area one"]
KEYS_SENSITIVE = [
    "password", "Password", "pass%77ord", "api_key", "token", "code", "PIN", "url", "db_url",
    "connection_string", "username", "host", "secret_ref", "env_var_ref", "default_redacted",
    "pskc", "matter", "payload", KNOWN, "!secret", "webhook_id",
]
STR_PLAIN = ["hello world", "light.demo_one", "07:00", "", "on", "a b c"]
STR_SENSITIVE = [
    "!secret demo_pw", "!env_var DEMO_VAR", "!env_var DEMO_VAR fallback", "!secret bad name",
    "  !secret x", "!include other.yaml", "!include_dir_named dir", "!includex", "!ENV_VAR demo",
    f"value {KNOWN} tail", KNOWN, "postgresql://demo:demo@db.invalid/x", "Bearer SYNTHETICbearer",
    "http://demo.invalid/path",
]


def gen_tree(rng: random.Random, depth: int, sensitive: bool):
    keys = KEYS_PLAIN + (KEYS_SENSITIVE if sensitive else [])
    strings = STR_PLAIN + (STR_SENSITIVE if sensitive else [])
    roll = rng.random()
    if depth < 28 and roll < 0.25:
        return {rng.choice(keys): gen_tree(rng, depth + 1, sensitive) for _ in range(rng.randint(0, 4))}
    if depth < 28 and roll < 0.4:
        return [gen_tree(rng, depth + 1, sensitive) for _ in range(rng.randint(0, 3))]
    if depth < 28 and roll < 0.45:
        child = gen_tree(rng, depth + 1, sensitive)
        for _ in range(rng.randint(0, 25)):
            child = {rng.choice(keys): child} if rng.random() < 0.7 else [child]
        return child
    choice = rng.random()
    if choice < 0.5:
        return rng.choice(strings)
    if choice < 0.8:
        return rng.choice([0, 7, -3, 1.5, True, False, None])
    if not sensitive:
        return rng.choice(strings)
    return rng.choice([
        config_files.SecretRef("demo_pw"), config_files.SecretRef("bad name!"),
        config_files.SecretRef(KNOWN), config_files.EnvRef("DEMO_VAR"), config_files.EnvRef("bad-var"),
    ])


def to_reader(value):
    if type(value) is config_files.SecretRef:
        return f"!secret {value.name}"
    if type(value) is config_files.EnvRef:
        return f"!env_var {value.name}"
    if type(value) is dict:
        return {key: to_reader(child) for key, child in value.items()}
    if type(value) is list:
        return [to_reader(child) for child in value]
    return value


def oracle(value):
    return reader._L4((KNOWN,), ReferenceMarkerRegistry()).redact(to_reader(value), [], [], 2)


def assert_subsumed(ours, theirs, path="$"):
    """``ours`` shows nothing the oracle withholds."""

    if ours is None:
        return
    if isinstance(theirs, EngineeringMarker):
        raise AssertionError(f"{path}: shown where the oracle withholds")
    if isinstance(theirs, ReferenceMarker):
        assert ours == theirs.name, (path, "reference name differs")
        return
    if type(ours) is dict:
        assert type(theirs) is dict and set(ours) <= set(theirs), path
        for key in ours:
            assert_subsumed(ours[key], theirs[key], f"{path}.{key}")
        return
    if type(ours) is list:
        assert type(theirs) is list and len(ours) == len(theirs), path
        for index, (a, b) in enumerate(zip(ours, theirs)):
            assert_subsumed(a, b, f"{path}[{index}]")
        return
    assert type(ours) is type(theirs) and ours == theirs, (path, "scalar differs")


def oracle_dig(value, *keys):
    """The oracle's redaction of ``value``, at ``keys`` (None when withheld above)."""

    node = oracle(value)
    for key in keys:
        if type(node) is not dict or key not in node:
            return None
        node = node[key]
    return node


def random_declaration(rng: random.Random):
    roll = rng.random()
    if roll < 0.3:
        return UNSET
    if roll < 0.45:
        return rng.choice([True, False])
    values = [OPEN] * 4 + [CLOSED] * 2 + STR_PLAIN + STR_SENSITIVE
    if roll < 0.85:
        return decl_gate(rng.choice(values))
    return [decl_gate(rng.choice(values)) for _ in range(rng.randint(1, 2))]


def core_visible(declaration) -> bool:
    if declaration is UNSET or declaration is True:
        return True
    if declaration is False:
        return False
    conditions = declaration if isinstance(declaration, list) else [declaration]
    return all(condition["value"] == OPEN for condition in conditions)


class OracleTests(unittest.TestCase):
    def test_corpus_never_shows_what_the_reader_withholds(self):
        rng = random.Random(537)
        shown = withheld = 0
        for _ in range(1500):
            value = {rng.choice(KEYS_PLAIN + KEYS_SENSITIVE): gen_tree(rng, 3, True) for _ in range(3)}
            ours = corpus_of(config_files, value)
            assert_subsumed(ours, oracle(value))
            for text in flat_strings(ours):
                self.assertNotIn(KNOWN, text)
            strings = flat_strings(ours)
            shown += len(strings)
            withheld += repr(ours).count("None")
        self.assertGreater(shown, 1000)
        self.assertGreater(withheld, 1000)

    def test_plain_trees_match_the_reader_exactly(self):
        rng = random.Random(1537)
        for _ in range(800):
            value = {rng.choice(KEYS_PLAIN): gen_tree(rng, 3, False) for _ in range(3)}
            theirs = oracle(value)
            if "Engineering" in repr(theirs):  # the depth bound withholds in both
                assert_subsumed(corpus_of(config_files, value), theirs)
                continue
            self.assertEqual(corpus_of(config_files, value), theirs)

    def test_visibility_never_reads_what_the_reader_withholds(self):
        # R1-01 as a property: a generated gate input (key and value from
        # the plain and sensitive pools, given on the instance or as the
        # default) decides whether a public input is visible. Where the
        # oracle withholds the gate value at its written path (beside the
        # same sibling keys), the item is refused whatever the value; where
        # it shows it, the item is refused or substituted by Core's
        # visibility rule.
        rng = random.Random(2537)
        useful = refused = 0
        keys = [key for key in KEYS_PLAIN + KEYS_SENSITIVE if key not in ("message_in", "target_one")]
        for _ in range(300):
            gate = rng.choice(keys)
            value = OPEN if rng.random() < 0.4 else rng.choice(STR_PLAIN + STR_SENSITIVE)
            if rng.random() < 0.5:
                corpus, not_read = gate_body(config_files, gate, instance_gate=value)
                written = {"target_one": "binary_sensor.demo_motion", "message_in": "instance-message-SYNTHETIC", gate: value}
                shown = oracle_dig({"use_blueprint": {"path": "demo/bp.yaml", "input": written}}, "use_blueprint", "input", gate)
            else:
                corpus, not_read = gate_body(config_files, gate, default_gate=value)
                written = {"target_one": {"name": "Target"}, gate: {"default": value}, "message_in": {"default": "hidden-default-SYNTHETIC"}}
                shown = oracle_dig({"blueprint": {"input": written}}, "blueprint", "input", gate, "default")
            if not (type(shown) is str and shown == value):
                self.assertEqual((corpus, not_read), (None, "blueprint_refused"), (gate, value))
                refused += 1
            elif not_read is None:
                message = corpus["actions"][0]["data"]["message"]
                expected = "instance-message-SYNTHETIC" if value == OPEN else "hidden-default-SYNTHETIC"
                self.assertEqual(message, expected, (gate, value))
                useful += 1
        self.assertGreater(useful, 50)
        self.assertGreater(refused, 50)

    def test_withheld_declarations_never_decide_substitution(self):
        # Q29 c and HAMCP-584 as a property: a generated section key (plain
        # or sensitive pool) with generated section and input declarations,
        # under both loaders. Where the oracle shows every present declaration
        # as written, the item follows Core's visibility. Where it does not,
        # the item is refused when Core's visibility would differ between the
        # withheld declarations holding and not (whatever they actually are),
        # and is read when it would not.
        rng = random.Random(3537)
        keys = [key for key in KEYS_PLAIN + KEYS_SENSITIVE if key not in ("message_in", "target_one", "mode_gate")]
        useful = refused = independent = 0
        for loader in LOADERS:
            _LOADER[0] = loader
            try:
                for _ in range(200):
                    section = rng.choice(keys)
                    section_visible = random_declaration(rng)
                    input_visible = random_declaration(rng)
                    kwargs = {"section": section, "section_visible": section_visible, "input_visible": input_visible}
                    inputs = decl_inputs(**kwargs)
                    declared = [path for path, value in (
                        ((section, "visible"), section_visible),
                        ((section, "input", "message_in", "visible"), input_visible),
                    ) if value is not UNSET]
                    outcome = decl_body(config_files, **kwargs)
                    if not all(shown_as_written(inputs, *path) for path in declared):
                        actual = {
                            "section": core_visible(section_visible),
                            "input": core_visible(input_visible),
                        }
                        withheld = [
                            kind for kind, path, value in (
                                ("section", (section, "visible"), section_visible),
                                ("input", (section, "input", "message_in", "visible"), input_visible),
                            )
                            if value is not UNSET and not shown_as_written(inputs, *path)
                        ]
                        outcomes = set()
                        for combination in range(2 ** len(withheld)):
                            forced = {kind: bool(combination >> i & 1) for i, kind in enumerate(withheld)}
                            outcomes.add({**actual, **forced}["section"] and {**actual, **forced}["input"])
                        if len(outcomes) > 1:
                            self.assertEqual(outcome, (None, "blueprint_refused"), kwargs)
                            refused += 1
                        else:
                            # What is shown does not depend on the withheld declarations.
                            corpus, not_read = outcome
                            self.assertIsNone(not_read, kwargs)
                            message = corpus["actions"][0]["data"]["message"]
                            self.assertIn(
                                message,
                                (INSTANCE_MESSAGE,) if outcomes == {True} else (HIDDEN_DEFAULT, None),
                                kwargs,
                            )
                            independent += 1
                        continue
                    visible = core_visible(section_visible) and core_visible(input_visible)
                    self.assertEqual(message_of(outcome), INSTANCE_MESSAGE if visible else HIDDEN_DEFAULT, kwargs)
                    useful += 1
            finally:
                _LOADER[0] = None
        self.assertGreater(useful, 80)
        self.assertGreater(refused, 40)
        self.assertGreater(independent, 20)

    def test_script_key_is_on_the_path(self):
        value = {"sequence": [{"data": {"password": "plain-pw-SYNTHETIC"}}]}
        self.assertEqual(
            corpus_of(config_files, value, ("password",)), None
        )
        self.assertEqual(
            corpus_of(config_files, {"x": "y"}, ("demo_script",)), {"x": "y"}
        )


# ---------------------------------------------------------------------------
# Loader differential: the iterative composer against PyYAML's own.


class _ReferenceLoader(yaml.SafeLoader):
    pass


def _ref_include(kind):
    return lambda loader, node: ("include", kind, loader.construct_scalar(node))


_ReferenceLoader.add_constructor("!secret", lambda l, n: config_files.SecretRef(l.construct_scalar(n)))
_ReferenceLoader.add_constructor("!env_var", lambda l, n: config_files.EnvRef(l.construct_scalar(n).split()[0]))
_ReferenceLoader.add_constructor("!input", lambda l, n: config_files.InputRef(l.construct_scalar(n)))
for _tag, _kind in (
    ("!include", "file"), ("!include_dir_list", "dir_list"), ("!include_dir_named", "dir_named"),
    ("!include_dir_merge_list", "dir_merge_list"), ("!include_dir_merge_named", "dir_merge_named"),
):
    _ReferenceLoader.add_constructor(_tag, _ref_include(_kind))


def normalize(value):
    if type(value) is config_files.IncludeRef:
        return ("include", value.kind, value.argument)
    if type(value) is dict:
        return {normalize(k): normalize(v) for k, v in value.items()}
    if type(value) is list:
        return [normalize(child) for child in value]
    return value


SCALARS = ["1", "-2", "1.5", "true", "on", "no", "null", "~", "2024-01-02", '"quoted text"', "plain text", "0x1f", "'single'", '""']
TAGGED = ["!secret demo_pw", "!env_var DEMO_VAR", "!env_var DEMO_VAR fallback", "!input motion", "!include a.yaml", "!include_dir_named dir", "!include_dir_merge_list d2"]


class _Emitter:
    def __init__(self, rng):
        self.rng = rng
        self.maps: list[str] = []
        self.anchors: list[str] = []
        self.count = 0

    def node(self, depth):
        rng = self.rng
        roll = rng.random()
        if self.anchors and roll < 0.1:
            return "*" + rng.choice(self.anchors)
        anchor = ""
        if rng.random() < 0.2:
            self.count += 1
            anchor = f"&a{self.count} "
        if depth < 6 and roll < 0.4:
            pairs = []
            if self.maps and rng.random() < 0.3:
                merged = rng.sample(self.maps, min(len(self.maps), rng.randint(1, 2)))
                pairs.append("<<: " + ("*" + merged[0] if len(merged) == 1 else "[" + ", ".join("*" + m for m in merged) + "]"))
            for index in range(rng.randint(0, 4)):
                pairs.append(f"k{rng.randint(0, 6)}: {self.node(depth + 1)}")
            text = anchor + "{" + ", ".join(pairs) + "}"
            if anchor:
                self.maps.append(anchor[1:-1])
        elif depth < 6 and roll < 0.6:
            text = anchor + "[" + ", ".join(self.node(depth + 1) for _ in range(rng.randint(0, 4))) + "]"
        elif roll < 0.75:
            text = anchor + rng.choice(TAGGED)
        else:
            text = anchor + rng.choice(SCALARS)
        if anchor:
            self.anchors.append(anchor[1:-1])
        return text


class LoaderDifferentialTests(unittest.TestCase):
    def test_generated_documents_load_like_pyyaml(self):
        rng = random.Random(2537)
        compared = 0
        for _ in range(600):
            text = "top: " + _Emitter(rng).node(0) + "\n"
            try:
                expected = normalize(yaml.load(text, Loader=_ReferenceLoader))
            except yaml.YAMLError:
                continue
            if config_files._has_cycle(ctx_for(config_files), expected):
                continue
            for loader in LOADERS:
                with self.subTest(text=text, loader=loader):
                    got = normalize(parse(config_files, text, loader or config_files._DEFAULT_LOADER_BASE))
                    self.assertEqual(got, expected)
            compared += 1
        self.assertGreater(compared, 400)

    def test_secret_and_merge_shapes(self):
        text = textwrap.dedent("""
            base: &base {a: 1, b: !secret demo_pw}
            over:
              <<: *base
              b: 2
            many:
              <<: [*base, {c: 3}]
            env: !env_var DEMO_VAR some default
            inc: !include_dir_merge_named sub
            """)
        for loader in LOADERS:
            got = normalize(parse(config_files, text, loader or config_files._DEFAULT_LOADER_BASE))
            self.assertEqual(got, {
                "base": {"a": 1, "b": config_files.SecretRef("demo_pw")},
                "over": {"a": 1, "b": 2},
                "many": {"a": 1, "b": config_files.SecretRef("demo_pw"), "c": 3},
                "env": config_files.EnvRef("DEMO_VAR"),
                "inc": ("include", "dir_merge_named", "sub"),
            })

    def test_empty_document_is_none(self):
        for loader in LOADERS:
            self.assertIsNone(parse(config_files, "", loader or config_files._DEFAULT_LOADER_BASE))
            self.assertIsNone(parse(config_files, "# only a comment\n", loader or config_files._DEFAULT_LOADER_BASE))


# ---------------------------------------------------------------------------
# Static guards on the module source.


class SourceGuardTests(unittest.TestCase):
    def test_no_environment_process_or_network_access(self):
        tree_ = ast.parse(MODULE_PATH.read_text())
        names = {node.id for node in ast.walk(tree_) if isinstance(node, ast.Name)}
        attrs = {node.attr for node in ast.walk(tree_) if isinstance(node, ast.Attribute)}
        imports = set()
        for node in ast.walk(tree_):
            if isinstance(node, ast.Import):
                imports.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                imports.add(node.module.split(".")[0])
        self.assertFalse({"environ", "getenv", "putenv", "environb", "system", "popen"} & attrs)
        self.assertFalse({"open", "eval", "exec", "compile", "__import__"} & names)
        # HAMCP-642: no asyncio name may appear. The adapter's thread hop is
        # the bulk pool's run_bulk since HAMCP-801/804 (pinned below).
        self.assertLessEqual(imports, {"__future__", "asyncio", "dataclasses", "fnmatch", "logging", "os", "re", "stat", "time", "typing", "yaml"})
        asyncio_attrs = {
            node.attr for node in ast.walk(tree_)
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
            and node.value.id == "asyncio"
        }
        self.assertEqual(asyncio_attrs, set())
        self.assertIn("run_bulk", names)

    def test_module_is_wired_only_into_search(self):
        # PR 2 (HAMCP-537) wires the read into ha_search: the tool binds
        # read_bodies with its secrets, the engine calls it, and configs maps
        # its result. Nothing else imports the module or names read_bodies.
        engineering = ROOT / "hass_mcp_engineering_beta/ha_mcp_engineering"
        importers, callers = set(), set()
        for path in engineering.rglob("*.py"):
            if path == MODULE_PATH:
                continue
            relative = path.relative_to(engineering).as_posix()
            for node in ast.walk(ast.parse(path.read_text())):
                if isinstance(node, ast.ImportFrom) and (
                        (node.module or "").endswith("config_files")
                        or any(alias.name == "config_files" for alias in node.names)):
                    importers.add(relative)
                elif isinstance(node, ast.Import) and any(
                        alias.name.endswith("config_files") for alias in node.names):
                    importers.add(relative)
                elif isinstance(node, (ast.Attribute, ast.Name)) and (
                        getattr(node, "attr", None) == "read_bodies"
                        or getattr(node, "id", None) == "read_bodies"):
                    callers.add(relative)
        # HAMCP-642: the native YAML reader adapter is also built by the
        # application root and consumed by the two reader-input modules
        # that name its provider id (reader factories only; read_bodies
        # stays search-only).
        # HAMCP-643: native_reads/options_reader.py borrows the bases and the
        # string screen only; it never calls read_bodies.
        self.assertEqual(importers, {
            "application.py", "dependency/yaml_sources.py",
            "native_reads/options_reader.py",
            "recorder_settings/projection.py",
            "search/configs.py", "search/engine.py", "tools/search.py",
            # HAMCP-642: the public ha_config_get_yaml tool reads one path
            # through the one reader (read_native_yaml_path); read_bodies
            # stays search-only.
            "tools/yaml_config.py",
            # HAMCP-640: the native dashboard provider reads a YAML-mode
            # dashboard's file through the one reader (read_native_yaml_file);
            # read_bodies stays search-only.
            "providers/core_dashboard.py",
            # HAMCP-676: list_helpers reads the YAML-defined helpers through
            # the reviewed native reader (read_native_yaml_path); read_bodies
            # stays search-only.
            "tools/native_reads.py",
            # HAMCP-686: get_blueprint reads one blueprint file through the
            # reviewed native reader (read_blueprint_source); read_bodies
            # stays search-only.
            "tools/compatibility.py"})
        self.assertEqual(callers, {"tools/search.py"})

    def test_closed_causes(self):
        source = MODULE_PATH.read_text()
        raised = set(__import__("re").findall(r'_(?:Skip|SourceFailed|ItemNotRead)\("([a-z_]+)"\)', source))
        self.assertLessEqual(raised, set(config_files.SOURCE_CAUSES) | set(config_files.ITEM_CAUSES))
        self.assertEqual(len(set(config_files.SOURCE_CAUSES)), len(config_files.SOURCE_CAUSES))
        self.assertTrue(set(config_files.FILE_CAUSES) <= set(config_files.SOURCE_CAUSES))


if __name__ == "__main__":
    unittest.main()
