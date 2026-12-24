"""HAMCP-797 (A24, rule 4): exact beta.24 code opens the stores we leave.

A downgrade is supported only from a drained store. These tests run the shipped
v2.4.2-beta.24 source, taken from its commit, in its own process. From a drained
store it works as usual. From one that is not drained it must still start,
ignore the files it does not know, send nothing, and keep a lock longer, never
shorter. Going forward again then finishes every duty. One loss is known and is
why a decided release rules "drained" out: beta.24 finishes it without an entry.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from tests import test_hamcp797_downgrade_inventory as inventory
from tests import test_hamcp797_missing_plan_passes as missing
from tests import test_hamcp797_obligation_scan as scan
from tests import test_hamcp797_release_audit as releases
from tests import test_hamcp797_unpromoted_hold as unpromoted

from ha_mcp_engineering.health import compact_health

ROOT = Path(__file__).resolve().parents[1]
READER = ROOT / "tests/hamcp797_beta24_reader.py"
COMMIT = "713e6c03259868ab58eb477728c16462e6c64984"
HELD = [[unpromoted.KEY, True]]
STRAYS = {f"{'0' * 64}.json": b"not json", "cursor.json": b"not json either"}


def _available() -> bool:
    try:
        return not subprocess.run(
            ["git", "-C", str(ROOT), "cat-file", "-e", COMMIT + "^{commit}"],
            capture_output=True,
        ).returncode
    except OSError:
        return False


class _Shipped:
    """Runs the shipped beta.24 code on a copy of the store of a test."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        scratch = tempfile.TemporaryDirectory()
        cls.addClassCleanup(scratch.cleanup)
        cls.source = Path(scratch.name).resolve() / "beta24"
        archive = subprocess.run(
            ["git", "-C", str(ROOT), "archive", COMMIT], capture_output=True, check=True
        ).stdout
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            tar.extractall(cls.source, filter="data")

    def place(self):
        """Where the store of this test is, and its time."""

        return Path(self.temp.name), self.clock()

    def pass_hours(self, hours):
        self.clock.advance(hours=hours)

    def beta24(self, declaration, *hours, reload_again=False):
        """Beta.24 starts now, then sweeps after each number of hours."""

        root, now = self.place()
        store = root / "downgraded"
        store.mkdir()
        shutil.copytree(root / "plans", store / "plans")
        log = Path(self.service.audit.path)
        (store / "audit.jsonl").write_bytes(log.read_bytes() if log.exists() else b"")
        request = {
            "child_id": declaration["child_id"],
            "times": [
                (now + timedelta(hours=step)).isoformat() for step in (0, *hours)
            ],
            "reload_again": reload_again,
        }
        done = subprocess.run(
            [sys.executable, "-P", str(READER), str(self.source), str(store),
             json.dumps(request)],
            cwd=self.source,
            env={
                **os.environ,
                "PYTHONPATH": os.pathsep.join(
                    (str(self.source), str(self.source / "hass_mcp_engineering_beta"))
                ),
            },
            capture_output=True,
            text=True,
            timeout=300,
        )
        self.assertEqual(0, done.returncode, done.stderr[-3000:])
        (line,) = [i for i in done.stdout.splitlines() if i.startswith("RESULT ")]
        answer = json.loads(line.removeprefix("RESULT "))
        # The store goes back to the current code, at the time beta.24 stopped.
        shutil.rmtree(root / "plans")
        shutil.copytree(store / "plans", root / "plans")
        shutil.copyfile(store / "audit.jsonl", self.service.audit.path)
        shutil.rmtree(store)
        self.pass_hours(max((0, *hours)))
        self.assertTrue(answer["ready"], answer)
        self.assertEqual(0, answer["sends"])
        return answer


@unittest.skipUnless(_available(), "the beta.24 commit is not in this checkout")
class DowngradeTests(_Shipped, scan._Scan):
    def files(self):
        if not self.directory.exists():
            return {}
        return {
            path.name: path.read_bytes()
            for path in self.directory.iterdir()
            if path.is_file() and not path.name.startswith(".")
        }

    def add_strays(self):
        """Also files that no version could read."""

        self.directory.mkdir(exist_ok=True)
        for name, content in STRAYS.items():
            path = self.directory / name
            if not path.exists():
                path.write_bytes(content)
        return self.files()

    def remove_strays(self):
        for name, content in STRAYS.items():
            path = self.directory / name
            if path.exists() and path.read_bytes() == content:
                path.unlink()

    async def forward_again(self):
        self.remove_strays()
        self.restart()
        await self.runtime.recover_once("startup")
        for _ in range(4):
            self.clock.advance(hours=2)
            await self.runtime.recover_once("periodic")

    async def test_a_drained_store(self):
        self.lifecycle.mode = "success"
        plan = await self._grant(await self.reload())
        result = await self.service.apply(plan["plan_id"], plan["plan_hash"])
        (declaration,) = self.runtime.children.declarations_for_task(result["task_id"])
        await self.sweeps(2)
        self.assertEqual(0, self.undelivered(declaration))
        self.assertEqual([], self.rows())
        self.assertFalse(set(self.files()) - {scan.CURSOR})
        answer = self.beta24(declaration, 1, reload_again=True)
        self.assertEqual("succeeded_verified", answer["reload_state"])
        self.assertEqual([], answer["rows"])

    async def test_a_hold_that_waits_for_its_24_hours(self):
        declaration = await self.held()
        await self.sweeps(2)
        with self.subTest("the duty has its file"):
            self.assertIn(scan.name_of(declaration), self.files())
        before = self.add_strays()
        # Beta.24 knows no timed release: longer than 24 hours, never shorter.
        answer = self.beta24(declaration, 1, 23, 25, 26, reload_again=True)
        self.assertEqual(HELD, answer["rows"])
        self.assertEqual(1, answer["hold_tokens"])
        self.assertEqual("manual_review_required", answer["outcome"])
        self.assertEqual("failed_pre_dispatch", answer["reload_state"])
        self.assertEqual(before, self.files())
        await self.forward_again()
        with self.subTest("forward again: released once, with its entry"):
            self.assert_finished(declaration, releases.TIMED)

    async def test_an_audit_tail(self):
        (declaration,) = await self.tails(1)
        owed = self.undelivered(declaration)
        await self.unaudited_sweeps()
        with self.subTest("the duty has its file"):
            self.assertIn(scan.name_of(declaration), self.files())
        before = self.add_strays()
        answer = self.beta24(declaration, 1, 2)
        self.assertEqual("succeeded_verified", answer["outcome"])
        self.assertEqual([], answer["rows"])
        # Late, but not given up: beta.24 never moves past what it did not send.
        self.assertEqual(owed, answer["undelivered"])
        self.assertEqual(before, self.files())
        await self.forward_again()
        with self.subTest("forward again: delivered"):
            self.assertEqual(0, self.undelivered(declaration))

    async def unaudited_sweeps(self):
        with self.refusing():
            await self.sweeps(2)

    async def test_a_release_that_was_decided(self):
        """The known loss: this state must never be called drained."""

        for step in ("authority", "lock"):
            with self.subTest(step):
                await self.asyncTearDown()
                await self.asyncSetUp()
                declaration = await self.held()
                self.readback_verifies()
                await self.stopped(
                    ("after", step), lambda: self.release(self.runtime, declaration)
                )
                self.assertIsNotNone(
                    self.runtime.children.runtime(declaration["child_id"])[
                        "hold_release_authority"
                    ]
                )
                answer = self.beta24(declaration, 1)
                self.assertEqual([], answer["rows"])
                self.assertFalse(answer["authority"])
                self.assertEqual(0, answer["hold_tokens"])
                self.assertEqual([], self.reasons())


class _LastingHold(inventory._Inventory, missing._MissingPlan):
    """A verified change whose plan is gone: Codex R3-C04."""

    async def lasting(self):
        child_id, path = await self.finished_script()
        path.unlink()
        await self.recover()
        self.assert_held(child_id)
        return child_id

    async def assert_kept(self, child_id):
        self.assert_held(child_id)
        self.assertEqual(
            "succeeded_verified", self.runtime.children.get(child_id).normalized_outcome
        )
        found = await self.inventory()
        self.assertEqual("drained", found["status"], found)
        self.assertFalse(any(found["pending"].values()), found)
        self.assertEqual(1, found["permanent_holds"])
        f3 = compact_health(await self.health())["governance"]["f3"]
        self.assertEqual(found["status"], f3[inventory.BLOCK]["status"])
        self.assertEqual(1, f3[inventory.BLOCK]["permanent_holds"])


class LastingHoldRuleTests(_LastingHold):
    async def test_only_the_complete_hold_of_a_lost_plan_is_lasting(self):
        child_id = await self.lasting()
        await self.assert_kept(child_id)
        children = self.runtime.children
        declaration, runtime = children.declaration(child_id), children.runtime(child_id)
        record = children.get(child_id)

        def kinds(runtime=runtime, *, more=(), **changes):
            held = self.runtime.locks.records()
            rows = [replace(item, **changes) for item in held]
            rows += [replace(item, key=key, conflict_hold=False)
                     for item in held for key in more]
            tokens = [{**item, "key": key}
                      for item in record.lock_tokens for key in more]
            return self.runtime._finished_child_duties(
                declaration,
                replace(record, lock_tokens=[*record.lock_tokens, *tokens]),
                runtime,
                rows,
                rows,
                now=self.clock[0],
            )

        cleanup = {"finished_lock_cleanup"}
        self.assertEqual(set(), kinds())
        self.assertEqual(cleanup, kinds(conflict_hold=False))
        self.assertEqual(cleanup, kinds({**runtime, "selective_hold_tokens": []}))
        self.assertEqual(cleanup, kinds(owner_id="runtime-" + "0" * 32))
        # The child's own ordinary row of a key outside its hold still waits.
        self.assertEqual(cleanup, kinds(more=("synthetic:not-declared",)))
        with patch.object(self.runtime, "_proven_missing", return_value=frozenset()):
            self.assertEqual(cleanup, kinds())


@unittest.skipUnless(_available(), "the beta.24 commit is not in this checkout")
class LastingHoldTests(_Shipped, _LastingHold):
    """The shipped beta.24 keeps that hold, so it does not block a downgrade."""

    KEPT = [[missing._MissingPlan.SCRIPT_KEY, True]]

    def place(self):
        return self.root, self.clock[0]

    def pass_hours(self, hours):
        self.clock[0] += timedelta(hours=hours)

    async def test_beta24_keeps_the_hold_of_a_verified_child(self):
        child_id = await self.lasting()
        declaration = self.runtime.children.declaration(child_id)
        answer = self.beta24(declaration, 1, 23, 25, 49)
        with self.subTest("beta.24 keeps the row and its tokens"):
            self.assertEqual(self.KEPT, answer["rows"])
            self.assertEqual(1, answer["hold_tokens"])
            self.assertFalse(answer["authority"])
            self.assertEqual("succeeded_verified", answer["outcome"])
        with self.subTest("forward again"):
            self._compose()
            await self.recover("startup")
            await self.recover()
            await self.assert_kept(child_id)


if __name__ == "__main__":
    unittest.main()
