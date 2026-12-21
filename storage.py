"""Локальные данные пользователя. Файлы не входят в дистрибутив."""

from collections import Counter
import json
import os
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile

from matching import DEFAULT_TOLERANCE_MS, duration_delta, within_tolerance


def data_directory():
    if getattr(sys, "frozen", False):
        return Path(os.environ["LOCALAPPDATA"]) / "Ya2Spotify" / "data"
    return Path(__file__).resolve().parent / "data"


def load(path):
    if not path.exists():
        command = "export" if path.name == "yandex.json" else "plan"
        raise RuntimeError(f"Файл {path.name} отсутствует. Сначала выполните {command}.")
    return json.loads(path.read_text(encoding="utf-8-sig"))


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    content = json.dumps(data, ensure_ascii=False, indent=None if path.name == "matches.json" else 2)
    with NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False, mode="w", encoding="utf-8") as file:
        temp = Path(file.name)
        file.write(content + "\n")
    try:
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def not_added_report(plan):
    """Плоский список пропусков для интерфейса, без истории аккаунта и альтернатив."""
    limit = plan.get("tolerance_ms", DEFAULT_TOLERANCE_MS)
    items = []
    for position, row in enumerate(plan["results"], 1):
        status = row["status"]
        if status not in ("review", "not_found", "unavailable"):
            continue
        source, candidate = row["source"], row["spotify"]
        delta = duration_delta(source, candidate) if candidate else None
        if status == "not_found":
            reason = "not_found"
        elif status == "unavailable":
            reason = "missing_metadata"
        elif delta is None:
            reason = "duration_unknown"
        elif not within_tolerance(delta, limit):
            reason = "duration_mismatch"
        else:
            reason = "review"  # Старые планы до введения отбора по длительности.
        items.append({"position": position, "reason": reason, "source": source,
                      "spotify": candidate, "delta_ms": delta})
    return {
        "version": 1, "complete": plan["complete"], "tolerance_ms": limit,
        "processed": len(plan["results"]), "total": plan.get("total", len(plan["results"])),
        "count": len(items), "reasons": dict(Counter(item["reason"] for item in items)),
        "items": items,
    }


def save_reports(path, unmatched_path, plan):
    save(path, plan)
    save(unmatched_path, {
        status: [r for r in plan["results"] if r["status"] == status]
        for status in ("review", "not_found", "unavailable")
    })
    save(path.with_name("not_added.json"), not_added_report(plan))
