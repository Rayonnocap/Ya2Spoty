import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from services import Spotify
from storage import load, save
from sync_engine import Paused, run_sync


def source(i):
    return {"yandex_id": str(i), "title": f"Song {i}", "artists": ["Artist"], "duration_ms": 180000}


def candidate(i):
    return {**source(i), "uri": f"spotify:track:{i:022d}"}


class SyncTests(unittest.TestCase):
    def setUp(self):
        self.data = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.spotify = Mock(spec=Spotify, account="test")
        self.spotify.saved_uris.return_value = set()
        self.spotify.search.side_effect = lambda q: [candidate(int(q.split()[1]))]

    def test_batch_resume_and_repeat(self):
        save(self.data / "yandex.json", [source(i) for i in range(83)])
        self.spotify.save_batch.side_effect = [None, RuntimeError("limit"), None, None]
        with self.assertRaises(RuntimeError):
            run_sync(self.spotify, self.data)
        self.assertEqual(len(load(self.data / "sent.json")["test"]), 40)
        self.assertFalse(load(self.data / "plan.json")["complete"])
        self.assertEqual(len(load(self.data / "matches.json")["test"]), 80)
        result = run_sync(self.spotify, self.data)
        self.assertEqual(result["stats"]["searches"], 3)
        self.assertEqual(result["stats"]["added"], 43)
        self.assertEqual(load(result["report"])["added"], [candidate(i) for i in range(40, 83)])
        self.assertEqual([len(c.args[0]) for c in self.spotify.save_batch.call_args_list], [40, 40, 40, 3])
        self.spotify.reset_mock()
        run_sync(self.spotify, self.data)
        self.spotify.search.assert_not_called()
        self.spotify.save_batch.assert_not_called()
        self.spotify.saved_uris.assert_not_called()

    def test_interrupted_search_preserves_results_and_skips_duplicate_query(self):
        save(self.data / "yandex.json", [source(1), source(2), {**source(1), "yandex_id": "3"}])
        self.spotify.search.side_effect = [[candidate(1)], RuntimeError("429"), [candidate(2)]]
        with self.assertRaises(RuntimeError):
            run_sync(self.spotify, self.data)
        self.spotify.save_batch.assert_not_called()
        self.spotify.saved_uris.return_value = {candidate(2)["uri"]}
        result = run_sync(self.spotify, self.data)
        self.assertEqual(result["stats"]["statuses"], {"saved": 2, "duplicate": 1})
        self.assertEqual(self.spotify.search.call_count, 3)
        self.spotify.save_batch.assert_called_once_with([candidate(1)["uri"]])
        self.spotify.account = "other"
        with self.assertRaises(RuntimeError):
            run_sync(self.spotify, self.data)

    def test_pause_between_searches_preserves_queue_and_resume(self):
        save(self.data / "yandex.json", [source(1), source(2)])
        states = []
        with self.assertRaises(Paused):
            run_sync(self.spotify, self.data, progress=states.append,
                     should_pause=lambda: states[-1].position == 2)
        self.assertEqual(states[-1].pending, 1)
        self.assertEqual(states[-1].completed, 0)
        self.assertFalse(load(self.data / "not_added.json")["complete"])
        self.spotify.save_batch.assert_not_called()
        result = run_sync(self.spotify, self.data)
        self.assertEqual(result["stats"]["searches"], 1)
        self.assertEqual(result["stats"]["added"], 2)

    def test_existing_history_is_scoped_to_account(self):
        save(self.data / "yandex.json", [source(1), source(2), source(3)])
        save(self.data / "sent.json", {"test": [candidate(1)["uri"]], "other": [candidate(3)["uri"]]})
        save(self.data / "known.json", {"test": [candidate(2)["uri"]]})
        result = run_sync(self.spotify, self.data)
        self.spotify.saved_uris.assert_called_once_with([candidate(3)["uri"]])
        self.spotify.save_batch.assert_called_once_with([candidate(3)["uri"]])
        self.assertEqual(result["added"], [candidate(3)])
        self.assertEqual(load(self.data / "sent.json")["other"], [candidate(3)["uri"]])

    def test_cached_query_accepts_version_and_remembers_saved_track(self):
        save(self.data / "yandex.json", [source(1)])
        run_sync(self.spotify, self.data)
        self.spotify.reset_mock()
        save(self.data / "yandex.json", [{**source(1), "yandex_id": "2", "version": "Live"}])
        result = run_sync(self.spotify, self.data)
        self.assertEqual(result["stats"]["statuses"], {"saved": 1})
        self.spotify.search.assert_not_called()
        self.spotify.save_batch.assert_not_called()

    def test_earlier_match_does_not_duplicate_a_saved_edition_with_another_uri(self):
        songs = [source(1), source(2)]
        cache = {str(i): {"source": source(i), "status": "ready",
                          "spotify": {**candidate(i), "isrc": "USABC2300001"}}
                 for i in (1, 2)}
        save(self.data / "yandex.json", songs)
        save(self.data / "matches.json", {"test": cache})
        save(self.data / "sent.json", {"test": [candidate(2)["uri"]]})
        run_sync(self.spotify, self.data)
        rows = load(self.data / "plan.json")["results"]
        self.assertEqual([r["status"] for r in rows], ["duplicate", "saved"])
        self.assertEqual(load(self.data / "not_added.json")["count"], 0)
        self.spotify.search.assert_not_called()
        self.spotify.saved_uris.assert_not_called()
        self.spotify.save_batch.assert_not_called()

    def test_review_is_preserved_and_fast_mode_is_opt_in(self):
        save(self.data / "yandex.json", [source(1), source(2)])
        explicit = {**candidate(5), "explicit": True, "duration_ms": 190000}
        self.spotify.search.side_effect = [[{**candidate(4), "duration_ms": 185000}, explicit], []]
        run_sync(self.spotify, self.data)
        self.spotify.save_batch.assert_not_called()
        self.assertEqual(len(load(self.data / "unmatched.json")["review"]), 1)
        run_sync(self.spotify, self.data, pohui=True)
        self.spotify.saved_uris.assert_not_called()
        self.spotify.save_batch.assert_called_once_with([explicit["uri"]])

    def test_quota_saved_across_sessions(self):
        auth = Mock()
        with patch("services.requests.Session") as session:
            response = Mock(status_code=200)
            response.json.return_value = {"id": "test"}
            quota = Mock(status_code=429, text="QUOTA_EXCEEDED", headers={"Retry-After": "7200"})
            request = session.return_value.request
            request.side_effect = [response, quota, response]
            for attempt in range(2):
                client = Spotify(auth=auth, data_dir=self.data, notify=Mock())
                with self.assertRaisesRegex(RuntimeError, "/search"):
                    client.search("test")
            self.assertEqual(request.call_count, 3)

    def test_search_interval(self):
        with patch("services.requests.Session") as session, patch("services.time.sleep") as sleep, \
                patch("services.time.monotonic", return_value=5):
            response = session.return_value.request.return_value
            response.status_code = 200
            response.json.return_value = {"id": "test", "tracks": {"items": []}}
            client = Spotify(auth=Mock(), data_dir=self.data, notify=Mock())
            client.search("one")
            client.search("two")
            sleep.assert_called_once_with(1)
