"""Раскопки потерь: что продукт терял за всю историю git и что из этого вернули.

ЗАЧЕМ. Сторож генома (tests/test_every_feature_keeps_its_door.py) появился
25.12.2026 и защищает продукт только с этого дня: всё, что потеряли раньше, он
принял за норму. А чтобы сказать «ИИ-агенты молча ломают продукт», нужна не
жалоба, а счёт: сколько раз, чем, на сколько дней, поймали ли это тесты.

ЧТО ДЕЛАЕТ. Тем же сканером, что и сторож (functional_genome.scan), снимает
геном с исторических снимков ветки (по умолчанию — последний коммит каждого
дня), сравнивает соседние снимки (functional_genome.changes) и для каждой
потери:
* находит точный коммит делением пополам по коммитам ветки;
* читает его заголовок и заголовок влитого PR — объяснена ли потеря словами
  «убрать», «объединить», «вместо» и т.п. (осознанная) или нет;
* ищет, вернули ли её позже, и сколько дней её не было.
Пишет журнал: <out>/ledger.json и <out>/ledger.md.

    python deploy/scripts/genome_history.py --out /tmp/ledger [--since 2026-07-01]
        [--branch origin/claude/telegram-bot-services-xfAh6] [--every] [--jobs 4]

`--every` — каждый коммит ветки вместо ежедневных снимков (дольше, точнее).
Снимки кэшируются в <out>/scans, повторный запуск досчитывает только новое.

ЧЕСТНО О ГРАНИЦАХ. Сканер — сегодняшний: в старом коде, где каталога «Разделы»
ещё не было, он видит меньше, и такие периоды в журнале просто беднее. Потеря,
которую сделали и вернули внутри одного дня, ежедневными снимками не видна
(для неё есть --every). «Вернули» — значит, запись снова жива под тем же
ключом, двойником или через ту же открывашку; не значит, что вернули люди
нарочно.

Скрипт — stdlib и git, импортов продукта нет.
"""
from __future__ import annotations

import collections
import datetime as dt
import importlib.util
import json
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ProcessPoolExecutor
from typing import Any

HERE = pathlib.Path(__file__).resolve()
_spec = importlib.util.spec_from_file_location("functional_genome_h", HERE.parent / "functional_genome.py")
fg = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fg)

APP = "tg-manager"
# Что нужно сканеру из выписки: фронт, бот, сервисы (вызовы ИИ).
PATHS = (f"{APP}/mini_app", f"{APP}/bot", f"{APP}/services")
# Слова, которыми люди объясняют осознанное удаление или слияние.
EXPLAINED = re.compile(
    r"убра|удал|снят|снима|слит|слия|объедин|свед[её]н|один экран|один модуль|в один|"
    r"retire|remov|delet|\bdrop|unif|deprecat", re.I)
# Заголовок слияния («Merge pull request #1 from …», «Merge … into …») ничего
# не объясняет: смотрим заголовок самой правки или PR.
_MERGE = re.compile(r"^Merge (pull request|remote-tracking branch|branch)\b.*$")


def git(repo: pathlib.Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True).stdout


# ── снимки ────────────────────────────────────────────────────────────────
def snapshot(repo: pathlib.Path, cache: pathlib.Path, sha: str) -> dict[str, Any] | None:
    """Геном и глубины коммита `sha` (из кэша или свежим сканом)."""
    path = cache / f"{sha}.json"
    if path.exists():
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if data.get("genome") else None
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="genome-"))
    data: dict[str, Any] = {"sha": sha, "genome": None, "depths": None, "error": None}
    try:
        present = git(repo, "ls-tree", "--name-only", sha, *PATHS).split()
        if f"{APP}/mini_app" not in present or f"{APP}/bot" not in present:
            data["error"] = "в этом коммите нет фронта или бота"
        else:
            arc = subprocess.Popen(["git", "-C", str(repo), "archive", sha, *present],
                                   stdout=subprocess.PIPE)
            subprocess.run(["tar", "-x", "-C", str(tmp)], stdin=arc.stdout, check=True)
            arc.wait()
            saved = fg.ROOT, fg.MINI_APP
            fg.ROOT, fg.MINI_APP = tmp / APP, tmp / APP / "mini_app"
            try:
                data["genome"] = fg.scan()
                data["depths"] = fg.Source().depths()
            except Exception as exc:  # старый код, которого сканер не понимает
                data["error"] = f"сканер не прочёл: {exc!r}"[:300]
            finally:
                fg.ROOT, fg.MINI_APP = saved
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return data if data["genome"] else None


def _scan_job(args: tuple[str, str, str]) -> str:
    repo, cache, sha = args
    snapshot(pathlib.Path(repo), pathlib.Path(cache), sha)
    return sha


def line(repo: pathlib.Path, branch: str, since: str | None) -> list[tuple[str, str]]:
    """Коммиты ветки по первому родителю, от старых к новым: (sha, дата UTC)."""
    out = []
    for row in git(repo, "log", "--first-parent", "--reverse", "--format=%H %cI", branch).split("\n"):
        if not row.strip():
            continue
        sha, when = row.split()
        day = dt.datetime.fromisoformat(when).astimezone(dt.UTC).date().isoformat()
        if since and day < since:
            continue
        out.append((sha, day))
    return out


def daily(commits: list[tuple[str, str]]) -> list[tuple[str, str]]:
    last: dict[str, str] = {}
    for sha, day in commits:
        last[day] = sha
    return [(sha, day) for day, sha in sorted(last.items())]


# ── сломано ли ────────────────────────────────────────────────────────────
def state(ev: dict[str, Any], g: dict[str, Any], depths: dict[str, int],
          base: dict[str, Any] | None = None) -> bool:
    """Потеря `ev` ещё стоит в снимке `g`? (True — сломано, False — живо).

    `base` — геном последнего целого снимка: двойника (переименованное поле)
    ищем только среди записей, которых там не было, как и сторож.
    """
    known = dict(base["features"]) if base else {}
    known[ev["fid"]] = ev["record"]
    found = [e for e in fg.changes({"features": known}, g, depths) if e["fid"] == ev["fid"]]
    return any(e["type"] in fg.LOSS_TYPES for e in found)


def bisect(repo: pathlib.Path, cache: pathlib.Path, ev: dict[str, Any]) -> str:
    """Первый коммит ветки между sha_ok и sha_bad, где потеря уже стоит."""
    base = snapshot(repo, cache, ev["sha_ok"])
    commits = git(repo, "rev-list", "--first-parent", "--reverse",
                  f"{ev['sha_ok']}..{ev['sha_bad']}").split()
    lo, hi = -1, len(commits) - 1
    while hi - lo > 1:
        mid = (lo + hi) // 2
        snap = snapshot(repo, cache, commits[mid])
        if snap is None or not state(ev, snap["genome"], snap["depths"],
                                     base["genome"] if base else None):
            lo = mid
        else:
            hi = mid
    return commits[hi] if commits else ev["sha_bad"]


def describe(repo: pathlib.Path, sha: str) -> dict[str, str]:
    subject = git(repo, "log", "-1", "--format=%s", sha).strip()
    when = git(repo, "log", "-1", "--format=%cI", sha).strip()
    parents = git(repo, "log", "-1", "--format=%P", sha).split()
    pr = ""
    if len(parents) > 1:
        body = git(repo, "log", "-1", "--format=%b", sha).strip().split("\n")
        pr = body[0] if body and body[0] and not body[0].startswith("#") else \
            git(repo, "log", "-1", "--format=%s", parents[1]).strip()
    return {"sha": sha, "when": when, "subject": subject, "pr": pr}


def _split_job(args: tuple[str, str, list[dict[str, Any]]]) -> list[tuple[str, list[dict[str, Any]]]]:
    """Записи одного вида, упавшие между двумя снимками, — по их коммитам.

    За день в ветку входят десятки правок, и одна потеря дня не значит, что
    остальные сделала та же правка (06.12.2026 Хранилище и поля TON ушли
    разными коммитами). Ищем коммит первой записи; к нему относим те, что
    сломаны в нём и целы у его родителя; для остальных ищем дальше.
    """
    repo_s, cache_s, batch = args
    repo, cache = pathlib.Path(repo_s), pathlib.Path(cache_s)
    left, out = list(batch), []
    base = snapshot(repo, cache, batch[0]["sha_ok"])
    while left:
        sha = bisect(repo, cache, left[0])
        parent = git(repo, "rev-parse", f"{sha}^1").strip()
        now, before = snapshot(repo, cache, sha), snapshot(repo, cache, parent)
        mine = [left[0]]
        for e in left[1:]:
            if now and before and base and state(e, now["genome"], now["depths"], base["genome"]) \
                    and not state(e, before["genome"], before["depths"], base["genome"]):
                mine.append(e)
        out.append((sha, mine))
        left = [e for e in left if e not in mine]
    return out


# ── раскопки ──────────────────────────────────────────────────────────────
def dig(repo: pathlib.Path, out: pathlib.Path, *, branch: str = "HEAD", since: str | None = None,
        every: bool = False, jobs: int = 4) -> dict[str, Any]:
    cache = out / "scans"
    cache.mkdir(parents=True, exist_ok=True)
    commits = line(repo, branch, since)
    points = commits if every else daily(commits)
    todo = [sha for sha, _ in points if not (cache / f"{sha}.json").exists()]
    if todo:
        with ProcessPoolExecutor(max_workers=max(1, jobs)) as pool:
            list(pool.map(_scan_job, [(str(repo), str(cache), s) for s in todo]))
    snaps = []
    for sha, day in points:
        s = snapshot(repo, cache, sha)
        if s:
            snaps.append((sha, day, s["genome"], s["depths"]))

    events: list[dict[str, Any]] = []
    for (s0, d0, g0, _dep0), (s1, d1, g1, dep1) in zip(snaps, snaps[1:]):
        for e in fg.changes(g0, g1, dep1):
            if e["type"] not in fg.LOSS_TYPES:
                continue
            events.append({**e, "record": g0["features"][e["fid"]], "last_ok": d0, "seen_broken": d1,
                           "sha_ok": s0, "sha_bad": s1})

    # Возврат: первый более поздний снимок, где запись снова жива.
    index = {s: i for i, (s, *_rest) in enumerate(snaps)}
    for e in events:
        e["returned"] = None
        base = snaps[index[e["sha_ok"]]][2]
        for sha, day, g, dep in snaps[index[e["sha_bad"]] + 1:]:
            if not state(e, g, dep, base):
                e["returned"] = day
                break

    # Одна правка часто роняет несколько записей сразу: ищем коммит один раз на группу.
    groups: dict[tuple[str, str], list[dict[str, Any]]] = collections.defaultdict(list)
    for e in events:
        groups[(e["sha_ok"], e["sha_bad"])].append(e)
    head_day = snaps[-1][1] if snaps else ""
    # Внутри дня правок может быть несколько: коммит ищем для первой записи
    # каждого вида, остальные этого вида считаем той же правкой.
    batches: list[list[dict[str, Any]]] = []
    for (_ok, _bad), evs in groups.items():
        by_type: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
        for e in evs:
            by_type[e["type"]].append(e)
        batches += list(by_type.values())
    with ProcessPoolExecutor(max_workers=max(1, jobs)) as pool:
        found = [x for part in pool.map(_split_job, [(str(repo), str(cache), b) for b in batches])
                 for x in part]
    incidents = []
    for sha, same in found:
        typ = same[0]["type"]
        info = describe(repo, sha)
        text = f"{_MERGE.sub('', info['subject'])} {info['pr']}"
        returned = [e["returned"] for e in same if e["returned"]]
        start = dt.datetime.fromisoformat(info["when"]).astimezone(dt.UTC).date()
        days = [(dt.date.fromisoformat(r) - start).days for r in returned]
        incidents.append({
            "type": typ, "commit": info, "explained": bool(EXPLAINED.search(text)),
            "count": len(same), "returned": len(returned),
            "days_missing_max": max(days) if days else None,
            "still_missing_since": None if len(returned) == len(same) else same[0]["seen_broken"],
            "features": [{"fid": e["fid"], "kind": e["kind"], "title": e["title"],
                          "was": e.get("was"), "now": e.get("now"), "returned": e["returned"]}
                         for e in same]})
    incidents.sort(key=lambda x: x["commit"]["when"])
    ledger = {"repo": str(repo), "branch": branch, "head_day": head_day,
              "snapshots": len(snaps), "points": len(points),
              "first_day": snaps[0][1] if snaps else None, "incidents": incidents,
              "summary": summary(incidents)}
    (out / "ledger.json").write_text(json.dumps(ledger, ensure_ascii=False, indent=1), encoding="utf-8")
    (out / "ledger.md").write_text(render(ledger), encoding="utf-8")
    return ledger


def summary(incidents: list[dict[str, Any]]) -> dict[str, Any]:
    feats = [f for i in incidents for f in i["features"]]
    returned = [i for i in incidents if i["returned"]]
    return {"incidents": len(incidents), "features": len(feats),
            "unexplained": sum(1 for i in incidents if not i["explained"]),
            "returned_incidents": len(returned),
            "returned_features": sum(i["returned"] for i in incidents),
            "still_missing_features": sum(i["count"] - i["returned"] for i in incidents)}


TYPE_RU = {"lost": "потеряно", "buried": "спрятано глубже", "ai_off": "ИИ выключен"}


def render(ledger: dict[str, Any]) -> str:
    s = ledger["summary"]
    rows = [f"# Журнал потерь продукта ({ledger['first_day']} — {ledger['head_day']})", "",
            f"Снимков: {ledger['snapshots']}. Случаев: {s['incidents']} ({s['features']} записей), "
            f"из них без объяснения в заголовке правки: {s['unexplained']}. "
            f"Позже вернули: {s['returned_incidents']} случаев ({s['returned_features']} записей). "
            f"До сих пор нет: {s['still_missing_features']} записей.", "",
            "| дата | что | сколько | правка | объяснено | вернули |", "|---|---|---|---|---|---|"]
    for i in ledger["incidents"]:
        c = i["commit"]
        what = TYPE_RU.get(i["type"], i["type"])
        names = ", ".join(sorted({fg._plain(f["title"] or f["fid"])[:40] for f in i["features"]})[:4])
        back = (f"через {i['days_missing_max']} дн." if i["returned"] == i["count"]
                else f"{i['returned']} из {i['count']}" if i["returned"] else "нет")
        title = (c["pr"] or c["subject"]).replace("|", "/")[:90]
        rows.append(f"| {c['when'][:10]} | {what}: {names} | {i['count']} | {c['sha'][:10]} {title} "
                    f"| {'да' if i['explained'] else 'нет'} | {back} |")
    return "\n".join(rows) + "\n"


def main(argv: list[str]) -> int:
    def opt(name: str, default: str | None = None) -> str | None:
        return argv[argv.index(name) + 1] if name in argv else default
    repo = pathlib.Path(opt("--repo", str(fg.ROOT.parent))).resolve()
    out = pathlib.Path(opt("--out", str(pathlib.Path(tempfile.gettempdir()) / "genome-ledger"))).resolve()
    ledger = dig(repo, out, branch=opt("--branch", "HEAD") or "HEAD", since=opt("--since"),
                 every="--every" in argv, jobs=int(opt("--jobs", "4") or 4))
    print(render(ledger))
    print(f"журнал: {out / 'ledger.md'}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
