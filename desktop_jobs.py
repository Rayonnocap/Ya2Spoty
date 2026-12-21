"""Фоновые операции мастера. Не запрашивают ввод из консоли."""

from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Event
from time import monotonic
from urllib.parse import parse_qs, urlsplit

from PySide6.QtCore import QThread, Signal
from requests.exceptions import RequestException
from spotipy.exceptions import SpotifyBaseException
from yandex_music.exceptions import YandexMusicError

from services import REDIRECT_URI, Spotify, export_likes, spotify_auth, yandex_client
from storage import load, save
from sync_engine import Paused, run_sync


def authorize(client_id, open_page, cancelled):
    """Одноразовый локальный callback для PKCE с ограниченным временем ожидания."""
    auth = spotify_auth(True, client_id=client_id)
    redirect = urlsplit(REDIRECT_URI)

    class Callback(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass  # В строке запроса есть одноразовый код.

        def do_GET(self):
            url = urlsplit(self.path)
            params = parse_qs(url.query)
            if url.path != redirect.path or params.get("state") != [auth.state]:
                self.send_error(400)
                return
            self.server.result = params.get("code", [""])[0] if "error" not in params else ""
            message = "Вернитесь в Ya2Spotify." if self.server.result else "Вход отменён."
            body = ('<!doctype html><meta charset="utf-8"><title>Ya2Spotify</title>'
                    '<body style="font:20px system-ui;text-align:center;padding:15vh">'
                    f'<h1>Ya2Spotify</h1>{message} Эту вкладку можно закрыть.</body>').encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    class Listener(HTTPServer):
        allow_reuse_address = False

        def get_request(self):
            connection, address = super().get_request()
            connection.settimeout(2)
            return connection, address

    try:
        listener = Listener((redirect.hostname, redirect.port), Callback)
        listener.timeout = .25
    except OSError as exc:
        raise RuntimeError("Порт 8888 занят. Закройте другое окно входа и повторите попытку.") from exc
    with listener:
        listener.result = None
        open_page(auth.get_authorize_url())
        deadline = monotonic() + 300
        while listener.result is None:
            if cancelled():
                raise Paused()
            if monotonic() > deadline:
                raise RuntimeError("Время входа истекло. Проверьте Client ID и Redirect URI.")
            listener.handle_request()
    if not listener.result:
        raise RuntimeError("Вход в Spotify отменён. Попробуйте ещё раз.")
    if cancelled():
        raise Paused()
    auth.get_access_token(code=listener.result)
    return auth


class Job(QThread):
    event = Signal(str, object)

    def __init__(self, mode, folder, payload=None):
        super().__init__()
        self.mode, self.folder, self.payload = mode, folder, payload
        self.stop = Event()
        self.result = self.error = None
        self.paused = False

    def check(self):
        if self.stop.is_set():
            raise Paused()

    def export_progress(self, done, total):
        self.check()
        self.event.emit("export", (done, total))

    def execute(self):
        if self.mode == "export":
            def code_ready(code):
                self.check()
                self.event.emit("code", (code.user_code, code.verification_url))

            client = yandex_client(code_ready, self.stop.is_set)
            self.check()
            self.event.emit("reading", None)
            tracks = export_likes(client, progress=self.export_progress)
            if not tracks:
                raise RuntimeError("В Яндекс Музыке нет любимых треков. Проверьте аккаунт.")
            self.check()
            save(self.folder / "yandex.json", tracks)
            return len(tracks)
        if self.mode == "login":
            auth = authorize(self.payload, lambda url: self.event.emit("browser", url), self.stop.is_set)
            self.check()
            sp = Spotify(auth=auth, data_dir=self.folder, notify=lambda _: None)
            plan = self.folder / "plan.json"
            if plan.exists() and load(plan)["account"] != sp.account:
                raise RuntimeError("Для этой выгрузки использовался другой аккаунт Spotify. "
                                   "Войдите в прежний аккаунт.")
            return sp
        if self.mode == "sync":
            return run_sync(self.payload, self.folder, should_pause=self.stop.is_set,
                            progress=lambda progress: self.event.emit("sync", progress))
        raise ValueError(self.mode)

    def run(self):
        try:
            self.result = self.execute()
        except Paused:
            self.paused = True
        except RuntimeError as exc:
            self.error = str(exc)
        except YandexMusicError:
            self.error = "Яндекс не ответил или код устарел. Проверьте подключение и запросите новый код."
        except SpotifyBaseException:
            self.error = "Spotify не подтвердил вход. Проверьте Client ID и Redirect URI."
        except RequestException:
            self.error = "Нет связи с сервисом. Проверьте подключение к интернету."
        except OSError:
            self.error = "Не удалось открыть или сохранить файл. Проверьте доступ к папке данных."
        except Exception as exc:
            self.error = f"Не удалось завершить операцию ({type(exc).__name__}). Проверьте данные и повторите."
        if self.stop.is_set() and self.mode != "sync":
            self.paused = True
