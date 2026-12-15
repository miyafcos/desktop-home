"""デスクトップを最新にする (予定タスク Desktop-Shinchoku-Wallpaper で 10 分ごと + ログオン時に裏で動く)。

1. 「1_いまの案件」フォルダ (エクスプローラーのクイックアクセスに固定) を、最近開いた案件フォルダで作り直す。
2. 画面 3 枚にまたがる壁紙を描く (desk_draw.py)。集める物は desk_collect.py。
"""
from __future__ import annotations

import ctypes
import datetime as dt
import json
import sys
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import win32api  # noqa: E402
import win32com.client  # noqa: E402

import desk_collect as dc  # noqa: E402
import desk_draw  # noqa: E402

OUT = Path.home() / "Desktop" / "1_いまの案件"
MADE = HERE / "_made.txt"
WALL = HERE / "wallpaper_dashboard.png"
ERRLOG = HERE / "error.log"
STATE = HERE / "last_run.json"  # 前回の画面の並びと時刻
INTERVAL = 10 * 60 - 30


def rebuild_folder(sh, items) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    if MADE.exists():
        for name in MADE.read_text(encoding="utf-8").splitlines():
            p = OUT / name
            if name.endswith(".lnk") and p.exists():
                p.unlink(missing_ok=True)  # 同時に動いた回が先に消していても止まらない
    made: list[str] = []
    for rank, (root, m, _f) in enumerate(items, 1):
        stamp = time.strftime("%m-%d", time.localtime(m))
        name = f"{rank:02d} {stamp} {Path(root).name}.lnk"  # 名前順 = 新しい順
        for ch in '<>:"/|?*':
            name = name.replace(ch, "_")
        if name.lower() in (n.lower() for n in made):
            name = name[:-4] + f" ({Path(root).parent.name}).lnk"
        if (OUT / name).exists():  # 自分で置いた物は上書きしない
            continue
        s = sh.CreateShortcut(str(OUT / name))
        s.TargetPath = root
        s.Description = root
        s.Save()
        made.append(name)
    MADE.write_text("\n".join(made), encoding="utf-8")


def monitors():
    out = []
    for h, _dc, _r in win32api.EnumDisplayMonitors():
        info = win32api.GetMonitorInfo(h)
        l, t, r, b = info["Monitor"]
        wl, wt, wr, wb = info["Work"]  # タスクバーを除いた範囲
        out.append((l, t, r - l, b - t, bool(info["Flags"] & 1), wl, wt, wr - wl, wb - wt))
    return out


def set_wallpaper(path: Path) -> None:
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Control Panel\Desktop", 0, winreg.KEY_SET_VALUE) as k:
        winreg.SetValueEx(k, "WallpaperStyle", 0, winreg.REG_SZ, "22")  # 画面をまたいで 1 枚
        winreg.SetValueEx(k, "TileWallpaper", 0, winreg.REG_SZ, "0")
    ctypes.windll.user32.SystemParametersInfoW(20, 0, str(path), 3)


def collect_data(fast: bool = False) -> dict:
    """fast: 画面の並びが変わった直後。古い壁紙が引き伸ばされて崩れて見える間を短くするため、
    重い取り寄せ (Staff Ops・メール・案件の更新数) をせず控えで描く。次の回に全部取り直す。"""
    import desk_pcload
    pl = desk_pcload.PcLoad()  # CPU は、ここから集め終わるまでの平均になる
    sh = win32com.client.Dispatch("WScript.Shell")
    anken = dc.collect_anken(sh)
    rebuild_folder(sh, anken)
    cl, cx = dc.claude_sessions(), dc.codex_sessions()
    procs = dc.process_counts()
    now_t = time.time()
    history = dc.record_history({"t": now_t,
                                  "claude_active": sum(1 for s in cl if now_t - s["mtime"] < 600),
                                  "codex_active": sum(1 for s in cx if now_t - s["mtime"] < 600),
                                  "claude_proc": procs["claude"], "codex_proc": procs["codex"]})
    tasks, note = dc.fetch_tasks(max_age=float("inf") if fast else dc.TASK_MAX_AGE)
    data = {"now": dt.datetime.now(), "tasks": tasks, "task_note": note, "tasks_at": dc.tasks_fetched_at(), "mail": dc.fetch_mail(cached_only=fast),
            "backup": dc.backup_state(), "claude": cl, "codex": cx, "procs": procs, "history": history,
            "anken": anken, "acts": {} if fast else {r: dc.activity(r) for r, _m, _f in anken[:10]},
            "downloads": dc.collect_downloads(), "disks": dc.disks()}
    data["daily"] = dc.daily_ai()
    data["timeline"] = dc.day_timeline()
    pl.tick()
    data["pc"] = pl.snapshot()
    data["stats"] = dc.record_daily(tasks, data["mail"], data["pc"]["disks"])
    return data


def main() -> None:
    """1 分ごとに呼ばれる。画面の並びが変わったか、前回から 10 分たったときだけ作り直す。"""
    ctypes.windll.shcore.SetProcessDpiAwareness(2)  # 画面の大きさを本当の画素で取る
    mons = monitors()
    sig = json.dumps(sorted(mons))
    try:
        st = json.loads(STATE.read_text(encoding="utf-8"))
    except Exception:
        st = {}
    if "--if-due" in sys.argv and st.get("sig") == sig and time.time() - st.get("at", 0) < INTERVAL:
        return
    fast = "--if-due" in sys.argv and st.get("sig") != sig  # 画面をつないだ・外した直後
    desk_draw.render(WALL, mons, collect_data(fast))
    if "--no-wallpaper" not in sys.argv:
        set_wallpaper(WALL)
        # 速い回は控えで描いたので、次の 1 分後の回で全部取り直す
        at = time.time() - INTERVAL if fast else time.time()
        STATE.write_text(json.dumps({"sig": sig, "at": at}), encoding="utf-8")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        with ERRLOG.open("a", encoding="utf-8") as f:  # 裏で動くので失敗は記録に残す
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + traceback.format_exc() + "\n")
        raise
