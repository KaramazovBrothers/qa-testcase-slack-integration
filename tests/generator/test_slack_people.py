"""Pasting a Slack profile link must be enough to mention a person by name.

People copy a link out of Slack, not a member ID. Accepting the link, then
showing the display name while storing the ID, keeps the UI obvious without
weakening the API call (Slack only notifies on `<@U…>`).
"""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from fastapi.testclient import TestClient

from app import main, slack_people, storage
from tests.pg_support import EngineTestCase
from app.current_user import get_current_user_id
from app.mentions import extract_member_id, normalize_mentions

PROFILE_LINK = "https://hglobal.enterprise.slack.com/team/U04BNNL48KF"


class LinkParsingTests(unittest.TestCase):
    def test_profile_link_yields_the_member_id(self):
        self.assertEqual(extract_member_id(PROFILE_LINK), "U04BNNL48KF")

    def test_link_with_trailing_slash_and_query(self):
        self.assertEqual(extract_member_id(PROFILE_LINK + "/"), "U04BNNL48KF")
        self.assertEqual(extract_member_id(PROFILE_LINK + "?foo=1"), "U04BNNL48KF")

    def test_other_link_forms(self):
        self.assertEqual(extract_member_id("https://redcore.slack.com/team/U99/"), "U99")
        self.assertEqual(extract_member_id("<@U04BNNL48KF>"), "U04BNNL48KF")
        self.assertEqual(extract_member_id("<@U04BNNL48KF|ilyos>"), "U04BNNL48KF")
        self.assertEqual(extract_member_id("U04BNNL48KF"), "U04BNNL48KF")
        self.assertEqual(extract_member_id("@U04BNNL48KF"), "U04BNNL48KF")

    def test_enterprise_user_prefix_is_accepted(self):
        self.assertEqual(extract_member_id("W04BNNL48KF"), "W04BNNL48KF")

    def test_usernames_are_not_mistaken_for_ids(self):
        self.assertIsNone(extract_member_id("@ilyos.ismoilov"))
        self.assertIsNone(extract_member_id("ilyos"))
        self.assertIsNone(extract_member_id("@Ilyos Ismoilov"))

    def test_normalize_keeps_the_id_and_drops_duplicates(self):
        self.assertEqual(
            normalize_mentions([PROFILE_LINK, "U04BNNL48KF", "<@U04BNNL48KF>"]),
            ["U04BNNL48KF"],
        )

    def test_normalize_accepts_a_mixed_list(self):
        self.assertEqual(
            normalize_mentions([PROFILE_LINK, "@ilyos.ismoilov"]),
            ["U04BNNL48KF", "@ilyos.ismoilov"],
        )

    def test_unrelated_url_is_kept_as_text(self):
        # It cannot notify anyone, but rejecting it must not block saving.
        value = "https://example.com/not-a-profile"
        self.assertEqual(normalize_mentions([value]), [value])


class PeopleCacheTests(EngineTestCase):
    def setUp(self):
        super().setUp()
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        storage.initialize()

    def test_remember_then_read_from_cache(self):
        slack_people.remember("U1", "Ilyos Ismoilov")
        self.assertEqual(slack_people.cached("U1"), "Ilyos Ismoilov")
        self.assertFalse(slack_people.is_stale("U1"))

    def test_unknown_person_has_no_name(self):
        self.assertIsNone(slack_people.cached("U404"))
        # A hand-maintained entry never expires, and a missing one has nothing
        # to expire either.
        self.assertFalse(slack_people.is_stale("U404"))

    def test_remember_updates_an_existing_row(self):
        slack_people.remember("U1", "Old Name")
        slack_people.remember("U1", "New Name")
        self.assertEqual(slack_people.cached("U1"), "New Name")
        self.assertEqual(slack_people.all_cached(), {"U1": "New Name"})

    def test_stale_entry_is_refreshed(self):
        slack_people.remember("U1", "Old Name")
        with storage.connection() as db:
            db.execute(
                "UPDATE slack_people SET fetched_at='2000-01-01T00:00:00+00:00' WHERE slack_user_id=?",
                ("U1",),
            )
        self.assertTrue(slack_people.is_stale("U1"))


class DisplayNameTests(unittest.TestCase):
    def test_prefers_display_name_then_real_name(self):
        user = {
            "name": "ilyos",
            "real_name": "Ilyos Ismoilov",
            "profile": {"display_name": "Ilyos", "real_name": "Ilyos Ismoilov"},
        }
        self.assertEqual(slack_people.display_name(user), "Ilyos")

    def test_falls_back_to_real_name_without_display_name(self):
        user = {"name": "ilyos", "real_name": "Ilyos Ismoilov", "profile": {}}
        self.assertEqual(slack_people.display_name(user), "Ilyos Ismoilov")

    def test_falls_back_to_login_when_nothing_else_is_set(self):
        user = {"name": "ilyos", "profile": {}}
        self.assertEqual(slack_people.display_name(user), "ilyos")

    def test_empty_user_yields_empty_string(self):
        self.assertEqual(slack_people.display_name({}), "")


class ResolveTests(EngineTestCase):
    def setUp(self):
        super().setUp()
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        storage.initialize()

    async def test_slack_result_is_returned_and_cached(self):
        user = {"name": "ilyos", "profile": {"display_name": "Ilyos"}}
        with patch.object(slack_people, "fetch_user", AsyncMock(return_value=user)):
            name = await slack_people.resolve("token", "U1")
        self.assertEqual(name, "Ilyos")
        self.assertEqual(slack_people.cached("U1"), "Ilyos")

    async def test_failure_keeps_the_id_and_returns_no_name(self):
        with patch.object(slack_people, "fetch_user", AsyncMock(return_value=None)):
            name = await slack_people.resolve("token", "U1")
        self.assertIsNone(name)
        self.assertIsNone(slack_people.cached("U1"))

    async def test_missing_token_does_not_call_slack(self):
        fetcher = AsyncMock()
        with patch.object(slack_people, "fetch_user", fetcher):
            self.assertIsNone(await slack_people.resolve(None, "U1"))
        fetcher.assert_not_awaited()

    async def test_cached_name_is_used_without_a_call(self):
        slack_people.remember("U1", "Cached Person")
        fetcher = AsyncMock()
        with patch.object(slack_people, "fetch_user", fetcher):
            self.assertEqual(await slack_people.resolve("token", "U1"), "Cached Person")
        fetcher.assert_not_awaited()

    async def test_refresh_keeps_the_curated_name(self):
        """A name the user typed is never replaced by a Slack answer."""
        slack_people.remember("U1", "Old Name")
        user = {"name": "ilyos", "profile": {"display_name": "New Name"}}
        fetcher = AsyncMock(return_value=user)
        with patch.object(slack_people, "fetch_user", fetcher):
            self.assertEqual(await slack_people.resolve("token", "U1", refresh=True), "Old Name")

    async def test_refresh_fills_a_blank_name_from_slack(self):
        slack_people.remember("U1", "")
        user = {"name": "ilyos", "profile": {"display_name": "New Name"}}
        with patch.object(slack_people, "fetch_user", AsyncMock(return_value=user)):
            self.assertEqual(await slack_people.resolve("token", "U1", refresh=True), "New Name")

    async def test_fetch_user_survives_a_slack_error(self):
        response = httpx.Response(200, json={"ok": False, "error": "missing_scope"})
        with patch.object(httpx.AsyncClient, "get", AsyncMock(return_value=response)):
            self.assertIsNone(await slack_people.fetch_user("token", "U1"))

    async def test_fetch_user_survives_a_network_error(self):
        with patch.object(httpx.AsyncClient, "get", AsyncMock(side_effect=httpx.ConnectError("down"))):
            self.assertIsNone(await slack_people.fetch_user("token", "U1"))


class PeopleEndpointTests(EngineTestCase):
    def setUp(self):
        super().setUp()
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.enterContext(patch("app.local_access.LOCAL_HOSTS", {"127.0.0.1", "testclient"}))
        storage.initialize()
        self.client = self.enterContext(
            TestClient(main.app, base_url="http://127.0.0.1", raise_server_exceptions=False)
        )
        main.app.dependency_overrides[get_current_user_id] = lambda: storage.LOCAL_USER_ID
        self.addCleanup(main.app.dependency_overrides.clear)

    def test_link_is_resolved_to_id_and_name(self):
        user = {"name": "ilyos", "profile": {"display_name": "Ilyos Ismoilov"}}
        with patch.object(storage, "get_slack_token", return_value="token"), \
                patch.object(slack_people, "fetch_user", AsyncMock(return_value=user)):
            response = self.client.post("/api/slack/people", json={"entries": [PROFILE_LINK]})
        self.assertEqual(response.status_code, 200, response.text)
        people = response.json()["people"]
        self.assertEqual(people[0]["id"], "U04BNNL48KF")
        self.assertEqual(people[0]["name"], "Ilyos Ismoilov")
        self.assertEqual(people[0]["label"], "Ilyos Ismoilov")

    def test_no_token_still_returns_the_id(self):
        with patch.object(storage, "get_slack_token", return_value=None):
            response = self.client.post("/api/slack/people", json={"entries": [PROFILE_LINK]})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["people"][0]["label"], "U04BNNL48KF")

    def test_unknown_entry_is_kept_instead_of_failing(self):
        with patch.object(storage, "get_slack_token", return_value=None):
            response = self.client.post("/api/slack/people", json={"entries": ["@Dzmitryi Karaliou"]})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["people"][0]["id"], "@Dzmitryi Karaliou")

    def test_broadcast_is_still_rejected(self):
        with patch.object(storage, "get_slack_token", return_value=None):
            response = self.client.post("/api/slack/people", json={"entries": ["<!channel>"]})
        self.assertEqual(response.status_code, 400)

    def test_endpoint_is_not_reachable_through_the_tunnel(self):
        public = self.enterContext(
            TestClient(main.app, base_url="http://public.ngrok.app", raise_server_exceptions=False)
        )
        self.assertEqual(public.post("/api/slack/people", json={"entries": []}).status_code, 403)


class DirectoryTests(EngineTestCase):
    """The shared per-region directory behind the workspace chips."""

    def setUp(self):
        super().setUp()
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.enterContext(patch("app.local_access.LOCAL_HOSTS", {"127.0.0.1", "testclient"}))
        storage.initialize()
        self.client = self.enterContext(
            TestClient(main.app, base_url="http://127.0.0.1", raise_server_exceptions=False)
        )
        main.app.dependency_overrides[get_current_user_id] = lambda: storage.LOCAL_USER_ID
        self.addCleanup(main.app.dependency_overrides.clear)

    def test_blank_name_does_not_erase_a_known_one(self):
        """Filing an existing person under a second region keeps the name."""
        slack_people.remember("U1", "Ilyos Ismoilov", region="UZ")
        slack_people.remember("U1", "", region="TR")
        self.assertEqual(slack_people.cached("U1"), "Ilyos Ismoilov")
        self.assertEqual(slack_people.in_region("TR")[0]["name"], "Ilyos Ismoilov")

    def test_blank_name_does_not_make_a_fetched_entry_expire(self):
        slack_people.remember("U1", "Ilyos Ismoilov", region="UZ")
        slack_people.remember("U1", "", region="TR")
        self.assertFalse(slack_people.is_stale("U1"))

    def test_region_lookup_ignores_case_and_padding(self):
        slack_people.remember("U1", "Ilyos Ismoilov", region="UZ")
        self.assertEqual(len(slack_people.in_region(" uz ")), 1)

    def test_directory_renders_a_user_group_label(self):
        slack_people.remember("<!subteam^S09TG08HJ12>", "@testrs_cis", region="RU")
        response = self.client.get("/api/slack/people", params={"region": "RU"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(
            response.json()["names"],
            {"<!subteam^S09TG08HJ12>": "@testrs_cis"},
        )

    def test_unknown_region_is_rejected_instead_of_returning_nobody(self):
        response = self.client.get("/api/slack/people", params={"region": "ZZ"})
        self.assertEqual(response.status_code, 400, response.text)

    def test_region_with_a_slack_route_is_accepted_without_a_generator_option(self):
        """`CD` has a channel but no entry in the generator's dropdown."""
        from app import slack_routes

        with patch.object(slack_routes, "_load_routes", return_value={"CD": {"channel_id": "C1", "user_ids": []}}), \
                patch.object(main, "configured_regions", return_value={"CD"}):
            response = self.client.get("/api/slack/people", params={"region": "cd"})
        self.assertEqual(response.status_code, 200, response.text)

    def test_lower_case_region_is_accepted(self):
        slack_people.remember("U1", "Ilyos Ismoilov", region="UZ")
        response = self.client.get("/api/slack/people", params={"region": "uz"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["people"][0]["id"], "U1")


if __name__ == "__main__":
    unittest.main()
