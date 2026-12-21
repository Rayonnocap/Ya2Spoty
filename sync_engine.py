"""Перенос из локальной выгрузки. Клиент Spotify и обратный вызов передаёт интерфейс."""

from collections import Counter
from dataclasses import dataclass
from datetime import datetime

from matching import DEFAULT_TOLERANCE_MS, Recordings, cached_candidates, fast_choices, isrc, resolve
from storage import load, save, save_reports


@dataclass(frozen=True)
class Progress:
    total: int
    completed: int
    position: int
    track: dict
    added: int
    pending: int


class Paused(Exception):
    """Запрошена остановка между запросами."""


def _query_index(cache):
    """Используем тот же ответ поиска для разных ID, но заново сравниваем версии."""
    queries = {}
    for entry in cache.values():
        source = entry["source"]
        if entry.get("manual") or isrc(source) or not source.get("title") or not source.get("artists"):
            continue
        query = f'track:{source["title"]} artist:{source["artists"][0]}'
        queries[query] = cached_candidates(entry)
    return queries


def run_sync(spotify, data_dir, *, tolerance_ms=DEFAULT_TOLERANCE_MS, pohui=False,
             notify=lambda message: None, progress=None, should_pause=lambda: False):
    """Пишет только одобренные совпадения, если явно не передан pohui."""
    tracks = load(data_dir / "yandex.json")
    if not tracks:
        raise RuntimeError("Выгрузка пуста. Сначала выполните export.")
    account = spotify.account
    plan_path = data_dir / "plan.json"
    if plan_path.exists() and load(plan_path)["account"] != account:
        raise RuntimeError("Аккаунт отличается от плана. Войдите в прежний аккаунт или создайте новый plan.")

    def read_store(name):
        path = data_dir / name
        return load(path) if path.exists() else {}

    matches = read_store("matches.json")
    cache = matches.setdefault(account, {})
    journal = read_store("sent.json")
    sent = set(journal.get(account, []))
    library = read_store("known.json")
    known = set(library.get(account, []))
    # Другие издания уже перенесённой записи могут встретиться раньше неё в выгрузке.
    saved_codes = {isrc(t) for entry in cache.values() for t in cached_candidates(entry)
                   if (t["uri"] in known or t["uri"] in sent) and isrc(t)}
    queries = _query_index(cache)
    seen = Recordings()
    rows, pending, added = [], [], []
    stats = {"searches": 0, "added": 0, "checked": 0}
    plan = {"account": account, "complete": False, "results": rows, "total": len(tracks),
            "pohui": pohui, "tolerance_ms": tolerance_ms, "sync": stats}
    started = datetime.now().astimezone()
    report_path = data_dir / f"sync-{started:%Y%m%d-%H%M%S-%f}.json"

    def update(position, source):
        if progress:
            progress(Progress(len(tracks), len(rows) - len(pending), position,
                              source, len(added), len(pending)))
        if should_pause():
            raise Paused()

    def search(query):
        if should_pause():
            raise Paused()
        if query not in queries:
            queries[query] = spotify.search(query)
            stats["searches"] += 1
        return queries[query]

    def checkpoint():
        stats["statuses"] = dict(Counter(r["status"] for r in rows))
        save_reports(plan_path, data_dir / "unmatched.json", plan)
        save(report_path, {"started": started.isoformat(), "complete": plan["complete"],
                           "account": account, "stats": stats, "added": added})

    def flush_batch():
        if not pending:
            return
        update(first_pending, pending[0]["source"])
        uris = [r["spotify"]["uri"] for r in pending]
        present = set() if pohui else spotify.saved_uris(uris)
        if not pohui:
            stats["checked"] += len(uris)
        missing = [uri for uri in uris if uri not in present]
        if missing:
            if should_pause():
                raise Paused()
            spotify.save_batch(missing)
            sent.update(missing)
            journal[account] = sorted(sent)
            save(data_dir / "sent.json", journal)
        if present:
            known.update(present)
            library[account] = sorted(known)
            save(data_dir / "known.json", library)
        for row in pending:
            row["status"] = "saved"
            if row["spotify"]["uri"] not in present:
                added.append(row["spotify"])
        stats["added"] = len(added)
        pending.clear()
        checkpoint()
        notify(f"Обработано {len(rows)} из {len(tracks)}. Spotify принял {len(added)} треков за запуск.")

    try:
        for position, source in enumerate(tracks, 1):
            update(position, source)
            row, cached = resolve(source, cache, search, tolerance_ms=tolerance_ms, single_query=pohui)
            if not cached:
                save(data_dir / "matches.json", matches)
            rows.append(row)
            if pohui and row["status"] in ("review", "ready"):
                _, chosen = next(fast_choices([row], cache))
                row.update(spotify=chosen, status="ready")
                row.pop("alternatives", None)
            if row["status"] == "ready":
                track = row["spotify"]
                if seen.find(track):
                    row["status"] = "duplicate"
                else:
                    editions = [track, *row.get("alternatives", [])]
                    if any(t["uri"] in sent or t["uri"] in known for t in editions):
                        row["status"] = "saved"
                    elif isrc(track) in saved_codes:
                        row["status"] = "duplicate"
                    else:
                        if not pending:
                            first_pending = position
                        pending.append(row)
                    if row["status"] != "duplicate":
                        seen.add(track)
            if len(pending) == 40:
                flush_batch()
            if not cached and stats["searches"] and stats["searches"] % 20 == 0:
                notify(f"Поисков — {stats['searches']}. Обработано {len(rows)} из {len(tracks)}.")
        flush_batch()
        plan["complete"] = True
    finally:
        checkpoint()
    return {"stats": stats, "added": added, "report": report_path}
