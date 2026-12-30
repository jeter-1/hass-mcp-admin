"""Record what the shipped read gateway answered for the 9.2.0 parity matrices.

HAMCP-652 deletes the read gateway. ``test_hamcp541_parity_matrix`` and
``test_hamcp592_parity_matrix`` compare the native reads with its replies, so
the replies are kept as a fixture, written by the code that shipped them:

    git clone --shared . .artifacts/rec
    git -C .artifacts/rec checkout --detach v2.4.2-beta.25
    python tests/support/record_hamcp652_delegated_replies.py .artifacts/rec

The two matrices run in that tree unchanged. This script only records, for each
delegated call they make, the tool, the arguments, a hash of the synthetic
upstream answer and the reply, plus the public input properties of each tool.
``timing`` differs from run to run and is dropped.
"""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import unittest

MODULES = ("test_hamcp541_parity_matrix", "test_hamcp592_parity_matrix")
TARGET = Path(__file__).resolve().parents[1] / "fixtures" / "hamcp652" / "delegated_replies_beta25.json"


def _load(source: Path):
    for path in (source, source / "tests", source / "hass_mcp_engineering_beta"):
        sys.path.insert(0, str(path))
    sys.dont_write_bytecode = True
    return [__import__(name) for name in MODULES]


def record(source: Path) -> dict:
    from delegated_replies import call_key

    matrices = _load(source)
    import test_hamcp319_device_projection as dp
    import test_hamcp319_parity_config as cfg
    import test_hamcp319_parity_entities as ent

    replies: dict[str, dict] = {}
    inputs: dict[str, dict] = {}

    def keep(name, arguments, upstream, reply, tools):
        reply = json.loads(json.dumps(reply))
        reply.pop("timing", None)
        row = {"tool": name, "arguments": json.loads(json.dumps(arguments)), "reply": reply}
        key = call_key(name, arguments, upstream)
        if replies.setdefault(key, row) != row:
            raise SystemExit(f"{name}: one call, two replies")
        inputs[name] = tools[name].parameters["properties"]

    def wrapped(original):
        async def call(self, name, arguments, *upstream):
            reply = await original(self, name, arguments, *upstream)
            keep(name, arguments, upstream[0] if upstream else None, reply,
                 self.gateway._registered_tool_registry.snapshot())
            return reply
        return call

    cfg._Base.call = wrapped(cfg._Base.call)
    ent.ParityBase.call = wrapped(ent.ParityBase.call)
    device_call = dp.Harness.call

    async def call_device(self, arguments, call_result=None, name=dp.DEVICE):
        reply, telemetry = await device_call(self, arguments, call_result, name)
        keep(name, arguments, call_result, reply, self.snapshot())
        return reply, telemetry

    dp.Harness.call = call_device
    suite = unittest.TestSuite(unittest.defaultTestLoader.loadTestsFromModule(one) for one in matrices)
    result = unittest.TextTestRunner(verbosity=0).run(suite)
    if not result.wasSuccessful() or result.skipped:
        raise SystemExit("the shipped matrices did not pass")
    commit = subprocess.run(["git", "-C", str(source), "rev-parse", "HEAD"],
                            check=True, capture_output=True, text=True).stdout.strip()
    return {
        "provenance": {"source_commit": commit, "source_version": "2.4.2-beta.25",
                       "generator": "tests/support/record_hamcp652_delegated_replies.py",
                       "tests_run": result.testsRun, "dropped": ["timing"]},
        "inputs": dict(sorted(inputs.items())),
        "replies": dict(sorted(replies.items(), key=lambda item: (item[1]["tool"], item[0]))),
    }


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    TARGET.write_text(json.dumps(record(Path(sys.argv[1]).resolve()), indent=1, ensure_ascii=False) + "\n",
                      encoding="utf-8")
