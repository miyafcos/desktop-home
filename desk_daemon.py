"""壁紙の常駐版 2 (2026-12-14)。予定タスク Desktop-Shinchoku-Wallpaper がログオン時と 5 分ごとに起こす。

1 秒ごとに更新するための作り:
- 画面に出す所: 壁紙の画像を毎回貼り直す (1 回 1.3 秒・Windows の画面の処理も重くなる) のをやめ、
  デスクトップのアイコンの層のすぐ下に自分のウィンドウを 1 枚置いて、そこへ描いた絵の「変わった所だけ」を送る。
  壁紙の画像は、もしものときの控えとして 30 分ごとと画面の並びが変わったときだけ貼る
- 描き直し: 全体は 1 分ごと (と、取り寄せたデータが変わったとき)。1 秒ごとに描き直すのは
  AI の状態・AI のログ・今日の流れの 3 区画だけで、それも AI の記録が増えたときだけ
- AI の記録: 1 秒ごとに見るのは 24 時間以内に動いた記録 100 本ほどの更新時刻だけ。増えた行だけを読む
  (desk_live_collect)。新しい記録を探すのは 15 秒ごと (裏の流れ)
- 重い取り寄せは裏の流れ: Staff Ops 25 分・メール 5 分・最近の案件 2 分・Codex の席 10 秒
- PC の負荷 (12/15): 全体の CPU・メモリは 2 秒ごと、プロセスごとは 15 秒ごとに測り (desk_pcload・1 回 13 ミリ秒ほど)、
  上の CPU・メモリ・ディスクのカード 3 枚だけを 5 秒に 1 回まで描き直す
- 同時に 2 つ動かない (名前つきの mutex)。予定タスクの 5 分ごとの起動は、落ちていたときの立て直し用
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import datetime as dt
import json
import sys
import threading
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import pythoncom  # noqa: E402
import win32api  # noqa: E402
import win32com.client  # noqa: E402
import win32con  # noqa: E402
import win32event  # noqa: E402
import win32gui  # noqa: E402
import winerror  # noqa: E402
from PIL import ImageChops  # noqa: E402

import desk_collect as dc  # noqa: E402
import desk_draw  # noqa: E402
import desk_live_collect as lc  # noqa: E402
import desk_pcload  # noqa: E402
import refresh_ima_no_anken as one  # noqa: E402  (1 回きりの版。部品を使い回す)

MUTEX_NAME = "Local\\DesktopShinchokuWallpaper"
TICK = 1.0          # 1 秒ごと
SETTLE = 1.5        # 画面の並びが変わってから落ち着くまで待つ (秒)
WALL_EVERY = 1800   # 控えの壁紙を貼り直す間隔 (秒)
EVERY = {"tasks": 60, "mail": 300, "anken": 120, "codex": 10, "scan": 15}
FLOW_EVERY = 5      # 今日の流れは 1 画素がおよそ 45 秒なので、描き直しは 5 秒に 1 回まで
PC_EVERY = 5        # PC の負荷のカードの描き直しも 5 秒に 1 回まで (測るのは 2 秒ごと・プロセスは 15 秒ごと)

lock = threading.Lock()
shared: dict = {"slow_version": 0}
live = lc.LiveClaude()
pc = desk_pcload.PcLoad()
_last_err: dict[str, float] = {}


def log_error(where: str) -> None:
    """同じ所の失敗は 1 時間に 1 回だけ残す。"""
    now = time.time()
    if now - _last_err.get(where, 0) < 3600:
        return
    _last_err[where] = now
    with one.ERRLOG.open("a", encoding="utf-8") as f:
        f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + f"[{where}] " + traceback.format_exc() + "\n")


# ================= 裏の流れ: 重い取り寄せ =================
def slow_worker() -> None:
    pythoncom.CoInitialize()
    sh = win32com.client.Dispatch("WScript.Shell")
    due = {k: 0.0 for k in EVERY}
    while True:
        now = time.time()
        for key, every in EVERY.items():
            if now < due[key]:
                continue
            due[key] = now + every
            try:
                if key == "scan":
                    live.scan()
                    continue
                if key == "tasks":
                    val = dc.fetch_tasks()
                elif key == "mail":
                    val = dc.fetch_mail()
                elif key == "codex":
                    val = dc.codex_sessions()
                else:
                    val = dc.collect_anken(sh)
                    one.rebuild_folder(sh, val)
                with lock:
                    if shared.get(key) != val:
                        shared[key] = val
                        if key in ("tasks", "mail"):  # Codex の席は 1 秒ごとの区画の描き直しで拾う
                            shared["slow_version"] += 1
            except Exception:
                log_error("slow:" + key)
        time.sleep(1)


def section_sigs(data: dict) -> dict:
    """区画ごとの「見えている中身」の目印。目印が同じ区画は描き直さない。
    時刻で変わる所 (「最後」の何分前・1 時間の数) は、毎分の全体の描き直しで拾う。"""
    cl, cx = data["claude"], data["codex"]
    status = (tuple((s["path"], s["state"], s["doing"], s["sub_active"], int(s["mtime"] // 60), len(s["events"]),
                     s["events"][-1][0] if s["events"] else 0) for s in cl),
              tuple((s.get("title"), int(s["mtime"] // 60)) for s in cx))
    log = tuple((s["path"], s["title"], len(s["events"]), s["events"][-1][0] if s["events"] else 0) for s in cl)
    flow = tuple((x["path"], len(x["ev"])) for x in data["timeline"]) + (status,)
    p = data.get("pc") or {}
    r = lambda v: None if v is None else round(v)  # noqa: E731
    pcs = (r(p.get("cpu")), round(p.get("mem_used", 0), 1), tuple(r(v) for v in p.get("cpu_bars", [])),
           tuple(r(v) for v in p.get("mem_bars", [])), tuple((n, round(v, 1)) for n, v in p.get("top_cpu", [])[:2]),
           tuple((n, round(v, 1)) for n, v in p.get("top_mem", [])[:2]), tuple((n, round(f)) for n, f, _t in p.get("disks", [])))
    return {"status": status, "log": log, "flow": flow, "pc": pcs}


def gather() -> dict:
    with lock:
        tasks, note = shared.get("tasks", ([], "読み込み中"))
        mail = shared.get("mail") or {"at": "", "pending": 0, "high": 0, "rows": [], "note": "読み込み中"}
        codex = shared.get("codex", [])
    snap = pc.snapshot()
    return {"now": dt.datetime.now(), "tasks": tasks, "task_note": note, "mail": mail, "tasks_at": dc.tasks_fetched_at(),
            "daily": dc.daily_ai(), "stats": dc.record_daily(tasks, mail, snap["disks"]),
            "timeline": live.timeline(), "claude": live.sessions(), "codex": codex, "pc": snap,
            "procs": {"claude": 0, "codex": 0}, "history": [], "anken": [], "acts": {}, "downloads": [], "disks": snap["disks"]}


# ================= 画面に出す所: アイコンの裏のウィンドウ =================
class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG), ("biPlanes", wt.WORD),
                ("biBitCount", wt.WORD), ("biCompression", wt.DWORD), ("biSizeImage", wt.DWORD),
                ("biXPelsPerMeter", wt.LONG), ("biYPelsPerMeter", wt.LONG), ("biClrUsed", wt.DWORD),
                ("biClrImportant", wt.DWORD)]


gdi32 = ctypes.windll.gdi32
CLASS_NAME = "DesktopShinchokuLive"


class DeskWindow:
    """デスクトップのアイコンの層のすぐ下に置く 1 枚のウィンドウ。絵 (img) の一部をそのまま映す。"""

    def __init__(self):
        self.hwnd = 0
        self.parent = 0
        self.img = None
        wc = win32gui.WNDCLASS()
        wc.lpszClassName = CLASS_NAME
        wc.lpfnWndProc = self._proc
        wc.hInstance = win32api.GetModuleHandle(None)
        wc.hCursor = win32gui.LoadCursor(0, win32con.IDC_ARROW)
        try:
            win32gui.RegisterClass(wc)
        except win32gui.error:
            pass
        self.hinst = wc.hInstance

    def _proc(self, h, msg, wp, lp):
        if msg == win32con.WM_PAINT:
            hdc, ps = win32gui.BeginPaint(h)
            try:
                self._blit(hdc, ps[2])
            finally:
                win32gui.EndPaint(h, ps)
            return 0
        if msg == win32con.WM_ERASEBKGND:
            return 1
        if msg == win32con.WM_NCHITTEST:
            return -1  # HTTRANSPARENT: クリックは下へ通す
        return win32gui.DefWindowProc(h, msg, wp, lp)

    def _blit(self, hdc, rect) -> None:
        if self.img is None:
            return
        W, H = self.img.size
        l, t, r, b = max(0, rect[0]), max(0, rect[1]), min(W, rect[2]), min(H, rect[3])
        if r <= l or b <= t:
            return
        data = self.img.crop((l, t, r, b)).tobytes("raw", "BGRX")
        bmi = BITMAPINFOHEADER(ctypes.sizeof(BITMAPINFOHEADER), r - l, -(b - t), 1, 32, 0, 0, 0, 0, 0, 0)
        gdi32.SetDIBitsToDevice(hdc, l, t, r - l, b - t, 0, 0, 0, b - t, data, ctypes.byref(bmi), 0)

    def healthy(self) -> bool:
        progman = win32gui.FindWindow("Progman", None)
        return bool(self.hwnd) and win32gui.IsWindow(self.hwnd) and progman == self.parent \
            and win32gui.GetParent(self.hwnd) == progman

    def attach(self, size) -> None:
        """Progman の子として、アイコンの層 (SHELLDLL_DefView) のすぐ下に置く (Windows 11 24H2 以降の形)。
        古い形 (アイコンの層が別の WorkerW にある) のときは、その裏の WorkerW の子にする。"""
        if self.hwnd and win32gui.IsWindow(self.hwnd):
            win32gui.DestroyWindow(self.hwnd)
        progman = win32gui.FindWindow("Progman", None)
        win32gui.SendMessageTimeout(progman, 0x052C, 0, 0, win32con.SMTO_NORMAL, 1000)
        defview = win32gui.FindWindowEx(progman, 0, "SHELLDLL_DefView", None)
        parent, after = progman, defview
        if not defview:
            found = []

            def cb(h, _):
                if win32gui.FindWindowEx(h, 0, "SHELLDLL_DefView", None):
                    found.append(h)
                return True
            win32gui.EnumWindows(cb, None)
            if found:
                nxt = win32gui.FindWindowEx(0, found[0], "WorkerW", None)
                parent, after = (nxt or progman), win32con.HWND_TOP
        w, h = size
        self.hwnd = win32gui.CreateWindowEx(win32con.WS_EX_LAYERED | win32con.WS_EX_NOACTIVATE | win32con.WS_EX_TRANSPARENT,
                                            CLASS_NAME, "desktop-shinchoku", win32con.WS_CHILD | win32con.WS_VISIBLE,
                                            0, 0, w, h, parent, 0, self.hinst, None)
        win32gui.SetLayeredWindowAttributes(self.hwnd, 0, 255, win32con.LWA_ALPHA)
        win32gui.SetWindowPos(self.hwnd, after, 0, 0, w, h, win32con.SWP_NOACTIVATE | win32con.SWP_SHOWWINDOW)
        self.parent = progman

    def keep_order(self) -> None:
        """壁紙の貼り直しなどで、壁紙を描くウィンドウ (WorkerW) が自分の上に来ることがある。
        アイコンの層のすぐ下にいなければ、そこへ戻す (毎秒・数マイクロ秒)。"""
        if not self.hwnd or self.parent != win32gui.FindWindow("Progman", None):
            return
        defview = win32gui.FindWindowEx(self.parent, 0, "SHELLDLL_DefView", None)
        if defview and win32gui.GetWindow(defview, win32con.GW_HWNDNEXT) != self.hwnd:
            win32gui.SetWindowPos(self.hwnd, defview, 0, 0, 0, 0,
                                  win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_NOACTIVATE)

    def show(self, img, rects=None) -> None:
        """絵を差し替え、変わった所 (rects・無ければ全体) だけを描き直させる。"""
        self.img = img
        if not self.hwnd:
            return
        if rects is None:
            win32gui.InvalidateRect(self.hwnd, None, False)
        else:
            for r in rects:
                win32gui.InvalidateRect(self.hwnd, tuple(int(v) for v in r), False)
        win32gui.UpdateWindow(self.hwnd)


def set_wallpaper_async(img) -> None:
    def run():
        try:
            img.save(one.WALL)
            one.set_wallpaper(one.WALL)
        except Exception:
            log_error("wallpaper")
    threading.Thread(target=run, daemon=True).start()


# ================= 表の流れ: 1 秒ごと =================
def main() -> None:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
    handle = win32event.CreateMutex(None, False, MUTEX_NAME)
    if win32api.GetLastError() == winerror.ERROR_ALREADY_EXISTS:
        return  # もう動いている
    shared["tasks"] = dc.fetch_tasks(max_age=float("inf"))  # 起動直後は控えで描く
    shared["mail"] = dc.fetch_mail(cached_only=True)
    shared["codex"] = dc.codex_sessions()
    live.scan()
    threading.Thread(target=slow_worker, daemon=True).start()

    win = DeskWindow()
    img = None
    shown_sig, shown_minute, shown_slow, shown_live = None, None, -1, -1
    sigs: dict = {}
    last_flow = last_pc = 0.0
    pending_sig, pending_since = None, 0.0
    last_wall = 0.0
    data: dict = {}
    while True:
        t0 = time.time()
        try:
            win32gui.PumpWaitingMessages()
            mons = one.monitors()
            sig = json.dumps(sorted(mons))
            now = time.time()
            if sig != pending_sig:
                pending_sig, pending_since = sig, now
            settled = now - pending_since >= SETTLE
            layout_changed = sig != shown_sig and settled
            win.keep_order()
            live.poll()
            try:
                pc.tick(now)  # 決めた間隔のときだけ測る (2 秒・15 秒)
            except Exception:
                log_error("pcload")
            with lock:
                slow_v = shared["slow_version"]
            minute = int(now // 60)
            if layout_changed or not win.healthy():
                if settled:
                    data = gather()
                    img = desk_draw.render_image(mons, data)
                    win.attach(img.size)
                    win.show(img)
                    set_wallpaper_async(img.copy())
                    last_wall = now
                    shown_sig, shown_minute, shown_slow, shown_live = sig, minute, slow_v, live.version
                    sigs, last_flow, last_pc = section_sigs(data), now, now
            elif minute != shown_minute or slow_v != shown_slow:
                data = gather()
                new = desk_draw.render_image(mons, data)
                box = ImageChops.difference(new, img).getbbox() if img is not None and img.size == new.size else None
                img = new
                win.show(img, [box] if box else ([] if img is not None else None))
                shown_minute, shown_slow, shown_live = minute, slow_v, live.version
                sigs, last_flow, last_pc = section_sigs(data), now, now
                if now - last_wall >= WALL_EVERY:
                    set_wallpaper_async(img.copy())
                    last_wall = now
                one.STATE.write_text(json.dumps({"sig": sig, "at": now, "mode": "live"}), encoding="utf-8")
            else:
                with lock:
                    codex = shared.get("codex", [])
                # 流れを 5 秒待たせたときも次の秒で拾えるよう、目印は毎秒作り直す (1 回 1 ミリ秒ほど)
                if img is not None:
                    data = dict(data, claude=live.sessions(), timeline=live.timeline(), codex=codex,
                                pc=pc.snapshot(), now=dt.datetime.now())
                    new_sigs = section_sigs(data)
                    names = [k for k in ("status", "log") if new_sigs[k] != sigs.get(k)]
                    if new_sigs["flow"] != sigs.get("flow") and now - last_flow >= FLOW_EVERY:
                        names.append("flow")
                        last_flow = now
                    if new_sigs["pc"] != sigs.get("pc") and now - last_pc >= PC_EVERY:
                        names.append("pc")
                        last_pc = now
                    if names:
                        rects = desk_draw.render_partial(img, data, tuple(names))
                        if rects:
                            win.show(img, rects)
                        for k in names:
                            sigs[k] = new_sigs[k]
                    shown_live = live.version
        except Exception:
            log_error("tick")
            time.sleep(10)
        # 次の 1 秒の区切りまで、メッセージを処理しながら待つ
        while True:
            win32gui.PumpWaitingMessages()
            left = TICK - (time.time() - t0)
            if left <= 0:
                break
            time.sleep(min(0.1, left))
    del handle


if __name__ == "__main__":
    try:
        main()
    except BaseException:
        with one.ERRLOG.open("a", encoding="utf-8") as f:  # 常駐が落ちたときの原因を残す
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + "[daemon died] " + traceback.format_exc() + "\n")
        raise
