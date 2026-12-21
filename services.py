"""Авторизация и запросы к музыкальным сервисам."""

from datetime import datetime
import os
import re
import secrets
import time
import webbrowser

import requests
from spotipy import SpotifyPKCE
from spotipy.cache_handler import MemoryCacheHandler
from yandex_music import Client
from yandex_music.exceptions import BadRequestError, NotFoundError
from storage import data_directory, load, save

REDIRECT_URI = "http://127.0.0.1:8888/callback"


def show_code(code):
    print(f"Откройте {code.verification_url} и введите код {code.user_code}", flush=True)
    webbrowser.open(code.verification_url)


def yandex_client(on_code=show_code, should_cancel=None):
    token = os.environ.get("YANDEX_MUSIC_TOKEN")
    client = Client(token)
    if not token:
        client.device_auth(on_code=on_code, should_cancel=should_cancel)
    return client.init(timeout=30)


def get_details(client, ids):
    """Отдельный удалённый трек не должен блокировать всю пачку."""
    try:
        return client.tracks(ids, timeout=30)
    except (BadRequestError, NotFoundError):
        if len(ids) == 1:
            return []
        mid = len(ids) // 2
        return get_details(client, ids[:mid]) + get_details(client, ids[mid:])


def export_likes(client, *, progress=None):
    likes = client.users_likes_tracks(timeout=30)
    if likes is None or likes.tracks is None:
        raise RuntimeError("Яндекс не вернул список лайков. Предыдущий файл сохранён.")
    tracks = []
    if progress:
        progress(0, len(likes.tracks))
    for pos in range(0, len(likes.tracks), 100):
        batch = likes.tracks[pos:pos + 100]
        details = get_details(client, [item.track_id for item in batch])
        by_id = {str(t.id): t for t in details if t}
        for item in batch:
            t = by_id.get(str(item.id)) or item.track
            tracks.append({
                "yandex_id": str(item.id),
                "album_id": item.album_id,
                "liked_at": item.timestamp,
                "title": t.title if t else None,
                "version": t.version if t else None,
                "artists": [a.name for a in t.artists if a and a.name] if t else [],
                "duration_ms": t.duration_ms if t else None,
                "isrc": t.isrc if t else None,
            })
        if progress:
            progress(len(tracks), len(likes.tracks))
        else:
            print(f"Яндекс Музыка — {len(tracks)} из {len(likes.tracks)}", flush=True)
    if tracks and not any(t["title"] for t in tracks):
        raise RuntimeError("Яндекс не вернул сведения ни об одном треке. Выгрузка прервана.")
    return tracks


def spotify_auth(write, *, client_id=None):
    console = client_id is None
    if console:
        client_id = os.getenv("SPOTIFY_CLIENT_ID") or input("Spotify Client ID: ").strip()
    if not client_id:
        raise RuntimeError("Укажите Client ID из Spotify Developer Dashboard.")
    scope = "user-library-read"
    if write:
        scope += " user-library-modify"
    if console:
        print("Подтвердите вход в Spotify в браузере. Для отмены нажмите Ctrl+C.")
    return SpotifyPKCE(
        client_id=client_id, redirect_uri=REDIRECT_URI, state=secrets.token_urlsafe(24),
        scope=scope, cache_handler=MemoryCacheHandler(), requests_timeout=30,
    )


def spotify_track(item):
    return {
        "uri": item.get("uri"),
        "title": item.get("name"),
        "album": (item.get("album") or {}).get("name"),
        "explicit": item.get("explicit"),
        "artists": [a["name"] for a in item.get("artists") or [] if a and a.get("name")],
        "duration_ms": item.get("duration_ms"),
        "isrc": (item.get("external_ids") or {}).get("isrc"),
    }


def track_batches(uris):
    unique = list(dict.fromkeys(uris))
    if not all(re.fullmatch(r"spotify:track:[A-Za-z0-9]{22}", uri) for uri in unique):
        raise RuntimeError("В плане есть неверный URI трека. Повторите plan.")
    for pos in range(0, len(unique), 40):
        yield unique[pos:pos + 40]


class Spotify:
    def __init__(self, write=False, *, auth=None, data_dir=None, notify=print):
        self.notify = notify
        self.limits_file = (data_dir or data_directory()) / "limits.json"
        self.limits = load(self.limits_file) if self.limits_file.exists() else {}
        self.auth = auth or spotify_auth(write)
        self.session = requests.Session()
        profile = self.request("GET", "me")
        self.account = profile.get("account_id") or profile["id"]
        self.display_name = profile.get('display_name') or self.account
        self.notify(f"Spotify — {self.display_name}")

    def request(self, method, path, **params):
        key = f"{method} /{path}"
        until = getattr(self, "limits", {}).get(key, 0)
        if time.time() < until:
            local = datetime.fromtimestamp(until)
            raise RuntimeError(f"Действует лимит Spotify для {key} до {local:%d.%m.%Y %H:%M:%S}.")
        for attempt in range(3):
            token = self.auth.get_access_token()
            if path == "search":
                delay = getattr(self, "_next_search", 0) - time.monotonic()
                if delay > 0:
                    time.sleep(delay)
                self._next_search = time.monotonic() + 1
            response = self.session.request(
                method, f"https://api.spotify.com/v1/{path}", params=params,
                headers={"Authorization": f"Bearer {token}"}, timeout=30,
            )
            if response.status_code == 429:
                retry = response.headers.get("Retry-After", "")
                seconds = int(retry) if retry.isdecimal() else 5
                if "QUOTA_EXCEEDED" in response.text or seconds > 60 or attempt == 2:
                    wait = "позже"
                    if retry.isdecimal():
                        deadline = time.time() + seconds
                        if hasattr(self, "limits_file"):
                            self.limits[key] = deadline
                            save(self.limits_file, self.limits)
                        local = datetime.fromtimestamp(deadline)
                        wait = f"после {local:%d.%m.%Y %H:%M:%S} по местному времени ({seconds} с)"
                    raise RuntimeError(f"Достигнут лимит Spotify для /{path}. Повторите команду {wait}.")
                self.notify(f"Пауза по запросу Spotify — {seconds} с.")
                time.sleep(seconds)
                continue
            if response.status_code >= 500 and attempt < 2:
                time.sleep(2 ** attempt)
                continue
            if response.status_code == 403:
                raise RuntimeError("Spotify отказал в доступе. Проверьте Premium и доступ к приложению.")
            if not 200 <= response.status_code < 300:
                raise RuntimeError(f"Spotify вернул HTTP {response.status_code} для {method} /{path}.")
            if method == "GET":
                return response.json()
            return None

    def search(self, query):
        data = self.request("GET", "search", q=query[:250], type="track", limit=10)
        return [
            spotify_track(t) for t in data["tracks"]["items"]
            if t and t.get("is_playable") is not False and not t.get("restrictions")
            and re.fullmatch(r"spotify:track:[A-Za-z0-9]{22}", t.get("uri") or "")
        ]

    def checked_batches(self, uris):
        """Проверяем только указанные URI. Сохраняем порядок для записи."""
        for batch in track_batches(uris):
            saved = self.request("GET", "me/library/contains", uris=",".join(batch))
            if not isinstance(saved, list) or len(saved) != len(batch) or not all(
                isinstance(flag, bool) for flag in saved
            ):
                raise RuntimeError("Не удалось проверить наличие треков в Spotify.")
            yield dict(zip(batch, saved))

    def saved_uris(self, uris):
        return {uri for batch in self.checked_batches(uris)
                for uri, present in batch.items() if present}

    def save_batch(self, batch):
        self.request("PUT", "me/library", uris=",".join(batch))

    def add_missing(self, uris):
        """Перед каждым PUT заново проверяем пачку, даже при повторном запуске."""
        added = 0
        for batch in self.checked_batches(uris):
            missing = [uri for uri, present in batch.items() if not present]
            if missing:
                self.save_batch(missing)
                added += len(missing)
                print(f"Добавлено в Spotify — {added}", flush=True)
        return added
