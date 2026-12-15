"""AI の記録を「増えた分だけ」読む部品 (常駐版の 1 秒ごとの更新用・2026-12-14)。

これまでは毎分、全部の記録ファイル (6000 本ほど) を探し直し、席ごとに末尾 600KB を読み直していた (CPU 約 2 秒)。
ここでは:
- 15 秒ごと (裏の流れ): 24 時間以内に更新された記録ファイルを探し直す (scan)
- 1 秒ごと (表の流れ): その 100 本ほどの更新時刻だけを見て、変わったファイルの増えた行だけを読む (poll)
読んだ行から、席の様子 (作業中・質問・裏で待機・報告済み)・いまの作業・出来事のログ・今日の流れの点を作る。
出す形は desk_collect.claude_sessions / day_timeline と同じなので、描画 (desk_draw) は変えなくてよい。
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import threading
import time
from pathlib import Path

import desk_collect as dc

HOME = Path.home()
PROJECTS = HOME / ".claude" / "projects"
FIRST_TODAY = 40_000_000   # 今日更新されたファイルを初めて読むときに末尾から読む量
FIRST_OLDER = 600_000      # 昨日以前に始まった 24 時間以内のファイルの初回の量
KEEP_EVENTS = 200


class Seat:
    __slots__ = ("path", "off", "mtime", "size", "title", "ev", "tl", "state", "doing", "sub_active", "lock")

    def __init__(self, path: str):
        self.path = path
        self.off = -1
        self.mtime = 0.0
        self.size = 0
        self.title = ""
        self.ev: list[tuple[float, str, str]] = []   # ログの出来事 (時刻, 種類, 中身)
        self.tl: list[tuple[float, str]] = []        # 今日の流れの点 (時刻, 指示/作業/返事)
        self.state = "working"
        self.doing = ""
        self.sub_active = 0


def _ts(o) -> float:
    try:
        return dt.datetime.fromisoformat(o["timestamp"].replace("Z", "+00:00")).timestamp()
    except Exception:
        return 0.0


class LiveClaude:
    def __init__(self):
        self.seats: dict[str, Seat] = {}
        self.lock = threading.Lock()
        self.version = 0          # 中身が変わるたびに増える (描き直すかの判断に使う)
        self.scanned_at = 0.0

    # ---- 15 秒ごと: 24 時間以内に更新されたファイルを探す ----
    def scan(self) -> None:
        now = time.time()
        found: dict[str, float] = {}
        try:
            for proj in os.scandir(PROJECTS):
                if not proj.is_dir():
                    continue
                try:
                    if now - proj.stat().st_mtime > 30 * 86400:
                        continue  # 1 か月動いていない場所は中を見ない
                    for e in os.scandir(proj.path):
                        if e.name.endswith(".jsonl"):
                            st = e.stat()
                            if now - st.st_mtime < 24 * 3600:
                                found[e.path] = st.st_mtime
                except OSError:
                    continue
        except OSError:
            return
        subs = {}
        for p, m in found.items():
            if now - m < 600:
                sd = Path(p).with_suffix("") / "subagents"
                try:
                    subs[p] = sum(1 for s in os.scandir(sd) if s.name.endswith(".jsonl") and now - s.stat().st_mtime < 600)
                except OSError:
                    subs[p] = 0
        with self.lock:
            for p in list(self.seats):
                if p not in found:
                    del self.seats[p]
                    self.version += 1
            for p in found:
                if p not in self.seats:
                    self.seats[p] = Seat(p)
                s = self.seats[p]
                if s.sub_active != subs.get(p, 0):
                    s.sub_active = subs.get(p, 0)
                    self.version += 1
        self.scanned_at = now
        self.poll()

    # ---- 1 秒ごと: 更新時刻を見て、増えた分だけ読む ----
    def poll(self) -> bool:
        changed = False
        with self.lock:
            seats = list(self.seats.values())
        for s in seats:
            try:
                st = os.stat(s.path)
            except OSError:
                continue
            if st.st_mtime == s.mtime and st.st_size == s.size:
                continue
            self._read(s, st)
            changed = True
        if changed:
            with self.lock:
                self.version += 1
        return changed

    def _read(self, s: Seat, st) -> None:
        day0 = dt.datetime.combine(dt.date.today(), dt.time()).timestamp()
        skip_first = False
        if s.off < 0 or st.st_size < s.off:
            first = FIRST_TODAY if st.st_mtime >= day0 else FIRST_OLDER
            s.off = max(0, st.st_size - first)
            skip_first = s.off > 0
            s.ev, s.tl = [], []
        try:
            with open(s.path, "rb") as f:
                f.seek(s.off)
                buf = f.read(st.st_size - s.off)
        except OSError:
            return
        cut = buf.rfind(b"\n") + 1
        lines = buf[:cut].split(b"\n")
        if skip_first and lines:
            lines = lines[1:]
        s.off += cut
        s.mtime, s.size = st.st_mtime, st.st_size
        hits = dc._TITLE.findall(buf[:cut])
        if hits:
            try:
                s.title = json.loads(b'"' + hits[-1] + b'"')
            except Exception:
                pass
        if not s.title:
            s.title = dc._claude_title(s.path) or "(題なし)"
        for ln in lines:
            if ln:
                self._line(s, ln, day0)
        if len(s.ev) > KEEP_EVENTS:
            s.ev = s.ev[-KEEP_EVENTS:]
        s.tl = [x for x in s.tl if x[0] >= day0]

    def _line(self, s: Seat, ln: bytes, day0: float) -> None:
        # 種類の欄 ("type":"assistant") は行の終わりのほうにあることが多いので、行の全体を見る
        if b'"type":"user"' not in ln and b'"type":"assistant"' not in ln:
            return
        try:
            o = json.loads(ln)
        except Exception:
            return
        if o.get("type") not in ("user", "assistant") or o.get("isSidechain"):
            return
        t = _ts(o)
        msg = o.get("message") or {}
        c = msg.get("content")
        if o["type"] == "user":
            if isinstance(c, str) and not c.startswith("<") and not c.startswith("Stop hook") and not c.startswith("Caveat"):
                s.ev.append((t, "指示", re.sub(r"\s+", " ", c)[:80]))
                s.tl.append((t, "指示"))
                s.state, s.doing = "working", ""
            elif isinstance(c, list) and any(b.get("type") == "tool_result" for b in c):
                s.tl.append((t, "作業"))
                s.state = "working"
            return
        blocks = c if isinstance(c, list) else []
        for b in blocks:
            if b.get("type") != "tool_use":
                continue
            name = b.get("name", "")
            inp = b.get("input") or {}
            desc = inp.get("description") or inp.get("file_path") or inp.get("pattern") or inp.get("skill") or ""
            s.tl.append((t, "作業"))
            if name == "AskUserQuestion":
                qs = inp.get("questions") or []
                s.ev.append((t, "質問", qs[0].get("question", "")[:80] if qs else ""))
                s.state, s.doing = "ask", "質問に答え待ち"
            else:
                label = dc.TOOL_JA.get(name, name.replace("mcp__", "")[:18])
                s.ev.append((t, label, str(desc)[:80]))
                s.state, s.doing = "working", f"{label}: {desc}"[:80]
        txt = "\n".join(b.get("text", "") for b in blocks if b.get("type") == "text").strip()
        if txt and msg.get("stop_reason") == "end_turn":
            tail = txt[-300:]
            s.state = "ask" if dc._ASK.search(tail) else "bg" if dc._BG.search(tail) else "done"
            s.ev.append((t, "質問" if s.state == "ask" else "報告", dc._last_sentence(txt)[:80]))
            s.tl.append((t, "返事"))
            s.doing = ""

    # ---- 描画に渡す形 ----
    def sessions(self) -> list[dict]:
        """desk_collect.claude_sessions() と同じ形。"""
        now = time.time()
        out = []
        with self.lock:
            for s in self.seats.values():
                if s.off < 0:
                    continue
                st = s.state
                if now - s.mtime < 90 and st != "ask":
                    st = "working"  # 1 分半以内に書かれた席は動いているとみなす
                out.append({"title": s.title or "(題なし)", "proj": Path(s.path).parent.name, "mtime": s.mtime,
                            "mb": s.size / 2**20, "sub_active": s.sub_active, "state": st, "doing": s.doing,
                            "path": s.path, "events": list(s.ev[-60:])})
        return sorted(out, key=lambda x: -x["mtime"])

    def timeline(self) -> list[dict]:
        """desk_collect.day_timeline() と同じ形。"""
        day0 = dt.datetime.combine(dt.date.today(), dt.time()).timestamp()
        out = []
        with self.lock:
            for s in self.seats.values():
                ev = [x for x in s.tl if x[0] >= day0]
                if ev:
                    out.append({"path": s.path, "title": s.title or "(題なし)", "ev": ev, "mtime": s.mtime})
        return out
