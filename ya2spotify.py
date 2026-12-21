"""Перенос лайков из Яндекс Музыки в Spotify."""

import argparse
from collections import Counter
import sys

import requests
from spotipy.exceptions import SpotifyBaseException
from yandex_music.exceptions import YandexMusicError

from matching import (DEFAULT_TOLERANCE_MS, Recordings, classify, duration_delta,
                      fast_choices, resolve, within_tolerance)
from services import Spotify, export_likes, track_batches, yandex_client
from storage import data_directory, load, save, save_reports as write_reports
from sync_engine import run_sync

DATA = data_directory()
LIKES = DATA / "yandex.json"
PLAN = DATA / "plan.json"
MATCHES = DATA / "matches.json"
UNMATCHED = DATA / "unmatched.json"
SENT = DATA / "sent.json"
LABELS = {
    "ready": "К добавлению",
    "saved": "Уже в Spotify",
    "duplicate": "Повторы",
    "review": "Не прошли фильтр длительности",
    "not_found": "Не найдено",
    "unavailable": "Не хватает данных",
}


def load_matches(account):
    data = load(MATCHES) if MATCHES.exists() else {}
    cache = data.setdefault(account, {})
    # В первой версии отчёта сохранялся только один вариант для спорных треков.
    # При переходе переносим из неё только уверенные совпадения.
    if not MATCHES.exists() and PLAN.exists():
        previous = load(PLAN)
        if previous["account"] == account:
            for row in previous["results"]:
                if row["status"] == "ready":
                    cache[row["source"]["yandex_id"]] = row
    return data, cache


def save_reports(plan):
    write_reports(PLAN, UNMATCHED, plan)


def build_plan(spotify, tracks, *, retry_unmatched=False, refresh=False,
               tolerance_ms=DEFAULT_TOLERANCE_MS, pohui=False):
    data, cache = load_matches(spotify.account)
    results = []
    plan = {"account": spotify.account, "complete": False, "results": results, "total": len(tracks),
            "tolerance_ms": tolerance_ms, "pohui": pohui}
    hits = 0
    print(f"Сопоставляю треки с каталогом Spotify — {len(tracks)}", flush=True)
    if pohui:
        print("Без проверки лайков. Совпадения по длительности отмечу для --ready-only.")
    else:
        rule = f"меньше {tolerance_ms / 1000:g} с" if tolerance_ms else "ровно 0 с"
        print(f"Разница длительности — {rule}. Приоритет у Explicit.")
    try:
        save(MATCHES, data)
        save(PLAN, plan)
        for source in tracks:
            row, cached = resolve(source, cache, spotify.search, tolerance_ms=tolerance_ms,
                                  retry_unmatched=retry_unmatched, refresh=refresh,
                                  single_query=pohui)
            hits += cached
            results.append(row)
            if not cached and (len(results) - hits) % 25 == 0:
                save(MATCHES, data)
            if len(results) % 25 == 0 or len(results) == len(tracks):
                print(f"Обработано {len(results)} из {len(tracks)}. Из кэша — {hits}", flush=True)
        if not pohui:
            print("Проверяю найденные треки в лайках Spotify...", flush=True)
            classify(results, spotify.saved_uris)
        plan["complete"] = True
    finally:
        save(MATCHES, data)
        save_reports(plan)
        if not plan["complete"]:
            print(f"Сохранено {len(results)} из {len(tracks)}. Сверка лайков не завершена.")
            if any(row["status"] == "review" for row in results):
                print("Спорные варианты можно проверить без сети — review --choose.")
            command = "plan --pohui" if pohui else "plan"
            print(f"Для продолжения запустите {command} без --refresh и --retry-unmatched.")
    counts = Counter(row["status"] for row in results)
    print(f"Проверено {len(results)}. Отчёт — {PLAN}")
    if pohui:
        print(f"Прошли отбор — {counts['ready']}. Вне допуска — {counts['review']}.")
        print(f"Без результата — {counts['not_found'] + counts['unavailable']}.")
        print("Лайки не проверялись. Библиотека не изменена.")
        print("Предпросмотр без сети — apply --pohui --dry-run")
        return
    for key, label in LABELS.items():
        print(f"{label} — {counts[key]}")
    if counts["review"]:
        print("Посмотреть спорные треки — review. Выбрать вручную — review --choose.")
    if any(counts[key] for key in ("review", "not_found", "unavailable")):
        print(f"Пропущенные треки и причины — {PLAN.with_name('not_added.json')}")
    print("Библиотека не изменена. Для добавления выполните apply.")


def checked_plan(*, allow_partial=False):
    plan = load(PLAN)
    if not plan["complete"] and not allow_partial:
        raise RuntimeError("Сверка прервана. Повторите plan.")
    rows = plan["results"]
    likes = load(LIKES)
    if [r["source"] for r in rows] != likes[:len(rows)]:
        raise RuntimeError("Выгрузка изменилась. Повторите plan.")
    plan.setdefault("total", len(likes))
    return plan


def reselect_plan(tolerance_ms=DEFAULT_TOLERANCE_MS):
    """Пересчитать локальный план без авторизации и повторной отправки треков."""
    plan = checked_plan(allow_partial=True)
    account = plan["account"]
    data, cache = load_matches(account)
    known = set()
    for path in (SENT, PLAN.with_name("known.json")):
        if path.exists():
            known.update(load(path).get(account, []))

    def missing_cache(query):
        raise RuntimeError("Для пересчёта не хватает кэша. Исходный план сохранён.")

    rows = []
    for previous in plan["results"]:
        if previous["status"] == "saved":
            rows.append(previous)
        else:
            row, _ = resolve(previous["source"], cache, missing_cache, tolerance_ms=tolerance_ms)
            rows.append(row)
    classify(rows, known.intersection)
    plan.pop("sync", None)
    plan.update(results=rows, tolerance_ms=tolerance_ms, offline=True, pohui=False)
    # --retry-unmatched опирается на статус отбора из кэша, до сверки лайков.
    save(MATCHES, data)
    save_reports(plan)
    counts = Counter(r["status"] for r in rows)
    print("Пересчёт из кэша. Запросов к Spotify не было.")
    for key, label in LABELS.items():
        print(f"{label} — {counts[key]}")
    print("Пропущенные треки и причины —", PLAN.with_name("not_added.json"))


def describe(track):
    parts = [", ".join(track["artists"]), track["title"], track.get("version"), track.get("album")]
    if track.get("explicit"):
        parts.append("[E]")
    if ms := track.get("duration_ms"):
        parts.append(f"{ms // 60000}:{ms % 60000 / 1000:06.3f}")
    return " — ".join(part for part in parts if part)


def review_plan(choose=False):
    plan = checked_plan(allow_partial=True)
    if choose:
        data, cache = load_matches(plan["account"])
    rows = plan["results"]
    if not plan["complete"]:
        print(f"Частичный план — {len(rows)} из {plan['total']}. Сверка с лайками ещё не завершена.")
        print("Выбор сохранится в кэше. Для обычного apply нужно завершить plan.")
    selected = Recordings(r["spotify"] for r in rows if r["status"] in ("ready", "saved"))
    for pos, row in enumerate(rows, 1):
        if row["status"] != "review":
            continue
        print(f"\n#{pos} Яндекс — {describe(row['source'])}")
        options = [row["spotify"], *row.get("alternatives", [])]
        for number, option in enumerate(options, 1):
            delta = duration_delta(row["source"], option)
            note = "длительность неизвестна" if delta is None else f"{delta / 1000:+.3f} с"
            if delta is not None and not within_tolerance(delta, plan.get("tolerance_ms", DEFAULT_TOLERANCE_MS)):
                note += ", вне допуска"
            print(f"  {number}. {describe(option)} ({note})")
            print("     https://open.spotify.com/track/" + option["uri"].split(":")[-1])
        if not choose:
            continue
        while True:
            answer = input("Номер для включения в план, Enter — пропустить, q — выйти: ").strip()
            if answer.lower() == "q":
                return
            if not answer:
                break
            if answer not in {str(n) for n in range(1, len(options) + 1)}:
                print("Введите номер из списка.")
                continue
            track = options[int(answer) - 1]
            row["spotify"] = track
            row.pop("alternatives", None)
            row["manual"] = True
            cache[row["source"]["yandex_id"]] = {**row, "status": "ready"}
            row["status"] = "duplicate" if selected.find(track) else "ready"
            selected.add(track)
            save(MATCHES, data)
            save_reports(plan)
            print(LABELS[row["status"]] if plan["complete"] else "Выбор сохранён.")
            break
    label = "К добавлению" if plan["complete"] and not plan.get("pohui") else "Совпадений до проверки лайков"
    print(label, "—", sum(r["status"] == "ready" for r in rows))
    print("Нужна проверка —", sum(r["status"] == "review" for r in rows))


def write_client(plan):
    spotify = Spotify(write=True)
    if spotify.account != plan["account"]:
        raise RuntimeError("Выполнен вход в другой аккаунт Spotify. Добавление отменено.")
    return spotify


def apply_fast(*, ready_only=False, dry_run=False, limit=None):
    plan = checked_plan(allow_partial=True)
    account = plan["account"]
    rows = plan["results"]
    cache = {} if ready_only else load_matches(account)[1]
    journal = load(SENT) if SENT.exists() else {}
    sent = set(journal.get(account, []))
    pending = {}
    choices = list(fast_choices(rows, cache, ready_only=ready_only))
    for row, track in choices:
        uri = track["uri"]
        if uri not in sent:
            pending.setdefault(uri, (row, track))
    uris = list(pending)[:limit]
    print(f"В плане {len(rows)} из {plan['total']}. К отправке без проверки лайков — {len(uris)}.")
    if not uris:
        print("Нет треков для отправки.")
        return
    risky = 0
    for uri in uris:
        row, track = pending[uri]
        if row["status"] == "review" or uri != row["spotify"]["uri"]:
            risky += 1
    if risky:
        print(f"Внимание! Вне фильтра или отличаются от выбора в плане — {risky}.")
        print("Чтобы исключить их, используйте apply --pohui --ready-only.")
    if dry_run:
        for uri in uris:
            row, track = pending[uri]
            print(f"{describe(row['source'])} -> {describe(track)}")
        print("Предпросмотр завершён. Запросов в Spotify не было.")
        return
    spotify = write_client(plan)
    done = 0
    for batch in track_batches(uris):
        spotify.save_batch(batch)
        sent.update(batch)
        journal[account] = sorted(sent)
        save(SENT, journal)
        # Принятые в обход фильтра варианты больше не относятся к пропущенным.
        accepted = set(batch)
        for row, track in choices:
            if track["uri"] in accepted:
                status = "saved" if pending[track["uri"]][0] is row else "duplicate"
                row.update(spotify=track, status=status)
                row.pop("alternatives", None)
        save_reports(plan)
        done += len(batch)
        print(f"Spotify принял {done} из {len(uris)} URI.", flush=True)
    print("Среди отправленных треков могут быть старые лайки.")


def apply_plan():
    plan = checked_plan()
    ready = [r["spotify"] for r in plan["results"] if r["status"] == "ready"]
    if not ready:
        print("Нет новых треков для добавления.")
        return
    spotify = write_client(plan)
    uris = [track["uri"] for track in ready]
    added = spotify.add_missing(uris)
    print(f"Добавлено — {added}. Пропущено из плана — {len(ready) - added}.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("export", help="сохранить лайки Яндекс Музыки в JSON")
    sync = commands.add_parser("sync", help="найти и сразу добавить недостающие треки пачками")
    tolerance_help = "разница строго меньше N секунд (по умолчанию %(default)s), 0 — точное совпадение"
    sync.add_argument("--tolerance", type=int, default=DEFAULT_TOLERANCE_MS // 1000,
                      help=tolerance_help)
    sync.add_argument("--pohui", action="store_true",
                      help="записывать и спорные результаты, без проверки лайков")
    plan = commands.add_parser("plan", help="сверить с библиотекой Spotify без добавления")
    plan.add_argument("--pohui", action="store_true", help="один поиск на новый трек, без сверки лайков")
    plan.add_argument("--limit", type=int, help="проверить только первые N треков")
    plan.add_argument("--tolerance", type=int, default=DEFAULT_TOLERANCE_MS // 1000,
                      help=tolerance_help)
    options = plan.add_mutually_exclusive_group()
    options.add_argument("--offline", action="store_true", help="пересчитать последний план из кэша без сети")
    options.add_argument("--retry-unmatched", action="store_true",
                         help="повторить поиск спорных и ненайденных треков")
    options.add_argument("--refresh", action="store_true",
                         help="повторить весь поиск, кроме сделанного вручную выбора")
    review = commands.add_parser("review", help="показать спорные совпадения и ссылки Spotify")
    review.add_argument("--choose", action="store_true", help="вручную включить варианты в план")
    apply = commands.add_parser("apply", help="добавить треки из последнего плана")
    apply.add_argument("--pohui", action="store_true",
                       help="из полного или частичного плана взять первый Explicit или первый результат без проверки лайков")
    apply.add_argument("--ready-only", action="store_true", help="с --pohui брать только выбранные совпадения ready")
    apply.add_argument("--dry-run", action="store_true", help="с --pohui показать выбор без запросов к Spotify")
    apply.add_argument("--limit", type=int, help="с --pohui отправить до N уникальных треков")
    args = parser.parse_args()
    if args.command == "export":
        tracks = export_likes(yandex_client())
        save(LIKES, tracks)
        print(f"Сохранено треков — {len(tracks)}. Файл — {LIKES}")
    elif args.command == "sync":
        if args.tolerance < 0:
            parser.error("--tolerance должен быть неотрицательным")
        if not load(LIKES):
            raise RuntimeError("Выгрузка пуста. Сначала выполните export.")
        if args.pohui:
            print("Внимание! Спорные совпадения тоже попадут в Spotify.")
        result = run_sync(Spotify(write=True), DATA, tolerance_ms=args.tolerance * 1000,
                          pohui=args.pohui, notify=lambda text: print(text, flush=True))
        stats = result["stats"]
        print(f"Поисков — {stats['searches']}. Принято Spotify — {stats['added']}.")
        print(f"Не прошли фильтр длительности — {stats['statuses'].get('review', 0)}. "
              f"Не найдено — {stats['statuses'].get('not_found', 0)}.")
        print("Пропущенные треки и причины —", DATA / "not_added.json")
        print("Отчёт —", result["report"])
    elif args.command == "plan":
        if args.limit is not None and args.limit < 1:
            parser.error("--limit должен быть положительным")
        if args.tolerance < 0:
            parser.error("--tolerance должен быть неотрицательным")
        if args.offline:
            if args.limit is not None or args.pohui:
                parser.error("--offline пересчитывает текущий план без --limit и --pohui")
            return reselect_plan(args.tolerance * 1000)
        tracks = load(LIKES)[:args.limit]
        if not tracks:
            raise RuntimeError("Выгрузка пуста. Проверьте аккаунт и выполните export.")
        build_plan(Spotify(), tracks, retry_unmatched=args.retry_unmatched, refresh=args.refresh, pohui=args.pohui,
                   tolerance_ms=args.tolerance * 1000)
    elif args.command == "review":
        review_plan(args.choose)
    elif args.pohui:
        if args.limit is not None and args.limit < 1:
            parser.error("--limit должен быть положительным")
        apply_fast(ready_only=args.ready_only, dry_run=args.dry_run, limit=args.limit)
    elif args.ready_only or args.dry_run or args.limit is not None:
        parser.error("В команде apply эти параметры доступны только с --pohui")
    else:
        apply_plan()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit("\nОстановлено. Для продолжения повторите команду.")
    except YandexMusicError as exc:
        sys.exit(f"Ошибка Яндекс Музыки ({type(exc).__name__}). Проверьте авторизацию и соединение.")
    except SpotifyBaseException:
        sys.exit("Не удалось войти в Spotify. Проверьте Client ID и Redirect URI.")
    except requests.RequestException:
        sys.exit("Ошибка соединения. Проверьте сеть и повторите команду.")
    except (ValueError, KeyError, TypeError, AttributeError):
        sys.exit("Неожиданный формат файла или ответа сервиса. Проверьте файлы в data.")
    except (OSError, EOFError, RuntimeError) as exc:
        sys.exit(f"Ошибка — {exc}")
