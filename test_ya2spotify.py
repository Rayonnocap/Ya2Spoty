import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from yandex_music import Client

import ya2spotify as app
from matching import choose_track, search_track
from services import REDIRECT_URI, Spotify, export_likes, spotify_auth, yandex_client

SONG = {"yandex_id": "1", "title": "Свет", "artists": ["Ёлка"], "duration_ms": 180000}
URI = "spotify:track:" + "a" * 22
TRACK = {**SONG, "artists": ["елка"], "uri": URI, "duration_ms": 181000}
CODE = "USABC2300001"


class TransferTests(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.multiple(
            app, PLAN=folder / "plan.json", LIKES=folder / "yandex.json",
            MATCHES=folder / "matches.json", UNMATCHED=folder / "unmatched.json", SENT=folder / "sent.json",
        ))
        self.enterContext(redirect_stdout(io.StringIO()))

    def test_export_preserves_order_and_missing_likes(self):
        client = Client("test")
        client.account_uid = 1
        likes = [{"id": str(i), "albumId": "4", "timestamp": "2026-07-01"} for i in range(101)]
        with patch.object(client._request, "get") as get, patch.object(client._request, "post") as post:
            get.return_value = {"library": {"uid": 1, "revision": 8, "tracks": likes}}
            post.side_effect = [[{"id": 2, "title": "Два"},
                                 {"id": 0, "title": "Свет", "durationMs": 180000,
                                  "artists": [{"name": "Ёлка"}], "isrc": CODE}], []]
            tracks = export_likes(client)
        self.assertEqual(post.call_count, 2)
        self.assertEqual(post.call_args_list[0].args[1]["track-ids"][0], "0:4")
        self.assertEqual(len(tracks), 101)
        self.assertEqual(tracks[0]["artists"], SONG["artists"])
        self.assertEqual(tracks[0]["duration_ms"], 180000)
        self.assertEqual(tracks[0]["isrc"], CODE)
        self.assertIsNone(tracks[1]["title"])
        self.assertEqual(tracks[2]["title"], "Два")

    @patch.dict("os.environ", {"YANDEX_MUSIC_TOKEN": ""})
    def test_device_login(self):
        client = Client()
        url = "https://example.org/activate"
        with patch("services.Client", return_value=client), patch("webbrowser.open") as browser, \
                patch.object(client._request, "post") as post, patch.object(client, "account_status"):
            post.side_effect = [
                {"device_code": "device", "user_code": "123", "verification_url": url,
                 "expires_in": 300, "interval": 1},
                {"access_token": "test-token", "token_type": "bearer",
                 "expires_in": 3600, "refresh_token": "test-refresh"},
            ]
            self.assertEqual(yandex_client().token, "test-token")
            browser.assert_called_once_with(url)
            self.assertEqual(post.call_args.args[1]["code"], "device")

    @patch.dict("os.environ", {"SPOTIFY_CLIENT_ID": "test-client"})
    def test_spotify_login(self):
        auth = spotify_auth(False)
        params = parse_qs(urlsplit(auth.get_authorize_url()).query)
        self.assertEqual(params["redirect_uri"], [REDIRECT_URI])
        self.assertEqual(params["state"], [auth.state])
        self.assertEqual(params["code_challenge_method"], ["S256"])
        with patch.object(auth._session, "post") as post:
            post.return_value.json.return_value = {
                "access_token": "test-token", "refresh_token": "test-refresh",
                "expires_in": 3600, "scope": "user-library-read",
            }
            auth.get_access_token(code="example")
            self.assertEqual(auth.get_access_token(), "test-token")
            self.assertEqual(post.call_count, 1)
            self.assertIn("code_verifier", post.call_args.kwargs["data"])
            self.assertNotIn("client_secret", post.call_args.kwargs["data"])

    def test_isrc_and_uncertain_matches(self):
        source = {**SONG, "isrc": CODE}
        search = Mock(return_value=[{**TRACK, "isrc": CODE, "title": "Light"}])
        self.assertEqual(search_track(source, search)[0], "ready")
        search.assert_called_once_with("isrc:" + CODE)
        for changes in ({"duration_ms": 190000}, {"duration_ms": None}):
            self.assertEqual(search_track(SONG, lambda q: [{**TRACK, **changes}])[0], "review")
        self.assertEqual(search_track(SONG, lambda q: [TRACK, {**TRACK, "uri": "other"}])[1], TRACK)
        self.assertEqual(search_track(source, lambda q: [{**TRACK, "isrc": "USABC2300002"}])[0],
                         "ready")

    def test_plan_and_safe_repeat(self):
        tracks = [SONG, SONG, {**SONG, "yandex_id": "2", "title": "Луна"},
                  {**SONG, "yandex_id": "3", "title": "Ветер"},
                  {**SONG, "yandex_id": "4", "title": "Лес"},
                  {**SONG, "yandex_id": "5", "title": None}]
        app.save(app.LIKES, tracks)
        spotify = Mock(spec=Spotify, account="user")
        spotify.saved_uris.return_value = {"another"}
        spotify.search.side_effect = [[TRACK], [{**TRACK, "title": "Луна", "uri": "another"}],
                                      [{**TRACK, "duration_ms": 184000}], []]
        app.build_plan(spotify, tracks)
        spotify.add_missing.assert_not_called()
        self.assertEqual(spotify.search.call_count, 4)
        rows = app.load(app.PLAN)["results"]
        self.assertEqual([r["status"] for r in rows],
                         ["ready", "duplicate", "saved", "review", "not_found", "unavailable"])
        self.assertEqual(app.load(app.UNMATCHED)["not_found"][0]["source"], tracks[4])
        with patch.object(app, "Spotify", return_value=spotify):
            spotify.account = "other"
            with self.assertRaises(RuntimeError):
                app.apply_plan()
            spotify.add_missing.assert_not_called()
            spotify.account = "user"
            spotify.add_missing.return_value = 1
            app.apply_plan()
            spotify.add_missing.assert_called_once_with([URI])
            spotify.saved_uris.return_value = {URI, "another"}
            app.build_plan(spotify, tracks)
            self.assertEqual(spotify.search.call_count, 4)
            app.apply_plan()
            spotify.add_missing.assert_called_once_with([URI])

    def test_resume_after_interruption(self):
        spotify = Mock(account="user")
        spotify.saved_uris.return_value = set()
        spotify.search.side_effect = [[TRACK], RuntimeError("429"), []]
        tracks = [SONG, {**SONG, "yandex_id": "2", "title": "Другая"}]
        with self.assertRaises(RuntimeError):
            app.build_plan(spotify, tracks)
        with self.assertRaises(RuntimeError):
            app.apply_plan()
        app.build_plan(spotify, tracks)
        self.assertTrue(app.load(app.PLAN)["complete"])
        self.assertEqual(spotify.search.call_count, 3)

    def test_partial_review_is_offline_and_cannot_enable_apply(self):
        songs = [SONG, {**SONG, "yandex_id": "2", "title": "Другая"}]
        app.save(app.LIKES, songs)
        spotify = Mock(spec=Spotify, account="user")
        spotify.saved_uris.return_value = set()
        alternative = {**TRACK, "uri": "spotify:track:" + "b" * 22, "duration_ms": 184000}
        spotify.search.side_effect = [[{**TRACK, "duration_ms": 183000}, alternative], RuntimeError("429"), []]
        with self.assertRaises(RuntimeError):
            app.build_plan(spotify, songs)
        # Прерванный план прошлой версии ещё не содержал общего числа треков.
        partial = app.load(app.PLAN)
        partial.pop("total")
        app.save(app.PLAN, partial)
        with patch.object(app, "Spotify") as login, patch("builtins.input", return_value="2"):
            with redirect_stdout(io.StringIO()) as output:
                app.review_plan(choose=True)
            self.assertIn("1 из 2", output.getvalue())
            self.assertNotIn("К добавлению", output.getvalue())
            with self.assertRaises(RuntimeError):
                app.apply_plan()
            login.assert_not_called()
        self.assertFalse(app.load(app.PLAN)["complete"])
        app.build_plan(spotify, songs)
        self.assertEqual(spotify.search.call_count, 3)
        self.assertEqual(app.checked_plan()["results"][0]["spotify"], alternative)
        spotify.saved_uris.assert_called_once_with([alternative["uri"]])

    def test_library_check_and_write_batches(self):
        spotify = Spotify.__new__(Spotify)
        uris = [f"spotify:track:{i:022d}" for i in range(41)]
        spotify.request = Mock(side_effect=[
            [False] * 40, [True],
            [True] + [False] * 39, None, [False], None,
            [True] * 40, [True],
        ])
        self.assertEqual(spotify.saved_uris(uris), {uris[-1]})
        self.assertEqual(spotify.add_missing(uris + [uris[0]]), 40)
        self.assertEqual(spotify.add_missing(uris), 0)
        calls = spotify.request.call_args_list
        self.assertEqual(len(calls), 8)
        self.assertEqual(calls[0].args, ("GET", "me/library/contains"))
        self.assertEqual(calls[0].kwargs["uris"], ",".join(uris[:40]))
        self.assertEqual(calls[1].kwargs["uris"], uris[40])
        self.assertEqual(calls[2].args, ("GET", "me/library/contains"))
        self.assertEqual(calls[3].args, ("PUT", "me/library"))
        self.assertEqual(calls[3].kwargs["uris"], ",".join(uris[1:40]))
        self.assertEqual(calls[5].kwargs["uris"], uris[40])

    def test_fast_mode_preserves_api_order_and_only_puts(self):
        songs = [{**SONG, "isrc": CODE}, {**SONG, "title": "Другая", "yandex_id": "2"}]
        app.save(app.LIKES, songs)
        first = {**TRACK, "title": "Альбом", "explicit": False}
        explicit = {**TRACK, "title": "Ремикс", "uri": "spotify:track:" + "b" * 22, "explicit": True}
        exact = {**TRACK, "uri": "spotify:track:" + "c" * 22, "explicit": True, "isrc": CODE}
        spotify = Spotify.__new__(Spotify)
        spotify.account = "user"
        spotify.search = Mock(side_effect=[[first, explicit, exact], [first, TRACK]])
        spotify.request = Mock()
        with patch.object(app, "Spotify", return_value=spotify):
            with patch("sys.argv", ["ya2spotify", "plan", "--pohui"]):
                app.main()
            spotify.request.assert_not_called()
            self.assertEqual(spotify.search.call_count, 2)
            self.assertEqual(spotify.search.call_args_list[0].args[0], "track:Свет artist:Ёлка")
            self.assertEqual(app.checked_plan()["results"][0]["spotify"], exact)
            # Повторный план из кэша не меняет порядок выдачи.
            app.build_plan(spotify, songs, pohui=True)
            with patch("sys.argv", ["ya2spotify", "apply", "--pohui"]):
                app.main()
        spotify.request.assert_called_once_with("PUT", "me/library", uris=explicit["uri"] + "," + URI)
        self.assertEqual(spotify.search.call_count, 2)

    def test_fast_partial_preview_ready_only_and_account_guard(self):
        songs = [SONG, {**SONG, "title": "Другая", "yandex_id": "2"}]
        app.save(app.LIKES, songs)
        rows = [{"source": SONG, "status": "ready", "spotify": TRACK},
                {"source": songs[1], "status": "review",
                 "spotify": {**TRACK, "uri": "spotify:track:" + "b" * 22}}]
        app.save(app.PLAN, {"account": "user", "complete": False, "results": rows})
        with patch.object(app, "Spotify") as login:
            app.apply_fast(dry_run=True)
            login.assert_not_called()
            self.assertFalse(app.SENT.exists())
            spotify = login.return_value
            spotify.account = "other"
            with self.assertRaises(RuntimeError):
                app.apply_fast()
            spotify.save_batch.assert_not_called()
            spotify.account = "user"
            app.apply_fast(ready_only=True)
            spotify.save_batch.assert_called_once_with([URI])
            with self.assertRaises(RuntimeError):
                app.apply_plan()
            self.assertFalse(app.load(app.PLAN)["complete"])

    def test_fast_mode_resume_after_rate_limit(self):
        uris = [f"spotify:track:{i:022d}" for i in range(41)]
        rows = [{"source": {**SONG, "yandex_id": str(i)}, "status": "ready",
                 "spotify": {**TRACK, "uri": uri}} for i, uri in enumerate(uris + [uris[0]])]
        app.save(app.PLAN, {"account": "user", "complete": False, "results": rows})
        app.save(app.LIKES, [r["source"] for r in rows])
        spotify = Mock(spec=Spotify, account="user")
        spotify.save_batch.side_effect = [None, RuntimeError("429"), None]
        with patch.object(app, "Spotify", return_value=spotify) as login:
            with self.assertRaisesRegex(RuntimeError, "429"):
                app.apply_fast()
            self.assertEqual(app.load(app.SENT)["user"], uris[:40])
            app.apply_fast(limit=1)
            spotify.save_batch.assert_called_with([uris[-1]])
            app.apply_fast()
            self.assertEqual(login.call_count, 2)
        self.assertEqual(spotify.save_batch.call_count, 3)
        spotify.saved_uris.assert_not_called()
        spotify.search.assert_not_called()

    def test_forced_transfer_removes_only_accepted_skips_from_report(self):
        songs = [SONG, {**SONG, "yandex_id": "2"}]
        app.save(app.LIKES, songs)
        spotify = Mock(spec=Spotify, account="user")
        spotify.search.side_effect = [[{**TRACK, "duration_ms": 182000}], []]
        app.build_plan(spotify, songs)
        report_path = app.PLAN.with_name("not_added.json")
        with patch.object(app, "Spotify", return_value=spotify):
            app.apply_fast(dry_run=True)
            self.assertEqual(app.load(report_path)["count"], 2)
            app.apply_fast()
        spotify.save_batch.assert_called_once_with([URI])
        self.assertEqual(app.load(report_path)["reasons"], {"not_found": 1})
        self.assertEqual(app.checked_plan()["results"][0]["status"], "saved")

    def test_cache_survives_reordering_and_rechecks_likes(self):
        spotify = Mock(spec=Spotify, account="user")
        spotify.saved_uris.return_value = {URI}
        spotify.search.side_effect = [[TRACK], [], [TRACK], [TRACK]]
        app.build_plan(spotify, [SONG])
        self.assertEqual(app.load(app.PLAN)["results"][0]["status"], "saved")
        spotify.saved_uris.return_value = set()
        tracks = [{**SONG, "yandex_id": "2", "title": "Новая"}, {**SONG, "liked_at": "today"}]
        app.build_plan(spotify, tracks)
        self.assertEqual(spotify.search.call_count, 2)
        self.assertEqual(app.load(app.PLAN)["results"][1]["status"], "ready")
        app.build_plan(spotify, [{**SONG, "version": "live"}])
        self.assertEqual(spotify.search.call_count, 3)
        spotify.account = "other"
        app.build_plan(spotify, [SONG])
        self.assertEqual(spotify.search.call_count, 4)

    def test_import_only_ready_from_old_plan(self):
        other = {**SONG, "yandex_id": "2", "title": "Другая"}
        rows = [{"status": "ready", "source": SONG, "spotify": TRACK},
                {"status": "review", "source": other, "spotify": TRACK}]
        app.save(app.PLAN, {"account": "user", "complete": True, "results": rows})
        spotify = Mock(spec=Spotify, account="user")
        spotify.saved_uris.return_value = {URI}
        spotify.search.return_value = []
        app.build_plan(spotify, [SONG, other])
        spotify.search.assert_called_once_with("track:Другая artist:Ёлка")
        self.assertEqual([r["status"] for r in app.load(app.PLAN)["results"]],
                         ["saved", "not_found"])

    def test_review_selection_persists_even_with_refresh(self):
        spotify = Mock(spec=Spotify, account="user")
        variant = {**TRACK, "uri": "spotify:track:" + "b" * 22, "duration_ms": 184000}
        spotify.search.return_value = [{**TRACK, "duration_ms": 183000}, variant]
        spotify.saved_uris.return_value = set()
        app.save(app.LIKES, [SONG])
        app.build_plan(spotify, [SONG])
        app.build_plan(spotify, [SONG])
        self.assertEqual(spotify.search.call_count, 1)
        app.build_plan(spotify, [SONG], retry_unmatched=True)
        with patch("builtins.input", return_value="2"):
            app.review_plan(choose=True)
        self.assertEqual(app.load(app.UNMATCHED)["review"], [])
        app.build_plan(spotify, [SONG], refresh=True)
        self.assertEqual(spotify.search.call_count, 2)
        spotify.saved_uris.assert_called_once_with([variant["uri"]])
        self.assertEqual(app.load(app.PLAN)["results"][0]["spotify"], variant)

    def test_saved_alternate_release(self):
        spotify = Mock(spec=Spotify, account="user")
        other_uri = "spotify:track:" + "b" * 22
        spotify.search.return_value = [{**TRACK, "isrc": CODE},
                                       {**TRACK, "isrc": CODE, "uri": other_uri}]
        spotify.saved_uris.return_value = {other_uri}
        app.build_plan(spotify, [SONG])
        spotify.saved_uris.assert_called_once_with([URI, other_uri])
        row = app.load(app.PLAN)["results"][0]
        self.assertEqual(row["status"], "saved")
        self.assertEqual(row["spotify"]["uri"], other_uri)

    def test_fail_closed_and_retry_library_check(self):
        spotify = Spotify.__new__(Spotify)
        spotify.account = "user"
        spotify.search = Mock(return_value=[TRACK])
        spotify.request = Mock(side_effect=[[], [False], ["false"]])
        with self.assertRaises(RuntimeError):
            app.build_plan(spotify, [SONG])
        self.assertFalse(app.load(app.PLAN)["complete"])
        app.build_plan(spotify, [SONG])
        self.assertEqual(spotify.search.call_count, 1)
        with self.assertRaises(RuntimeError):
            spotify.add_missing([URI])
        self.assertTrue(all(c.args[0] == "GET" for c in spotify.request.call_args_list))

    def test_different_titles_and_latin_diacritics(self):
        source = {**SONG, "artists": ["Test Artist"], "title": "Rain Before Snow"}
        other = {**TRACK, "artists": ["Test Artist"], "title": "Snow Before Rain"}
        self.assertEqual(search_track(source, lambda _: [other])[0], "ready")
        self.assertEqual(search_track(source, lambda _: [{**other, "duration_ms": 186000}])[0], "review")
        plain = {**SONG, "artists": ["Sky-7"]}
        self.assertEqual(search_track(plain, lambda _: [{**TRACK, "artists": ["SKŸ-7"]}])[0],
                         "ready")

    def test_explicit_and_nearest_edition_within_tolerance(self):
        edited = {**TRACK, "explicit": False, "duration_ms": 180000, "isrc": "USABC2300002"}
        explicit = {**TRACK, "explicit": True, "duration_ms": 181999, "isrc": CODE,
                    "uri": "spotify:track:" + "b" * 22}
        closer = {**explicit, "duration_ms": 179995, "uri": "spotify:track:" + "c" * 22}
        self.assertEqual(choose_track(SONG, [edited, explicit, closer]),
                         ("ready", closer, [explicit]))
        self.assertEqual(choose_track(SONG, [edited, explicit]), ("ready", explicit, []))
        too_long = {**explicit, "duration_ms": 182000}
        remix = {**explicit, "title": "Свет (Remix)", "duration_ms": 180000}
        self.assertEqual(choose_track(SONG, [edited, too_long, remix]), ("ready", edited, []))
        self.assertEqual(choose_track({**SONG, "isrc": CODE}, [too_long])[0], "review")
        self.assertEqual(choose_track(SONG, [{**closer, "duration_ms": None}])[0], "review")

    def test_cached_choice_changes_with_tolerance_without_search(self):
        spotify = Mock(spec=Spotify, account="user")
        spotify.saved_uris.return_value = set()
        edited = {**TRACK, "duration_ms": 179990, "explicit": False}
        explicit = {**TRACK, "explicit": True, "uri": "spotify:track:" + "b" * 22}
        app.save(app.MATCHES, {"user": {"1": {"status": "review", "source": SONG,
                                              "spotify": edited, "alternatives": [explicit]}}})
        for tolerance, expected in [(3000, explicit), (500, edited), (3000, explicit)]:
            app.build_plan(spotify, [SONG], tolerance_ms=tolerance)
            row = app.load(app.PLAN)["results"][0]
            self.assertEqual((row["status"], row["spotify"]), ("ready", expected))
            self.assertNotIn("alternatives", row)
            spotify.saved_uris.assert_called_with([expected["uri"]])
        spotify.search.assert_not_called()

    def test_version_and_credits_rank_but_do_not_veto(self):
        source = {**SONG, "artists": ["Te$t Artist"]}
        match = {**TRACK, "title": "Свет (with Guest)", "artists": ["Test Artist", "Guest"]}
        self.assertEqual(choose_track(source, [match])[0], "ready")
        for changes in ({"title": "Свет (with Other)"}, {"title": "Свет (live)"},
                        {"artists": ["Другой", "Guest"]}):
            variant = {**match, **changes}
            self.assertEqual(choose_track(source, [variant])[0], "ready")
            self.assertEqual(choose_track(source, [variant, match])[1], match)
        self.assertEqual(choose_track({**SONG, "version": "из фильма «Фильм»"}, [TRACK])[0],
                         "ready")
        self.assertEqual(choose_track({**SONG, "version": "Radio Edit"}, [TRACK])[0], "ready")

    def test_duration_gate_and_review_display(self):
        source = {**SONG, "artists": ["Группа А", "Guest"]}
        near = {**TRACK, "duration_ms": 180001, "artists": ["Band A", "Guest"]}
        far = {**near, "duration_ms": 174000}
        self.assertEqual(choose_track(source, [far, near]), ("ready", near, []))
        boundary = {**near, "duration_ms": 182000}
        app.save(app.LIKES, [source])
        app.build_plan(Mock(account="user", search=Mock(return_value=[far, boundary])), [source])
        with redirect_stdout(io.StringIO()) as output:
            app.review_plan()
        self.assertIn("+2.000 с, вне допуска", output.getvalue())
        self.assertIn("-6.000 с, вне допуска", output.getvalue())

    def test_strict_two_second_boundary_for_remixes_and_different_artists(self):
        for delta in (-2001, -2000, -1999, 0, 1999, 2000, 2001):
            with self.subTest(delta=delta):
                variant = {**TRACK, "title": "Свет (Remix)", "artists": ["Band", "Guest"],
                           "duration_ms": SONG["duration_ms"] + delta}
                self.assertEqual(choose_track(SONG, [variant])[0],
                                 "ready" if abs(delta) < 2000 else "review")

    def test_offline_report_and_manual_override(self):
        songs = [{**SONG, "yandex_id": str(i)} for i in range(6)]
        songs[3]["artists"] = []
        app.save(app.LIKES, songs)
        sp = Mock(spec=Spotify, account="user")
        sp.saved_uris.return_value = set()
        sp.search.side_effect = [[TRACK], [{**TRACK, "duration_ms": 178000, "uri": "other"}],
                                 [], [{**TRACK, "duration_ms": None}], [{**TRACK, "duration_ms": 187000}]]
        app.build_plan(sp, songs, tolerance_ms=3000)
        with patch.object(app, "Spotify") as login, patch("sys.argv", ["ya2spotify", "plan", "--offline"]):
            app.main()
            login.assert_not_called()
        report_path = app.PLAN.with_name("not_added.json")
        report = app.load(report_path)
        self.assertEqual(report["count"], 5)
        self.assertEqual(report["reasons"], {"duration_mismatch": 2, "not_found": 1,
                                             "missing_metadata": 1, "duration_unknown": 1})
        self.assertEqual(report["items"][0]["position"], 2)
        self.assertEqual(report["items"][0]["delta_ms"], -2000)
        with patch("builtins.input", side_effect=["1", "q"]):
            app.review_plan(choose=True)
        app.reselect_plan()
        self.assertEqual(app.load(report_path)["count"], 4)
        self.assertTrue(app.checked_plan()["results"][1]["manual"])

    def test_offline_without_cached_results_does_not_overwrite_plan(self):
        app.save(app.LIKES, [SONG])
        plan = {"account": "user", "complete": True,
                "results": [{"source": SONG, "status": "review", "spotify": TRACK}]}
        app.save(app.PLAN, plan)
        with patch.object(app, "Spotify") as login, self.assertRaisesRegex(RuntimeError, "кэша"):
            app.reselect_plan()
        login.assert_not_called()
        self.assertEqual(app.load(app.PLAN), plan)
        self.assertFalse(app.MATCHES.exists())

    @patch.dict("os.environ", {"SPOTIFY_CLIENT_ID": "test-client"})
    def test_scope_and_quota(self):
        spotify = Spotify.__new__(Spotify)
        spotify.auth = spotify_auth(False)
        self.assertNotIn("modify", spotify.auth.scope)
        self.assertIn("user-library-modify", spotify_auth(True).scope)
        spotify.auth.get_access_token = Mock(return_value="test")
        spotify.session = Mock()
        response = spotify.session.request.return_value
        response.status_code = 429
        response.headers = {"Retry-After": "100"}
        response.text = '{"error":{"reason":"QUOTA_EXCEEDED"}}'
        with self.assertRaisesRegex(RuntimeError, r"/search.*\d{2}\.\d{2}\.\d{4}.*100 с"):
            spotify.request("GET", "search")
        self.assertEqual(spotify.session.request.call_count, 1)
