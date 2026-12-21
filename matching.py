"""Сопоставление записей. Сеть и локальные файлы здесь не нужны."""

from collections import defaultdict
import re
import unicodedata

DEFAULT_TOLERANCE_MS = 2000
FEATURE = re.compile(r"\b(?:feat(?:uring)?|ft|with)\b\.?", re.IGNORECASE)


def normalize(value):
    text = unicodedata.normalize("NFKC", value or "").casefold().replace("ё", "е")
    return " ".join(re.findall(r"\w+", text))


def artist_name(name):
    name = re.sub(r"(?<=[a-zA-Z])\$(?=[a-zA-Z])", "s", name)
    # Диакритику снимаем только у латиницы, чтобы различать «й» и «и».
    return "".join(
        unicodedata.normalize("NFD", ch)[0]
        if unicodedata.name(ch, "").startswith("LATIN ") else ch
        for ch in normalize(name)
    )


def isrc(track):
    value = (track.get("isrc") or "").upper().replace("-", "").strip()
    return value if re.fullmatch(r"[A-Z]{2}[A-Z0-9]{3}\d{7}", value) else ""


def title_and_credits(track, artists):
    title = track.get("title") or ""
    version = track.get("version") or ""
    if re.fullmatch(r'из фильма\s+«[^»]+»', version, re.IGNORECASE):
        version = ""
    # Убираем приписку только если все упомянутые в ней артисты
    # действительно перечислены в метаданных трека.
    suffix = re.search(r"\(([^()]+)\)\s*$", title)
    credit = suffix[1] if suffix else version
    guests = set()
    if FEATURE.search(credit):
        parts = re.split(r"[,&]", FEATURE.sub(",", credit))
        names = {artist_name(p) for p in parts if p.strip()}
        if names and names.issubset(artists):
            guests = names
            if suffix:
                title = title[:suffix.start()]
            else:
                version = ""
    title, version = normalize(title), normalize(version)
    if version and not title.endswith(" " + version):
        title = f"{title} {version}"
    return title, guests


def signature(track):
    artists = tuple(sorted(artist_name(name) for name in track["artists"]))
    return title_and_credits(track, artists)[0], artists


def duration_delta(source, track):
    if (source.get("duration_ms") or 0) <= 0 or (track.get("duration_ms") or 0) <= 0:
        return None
    return track["duration_ms"] - source["duration_ms"]


def within_tolerance(delta_ms, tolerance_ms):
    """Граница открытая. Нулевой допуск означает точное совпадение."""
    return delta_ms is not None and (abs(delta_ms) < tolerance_ms or delta_ms == 0)


def distance(source, track):
    delta = duration_delta(source, track)
    return abs(delta) if delta is not None else float("inf")


def same_metadata(a, b, tolerance_ms=DEFAULT_TOLERANCE_MS):
    if not within_tolerance(duration_delta(a, b), tolerance_ms):
        return False
    title, artists = signature(a)
    other, others = signature(b)
    if not title or title != other or not artists or not all(artists):
        return False
    if artists == others:
        return True
    # Например, «Song (with B)» у A и B может быть «Song» у A в Яндексе.
    extras = set(others) - set(artists)
    return bool(extras and set(artists) < set(others)
                and artist_name(a["artists"][0]) == artist_name(b["artists"][0])
                and extras.issubset(title_and_credits(b, others)[1]))


class Recordings:
    """У одной записи на разных релизах могут быть разные Spotify URI."""

    def __init__(self, tracks=()):
        self.by_code = {}
        self.by_name = defaultdict(list)
        self.by_uri = {}
        for track in tracks:
            self.add(track)

    def add(self, track):
        if code := isrc(track):
            self.by_code[code] = track
        if uri := track.get("uri"):
            self.by_uri[uri] = track
        self.by_name[signature(track)].append(track)

    def find(self, source):
        exact = self.by_uri.get(source.get("uri")) or self.by_code.get(isrc(source))
        if exact:
            return exact
        # Разные коды могут означать разные версии с одинаковой длительностью.
        return next((t for t in self.by_name.get(signature(source), ())
                     if not (isrc(source) and isrc(t)) and same_metadata(source, t)), None)


def search_candidates(source, search, *, single_query=False):
    code = isrc(source)
    if code and not single_query:
        exact = [t for t in search(f"isrc:{code}") if isrc(t) == code]
        if exact:
            return exact
    if not source["title"] or not source["artists"]:
        return []
    query = f'track:{source["title"]} artist:{source["artists"][0]}'
    return search(query)


def choose_track(source, candidates, tolerance_ms=DEFAULT_TOLERANCE_MS):
    if not candidates:
        status = "not_found" if source["title"] and source["artists"] else "unavailable"
        return status, None, []

    ordered = sorted(candidates, key=lambda t: distance(source, t))
    close = [t for t in ordered if within_tolerance(duration_delta(source, t), tolerance_ms)]
    if not close:
        return "review", ordered[0], ordered[1:]

    # Название, версия и состав исполнителей помогают ранжировать варианты,
    # но сами по себе не блокируют перенос. При равенстве сохраняем порядок API.
    code = isrc(source)
    exact = [t for t in close if code and isrc(t) == code]
    matches = exact or [t for t in close if same_metadata(source, t, tolerance_ms)] or close
    preferred = [t for t in matches if t.get("explicit") is True] or matches
    best = preferred[0]
    key = isrc(best) or best["uri"]
    editions = [t for t in preferred if (isrc(t) or t["uri"]) == key]
    return "ready", best, editions[1:]


def search_track(source, search, tolerance_ms=DEFAULT_TOLERANCE_MS):
    return choose_track(source, search_candidates(source, search), tolerance_ms)


def cached_candidates(entry):
    """В старом кэше первая позиция принадлежит выбранному скриптом треку."""
    if not entry.get("spotify"):
        return []
    candidates = list(entry.get("alternatives", []))
    candidates.insert(entry.get("selected_index", 0), entry["spotify"])
    return candidates


def fast_choices(rows, cache, *, ready_only=False):
    """Возвращает пары (строка плана, выбранный вариант) без сетевых запросов."""
    for row in rows:
        if row["status"] not in ("ready", "review"):
            continue
        if ready_only:
            if row["status"] == "ready":
                yield row, row["spotify"]
            continue
        entry = cache.get(row["source"]["yandex_id"])
        if not entry or entry["source"] != row["source"] or row.get("manual"):
            entry = row
        candidates = cached_candidates(entry)
        if candidates:
            track = next((t for t in candidates if t.get("explicit") is True), candidates[0])
            yield row, track


def resolve(source, cache, search, *, retry_unmatched=False, refresh=False,
            tolerance_ms=DEFAULT_TOLERANCE_MS, single_query=False):
    """Кэшируем результаты поиска отдельно от текущих лайков в Spotify."""
    key = source["yandex_id"]
    entry = cache.get(key)
    candidates = None
    fields = ("title", "version", "artists", "duration_ms", "isrc")
    if entry and all(entry["source"].get(k) == source.get(k) for k in fields):
        retry = retry_unmatched and entry["status"] in ("review", "not_found")
        if entry.get("manual"):
            return {**entry, "source": source}, True
        if not (refresh or retry):
            candidates = cached_candidates(entry)

    cached = candidates is not None
    if not cached:
        candidates = search_candidates(source, search, single_query=single_query)
    status, track, alternatives = choose_track(source, candidates, tolerance_ms)
    row = {"source": source, "status": status, "spotify": track}
    # В кэше оставляем весь ответ поиска для пересчёта при изменении допуска.
    # В плане у ready должны быть только издания выбранной записи.
    cache[key] = {**row, "alternatives": [t for t in candidates if t is not track]}
    if track is not None:
        cache[key]["selected_index"] = candidates.index(track)
    if alternatives:
        row["alternatives"] = alternatives
    return row, cached


def classify(rows, saved_uris):
    """Среди однозначных совпадений ищем уже сохранённые издания и повторы."""
    ready = [row for row in rows if row["status"] == "ready"]
    uris = [track["uri"] for row in ready
            for track in (row["spotify"], *row.get("alternatives", []))]
    saved = saved_uris(uris) if uris else set()
    seen = Recordings(r["spotify"] for r in rows if r["status"] == "saved")
    for row in ready:
        track = row["spotify"]
        editions = [track, *row.get("alternatives", [])]
        present = next((t for t in editions if t["uri"] in saved), None)
        if present:
            row["status"] = "duplicate" if seen.find(present) else "saved"
            row["spotify"] = present
            seen.add(present)
    for row in ready:
        if row["status"] == "ready":
            if seen.find(row["spotify"]):
                row["status"] = "duplicate"
            else:
                seen.add(row["spotify"])
