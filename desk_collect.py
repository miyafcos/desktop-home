"""デスクトップの壁紙に出す情報を集める (読むだけ)。"""
from __future__ import annotations

import csv
import datetime as dt
import glob
import io
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

HOME = Path.home()
HERE = Path(__file__).resolve().parent
RECENT = Path(os.environ["APPDATA"]) / "Microsoft" / "Windows" / "Recent"
DOWNLOADS = HOME / "Downloads"
BACKUP_LOG = HOME / ".claude" / "logs" / "backup_silence_check.log"
STAFFOPS_DIR = HOME / ".claude" / "skills" / "staff-ops-portal"
MAIL_SCRIPT = HOME / ".claude" / "skills" / "unreplied-sweep" / "bot" / "snapshot_pending.py"
PY = str(HOME / "AppData" / "Local" / "Programs" / "Python" / "Python312" / "python.exe")
NODE = r"C:\Program Files\nodejs\node.exe"
NO_WINDOW = 0x08000000
TASK_CACHE = HERE / "cache_tasks.json"
MAIL_CACHE = HERE / "cache_mail.json"
HISTORY = HERE / "history.jsonl"
TASK_MAX_AGE = 25 * 60  # Staff Ops は重い (30〜40 秒) ので 25 分に 1 回

ROOTS = [  # (根, 根から何段下を案件とみなすか)
    (str(HOME / "_work"), 1),
    (r"D:\home\_work", 1),
    (r"D:\cold\_work\research", 2),
    (r"D:\cold\_work", 1),
    (r"X:\事務関係", 2),
    (r"G:\マイドライブ", 3),
]
ALIAS = {r"D:\home\_work": str(HOME / "_work")}


def _run(args, cwd=None, timeout=60) -> str:
    """出力は一時ファイルに受ける。パイプだと、時間切れで止めた後も孫の処理がパイプを握って
    待ち続け、予定タスクの 5 分の上限で壁紙ごと止められていた (12/14 18:20〜18:48 の更新が止まった)。
    時間切れのときは子と孫をまとめて止める。"""
    import tempfile
    with tempfile.TemporaryFile() as out:
        p = subprocess.Popen(args, cwd=cwd, stdout=out, stderr=subprocess.DEVNULL,
                             stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
        try:
            p.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True,
                           timeout=20, creationflags=NO_WINDOW)
            p.wait(timeout=20)
            raise
        out.seek(0)
        return out.read().decode("utf-8", errors="replace")


# ---------- 案件フォルダ ----------
def anken_root(target: str) -> str | None:
    t = target.rstrip("\\")
    low = t.lower()
    for root, depth in ROOTS:
        r = root.lower()
        if low == r or not low.startswith(r + "\\"):
            continue
        parts = t[len(root) + 1:].split("\\")
        if len(parts) < depth:
            return None
        return ALIAS.get(root, root) + "\\" + "\\".join(parts[:depth])
    return None


def collect_anken(sh, days: int = 14, limit: int = 15) -> list[tuple[str, float, str]]:
    """[(案件フォルダ, 最後に開いた時刻, 最後に開いたファイル名)] 新しい順。"""
    cutoff = time.time() - days * 86400
    latest: dict[str, float] = {}
    last_file: dict[str, tuple[float, str]] = {}  # フォルダの記録も同時に更新されるのでファイルだけで数える
    for lnk in RECENT.glob("*.lnk"):
        try:
            m = lnk.stat().st_mtime
        except OSError:  # 読んでいる間に Windows が消すことがある
            continue
        if m < cutoff:
            continue
        try:
            target = sh.CreateShortcut(str(lnk)).TargetPath
        except Exception:
            continue
        root = anken_root(target) if target else None
        if not root or not os.path.isdir(root):
            continue
        latest[root] = max(latest.get(root, 0), m)
        if os.path.isfile(target) and m > last_file.get(root, (0, ""))[0]:
            last_file[root] = (m, Path(target).name)
    items = sorted(latest.items(), key=lambda kv: -kv[1])[:limit]
    return [(r, m, last_file.get(r, (0, ""))[1]) for r, m in items]


def activity(root: str, days: int = 7, max_entries: int = 40000, budget_s: float = 1.2) -> list[int]:
    """root の下で日ごとに更新されたファイルの数 (古い日 → 今日)。
    ponytail: 素朴な全走査を件数と時間で打ち切る (大きいフォルダは少なめに出る)。"""
    today = dt.date.today()
    counts = [0] * days
    start, seen, stack = time.time(), 0, [root]
    while stack and seen < max_entries and time.time() - start < budget_s:
        try:
            with os.scandir(stack.pop()) as it:
                for e in it:
                    seen += 1
                    try:
                        if e.is_dir(follow_symlinks=False):
                            if not e.name.startswith((".git", "node_modules", "__pycache__", ".venv")):
                                stack.append(e.path)
                        else:
                            k = (today - dt.date.fromtimestamp(e.stat().st_mtime)).days
                            if 0 <= k < days:
                                counts[days - 1 - k] += 1
                    except OSError:
                        pass
        except OSError:
            pass
    return counts


# ---------- Staff Ops のタスク ----------
def tasks_fetched_at() -> float:
    """Staff Ops の控えを取った時刻 (壁紙に「何時の内容か」を出すため)。無ければ 0。"""
    try:
        return float(json.loads(TASK_CACHE.read_text(encoding="utf-8"))["at"])
    except Exception:
        return 0.0


def fetch_tasks(max_age: float = TASK_MAX_AGE) -> tuple[list[dict], str]:
    """終わっていないタスク。max_age 秒以内の控えがあればそれを使う。(tasks, 注記)"""
    cache = None
    try:
        cache = json.loads(TASK_CACHE.read_text(encoding="utf-8"))
        if time.time() - cache["at"] < max_age:
            return cache["tasks"], ""
    except Exception:
        pass
    try:
        data = json.loads(_run([NODE, "staffops-cli.mjs", "call", "staffops_list_calendar_tasks", "limit=500"], cwd=STAFFOPS_DIR, timeout=90))
        tasks = data["result"]["tasks"]
        TASK_CACHE.write_text(json.dumps({"at": time.time(), "tasks": tasks}, ensure_ascii=False), encoding="utf-8")
        return tasks, ""
    except Exception:
        if cache:
            return cache["tasks"], time.strftime("Staff Ops に繋がらず %m/%d %H:%M の内容", time.localtime(cache["at"]))
        return [], "Staff Ops に繋がらず、控えもありません"


# ---------- 返していないメール ----------
def fetch_mail(cached_only: bool = False) -> dict:
    """{'at': 生成時刻の文字列, 'pending': n, 'high': n, 'rows': [(prio, who, subject, age_days)], 'note': ''}"""
    if cached_only:
        try:
            return json.loads(MAIL_CACHE.read_text(encoding="utf-8"))
        except Exception:
            pass
    try:
        dest = HERE / "mail"
        dest.mkdir(exist_ok=True)
        out = _run([PY, "-X", "utf8", str(MAIL_SCRIPT), "--dest", str(dest)], timeout=60)
        lines = out.splitlines()
        res = {"at": "", "pending": 0, "high": 0, "rows": [], "note": ""}
        tsv = []
        for ln in lines:
            if ln.startswith("generated_at_jst:"):
                res["at"] = ln.split()[1] + " " + ln.split()[2]
            elif ln.startswith("counts:"):
                c = json.loads(ln[len("counts:"):].strip())
                res["pending"], res["high"] = c.get("pending", 0), c.get("high_pending", 0)
            elif ln.startswith("STALE"):
                res["note"] = "台帳が古い (26 時間超)"
            elif "\t" in ln:
                tsv.append(ln)
        for row in csv.reader(io.StringIO("\n".join(tsv)), delimiter="\t"):
            if row and row[0] in ("high", "mid", "low"):
                try:
                    draft = len(row) > 4 and row[4].strip().lower() in ("true", "1", "yes")
                    res["rows"].append((row[0], row[1], row[2], float(row[3]), draft))
                except (IndexError, ValueError):
                    pass
        if not res["at"]:
            raise ValueError("no header")
        MAIL_CACHE.write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")
        return res
    except Exception:
        try:
            res = json.loads(MAIL_CACHE.read_text(encoding="utf-8"))
            res["note"] = "台帳に繋がらず前回の内容"
            return res
        except Exception:
            return {"at": "", "pending": 0, "high": 0, "rows": [], "note": "台帳に繋がらず"}


# ---------- Claude / Codex ----------
_TITLE = re.compile(rb'"aiTitle":"((?:[^"\\]|\\.)*)"')


def _claude_title(path: str) -> str:
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            f.seek(max(0, size - 400_000))
            hits = _TITLE.findall(f.read())
            if not hits:
                f.seek(0)
                hits = _TITLE.findall(f.read(400_000))
        return json.loads(b'"' + hits[-1] + b'"') if hits else ""
    except Exception:
        return ""


_STATE_CACHE: dict[str, tuple[float, tuple[str, str]]] = {}
_ASK = re.compile(r"[?？]|ますか|ですか|でしょうか|どちら|どれに|教えてください|答えて|決めてください|選んで|と打って|答え待ち|見てください")
_BG = re.compile(r"待ちます|待っています|終わったら|届いたら|戻ったら|返事待ち|済んだら|知らせが来")


def _last_sentence(text: str) -> str:
    """最後の 1 行 (パスだけ・空の行は飛ばす) を返す。席が今なにを言っているかの要約に使う。"""
    for ln in reversed([l.strip() for l in text.splitlines()]):
        bare = re.sub(r"`[^`]*`|\*\*|^[-#>*\s]+", "", ln).strip(" ()（）:：")
        if len(bare) >= 6:
            return re.sub(r"\s+", " ", re.sub(r"`[^`]*`", "…", ln).lstrip("-#>* ")).strip()
    return ""


TOOL_JA = {"Bash": "コマンド", "PowerShell": "コマンド", "Read": "読む", "Edit": "直す", "Write": "書く",
           "Grep": "探す", "Glob": "探す", "Agent": "別の AI に依頼", "WebFetch": "ウェブ", "WebSearch": "検索",
           "Skill": "手順書", "AskUserQuestion": "質問", "TaskStop": "止める", "ToolSearch": "道具の準備"}


def _ts(o) -> float:
    try:
        return dt.datetime.fromisoformat(o["timestamp"].replace("Z", "+00:00")).timestamp()
    except Exception:
        return 0.0


def seat_scan(path: str, mtime: float) -> tuple[str, str, list[tuple[float, str, str]]]:
    """Claude の席の今の様子・いまの作業・最近の出来事 (ログ) を、記録の末尾から読む。
    様子: working = 作業中 / ask = 質問している / bg = 裏の作業を待っている / done = 報告して止まっている。
    出来事: (時刻, 種類, 中身)。種類は 指示・報告・質問・道具の名前。
    ponytail: 記録の末尾 600KB だけを読む。巨大な道具の結果が末尾を埋めると古い判定になる。"""
    hit = _STATE_CACHE.get(path)
    if hit and hit[0] == mtime:
        return hit[1]
    state, now_doing, events = None, "", []
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            f.seek(max(0, size - 600_000))
            lines = f.read().splitlines()
        if size > 600_000:
            lines = lines[1:]
        for ln in lines:
            if b'"type":"user"' not in ln and b'"type":"assistant"' not in ln:
                continue
            try:
                o = json.loads(ln)
            except Exception:
                continue
            if o.get("type") not in ("user", "assistant") or o.get("isSidechain"):
                continue
            t = _ts(o)
            msg = o.get("message") or {}
            c = msg.get("content")
            if o["type"] == "user":
                if isinstance(c, str) and not c.startswith("<"):
                    events.append((t, "指示", re.sub(r"\s+", " ", c)[:80]))
                    state, now_doing = "working", ""
                elif isinstance(c, list) and any(b.get("type") == "tool_result" for b in c):
                    state = "working"
                continue
            blocks = c if isinstance(c, list) else []
            for b in blocks:
                if b.get("type") == "tool_use":
                    name = b.get("name", "")
                    inp = b.get("input") or {}
                    desc = inp.get("description") or inp.get("file_path") or inp.get("pattern") or inp.get("skill") or ""
                    if name == "AskUserQuestion":
                        qs = inp.get("questions") or []
                        events.append((t, "質問", qs[0].get("question", "")[:80] if qs else ""))
                        state, now_doing = "ask", "質問に答え待ち"
                    else:
                        label = TOOL_JA.get(name, name.replace("mcp__", "")[:18])
                        events.append((t, label, str(desc)[:80]))
                        state, now_doing = "working", f"{label}: {desc}"[:80]
            txt = "\n".join(b.get("text", "") for b in blocks if b.get("type") == "text").strip()
            if txt and msg.get("stop_reason") == "end_turn":
                tail = txt[-300:]
                state = "ask" if _ASK.search(tail) else "bg" if _BG.search(tail) else "done"
                events.append((t, "質問" if state == "ask" else "報告", _last_sentence(txt)[:80]))
                now_doing = ""
    except Exception:
        pass
    if state is None:
        state = "working"
    if time.time() - mtime < 90 and state != "ask":
        state = "working"
    res = (state, now_doing, events[-60:])
    _STATE_CACHE[path] = (mtime, res)
    return res


def seat_state(path: str, mtime: float) -> tuple[str, str]:
    st, doing, _ev = seat_scan(path, mtime)
    return st, doing


def claude_sessions(hours: int = 24) -> list[dict]:
    now = time.time()
    out = []
    for p in glob.glob(str(HOME / ".claude" / "projects" / "*" / "*.jsonl")):
        try:
            m = os.path.getmtime(p)
        except OSError:
            continue
        if now - m > hours * 3600:
            continue
        proj = Path(p).parent.name
        sub = len([s for s in glob.glob(str(Path(p).with_suffix("") / "subagents" / "*.jsonl"))
                   if now - os.path.getmtime(s) < 600])
        st, doing, events = seat_scan(p, m)
        out.append({"title": _claude_title(p) or "(題なし)", "proj": proj, "mtime": m,
                    "mb": os.path.getsize(p) / 2**20, "sub_active": sub, "state": st, "doing": doing, "path": p,
                    "events": events})
    return sorted(out, key=lambda x: -x["mtime"])


def codex_sessions(hours: int = 24) -> list[dict]:
    idx = HOME / ".codex" / "session_index.jsonl"
    seen: dict[str, dict] = {}
    try:
        with open(idx, "rb") as f:
            f.seek(max(0, os.path.getsize(idx) - 300_000))
            for ln in f.read().splitlines():
                try:
                    o = json.loads(ln)
                except Exception:
                    continue
                t = dt.datetime.fromisoformat(o["updated_at"][:19]).replace(tzinfo=dt.timezone.utc).timestamp()
                seen[o["id"]] = {"title": o.get("thread_name") or "(題なし)", "mtime": t}
    except Exception:
        return []
    now = time.time()
    return sorted([v for v in seen.values() if now - v["mtime"] < hours * 3600], key=lambda x: -x["mtime"])


def process_counts() -> dict:
    counts = {"claude": 0, "codex": 0}
    try:
        for row in csv.reader(io.StringIO(_run(["tasklist", "/fo", "csv", "/nh"], timeout=20))):
            name = row[0].lower() if row else ""
            if name == "claude.exe":
                counts["claude"] += 1
            elif name == "codex.exe":
                counts["codex"] += 1
    except Exception:
        pass
    return counts


def record_history(point: dict, keep_hours: int = 72) -> list[dict]:
    rows = []
    try:
        rows = [json.loads(x) for x in HISTORY.read_text(encoding="utf-8").splitlines() if x.strip()]
    except Exception:
        pass
    rows.append(point)
    rows = [r for r in rows if point["t"] - r["t"] < keep_hours * 3600]
    HISTORY.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    return rows


# ---------- PC ----------
def collect_downloads(n: int = 30) -> list[tuple[float, str, int]]:
    skip = (".tmp", ".crdownload", ".part", ".ini")
    rows = []
    for p in DOWNLOADS.iterdir():
        if p.name.lower().endswith(skip) or p.name.startswith("~$"):
            continue
        try:
            st = p.stat()
        except OSError:
            continue
        rows.append((st.st_mtime, p.name + ("\\" if p.is_dir() else ""), st.st_size if p.is_file() else -1))
    return sorted(rows, reverse=True)[:n]


FRESHNESS = Path(r"D:/backup-api/logs/freshness-last.json")  # D: 経由で API で上げる新しいバックアップの見張り
FRESH_HOURS = 36  # 毎日 1 回書く記録なので、これより古い記録は使わない (切り替えで書かれなくなった方を拾わない)


def _legacy_state() -> tuple[bool, str, float] | None:
    """旧 (G: 経由) の 10:00 の点検の記録。"""
    try:
        if time.time() - BACKUP_LOG.stat().st_mtime > FRESH_HOURS * 3600:
            return None
        lines = BACKUP_LOG.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        if line[20:].startswith("OK"):
            return True, "正常", 0
        if "ALERT:" in line:
            m = re.search(r"last update ([\d.]+) days", line)
            days = float(m.group(1)) if m else 0
            return False, (f"{days:.0f} 日止まっている" if m else "失敗が続いている"), days
    return None


def _api_state() -> tuple[bool, str, float] | None:
    """新 (D: 経由・API) の 10:30 の見張りの記録。"""
    try:
        if time.time() - FRESHNESS.stat().st_mtime > FRESH_HOURS * 3600:
            return None
        d = json.loads(FRESHNESS.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    if d.get("result") == "ok" and not d.get("alerts"):
        return True, "正常", 0
    return False, f"知らせ {d.get('alerts', '?')} 件", 0


def backup_state() -> tuple[bool, str, float]:
    """(正常か, 説明, 止まっている日数)。新旧の見張りのうち、36 時間以内に書かれた記録だけを見て、
    1 つでも警告があれば警告にする。どちらも古いときは見張り自体が止まっている。"""
    got = [x for x in (_legacy_state(), _api_state()) if x]
    if not got:
        return False, "見張りの記録が 36 時間以上ありません", 0
    bad = [x for x in got if not x[0]]
    if bad:
        return max(bad, key=lambda x: x[2])
    return True, "正常", 0


def disks() -> list[tuple[str, float, float]]:
    out = []
    for d in ("C:\\", "D:\\"):
        try:
            u = shutil.disk_usage(d)
            out.append((d[:2], u.free / 2**30, u.total / 2**30))
        except OSError:
            pass
    return out


# ---------- 日ごとの数 (毎日の推移) ----------
HISTORY_PROMPTS = HOME / ".claude" / "history.jsonl"
DAILY_STATS = HERE / "daily_stats.json"
_DAILY_CACHE: dict = {}


def daily_ai(days: int = 30) -> dict:
    """日ごとの「あなたの指示」の数・Claude の席の数 (指示のあった席)・Codex の席の数、
    今日と 14 日平均の時間帯ごとの指示の数。2 分ごとに読み直す。"""
    if _DAILY_CACHE.get("at", 0) > time.time() - 120:
        return _DAILY_CACHE["val"]
    today = dt.date.today()
    dates = [today - dt.timedelta(days=days - 1 - i) for i in range(days)]
    idx = {d: i for i, d in enumerate(dates)}
    prompts, sessions = [0] * days, [set() for _ in range(days)]
    hour_today, hour_hist = [0] * 24, [0] * 24
    start = dt.datetime.combine(dates[0], dt.time()).timestamp()
    try:
        size = HISTORY_PROMPTS.stat().st_size
        with open(HISTORY_PROMPTS, "rb") as f:
            f.seek(max(0, size - 12_000_000))
            data = f.read().splitlines()
        for ln in data:
            m = re.search(rb'"timestamp":(\d{13})', ln)
            if not m:
                continue
            t = int(m.group(1)) / 1000
            if t < start:
                continue
            lt = dt.datetime.fromtimestamp(t)
            i = idx.get(lt.date())
            if i is None:
                continue
            prompts[i] += 1
            sm = re.search(rb'"sessionId":"([^"]+)"', ln)
            if sm:
                sessions[i].add(sm.group(1))
            if lt.date() == today:
                hour_today[lt.hour] += 1
            elif (today - lt.date()).days <= 14:
                hour_hist[lt.hour] += 1
    except Exception:
        pass
    codex = []
    for d in dates:
        dd = HOME / ".codex" / "sessions" / f"{d.year}" / f"{d.month:02d}" / f"{d.day:02d}"
        try:
            codex.append(sum(1 for _ in dd.iterdir()))
        except OSError:
            codex.append(0)
    val = {"dates": dates, "prompts": prompts, "claude": [len(x) for x in sessions], "codex": codex,
           "hour_today": hour_today, "hour_avg": [v / 14 for v in hour_hist]}
    _DAILY_CACHE.update(at=time.time(), val=val)
    return val


def record_daily(tasks: list[dict], mail: dict, drives: list | None = None) -> dict:
    """期日を過ぎたタスクと返していないメールの数、C: の使っている量 (GB) を、日ごとに 1 つ (その日の最後の値) 残す。
    過去の分は取り寄せ元に無いので、記録を始めた日 (2026-12-14・C: は 12-15) からたまっていく。"""
    today = dt.date.today()
    try:
        stats = json.loads(DAILY_STATS.read_text(encoding="utf-8"))
    except Exception:
        stats = {}
    if tasks:
        ov = sum(1 for t in tasks if t.get("dueDate") and t["dueDate"][:10] < today.isoformat())
        rows = [r for r in mail.get("rows", []) if float(r[3]) < 7]
        stats[today.isoformat()] = {"overdue": ov, "mail": len(rows), "mail5": sum(1 for r in rows if float(r[3]) >= 5)}
        c = next((x for x in drives or [] if x[0] == "C:"), None)
        if c:
            stats[today.isoformat()]["c_used"] = round(c[2] - c[1], 1)
        keep = sorted(stats)[-120:]
        stats = {k: stats[k] for k in keep}
        tmp = DAILY_STATS.with_suffix(".tmp")
        tmp.write_text(json.dumps(stats, ensure_ascii=False), encoding="utf-8")
        tmp.replace(DAILY_STATS)
    return stats


# ---------- 今日の流れ (席ごとの出来事を今日の 0 時から) ----------
_TL: dict[str, dict] = {}
_RE_TS = re.compile(rb'"timestamp":"([0-9T:\.\-]+)Z?"')
_RE_SIDE = re.compile(rb'"isSidechain":true')


def _classify(ln: bytes) -> str | None:
    """1 行を 指示 / 作業 / 返事 のどれかに分ける (大きな行は JSON を読まずに字面で)。"""
    head = ln[:400]
    if b'"type":"user"' in head or b'"type":"user"' in ln[:2000]:
        if b'"tool_result"' in ln[:3000]:
            return "作業"
        if re.search(rb'"role":"user","content":"(?!<|Stop hook|\\n|Caveat)', ln[:3000]):
            return "指示"
        return None
    if b'"type":"assistant"' in ln[:3000]:
        if b'"stop_reason":"end_turn"' in ln and b'"type":"text"' in ln:
            return "返事"
        if b'"type":"tool_use"' in ln:
            return "作業"
    return None


def day_timeline() -> list[dict]:
    """今日動いた Claude の席ごとの出来事 [(時刻, 種類)]。前回の続きから読むので 2 回目からは軽い。
    ponytail: 初回は今日更新された記録を末尾 40MB まで読む (それより前の今日の分は落ちる)。"""
    start = dt.datetime.combine(dt.date.today(), dt.time()).timestamp()
    out = []
    for p in glob.glob(str(HOME / ".claude" / "projects" / "*" / "*.jsonl")):
        try:
            st = os.stat(p)
        except OSError:
            continue
        if st.st_mtime < start:
            _TL.pop(p, None)
            continue
        ent = _TL.get(p)
        if ent is None or ent["day"] != start or st.st_size < ent["off"]:
            ent = {"day": start, "off": max(0, st.st_size - 40_000_000), "ev": [], "skip_first": st.st_size > 40_000_000}
            _TL[p] = ent
        if st.st_size > ent["off"]:
            try:
                with open(p, "rb") as f:
                    f.seek(ent["off"])
                    buf = f.read()
            except OSError:
                continue
            cut = buf.rfind(b"\n") + 1
            lines = buf[:cut].split(b"\n")
            if ent.pop("skip_first", False) and lines:
                lines = lines[1:]
            ent["off"] += cut
            for ln in lines:
                if not ln or _RE_SIDE.search(ln[:3000]):
                    continue
                kind = _classify(ln)
                if not kind:
                    continue
                m = _RE_TS.search(ln[-600:]) or _RE_TS.search(ln[:3000])
                if not m:
                    continue
                try:
                    t = dt.datetime.fromisoformat(m.group(1).decode()[:19]).replace(tzinfo=dt.timezone.utc).timestamp()
                except ValueError:
                    continue
                if t >= start:
                    ent["ev"].append((t, kind))
        if ent["ev"]:
            if ent.get("title_at", 0) < st.st_mtime - 300:
                ent["title"], ent["title_at"] = _claude_title(p) or "(題なし)", st.st_mtime
            out.append({"path": p, "title": ent["title"], "ev": ent["ev"], "mtime": st.st_mtime})
    return out
