"""HAMCP-779, 761, 859 (S1): the panel over real holds.

The F3 holds are of a store that release beta.25 wrote; the typed holds are
made by the typed services over a made-up house. A hold key holds a target id
in lower case, so a page hides it, and what a decision is checked against
stays in the server. Every value is made up.
"""

from __future__ import annotations

from pathlib import Path
import re
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT / "tests"), str(ROOT)]

import httpx  # noqa: E402

from approval_identity_support import admin_verifier  # noqa: E402
from hamcp779_finder_corpus import ACCESS, GITHUB, GITHUB_FINE, PHRASE, SK  # noqa: E402
from hamcp779_stored_support import HEADERS, STORES, StoredCase, fields, files  # noqa: E402
import test_hamcp192_observing_fix as fan_support  # noqa: E402
import test_hamcp297_device_configuration as device_support  # noqa: E402
import test_typed_power as power_support  # noqa: E402

from ha_mcp_engineering import secret_set  # noqa: E402
from ha_mcp_engineering.approval_web import create_approval_application  # noqa: E402

OTHER = {**HEADERS, "X-Remote-User-Id": "ha-user-2"}
LATE, HELD = "Made9-Up-Target-Name", "ghp_Ab3dEf6hAb3dEf6hAb3dEf6h"
MARKED = "automation:[REDACTED"


class F3HoldPageTests(StoredCase):
    """Three stored holds whose target id holds a secret, and a plain one."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.configure((ACCESS, PHRASE))
        await self.open(STORES["held"])
        # A name that became a secret while the add-on ran. After a restart
        # its plan is refused, as in the release.
        secret_set.configure((ACCESS, PHRASE, LATE))
        self.children = {
            item["target"].removeprefix("automation:"): item
            for item in self.runtime.reconciliation_items()
        }
        self.secret_targets = {
            target for target in self.children
            if target == LATE or target.startswith(("ghp_", "sk-"))
        }
        self.assertEqual(len(self.secret_targets), 3, sorted(self.children))
        [self.plain] = [target for target in self.children if target == "ordinary_target"]

    async def show(self, target: str, client) -> tuple[str, dict[str, str]]:
        page = await client.get(f"/f3/{self.children[target]['child_id']}")
        self.assertEqual(page.status_code, 200, page.text[-600:])
        return page.text, fields(page.text)

    def runtime_row(self, target: str) -> dict:
        return self.runtime.children.runtime(self.children[target]["child_id"])

    async def decide(self, client, target: str, form: dict, action: str = "retain_hold"):
        child_id = self.children[target]["child_id"]
        return await client.post(f"/f3/{child_id}/reconcile", data={**form, "action": action})

    async def test_no_page_holds_the_target_or_the_key_in_any_case(self):
        async with self.panel() as client:
            for target in sorted(self.secret_targets):
                with self.subTest(target=target):
                    [token] = self.runtime_row(target)["selective_hold_tokens"]
                    self.assertEqual(token["key"], "automation:" + target.lower())
                    page, form = await self.show(target, client)
                    answers = [(await client.get("/f3")).text, page]
                    self.assertEqual(set(form), {
                        "csrf", "record_generation", "prepared_hash", "action",
                    })
                    done = await self.decide(client, target, form)
                    if target == LATE:
                        # A stored plan with a configured secret is refused.
                        self.assertEqual(done.status_code, 409)
                    else:
                        self.assertEqual(done.status_code, 200, done.text[-900:])
                        self.assertIn("hold_retained", done.text)
                    for text in (*answers, done.text):
                        self.assertNotIn(target.lower(), text.lower())
                    self.assertIn(MARKED, page)

    async def test_an_ordinary_key_is_shown_whole(self):
        async with self.panel() as client:
            page, _form = await self.show(self.plain, client)
        self.assertIn("automation:ordinary_target", page)
        self.assertNotIn("REDACTED", page)

    async def test_what_is_stored_keeps_the_true_key(self):
        before = files(self.store)
        rows = {target: self.runtime_row(target) for target in self.children}
        async with self.panel() as client:
            for target in self.children:
                await self.show(target, client)
            await client.get("/f3")
        self.assertEqual(files(self.store), before)
        self.assertEqual({target: self.runtime_row(target) for target in self.children}, rows)

    async def test_a_changed_hold_or_record_is_refused(self):
        target = HELD
        child_id = self.children[target]["child_id"]
        real = self.runtime.children.runtime

        def moved(asked: str) -> dict:
            row = real(asked)
            if asked == child_id:
                row = {**row, "selective_hold_tokens": [
                    {**token, "generation": token["generation"] + 1}
                    for token in row["selective_hold_tokens"]
                ]}
            return row

        async with self.panel() as client:
            _page, form = await self.show(target, client)
            before = files(self.store)
            with patch.object(self.runtime.children, "runtime", side_effect=moved):
                refused = await self.decide(client, target, form)
            self.assertEqual(refused.status_code, 409)
            self.assertNotIn(target.lower(), refused.text.lower())
            self.assertEqual(files(self.store), before)
            for name, value in (
                ("record_generation", str(int(form["record_generation"]) + 1)),
                ("prepared_hash", "0" * 64), ("csrf", "x" * 43),
            ):
                with self.subTest(changed=name):
                    _page, form = await self.show(target, client)
                    refused = await self.decide(client, target, {**form, name: value})
                    self.assertEqual(refused.status_code, 400)
                    # The token of that page is used up.
                    refused = await self.decide(client, target, form)
                    self.assertEqual(refused.status_code, 400)
            self.assertEqual(files(self.store), before)

    async def test_a_page_that_is_old_is_refused_and_a_new_one_decides(self):
        async with self.panel() as client:
            _page, first = await self.show(HELD, client)
            _page, second = await self.show(HELD, client)
            old = await self.decide(client, HELD, first)
            self.assertEqual(old.status_code, 400)
            # The refused form took the token with it: the page is opened again.
            self.assertEqual((await self.decide(client, HELD, second)).status_code, 400)
            _page, third = await self.show(HELD, client)
            done = await self.decide(client, HELD, third)
            self.assertEqual(done.status_code, 200, done.text[-900:])
            self.assertEqual((await self.decide(client, HELD, third)).status_code, 400)

    async def test_the_page_of_one_administrator_is_no_answer_of_another(self):
        before = files(self.store)
        async with self.panel() as client:
            _page, form = await self.show(self.plain, client)
            row = self.runtime_row(self.plain)
            path = f"/f3/{self.children[self.plain]['child_id']}/reconcile"
            given = {**form, "action": "retain_hold"}
            with patch.object(self.runtime, "reconcile_child") as asked:
                refused = await client.post(path, data=given, headers=OTHER)
            self.assertEqual(refused.status_code, 400)
            asked.assert_not_called()
            self.assertEqual(files(self.store), before)
            self.assertEqual(self.runtime_row(self.plain), row)
            # That administrator decides from an own page.
            page = await client.get(
                f"/f3/{self.children[self.plain]['child_id']}", headers=OTHER)
            given = {**fields(page.text), "action": "retain_hold"}
            done = await client.post(path, data=given, headers=OTHER)
            self.assertEqual(done.status_code, 200, done.text[-900:])

    async def test_the_runtime_gets_the_true_holds_once(self):
        given = []
        real = self.runtime.reconcile_child

        async def watched(**kwargs):
            given.append(kwargs)
            return await real(**kwargs)

        with patch.object(self.runtime, "reconcile_child", side_effect=watched):
            async with self.panel() as client:
                _page, form = await self.show(HELD, client)
                # A field of the page before this release is not read.
                form["hold_generation_binding"] = "automation:other:1"
                done = await self.decide(client, HELD, form)
                self.assertEqual(done.status_code, 200, done.text[-900:])
                await self.decide(client, HELD, form)
        [call] = given
        [token] = self.runtime_row(HELD)["selective_hold_tokens"]
        self.assertEqual(
            call["hold_generation_binding"], f"automation:{HELD.lower()}:{token['generation']}"
        )

    async def test_a_binding_longer_than_a_form_value_can_be_decided(self):
        child_id = self.children[HELD]["child_id"]
        real = self.runtime.children.runtime
        many = [
            {"key": f"automation:{'k' * 100}{number}", "generation": number, "mode": "exclusive"}
            for number in range(1, 40)
        ]

        def long(asked: str) -> dict:
            row = real(asked)
            return {**row, "selective_hold_tokens": many} if asked == child_id else row

        items = [
            {**item, "hold_tokens": many} if item["child_id"] == child_id else item
            for item in self.runtime.reconciliation_items()
        ]
        with patch.object(self.runtime.children, "runtime", side_effect=long), \
                patch.object(self.runtime, "reconciliation_items", return_value=items):
            async with self.panel() as client:
                _page, form = await self.show(HELD, client)
                done = await self.decide(client, HELD, form)
        self.assertEqual(done.status_code, 200, done.text[-900:])


class _TypedPages:
    """What the three typed kinds share."""

    kind = ""
    entity = ""

    def panel(self) -> httpx.AsyncClient:
        app = create_approval_application(
            object(), typed_services={self.kind: lambda: self.service},
            administrator_verifier=admin_verifier(),
        )
        client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=("172.30.32.2", 12345)),
            base_url="http://panel.invalid", headers=HEADERS,
        )
        self.addAsyncCleanup(client.aclose)
        return client

    def known(self, *values: str) -> None:
        self.addCleanup(secret_set.reset)
        secret_set.configure(values)

    def held(self, task_id: str) -> str:
        [item] = [item for item in self.service.hold_release_items() if item["task_id"] == task_id]
        return item["hold_binding"]

    async def show(self, client, task_id: str) -> tuple[str, dict[str, str]]:
        page = await client.get(f"/typed/{self.kind}/{task_id}")
        self.assertEqual(page.status_code, 200, page.text[-600:])
        return page.text, fields(page.text)

    @staticmethod
    def states(page: str) -> list[list[str]]:
        [table] = re.findall(
            r'<table class="typed-state-comparison">.*?<tbody>(.*?)</tbody>', page, re.S
        )
        return [
            [re.sub("<[^>]+>", "", cell) for cell in re.findall(r"<t[hd]>(.*?)</t[hd]>", row)]
            for row in re.findall("<tr>(.*?)</tr>", table, re.S)
        ]

    async def test_a_configured_entity_id_is_on_no_page(self):
        request = await self.held_task()
        binding = self.held(request.task_id)
        self.assertRegex(binding, rf"\A[a-z_]+:{re.escape(self.entity)}:\d+\Z")
        key, generation = binding.rsplit(":", 1)
        client = self.panel()
        # Without the setting the page shows it, key and generation.
        page, _form = await self.show(client, request.task_id)
        self.assertIn(f"<code>{binding}</code>", page)
        self.known(self.entity)
        listing = await client.get("/typed")
        page, form = await self.show(client, request.task_id)
        self.assertEqual(set(form), {"csrf", "record_generation", "prepared_hash"})
        self.assertIn(f"<code>{key.split(':')[0]}:[REDACTED:token]:{generation}</code>", page)
        done = await client.post(f"/typed/{self.kind}/{request.task_id}/release", data=form)
        self.assertEqual(done.status_code, 200, done.text[-900:])
        self.assertIn("hold_released", done.text)
        self.assertEqual(self.service.locks.records(), ())
        for text in (listing.text, page, done.text):
            self.assertNotIn(self.entity, text.lower())

    async def test_a_secret_with_capitals_is_hidden_in_the_lower_case_key(self):
        request = await self.held_task()
        kind, _entity, generation = self.held(request.task_id).split(":")
        self.known(self.entity.title())
        page, _form = await self.show(self.panel(), request.task_id)
        [hold] = re.findall("<th>Hold</th><td><code>(.*?)</code>", page)
        self.assertEqual(hold, f"{kind}:[REDACTED:token]:{generation}")

    async def test_a_hold_that_changed_after_the_page_is_refused(self):
        request = await self.held_task()
        client = self.panel()
        path = f"/typed/{self.kind}/{request.task_id}/release"
        real = self.service.hold_release_item
        for name, moved in (
            ("before the press", [1]), ("while the state is read", [2]),
        ):
            with self.subTest(changed=name):
                _page, form = await self.show(client, request.task_id)
                calls = []

                def item(*args, **kwargs):
                    calls.append(None)
                    found = real(*args, **kwargs)
                    if found is not None and len(calls) >= moved[0]:
                        key, generation = found["hold_binding"].rsplit(":", 1)
                        found = {**found, "hold_binding": f"{key}:{int(generation) + 1}"}
                    return found

                with patch.object(self.service, "hold_release_item", side_effect=item):
                    refused = await client.post(path, data=form)
                self.assertEqual(len(calls), moved[0])
                self.assertEqual(refused.status_code, 409, refused.text[-600:])
                self.assertIn("hold_release_stale", refused.text)
                self.assertEqual(len(self.service.locks.records()), 1)
        _page, form = await self.show(client, request.task_id)
        self.assertEqual((await client.post(path, data=form)).status_code, 200)

    async def test_a_second_page_makes_the_first_one_old(self):
        request = await self.held_task()
        client = self.panel()
        path = f"/typed/{self.kind}/{request.task_id}/release"
        _page, first = await self.show(client, request.task_id)
        _page, second = await self.show(client, request.task_id)
        self.assertEqual((await client.post(path, data=first)).status_code, 400)
        # One press uses the token up, also a refused one.
        self.assertEqual((await client.post(path, data=second)).status_code, 400)
        self.assertEqual(len(self.service.locks.records()), 1)


    async def test_the_page_of_one_administrator_is_no_answer_of_another(self):
        request = await self.held_task()
        client = self.panel()
        path = f"/typed/{self.kind}/{request.task_id}/release"
        _page, form = await self.show(client, request.task_id)
        # The real one behind it: a page that is taken wrongly gets its answer.
        with patch.object(
            self.service, "release_hold", wraps=self.service.release_hold,
        ) as asked:
            refused = await client.post(path, data=form, headers=OTHER)
        self.assertEqual(refused.status_code, 400)
        asked.assert_not_called()
        self.assertEqual(len(self.service.locks.records()), 1)
        # That administrator releases it from an own page.
        page = await client.get(f"/typed/{self.kind}/{request.task_id}", headers=OTHER)
        done = await client.post(path, data=fields(page.text), headers=OTHER)
        self.assertEqual(done.status_code, 200, done.text[-900:])
        self.assertEqual(self.service.locks.records(), ())


class FanHoldPageTests(_TypedPages, fan_support.ObservingFixture):
    kind, entity = "fan", "fan.synthetic"


class PowerHoldPageTests(_TypedPages, power_support.PowerTests):
    kind, entity = "power", "light.synthetic"

    async def held_task(self):
        self.transport.mode = "ack_only"
        request = self.request()
        await self.call(request)
        for _round in range(40):
            self.clock.value += fan_support.timedelta(seconds=30)
            await self.service.recover_once()
            if self.service.receipt(request.task_id)["terminal"]:
                break
        self.assertEqual(
            self.service.receipt(request.task_id)["terminal_outcome"], "manual_review_required"
        )
        return request


class DeviceConfigurationHoldPageTests(_TypedPages, device_support.DeviceConfigurationTests):
    kind, entity = "device_configuration", device_support.SELECT

    async def held_task(self, value="on", options=("previous", "on")):
        select = self.ha.entities[device_support.SELECT]
        select["attributes"]["options"] = list(options)
        self.ha.mode = "acknowledged only"
        request = self.request(value=value)
        await self.call(request)
        for _round in range(40):
            self.clock.value += fan_support.timedelta(seconds=30)
            await self.service.recover_once()
            if self.service.receipt(request.task_id)["terminal"]:
                break
        self.assertEqual(
            self.service.receipt(request.task_id)["terminal_outcome"], "manual_review_required"
        )
        return request

    async def test_an_option_that_is_a_secret_is_hidden_and_compared_as_it_is(self):
        select = self.ha.entities[device_support.SELECT]
        asked, other = GITHUB, GITHUB_FINE
        request = await self.held_task(asked, ("previous", asked, other, SK))
        client = self.panel()
        path = f"/typed/{self.kind}/{request.task_id}/release"
        for live, verdict in ((other, "DIFFERENT"), (SK, "DIFFERENT"), (asked, "same")):
            with self.subTest(verdict=verdict):
                select["state"] = live
                page, _form = await self.show(client, request.task_id)
                [row] = self.states(page)
                self.assertEqual(row, ["state", "[REDACTED:token]", "[REDACTED:token]", verdict])
        # The page showed two markers; the state behind one of them changed.
        select["state"] = other
        page, form = await self.show(client, request.task_id)
        select["state"] = SK
        refused = await client.post(path, data=form)
        self.assertEqual(refused.status_code, 409)
        self.assertIn("hold_release_state_changed", refused.text)
        self.assertEqual(len(self.service.locks.records()), 1)
        page, form = await self.show(client, request.task_id)
        done = await client.post(path, data=form)
        self.assertEqual(done.status_code, 200, done.text[-900:])
        self.assertEqual(self.states(done.text)[0][3], "DIFFERENT")
        for text in (page, refused.text, done.text):
            for secret in (asked, other, SK):
                self.assertNotIn(secret[:8], text)


# The borrowed fixtures bring their own tests; they run in their own modules.
for _case in (PowerHoldPageTests, DeviceConfigurationHoldPageTests):
    for _name in dir(_case):
        if _name.startswith("test_") and _name not in vars(_TypedPages) and _name not in vars(_case):
            setattr(_case, _name, None)
# A loop name left behind is a second name for the last class: it would load twice.
del _case, _name


if __name__ == "__main__":
    unittest.main()
