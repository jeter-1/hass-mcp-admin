"""HAMCP-537 PR 2: guard mutants of the configuration files wiring (design
revision 3 section 9.4).

The reader's own guards (the secrets basenames, ``O_NOFOLLOW`` and the
``/proc/self/fd`` check, the deny floor, rule K, the alias cycle, the bounds
and the deadline, the blueprint fallback, the skipped-file counts and the
exception log) are mutated by ``GuardMutationTests`` in
``tests/test_hamcp537_config_files.py`` (PR 1). This check covers the guards
PR 2 adds or relies on where the reader meets native search:

- the tie of file items to loaded entities in ``search/configs.py``: the
  duplicate-id and alias-uniqueness checks, a shared id attribute or alias,
  an item that was not read, two items naming one entity, the registry
  platform and the loaded-entity check;
- a type whose configuration files read failed still body-matching, and its
  ``body_source_failed`` and ``body_not_read`` disclosures;
- a one-file refusal on an include or a directory include failing the whole
  type (D-3, in ``search/config_files.py``);
- the ``config_files_differ`` warning, the scene corpus rules and the
  registry name;
- the engine's reader call: only for an automation or script search, a
  raising or ill-typed reader failing closed;
- ``metadata["config_bodies"]`` always present, or emitted as a warning or a
  reason (D-5), and the audit summary;
- the runtime's secrets bound to the reader (design section 4.2);
- Row 25 and the gateway dropping the ``automations`` bucket name (M-3);
- an automation sub-call admitted again (D-7: no fallback).

"The filter sees the query" has no textual mutant: ``read_bodies`` takes no
query, and ``RuntimeSecretsTests`` pins the bound reader's arguments to the
known secrets alone.

Each mutant is one textual edit of one module, served by an in-memory import
hook (the files on disk are not changed). Each runs in a fresh interpreter,
which imports the mutated module through the hook and then runs the
mutant's suites, stopping at the first failing test, which the report names;
the mutant is killed when one test fails. ``EQUIVALENT`` holds an edit that
changes no observable outcome, with the reason; it is run and reported, not
required to fail.

Usage, from the repository root::

    python -I docs/evidence/hamcp537/wiring_mutation_check.py

Exit status 1 when a non-equivalent mutant survives, 2 when the baseline
fails, a child fails or an anchor is not found exactly once.
"""

from __future__ import annotations

import importlib
import importlib.abc
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import unittest

ROOT = Path(__file__).resolve().parents[3]
ENGINEERING = ROOT / "hass_mcp_engineering_beta/ha_mcp_engineering"
WIRING = "tests.test_hamcp537_wiring"
ENGINE = "tests.test_hamcp481_native_search_engine"
DIFFERENTIAL = "tests.test_hamcp537_differential"
READERS = "tests.test_hamcp501_search_subcall_readers"
CONFIG_FILES = "tests.test_hamcp537_config_files"
SUITES = (ENGINE, WIRING, DIFFERENTIAL, READERS, CONFIG_FILES)
# module key -> (module, file)
TARGETS = {
    "configs": ("ha_mcp_engineering.search.configs", ENGINEERING / "search/configs.py"),
    "engine": ("ha_mcp_engineering.search.engine", ENGINEERING / "search/engine.py"),
    "reply": ("ha_mcp_engineering.search.reply", ENGINEERING / "search/reply.py"),
    "subcalls": ("ha_mcp_engineering.search.subcalls", ENGINEERING / "search/subcalls.py"),
    "config_files": ("ha_mcp_engineering.search.config_files",
                     ENGINEERING / "search/config_files.py"),
    "tool": ("ha_mcp_engineering.tools.search", ENGINEERING / "tools/search.py"),
    "gateway": ("ha_mcp_engineering.providers.upstream_read_gateway",
                ENGINEERING / "providers/upstream_read_gateway.py"),
    "keys": ("ha_mcp_engineering.providers.upstream_reads_9_2_keys",
             ENGINEERING / "providers/upstream_reads_9_2_keys.py"),
}
SOURCES = {key: path.read_text(encoding="utf-8") for key, (_, path) in TARGETS.items()}
TIE = (ENGINE, DIFFERENTIAL, WIRING)
TOOL = (WIRING,)

# name -> (module key, original text, mutated text, suites in run order)
MUTANTS = {
    # The tie of file items to loaded entities (design section 3.9).
    "tie_two_items": (
        "configs", "            if len(items) == 1 and items[0].not_read is None:\n",
        "            if items[0].not_read is None:\n", TIE),
    "tie_not_read": (
        "configs", "            if len(items) == 1 and items[0].not_read is None:\n",
        "            if len(items) == 1:\n", TIE),
    "duplicate_id_tied": (
        "configs", "            if shown_ids[item.item_id] > 1:\n", "            if False:\n", TIE),
    "duplicate_alias_tied": (
        "configs", '        elif (item.id_state == "absent" and item.alias_state == "shown"\n'
        "              and shown_aliases[item.alias] == 1):\n",
        '        elif (item.id_state == "absent" and item.alias_state == "shown"):\n', TIE),
    "shared_alias_tied": (
        "configs", "            candidates = id_less.get(item.alias, ())\n            if len(candidates) == 1:\n",
        "            candidates = id_less.get(item.alias, ())\n            if candidates:\n", TIE),
    "shared_id_attribute_tied": (
        "configs", "            candidates = by_id_attribute.get(item.item_id, ())\n"
        "            if len(candidates) == 1:\n",
        "            candidates = by_id_attribute.get(item.item_id, ())\n            if candidates:\n", TIE),
    "automation_platform_unchecked": (
        "configs", 'if row["platform"] == "automation" and row["unique_id"]}', 'if row["unique_id"]}', TIE),
    "script_platform_unchecked": (
        "configs", 'if row["platform"] == "script" and row["unique_id"]}', 'if row["unique_id"]}', TIE),
    "unloaded_registry_entity_tied": (
        "configs", "                if entity_id in loaded_set:\n                    pairs.append((entity_id, item))\n"
        "                # A registry entity with no state",
        "                if True:\n                    pairs.append((entity_id, item))\n"
        "                # A registry entity with no state", TIE),
    "script_key_withheld_tied": (
        "configs", '        if item.key_state != "shown":\n            continue\n', "", TIE),
    "automation_differ_dropped": (
        "configs", "            else:\n                result.differ = True\n        elif",
        "            else:\n                pass\n        elif", TIE),
    "script_differ_dropped": (
        "configs", "        else:\n            result.differ = True\n    result.tie(pairs)\n    return result\n\n\n"
        "def _file_entities",
        "        else:\n            pass\n    result.tie(pairs)\n    return result\n\n\ndef _file_entities", TIE),
    "differ_not_merged": (
        "configs", "            differ = differ or (maps[search_type] is not None and maps[search_type].differ)\n",
        "", TIE),
    # A failed configuration files read (D-3, D-7, design section 3.10).
    "failed_read_body_matches": (
        "configs", '    read = files is not None and files.outcome == "read"\n',
        "    read = files is not None\n", TIE),
    "body_source_failed_undisclosed": (
        "configs", '        reasons.add("not_searched", search_type, "body_source_failed", None)\n',
        "        pass\n", TIE),
    "body_not_read_uncounted": (
        "configs", '        reasons.add("not_searched", search_type, "body_not_read", name_only)\n',
        '        reasons.add("not_searched", search_type, "body_not_read", 0)\n', TIE),
    "config_bodies_always": (
        "configs", "            config_bodies = config_bodies or read\n",
        "            config_bodies = True\n", (WIRING, ENGINE)),
    "audit_cause_dropped": (
        "configs", '    if files.cause is not None:\n        summary["cause"] = files.cause\n', "", TOOL),
    # The scene corpus (design section 3.8) and the registry name (3.9).
    "scene_platform_unchecked": (
        "configs", 'qualifies = (row["platform"] == "homeassistant") if row is not None else listed',
        "qualifies = True", TIE),
    "scene_malformed_kept": (
        "configs", "                malformed += 1\n            else:\n",
        "                malformed += 1\n            if True:\n", TIE),
    "registry_name_invalid_used": (
        "configs", "        if original_name is INVALID:\n"
        '            raise SearchError("source_unavailable", source="entity_registry")\n', "", TIE),
    # D-3: a one-file refusal skips that file, not the type.
    "include_refusal_fails_type": (
        "config_files", "        except _Skip as skip:\n            ctx.skip(skip.cause)\n"
        "            return SkippedRef(skip.cause)\n",
        "        except _Skip as skip:\n            raise _SourceFailed(skip.cause) from None\n",
        (WIRING, CONFIG_FILES)),
    "dir_include_refusal_fails_type": (
        "config_files", "            except _Skip as skip:\n                ctx.skip(skip.cause)\n"
        "                continue\n",
        "            except _Skip as skip:\n                raise _SourceFailed(skip.cause) from None\n",
        (WIRING, CONFIG_FILES)),
    # The engine's reader call.
    "reader_called_unrequested": (
        "engine", "            if any(search_type in config.search_types for search_type in configs.FILE_TYPES):\n"
        "                files = await _read_files(config_reader)\n",
        "            if True:\n                files = await _read_files(config_reader)\n", (WIRING, ENGINE)),
    "reader_exception_raised": (
        "engine", "    except Exception:  # noqa: BLE001 - fail closed; the reader logs its causes.\n"
        '        return _failed_files("internal")\n',
        "    except Exception:  # noqa: BLE001 - fail closed; the reader logs its causes.\n"
        "        raise\n", (WIRING, ENGINE)),
    "reader_type_unchecked": (
        "engine", "    if type(result) is not config_files.ConfigFilesResult:\n"
        '        return _failed_files("internal")\n', "", (WIRING, ENGINE)),
    "reader_on_the_event_loop": (
        "engine", "        result = await asyncio.to_thread(config_reader)\n",
        "        result = config_reader()\n", (WIRING, ENGINE)),
    "differ_warning_dropped": (
        "engine", "                warnings.append(WARNING_CONFIG_FILES_DIFFER)\n", "                pass\n",
        (ENGINE, WIRING)),
    "report_config_bodies_always": (
        "engine", 'report["config_bodies"] = config_outcome is not None and config_outcome.config_bodies',
        'report["config_bodies"] = True', (WIRING,)),
    "differ_warning_code_dropped": (
        "reply", '    WARNING_CONFIG_FILES_DIFFER: "config_files_differ",\n', "", (WIRING, ENGINE)),
    # D-5: the disclosure is metadata only, and only when a body was searched.
    "metadata_always": (
        "tool", '        if report.get("config_bodies") is True:\n'
        '            metadata["config_bodies"] = CONFIG_BODIES\n',
        '        if True:\n            metadata["config_bodies"] = CONFIG_BODIES\n', TOOL),
    "metadata_as_warning": (
        "tool", '            metadata["config_bodies"] = CONFIG_BODIES\n',
        '            metadata["config_bodies"] = CONFIG_BODIES\n'
        '            reply.setdefault("warnings", []).append(CONFIG_BODIES)\n', TOOL),
    "metadata_as_reason": (
        "tool", '            metadata["config_bodies"] = CONFIG_BODIES\n',
        '            metadata["config_bodies"] = CONFIG_BODIES\n'
        '            reply["partial_reasons"].append({"reason": CONFIG_BODIES})\n', TOOL),
    "audit_summary_dropped": (
        "tool", '            if "config_files" in report:\n', "            if False:\n", TOOL),
    # Design section 4.2: the runtime's secrets are bound to the reader.
    "reader_secrets_unbound": (
        "tool", "return functools.partial(config_files.read_bodies, known_secrets=self.known_secrets)",
        "return functools.partial(config_files.read_bodies, known_secrets=())", TOOL),
    "endpoint_secrets_dropped": (
        "tool", "                                *(endpoint.secret_values if endpoint else ()))\n",
        "                                )\n", TOOL),
    # M-3: a helper page carrying another bucket's rows is still refused.
    "row25_automations_dropped": (
        "keys", "'aliases', 'area', 'automations', 'config_has_more',", "'aliases', 'area', 'config_has_more',",
        (READERS,)),
    "page_buckets_automations_dropped": (
        "gateway", '_SEARCH_PAGE_BUCKETS = (\n    "entities", "automations",',
        '_SEARCH_PAGE_BUCKETS = (\n    "entities",', (READERS,)),
    # D-7: no automation sub-call remains to fall back to.
    "automation_subcall_admitted": (
        "subcalls", 'SUBCALL_TYPES = ("helper",)', 'SUBCALL_TYPES = ("helper", "automation")',
        (WIRING, READERS)),
}

EQUIVALENT: dict = {}

# A failing child's stderr is shown only with these lines removed.
_HIDDEN = re.compile(r"secret|token|bearer|password|https?:", re.IGNORECASE)


class _Mutant(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    """Serves one module from mutated source text; writes no bytecode."""

    def __init__(self, key: str, source: str) -> None:
        self.fullname, path = TARGETS[key]
        self.path = str(path)
        self.source = source

    def find_spec(self, fullname, path, target=None):
        if fullname != self.fullname:
            return None
        return importlib.util.spec_from_file_location(fullname, self.path, loader=self)

    def create_module(self, spec):
        return None

    def exec_module(self, module) -> None:
        exec(compile(self.source, self.path, "exec"), module.__dict__)


def child(name: str | None) -> int:
    """Run the suites, with ``name`` mutated; print one JSON line."""

    sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]
    sys.dont_write_bytecode = True
    finder = None
    suites = SUITES
    if name is not None:
        key, original, mutated, suites = {**MUTANTS, **EQUIVALENT}[name]
        finder = _Mutant(key, SOURCES[key].replace(original, mutated))
        sys.meta_path.insert(0, finder)
    modules = [importlib.import_module(suite) for suite in suites]
    if finder is not None:
        module = sys.modules[finder.fullname]
        if module.__spec__.loader is not finder:
            raise RuntimeError("mutant not loaded")
    result = unittest.TestResult()
    result.failfast = name is not None
    loader = unittest.TestLoader()
    unittest.TestSuite(loader.loadTestsFromModule(module) for module in modules).run(result)
    failing = result.failures + result.errors
    print(json.dumps({"failing": len(failing), "run": result.testsRun,
                      "first": failing[0][0].id() if failing else None}))
    return 0


def failures_for(name: str | None) -> tuple[int, int, str | None]:
    command = [sys.executable, "-I", __file__, "--child"] + ([name] if name else [])
    completed = subprocess.run(
        command, cwd=ROOT, capture_output=True, text=True, timeout=1800, env=dict(os.environ),
    )
    lines = [line for line in completed.stdout.splitlines() if line.startswith('{"failing"')]
    if completed.returncode != 0 or len(lines) != 1:
        print(f"{name}: child failed (exit {completed.returncode})", file=sys.stderr)
        shown = [line for line in completed.stderr[-4000:].splitlines() if not _HIDDEN.search(line)]
        print("\n".join(shown), file=sys.stderr)
        raise SystemExit(2)
    record = json.loads(lines[0])
    return record["failing"], record["run"], record["first"]


def main() -> int:
    for name, (key, original, _, _) in {**MUTANTS, **EQUIVALENT}.items():
        if SOURCES[key].count(original) != 1:
            print(f"{name}: anchor not found once", file=sys.stderr)
            return 2
    baseline, run, _ = failures_for(None)
    print(f"baseline: failing tests={baseline} of {run}")
    if baseline:
        return 2
    survivors = []
    for group, mutants in (("mutant", MUTANTS), ("equivalent", EQUIVALENT)):
        for name in mutants:
            started = time.monotonic()
            count, run, first = failures_for(name)
            killed = f"killed by {first} after {run} tests" if count else f"survived {run} tests"
            print(f"{group} {name}: {killed} ({time.monotonic() - started:.1f}s)", flush=True)
            if group == "mutant" and count == 0:
                survivors.append(name)
    print(f"mutants: {len(MUTANTS)}, equivalent: {len(EQUIVALENT)}")
    print("survivors: " + (", ".join(survivors) or "none"))
    return 1 if survivors else 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["--child"]:
        raise SystemExit(child(sys.argv[2] if len(sys.argv) > 2 else None))
    raise SystemExit(main())
