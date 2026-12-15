"""画面 1〜3 枚にまたがる 1 枚の壁紙を描く (4 版・2026-12-14)。

4 版: 数字の見せ方を stat() 1 つに (色は点だけ)。
11 版 (12/15): 上のカードから「期日を過ぎた」と「バックアップ」(とドライブの空きの警告) を外し、右に PC の CPU・メモリ・ディスクの 3 枚。
     CPU とメモリは 60 分の推移 (3 分ごと) と、いま多く使っているプロセス。3 枚は 5 秒ごとに描き直す区画。
10 版: データ図解の基準に合わせる (青みのない暗い面・状態の 4 色と系列 2 色を分ける・棒は上だけ丸め 2px 空け・字には色を塗らない)。
9 版: 左の画面は「今日の流れ」(席 × 時刻の帯・同時に動いた席・返事までの時間)。
8 版: 監視画面 (Grafana など) にならい、同じ幅のパネルのマス目に。表は細いパネルに入れ、数字と時刻は右ぞろえ。
7 版: カードに 14 日の棒・前日比、左の画面に毎日の推移 (30 日) と時間帯。
6 版: AI は状態の表 (1 席 1 行) と、全部の席の出来事のログ。
5 版: 見て何をするかが言えない物は外した (ダウンロード・手を動かした案件・AI の時間ごとのマス)。
     AI は「あなたを待っている席」(質問している席が先頭・最後の一文)。バックアップと空きはおかしいときだけカードに。

3 版の方針 (使う人の指摘から):
- 全部の区画を同じ作りにそろえる。角の丸い面・同じ余白・同じ見出し・同じ字の段・同じ行の高さ・同じタグの形。
  色は意味だけに使う (赤 = 遅れ・止まっている / 黄 = 近い / 緑 = Claude・進んでいる / 青 = Codex)
- 余白を残さない。区画は縦に詰めて流し込み、一覧は区画の高さいっぱいまで出す
- メールは急ぎの区別をやめ、経過日数の多い順に「6日」と出す
- 締切の山・担当ごとの詰まりは外した
画面の枚数ごとに別の並べ方 (layout_one / layout_two / layout_three)。タスクバーの下には描かない。
"""
from __future__ import annotations

import datetime as dt
import re
import time
from collections import Counter, defaultdict
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageChops

WEEK = "月火水木金土日"
MAIL_DAYS = 7  # これ以上たった未返信は出さない

# ---- デザインの決まり (ここ以外で色・字の大きさ・余白を決めない) ----
# 面は青みのない灰色 (ページ #0e0f11・区画 #1b1c1f)。目盛りの線は面から 1 段だけ明るい細い線。
BG_TOP, BG_BOT = (14, 15, 17), (14, 15, 17)
SURFACE = (27, 28, 31)          # 区画の面
SURFACE_ALT = (33, 34, 38)      # 一覧の 1 行おきの面
STROKE = (48, 48, 50)           # 目盛りの線・枠
BASELINE = (71, 71, 74)         # 棒の根元の線
FG, MUTED, FAINT = (239, 239, 239), (156, 156, 156), (112, 112, 114)
# 状態の色 (意味が「悪い・注意・良い」のときだけ。必ず文字のラベルか目印と組にする)
RED, AMBER, GREEN, GRAY = (220, 60, 61), (251, 179, 21), (10, 172, 35), (110, 112, 118)
# 系列の色 (何の数かを表す。検査で色覚の違いを含めて合格: 青 #338ced・橙 #e76624)
BLUE = (51, 140, 237)           # 1 つ目の系列・Claude・あなたの指示
ORANGE = (231, 102, 36)         # 2 つ目の系列・Codex
RED_SURFACE = (82, 46, 52)      # 赤い区画の面
T_NUM, T_TITLE, T_BODY, T_SMALL, T_TINY = 22, 13, 11, 9.5, 8.5
ROW = 18                         # 一覧の行の高さ
PAD = 12                         # 区画の内側の余白
GAP = 10                         # 区画どうしの間
MARGIN = 14                      # 画面の端
RADIUS = 9
HEAD = 30                        # 区画の見出しの高さ
FONT_R = r"C:\Windows\Fonts\YuGothM.ttc"  # BIZ UD は小さい字で 8 と 0 が潰れるため游ゴシック
FONT_B = r"C:\Windows\Fonts\YuGothB.ttc"
_fonts: dict = {}
# 字の絵と幅を覚えて使い回す (1 秒ごとの描き直しで、同じ字を毎回描き起こさないように)
# ponytail: 上限を超えたら全部捨てる素朴な形。字の種類が増えて捨てる回数が多ければ、古い順に捨てる形にする
_glyphs: dict = {}
_widths: dict = {}
_CACHE_MAX = 40000


def _len(d, t: str, fo) -> float:
    k = (t, id(fo))
    v = _widths.get(k)
    if v is None:
        if len(_widths) > _CACHE_MAX:
            _widths.clear()
        v = _widths[k] = d.textlength(t, font=fo)
    return v


def _draw_text(d, x, y, t: str, fo, fill, anchor) -> None:
    """d.text と同じ見た目で描く。字の形 (濃淡の型) は覚えておき、2 回目からは型を押すだけにする。"""
    xi, yi = int(round(x)), int(round(y))
    k = (t, id(fo), anchor)
    g = _glyphs.get(k)
    if g is None:
        if len(_glyphs) > _CACHE_MAX // 4:
            _glyphs.clear()
        try:
            g = _glyphs[k] = fo.getmask2(t, "L", anchor=anchor)
        except Exception:
            d.text((xi, yi), t, font=fo, fill=fill, anchor=anchor)
            return
    mask, off = g
    d.draw.draw_bitmap((xi + off[0], yi + off[1]), mask, d._getink(fill)[0])


# ================= 道具 =================
class Pane:
    """1 つの区画に描くための道具。座標は区画の中の論理座標、s は字と線の倍率。"""

    def __init__(self, d: ImageDraw.ImageDraw, x0, y0, w, h, s=1.0):
        self.d, self.x0, self.y0, self.w, self.h, self.s = d, x0, y0, w, h, s

    def f(self, size, bold=False):
        key = (max(6, round(size * self.s)), bold)
        if key not in _fonts:
            _fonts[key] = ImageFont.truetype(FONT_B if bold else FONT_R, key[0])
        return _fonts[key]

    def text(self, x, y, t, size=T_BODY, bold=False, fill=FG, maxw=None, anchor="la"):
        fo = self.f(size, bold)
        t = str(t)
        if maxw is not None:
            if maxw <= 4:
                return 0
            t = fit(self.d, t, fo, maxw * self.s)
        _draw_text(self.d, self.x0 + x * self.s, self.y0 + y * self.s, t, fo, fill, anchor)
        return _len(self.d, t, fo) / self.s

    def tw(self, t, size=T_BODY, bold=False):
        return _len(self.d, str(t), self.f(size, bold)) / self.s

    def _b(self, x0, y0, x1, y1):
        s = self.s
        return (self.x0 + x0 * s, self.y0 + y0 * s, self.x0 + x1 * s, self.y0 + y1 * s)

    def rect(self, x0, y0, x1, y1, fill=None):
        if x1 > x0 and y1 > y0:
            self.d.rectangle(self._b(x0, y0, x1, y1), fill=fill)

    def rrect(self, x0, y0, x1, y1, r=RADIUS, fill=None, outline=None, width=1):
        if x1 > x0 and y1 > y0:
            self.d.rounded_rectangle(self._b(x0, y0, x1, y1), radius=round(r * self.s), fill=fill, outline=outline,
                                     width=max(1, round(width * self.s)) if outline else 0)

    def line(self, x0, y0, x1, y1, fill=STROKE, width=1):
        self.d.line(self._b(x0, y0, x1, y1), fill=fill, width=max(1, round(width * self.s)))

    def bar(self, x0, y0, x1, y1, fill, r=3.0):
        """棒 1 本。上の角だけ丸め、根元 (y1) は四角にする。"""
        if x1 - x0 < 0.5 or y1 - y0 < 0.5:
            return
        r = min(r, (x1 - x0) / 2, y1 - y0)
        self.rrect(x0, y0, x1, y1, r=r, fill=fill)
        self.rect(x0, max(y0, y1 - r), x1, y1, fill=fill)

    def dot(self, x, y, r, fill):
        self.d.ellipse(self._b(x - r, y - r, x + r, y + r), fill=fill)

    def tag(self, x, y, label, color, right=False):
        """タグは 1 種類だけ: 色を薄く敷いた面に、同じ色の字。"""
        w = self.tw(label, T_TINY, True) + 8
        x0 = x - w if right else x
        self.rrect(x0, y + 2, x0 + w, y + ROW - 4, r=4, fill=mix(SURFACE, color, 0.22))
        self.text(x0 + w / 2, y + ROW / 2 - 1, label, T_TINY, True, color, anchor="mm")
        return w

    def sub(self, x, y, w, h) -> "Pane":
        return Pane(self.d, self.x0 + x * self.s, self.y0 + y * self.s, w * self.s, h * self.s, self.s)

    @property
    def W(self):
        return self.w / self.s

    @property
    def H(self):
        return self.h / self.s


_fits: dict = {}


def fit(d, text: str, f, maxw: float) -> str:
    if _len(d, text, f) <= maxw:
        return text
    k = (text, id(f), int(maxw))
    if k in _fits:
        return _fits[k]
    if len(_fits) > _CACHE_MAX // 4:
        _fits.clear()
    lo, hi = 0, len(text)  # 入る長さを二分探索で探す (1 字ずつ削るより速い)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if d.textlength(text[:mid] + "…", font=f) <= maxw:
            lo = mid
        else:
            hi = mid - 1
    _fits[k] = text[:lo] + "…"
    return _fits[k]


def clean(text) -> str:
    return "".join(ch for ch in str(text or "") if ord(ch) < 0x10000 and ch != "\ufe0f").strip()


def short_title(title: str) -> str:
    t = re.sub(r"^【[^】]*】|^\[[^\]]*\]", "", clean(title)).strip()
    return t or clean(title)


def parent_short(t) -> str:
    return re.sub(r"[【】\[\]]", "", clean(t.get("parentTaskName") or ""))


def due(t) -> dt.date | None:
    try:
        return dt.date.fromisoformat(t["dueDate"][:10]) if t.get("dueDate") else None
    except ValueError:
        return None


def status_of(t, today: dt.date) -> str:
    st = t.get("status")
    if st == "blocked":
        return "停止"
    if st == "active":
        return "進行中"
    sd = t.get("startDate")
    if sd and sd[:10] <= today.isoformat():
        return "着手遅れ"
    return ""


ST_COLOR = {"停止": RED, "進行中": GREEN, "着手遅れ": AMBER}


def ago_min(ts: float) -> str:
    m = int((time.time() - ts) / 60)
    if m < 1:
        return "今"
    if m < 60:
        return f"{m}分前"
    if m < 24 * 60:
        return f"{m // 60}時間前"
    return f"{m // 1440}日前"


def mix(a, b, k):
    k = max(0.0, min(1.0, k))
    return tuple(int(a[i] * (1 - k) + b[i] * k) for i in range(3))


def short_num(n: int) -> str:
    return f"{n / 1000:.0f}k" if n >= 10000 else f"{n / 1000:.1f}k" if n >= 1000 else str(n)


def age_color(days: float):
    return RED if days >= 5 else AMBER if days >= 3 else MUTED


# ================= 区画 (全部この形) =================
def panel(p: Pane, title, sub="", alert=False) -> Pane:
    """面を敷いて見出しを書き、中身を描く Pane を返す (見出しの下・内側の余白の内)。"""
    p.rrect(0, 0, p.W, p.H, fill=RED_SURFACE if alert else SURFACE)
    p.text(PAD, PAD - 1, title, T_TITLE, True, RED if alert else FG)
    if sub:
        tw = p.tw(title, T_TITLE, True)
        p.text(PAD + tw + 8, PAD + 1, sub, T_SMALL, fill=FAINT, maxw=p.W - 2 * PAD - tw - 8)
    return p.sub(PAD, HEAD, p.W - 2 * PAD, p.H - HEAD - PAD + 4)


def more(p: Pane, n, unit="件"):
    if n > 0:
        p.text(p.W, p.H - ROW + 3, f"ほか {n} {unit}", T_SMALL, fill=FAINT, anchor="ra")


# ================= 集計 =================
def mail_rows(mail) -> list[tuple]:
    out = []
    for r in mail.get("rows", []):
        age = float(r[3])
        if age < MAIL_DAYS:
            out.append((r[1], r[2], age, bool(r[4]) if len(r) > 4 else False))
    return sorted(out, key=lambda r: -r[2])  # 日数の多い順


def summarize(data) -> dict:
    now = data["now"]
    today = now.date()
    dated = sorted([(due(t), t) for t in data["tasks"] if due(t)], key=lambda x: x[0])
    by_day = defaultdict(list)
    for d, t in dated:
        if d >= today:
            by_day[d].append(t)
    week = [today + dt.timedelta(days=i) for i in range(1, 8)]
    t = time.time()
    return {"now": now, "today": today, "tasks": data["tasks"], "overdue": [t_ for d, t_ in dated if d < today],
            "by_day": by_day, "peak_day": max(week, key=lambda d: len(by_day[d])),
            "week_n": sum(len(by_day[d]) for d in week), "mails": mail_rows(data["mail"]),
            "cl": data["claude"], "cx": data["codex"],
            "cl10": [s for s in data["claude"] if t - s["mtime"] < 600],
            "cx10": [s for s in data["codex"] if t - s["mtime"] < 600]}


# ================= 上: 数字のカード =================
def stats_series(data, key, days=14):
    """記録した日ごとの値 (期日を過ぎた・メール)。記録の無い日は None。"""
    st = data.get("stats") or {}
    today = dt.date.today()
    return [(st.get((today - dt.timedelta(days=days - 1 - i)).isoformat()) or {}).get(key) for i in range(days)]


def cards_of(m, data) -> list[dict]:
    """仕事のカード 4 枚。数字と 14 日の棒。棒は「日ごとにどう変わっているか」を見るため。
    bars: [(値, 色)]・hl: 目立たせる位置・axis: (左の目盛, 右の目盛)。
    「期日を過ぎた」は下の「やること」の頭に出ているので、カードからは外した (11 版)。"""
    today = m["today"]
    tt = m["by_day"][today]
    mails = m["mails"]
    old5 = sum(1 for r in mails if r[2] >= 5)
    pk = m["peak_day"]
    daily = data.get("daily") or {}

    # 締切: 今日から 14 日
    fut = [(len(m["by_day"][today + dt.timedelta(days=i)]), BLUE if (today + dt.timedelta(days=i)).weekday() < 5 else mix(SURFACE, BLUE, 0.45)) for i in range(14)]
    pk_i = (pk - today).days
    # メール: 古い順 (6 日 → 0 日)
    age_n = Counter(int(r[2]) for r in mails)
    mail_bars = [(age_n.get(k, 0), RED if k >= 5 else AMBER if k >= 3 else BLUE) for k in range(6, -1, -1)]
    # あなたの指示と AI の席: 14 日
    pr = (daily.get("prompts") or [0] * 14)[-14:]
    clx = list(zip((daily.get("claude") or [0] * 14)[-14:], (daily.get("codex") or [0] * 14)[-14:]))
    avg = sum(pr[:-1]) / max(1, len(pr) - 1)

    def delta(seq):
        rec = [v for v in seq if v is not None]
        return (rec[-1] - rec[-2]) if len(rec) >= 2 else None

    mail_hist = stats_series(data, "mail")
    asks = [s for s in m["cl"] if s.get("state") == "ask" and time.time() - s["mtime"] < 6 * 3600]
    return [
        {"title": "今日が締切", "value": len(tt), "unit": "件", "alert": False, "hot": bool(tt),
         "note": f"山は {pk.month}/{pk.day} ({WEEK[pk.weekday()]}) {len(m['by_day'][pk])} 件", "bars": fut, "axis": ("今日", "14日後"), "hl": pk_i},
        {"title": "返していないメール", "value": len(mails), "unit": "件", "alert": old5 > 0, "delta": delta(mail_hist), "worse_up": True,
         "note": f"5 日以上 {old5} 件", "bars": mail_bars, "axis": ("6日前", "今日"), "hl": None},
        {"title": "あなたの指示", "value": pr[-1], "unit": "回", "alert": False,
         "note": f"14 日平均 {avg:.0f} 回・昨日 {pr[-2]} 回", "bars": [(v, BLUE) for v in pr], "axis": ("14日前", "今日"),
         "hl": len(pr) - 1, "avg": avg},
        {"title": "AI の席", "value": clx[-1][0] + clx[-1][1], "unit": "席", "alert": False,
         "note": f"青 Claude {clx[-1][0]}・橙 Codex {clx[-1][1]}・質問で止まり {len(asks)}", "stack": clx, "axis": ("14日前", "今日")},
    ]


# PC の負荷の色の境目 (%): 黄 = 注意・赤 = 足りない。ディスクは C: の空き (GB) で見る
CPU_WARN, CPU_BAD = 80, 95
MEM_WARN, MEM_BAD = 85, 95
DISK_WARN_GB, DISK_BAD_GB = 50, 20


def load_tone(v, warn, bad):
    return None if v is None else RED if v >= bad else AMBER if v >= warn else None


def top_note(rows, fmt) -> str:
    return ("多い " + "・".join(fmt(n, v) for n, v in rows[:2])) if rows else "多い物を測っています"


def pc_cards(data) -> list[dict]:
    """PC のカード 3 枚 (CPU・メモリ・ディスク)。CPU とメモリの棒は 60 分 (3 分ごとの平均・上端 100%)。
    見て何をするか: 重いときに、どのプロセスを閉じればよいか・C: を空ける要るかを決める。"""
    pc = data.get("pc") or {}
    axis = ("60分前", "今")

    def bars(seq, warn, bad):
        return [(v, RED if v >= bad else AMBER if v >= warn else BLUE) if v is not None else (None, BLUE) for v in seq]

    cpu, cb = pc.get("cpu"), [v for v in pc.get("cpu_bars", []) if v is not None]
    used, total = pc.get("mem_used"), pc.get("mem_total")
    mem = 100 * used / total if used and total else None
    cards = [
        {"title": "CPU", "value": "—" if cpu is None else f"{cpu:.0f}", "unit": "%", "alert": False,
         "tone": load_tone(cb[-1] if cb else cpu, CPU_WARN, CPU_BAD),
         "sub": f"60 分平均 {sum(cb) / len(cb):.0f}%・最大 {max(cb):.0f}%" if cb else "",
         "note": top_note(pc.get("top_cpu", []), lambda n, v: f"{n} {v:.0f}%"),
         "bars": bars(pc.get("cpu_bars", []), CPU_WARN, CPU_BAD), "top": 100, "axis": axis},
        {"title": "メモリ", "value": "—" if mem is None else f"{mem:.0f}", "unit": "%", "alert": False,
         "tone": load_tone(mem, MEM_WARN, MEM_BAD),
         "sub": f"{used:.1f} / {total:.0f} GB" if mem is not None else "",
         "note": top_note(pc.get("top_mem", []), lambda n, v: f"{n} {v:.1f}GB"),
         "bars": bars(pc.get("mem_bars", []), MEM_WARN, MEM_BAD), "top": 100, "axis": axis},
    ]
    dks = pc.get("disks") or []
    c = next((x for x in dks if x[0] == "C:"), dks[0] if dks else None)
    if c:
        name, free, tot = c
        meters = [(n, 1 - f / t if t else 0, RED if f < DISK_BAD_GB else AMBER if f < DISK_WARN_GB else GRAY)
                  for n, f, t in dks]
        hist = stats_series(data, "c_used")
        rec = [v for v in hist if v is not None]
        cards.append({"title": "ディスク", "value": f"{100 * (1 - free / tot):.0f}" if tot else "—", "unit": f"% ({name})",
                      "alert": False, "tone": RED if free < DISK_BAD_GB else AMBER if free < DISK_WARN_GB else None,
                      "delta": round(rec[-1] - rec[-2], 1) if len(rec) >= 2 else None, "delta_unit": "GB", "worse_up": True,
                      "note": "空き " + "・".join(f"{n} {f:.0f}GB" for n, f, _t in dks), "meters": meters})
    else:
        cards.append({"title": "ディスク", "value": "—", "unit": "", "alert": False, "note": "読めません"})
    return cards


def slot(bw):
    """棒の置き場の幅 bw から、棒の左の空きと棒の太さ (2px 空け・24px まで)。"""
    t = min(24.0, max(1.0, bw - 2.0))
    return (bw - t) / 2, t


def mini_bars(p: Pane, x, y, w, h, bars=None, stack=None, hl=None, avg=None, axis=None, top=None):
    """カードの中の小さな棒グラフ。物差しはそのカードの中だけ (最大を上端)。top を渡すと上端はその値 (% の 100 など)。
    値が None の所は記録が無いので棒を描かない。"""
    if axis:
        h -= 10
    vals = [v for v, _c in bars] if bars else [a + b for a, b in stack]
    n = len(vals)
    if not n:
        return
    mx = top or max([v for v in vals if v is not None] + [1])
    bw = w / n
    for i in range(n):
        bx = x + i * bw
        off, t = slot(bw)
        if bars:
            v, col = bars[i]
            if v:
                p.bar(bx + off, y + h - max(h * v / mx, 1.5), bx + off + t, y + h, col, r=2)
        else:
            a, b = stack[i]
            ha, hb = h * a / mx, h * b / mx
            if a:
                p.bar(bx + off, y + h - ha, bx + off + t, y + h, BLUE, r=0 if b else 2)
            if b:
                p.bar(bx + off, y + h - ha - hb, bx + off + t, y + h - ha - (1 if a else 0), ORANGE, r=2)
        if hl is not None and i == hl:
            p.text(bx + bw / 2, y - 2, "▼", T_TINY, fill=FG, anchor="mb")
    p.line(x, y + h, x + w, y + h, fill=BASELINE)
    if avg:
        ay = y + h - h * avg / mx
        p.line(x, ay, x + w, ay, fill=MUTED, width=1)
    if axis:
        p.text(x, y + h + 2, axis[0], T_TINY, fill=FAINT)
        p.text(x + w, y + h + 2, axis[1], T_TINY, fill=FAINT, anchor="ra")


def stat(p: Pane, x, y, label, value, unit="", tone=None, size=T_NUM, maxw=None):
    """数字の見せ方は全部これ 1 つ: 上に小さな見出し、下に数と単位を同じ基準線で。
    色は数字に塗らず、見出しの前の小さな点だけで知らせる (tone = RED/AMBER/GREEN/BLUE)。"""
    lx = x
    if tone:
        p.dot(x + 3, y + 6, 3, tone)
        lx += 11
    p.text(lx, y, label, T_SMALL, fill=MUTED, maxw=(maxw - (lx - x)) if maxw else None)
    base = y + 14 + size
    w = p.text(x, base, value, size, False, FG, anchor="ls")
    if unit:
        p.text(x + w + 3, base, unit, T_SMALL, fill=MUTED, anchor="ls")
    return base


def draw_cards(p: Pane, cards):
    n = len(cards)
    cw = (p.W - GAP * (n - 1)) / n
    for i, c in enumerate(cards):
        x = i * (cw + GAP)
        p.rrect(x, 0, x + cw, p.H, fill=SURFACE)
        tone = c.get("tone") or (RED if c["alert"] else AMBER if c.get("hot") else None)
        lw = min(cw * 0.42, 150)
        stat(p, x + PAD, PAD - 2, c["title"], c["value"], c["unit"], tone, maxw=cw - 2 * PAD)
        d = c.get("delta")
        if d:
            up = d > 0
            col = (RED if up else GREEN) if c.get("worse_up") else MUTED
            w_ = p.text(x + PAD, PAD + 42, "▲" if up else "▼", T_TINY, fill=col)
            p.text(x + PAD + w_ + 3, PAD + 42, f"{abs(d)}{c.get('delta_unit', '')} 前日比", T_TINY, fill=MUTED)
        elif c.get("sub"):
            p.text(x + PAD, PAD + 42, c["sub"], T_TINY, fill=MUTED, maxw=lw - 4)
        p.text(x + PAD, p.H - PAD - 9, c["note"], T_SMALL, fill=MUTED if c["alert"] else FAINT, maxw=cw - 2 * PAD)
        gx, gw, gh = x + PAD + lw, cw - 2 * PAD - lw, p.H - 2 * PAD - 16
        if c.get("bars") or c.get("stack"):
            mini_bars(p, gx, PAD, gw, gh, bars=c.get("bars"), stack=c.get("stack"), hl=c.get("hl"), avg=c.get("avg"),
                      axis=c.get("axis"), top=c.get("top"))
        elif c.get("meters"):
            meters(p, gx, PAD, gw, gh, c["meters"])


def meters(p: Pane, x, y, w, h, rows):
    """横の目盛り (ドライブごとの使用率)。rows: [(名前, 0〜1, 色)]。"""
    rh = min(24.0, h / max(1, len(rows)))
    for i, (name, frac, col) in enumerate(rows):
        ry = y + i * rh
        p.text(x, ry, name, T_TINY, fill=MUTED)
        p.text(x + w, ry, f"{100 * frac:.0f}%", T_TINY, fill=MUTED, anchor="ra")
        p.rrect(x, ry + 13, x + w, ry + 19, r=3, fill=SURFACE_ALT)
        if frac > 0:
            p.rrect(x, ry + 13, x + max(6.0, w * min(1.0, frac)), ry + 19, r=3, fill=col)


def freshness(data) -> str:
    at = data.get("tasks_at") or 0
    parts = [f"{data['now']:%H:%M} 更新"]
    if at:
        parts.append(f"タスク {time.strftime('%H:%M', time.localtime(at))}")
    if data["mail"].get("at"):
        parts.append(f"メール {str(data['mail']['at'])[-5:]}")
    if data.get("task_note"):
        parts.append(data["task_note"])
    return "・".join(parts)


# ================= やること =================
def draw_tasks(p: Pane, m, sub=""):
    """遅れ → 今日 → 明日 … を区画の高さいっぱいまで。"""
    today = m["today"]
    c = panel(p, "やること", sub or "今日だれに何を確かめるかを決める・遅れ → 今日 → 先の日")
    W = c.W
    groups = [("期日を過ぎた", m["overdue"], RED)]
    for i in range(60):
        d = today + dt.timedelta(days=i)
        if m["by_day"][d]:
            name = "今日" if i == 0 else "明日" if i == 1 else f"{i}日後"
            groups.append((f"{d.month}/{d.day} ({WEEK[d.weekday()]}) {name}", m["by_day"][d], AMBER if i <= 1 else FG))
    total = sum(len(g[1]) for g in groups)
    shown, y = 0, 0
    for gt, ts, col in groups:
        if not ts:
            continue
        if y > c.H - ROW * 2.5:
            break
        c.text(0, y + 2, gt, T_BODY, True, FG)
        if col in (RED, AMBER):
            c.dot(c.tw(gt, T_BODY, True) + 8, y + ROW / 2 + 1, 3, col)
        c.text(c.W, y + 3, f"{len(ts)} 件", T_SMALL, fill=FAINT, anchor="ra")
        y += ROW + 2
        late = gt == "期日を過ぎた"
        for k, t in enumerate(ts):
            if y > c.H - ROW * 1.6:
                break
            if k % 2 == 0:
                c.rrect(-4, y, W + 4, y + ROW, r=4, fill=SURFACE_ALT)
            x = 2
            if late:
                dl = (today - due(t)).days
                c.rrect(x, y + 4, x + 3, y + ROW - 4, r=1.5, fill=RED if dl >= 3 else AMBER)
                c.text(x + 32, y + 2, f"{dl}日", T_BODY, False, FG, anchor="ra")
                x += 38
            s = status_of(t, today)
            if s:
                x += c.tag(x, y, s, ST_COLOR[s]) + 6
            owner = clean(t.get("ownerName") or "")
            ow = 64
            par = parent_short(t)
            used = c.text(x, y + 3, par, T_SMALL, fill=MUTED, maxw=min(200, (W - x - ow) * 0.42)) + 6 if par else 0
            c.text(x + used, y + 2, short_title(t["title"]), T_BODY, fill=FG, maxw=W - x - used - ow - 4)
            c.text(W - 2, y + 3, owner or "担当なし", T_SMALL, fill=FAINT if owner else FG, anchor="ra", maxw=ow)
            if not owner:
                c.dot(W - 2 - c.tw("担当なし", T_SMALL) - 6, y + ROW / 2, 2.5, AMBER)
            y += ROW
            shown += 1
        y += 6
    more(c, total - shown)


# ================= 返していないメール (日数の多い順) =================
def mail_height(m, max_h):
    return min(max_h, HEAD + PAD + max(1, len(m["mails"])) * ROW + 6)


def draw_mail(p: Pane, m, note=""):
    rows = m["mails"]
    c = panel(p, "返していないメール", f"古い順に返す・7 日以内 {len(rows)} 件" + (f"・{note}" if note else ""))
    W = c.W
    n = int(c.H // ROW)
    if len(rows) > n:
        n -= 1  # 「ほか」の行を空ける
    for i, (who, subj, age, draft) in enumerate(rows[:n]):
        y = i * ROW
        if i % 2 == 0:
            c.rrect(-4, y, W + 4, y + ROW, r=4, fill=SURFACE_ALT)
        if age >= 3:
            c.rrect(0, y + 4, 3, y + ROW - 4, r=1.5, fill=age_color(age))
        c.text(32, y + 2, f"{int(age)}日", T_BODY, False, FG if age >= 3 else MUTED, anchor="ra")
        c.text(40, y + 3, clean(who), T_SMALL, fill=MUTED, maxw=120)
        dw = c.tag(W, y, "下書きあり", GREEN, right=True) + 6 if draft else 0
        c.text(168, y + 2, clean(subj).replace("Re: ", "").replace("RE: ", ""), T_BODY, fill=FG, maxw=W - 168 - dw)
    more(c, len(rows) - n)


# ================= 案件ごとの工程 (案件 × 21 日) =================
def project_rows(m, horizon):
    today = m["today"]
    end = today + dt.timedelta(days=horizon - 1)
    by_parent = defaultdict(list)
    for t in m["tasks"]:
        by_parent[clean(t.get("parentTaskName") or t["title"])].append(t)
    rows = []
    for parent, ts in by_parent.items():
        dated = [(due(t), t) for t in ts if due(t)]
        over = [t for d, t in dated if d < today]
        win = [(d, t) for d, t in dated if today <= d <= end]
        if not over and not win:
            continue
        nxt = min(win, key=lambda x: x[0]) if win else None
        rows.append({"parent": parent, "over": len(over), "blocked": sum(1 for t in ts if t.get("status") == "blocked"),
                     "win": win, "spans": [(t.get("startDate"), d) for d, t in win if t.get("startDate")],
                     "next": nxt, "rest": len(ts), "later": max((d for d, _ in dated), default=today) > end})
    rows.sort(key=lambda r: (-(r["over"] > 0 or r["blocked"] > 0), r["next"][0] if r["next"] else today, -r["over"]))
    return rows


def draw_projects(p: Pane, m, horizon=21):
    today = m["today"]
    rows_all = project_rows(m, horizon)
    risky = sum(1 for r in rows_all if r["over"] or r["blocked"])
    c = panel(p, "案件ごとの工程", f"重なる週と止まった案件を先に見つける・3 週間・{len(rows_all)} 案件・遅れか停止の {risky} 案件が上・数字は同じ日の工程数・赤枠は停止")
    W = c.W
    name_w = min(340, W * 0.3)
    tx0 = name_w + 30
    col = (W - tx0) / horizon
    hh = 26  # 日付の見出し
    rh = 22
    n = max(0, int((c.H - hh) // rh))
    if len(rows_all) > n:
        n -= 1
    rows = rows_all[:n]
    bottom = hh + rh * len(rows)
    for i in range(horizon):
        d = today + dt.timedelta(days=i)
        cx = tx0 + col * i
        weekend = d.weekday() >= 5
        if i == 0:
            c.rrect(cx, 0, cx + col, bottom, r=4, fill=mix(SURFACE, BLUE, 0.14))
        elif weekend:
            c.rect(cx, hh, cx + col, bottom, fill=mix(SURFACE, (0, 0, 0), 0.12))
        lab = f"{d.month}/{d.day}" if i == 0 or d.day == 1 or d.weekday() == 0 else f"{d.day}"
        c.text(cx + col / 2, 1, lab, T_TINY, i == 0, FG if not weekend else FAINT, anchor="ma")
        c.text(cx + col / 2, 12, WEEK[d.weekday()], T_TINY, fill=FAINT, anchor="ma")
    c.text(tx0 - 4, 12, "遅れ", T_TINY, fill=RED, anchor="ra")
    for r_i, r in enumerate(rows):
        ry = hh + r_i * rh
        if r_i % 2 == 0:
            c.rrect(-4, ry, tx0 - 4, ry + rh, r=4, fill=SURFACE_ALT)
        c.text(2, ry + 1, r["parent"], T_SMALL, True, FG, maxw=name_w - 6)
        if r["next"]:
            nd, nt = r["next"]
            owner = clean(nt.get("ownerName") or "")
            sub_ = f"次 {nd.month}/{nd.day} {short_title(nt['title'])}" + (f"・{owner}" if owner else "")
        else:
            sub_ = "これからの期日なし"
        c.text(2, ry + 12, sub_ + f"・残 {r['rest']}", T_TINY, fill=MUTED, maxw=name_w - 6)
        if r["over"]:
            c.tag(tx0 - 4, ry + 2, f"遅れ {r['over']}", RED, right=True)
        elif r["blocked"]:
            c.tag(tx0 - 4, ry + 2, f"停止 {r['blocked']}", RED, right=True)
        cy = ry + rh / 2
        for sd, dd in r["spans"]:
            try:
                s0 = max(today, dt.date.fromisoformat(sd[:10]))
            except ValueError:
                continue
            if s0 < dd:
                c.line(tx0 + col * ((s0 - today).days + 0.5), cy, tx0 + col * ((dd - today).days + 0.5), cy, mix(SURFACE, GRAY, 0.6), 2)
        per = defaultdict(list)
        for d, t in r["win"]:
            per[d].append(t)
        for d, ts in per.items():
            k = (d - today).days
            cx = tx0 + col * (k + 0.5)
            sz = min(col * 0.38, 7.5)
            blocked = any(t.get("status") == "blocked" for t in ts)
            fillc = BLUE if k <= 2 else mix(SURFACE, FG, 0.45)
            c.rrect(cx - sz, cy - sz, cx + sz, cy + sz, r=3, fill=fillc, outline=RED if blocked else None, width=2)
            if len(ts) > 1:
                c.text(cx, cy, len(ts), T_TINY, True, (30, 34, 41), anchor="mm")
        if r["later"]:
            c.text(W, cy, "→", T_TINY, fill=FAINT, anchor="rm")
    more(c, len(rows_all) - len(rows), "案件")


# ================= AI の動き =================
def history_slots(history, hours, step=300):
    t = time.time()
    n = int(hours * 3600 // step)
    cl, cx = [None] * n, [None] * n
    for h in history:
        k = int((t - h["t"]) // step)
        if 0 <= k < n:
            i = n - 1 - k
            cl[i] = max(cl[i] or 0, h.get("claude_active", 0))
            cx[i] = max(cx[i] or 0, h.get("codex_active", 0))
    return cl, cx


STATE_ORDER = {"ask": 0, "done": 1, "bg": 2, "working": 3}
STATE_LABEL = {"ask": ("質問", AMBER), "done": ("報告済み", GRAY), "bg": ("裏で待機", GRAY), "working": ("作業中", GREEN)}


def ai_status_rows(m, hours=3):
    t = time.time()
    rows = [("C", s) for s in m["cl"] if t - s["mtime"] < hours * 3600]
    rows += [("X", s) for s in m["cx"] if t - s["mtime"] < hours * 3600]
    rows.sort(key=lambda r: (STATE_ORDER.get(r[1].get("state", "working" if t - r[1]["mtime"] < 600 else "done"), 9), -r[1]["mtime"]))
    return rows


def state_of(kind, s):
    if kind == "X":
        return "working" if time.time() - s["mtime"] < 600 else "done"
    return s.get("state", "done")


def status_height(m, max_h, hours=3):
    return min(max_h, HEAD + PAD + 14 + max(3, len(ai_status_rows(m, hours)) + 1) * ROW + 6)


def draw_status(p: Pane, m, data, hours=3):
    """AI の状態の表。1 席 1 行: 様子・席・いまの作業・直近 1 時間の作業数・最後の更新。
    見る理由: 止まっている席と、質問で止めている席と、動いている席の数を一目で分けるため。"""
    t = time.time()
    rows = ai_status_rows(m, hours)
    cnt = {k: 0 for k in STATE_LABEL}
    for kind, s in rows:
        cnt[state_of(kind, s)] = cnt.get(state_of(kind, s), 0) + 1
    sub = "・".join(f"{STATE_LABEL[k][0]} {cnt[k]}" for k in ("working", "ask", "bg", "done")) + f"・{hours} 時間"
    c = panel(p, "AI の状態", sub)
    W = c.W
    x_num, x_time = W - 44, W
    x_name = 62
    w_name = (x_num - 40 - x_name) * 0.5
    x_doing = x_name + w_name + 8
    for x, lab, anc in [(0, "様子", "la"), (x_name, "席", "la"), (x_doing, "いまの作業", "la"),
                        (x_num, "1時間", "ra"), (x_time, "最後", "ra")]:
        c.text(x, 0, lab, T_TINY, fill=FAINT, anchor=anc)
    y = 14
    n = max(0, int((c.H - y) // ROW))
    if len(rows) > n:
        n -= 1
    for i, (kind, s) in enumerate(rows[:n]):
        yy = y + i * ROW
        if i % 2 == 0:
            c.rrect(-4, yy, W + 4, yy + ROW, r=4, fill=SURFACE_ALT)
        st = state_of(kind, s)
        label, col = STATE_LABEL[st]
        c.tag(0, yy, label, col)
        name = ("Codex " if kind == "X" else "") + clean(s["title"])
        c.text(x_name, yy + 2, name, T_BODY, fill=FG if st in ("working", "ask") else MUTED, maxw=w_name)
        doing = s.get("doing", "") if st == "working" else ""
        sa = f" +AI {s['sub_active']}" if s.get("sub_active") else ""
        c.text(x_doing, yy + 3, (clean(doing) + sa).strip() or "—", T_SMALL, fill=MUTED, maxw=x_num - 40 - x_doing)
        n1 = sum(1 for e in s.get("events", []) if t - e[0] < 3600)
        c.text(x_num, yy + 2, n1 if n1 else "—", T_BODY, fill=FG if n1 else FAINT, anchor="ra")
        c.text(x_time, yy + 2, time.strftime("%H:%M", time.localtime(s["mtime"])), T_BODY, fill=MUTED, anchor="ra")
    more(c, len(rows) - n, "席")


EV_COLOR = {"指示": BLUE, "報告": GREEN, "質問": AMBER}


def draw_log(p: Pane, m, data):
    """全部の席の出来事を時刻順に。1 行目に時刻・種類・中身、席の名前は右に小さく。
    見る理由: いつ何を頼み、どの席がいつ何をしたかを後から追うため。"""
    evs = []
    for s in m["cl"]:
        for ts, kind, text in s.get("events", []):
            evs.append((ts, kind, text, s["title"]))
    evs.sort(key=lambda e: -e[0])
    c = panel(p, "AI のログ", f"新しい順・24 時間で指示 {sum(1 for e in evs if e[1] == '指示')}・報告 {sum(1 for e in evs if e[1] == '報告')}・道具 {sum(1 for e in evs if e[1] not in EV_COLOR)}")
    W = c.W
    w_seat = min(150, W * 0.24)
    n = max(0, int(c.H // ROW))
    for i, (ts, kind, text, title) in enumerate(evs[:n]):
        y = i * ROW
        if i % 2 == 0:
            c.rrect(-4, y, W + 4, y + ROW, r=4, fill=SURFACE_ALT)
        c.text(0, y + 2, time.strftime("%H:%M", time.localtime(ts)), T_BODY, fill=FG)
        col = EV_COLOR.get(kind, STROKE)
        c.dot(50, y + ROW / 2, 3, col)
        c.text(58, y + 3, kind, T_SMALL, kind in EV_COLOR, FG if kind in EV_COLOR else MUTED, maxw=46)
        c.text(108, y + 2, clean(text), T_BODY, fill=FG if kind in EV_COLOR else MUTED, maxw=W - 108 - w_seat - 8)
        c.text(W, y + 3, clean(title), T_SMALL, fill=FAINT, maxw=w_seat, anchor="ra")


def chart(c: Pane, x, y, w, h, series, colors, dates, title, unit, avg_line=True, today_hl=True):
    """日ごとの積み上げ棒 (30 日)。目盛は 0 と最大・平均の線・月曜に日付。"""
    n = len(dates)
    tot = [sum(s[i] for s in series) for i in range(n)]
    mx = max(tot + [1])
    if title:
        c.text(x, y, title, T_BODY, True, FG)
    last = tot[-1]
    avg = sum(tot[:-1]) / max(1, n - 1)
    c.text(x + w, y + 1, f"今日 {last} {unit}・{n - 1} 日平均 {avg:.0f} {unit}・最大 {mx} {unit}", T_SMALL, fill=MUTED, anchor="ra")
    y0, hh = y + 20, h - 36
    bw = w / n
    for k in (0.5, 1.0):
        gy = y0 + hh - hh * k
        c.line(x, gy, x + w, gy, fill=STROKE)
        c.text(x - 4, gy, f"{mx * k:.0f}", T_TINY, fill=FAINT, anchor="rm")
    for i in range(n):
        bx = x + i * bw
        base = y0 + hh
        off, t = slot(bw)
        top_i = max([k for k, s_ in enumerate(series) if s_[i]] + [-1])
        for k, (s_, col) in enumerate(zip(series, colors)):
            v = s_[i]
            if not v:
                continue
            vh = hh * v / mx
            c.bar(bx + off, base - vh, bx + off + t, base - (1 if base < y0 + hh else 0), col, r=3 if k == top_i else 0)
            base -= vh
        d = dates[i]
        if d.weekday() >= 5:
            c.rect(bx + off, y0 + hh + 2, bx + off + t, y0 + hh + 3, fill=FAINT)
        if i == n - 1 or d.weekday() == 0:
            c.text(bx + bw / 2, y0 + hh + 4, f"{d.month}/{d.day}", T_TINY, i == n - 1, FG if i == n - 1 else FAINT, anchor="ma")
    c.line(x, y0 + hh, x + w, y0 + hh, fill=BASELINE)
    if avg_line:
        ay = y0 + hh - hh * avg / mx
        c.line(x, ay, x + w, ay, fill=MUTED)
        c.text(x + 2, ay - 2, f"平均 {avg:.0f}", T_TINY, fill=MUTED, anchor="lb")


def trend_panel(p: Pane, data, which):
    """毎日の推移を 1 枚のパネルに 1 つ。見る理由: 今日が多いか少ないか、増えているか減っているかを過去と比べて知るため。"""
    daily = data.get("daily") or {}
    dates = daily.get("dates") or []
    titles = {"prompts": ("あなたの指示", "30 日・横線は平均"), "seats": ("AI の席", "30 日・青 Claude・橙 Codex・横線は平均"),
              "hours": ("今日の時間帯", "棒 = 今日の指示・白い点 = 14 日平均"), "due": ("これからの締切", "30 日・薄い棒は土日")}
    t, sub = titles[which]
    c = panel(p, t, sub)
    if not dates and which != "due":
        c.text(0, 4, "集計中…", T_SMALL, fill=FAINT)
        return
    lx = 30
    W, H = c.W, c.H
    if which == "prompts":
        chart(c, lx, 0, W - lx, H, [daily["prompts"]], [BLUE], dates, "", "回")
    elif which == "seats":
        chart(c, lx, 0, W - lx, H, [daily["claude"], daily["codex"]], [BLUE, ORANGE], dates, "", "席")
    elif which == "hours":
        ht, ha = daily["hour_today"], daily["hour_avg"]
        mx = max(ht + ha + [1])
        y0, hh = 20, H - 36
        bw = (W - lx) / 24
        now_h = dt.datetime.now().hour
        c.text(W, 1, f"今日 {sum(ht)} 回・14 日平均 {sum(ha):.0f} 回", T_SMALL, fill=MUTED, anchor="ra")
        for k in (0.5, 1.0):
            gy = y0 + hh - hh * k
            c.line(lx, gy, W, gy, fill=STROKE)
            c.text(lx - 4, gy, f"{mx * k:.0f}", T_TINY, fill=FAINT, anchor="rm")
        for h_ in range(24):
            bx = lx + h_ * bw
            if ht[h_]:
                vh = hh * ht[h_] / mx
                off, t = slot(bw)
                c.bar(bx + off, y0 + hh - vh, bx + off + t, y0 + hh, BLUE if h_ <= now_h else STROKE)
            c.dot(bx + bw / 2, y0 + hh - hh * ha[h_] / mx, 2.5, FG)
            if h_ % 3 == 0:
                c.text(bx + bw / 2, y0 + hh + 4, f"{h_}時", T_TINY, fill=FAINT, anchor="ma")
    else:
        m = summarize(data)
        today = m["today"]
        ds = [today + dt.timedelta(days=i) for i in range(30)]
        vals = [len(m["by_day"][d]) for d in ds]
        mx = max(vals + [1])
        y0, hh = 20, H - 36
        bw = (W - lx) / 30
        c.text(W, 1, f"今日 {vals[0]} 件・7 日で {sum(vals[1:8])} 件・最大 {mx} 件 ({ds[vals.index(mx)].month}/{ds[vals.index(mx)].day})", T_SMALL, fill=MUTED, anchor="ra")
        for k in (0.5, 1.0):
            gy = y0 + hh - hh * k
            c.line(lx, gy, W, gy, fill=STROKE)
            c.text(lx - 4, gy, f"{mx * k:.0f}", T_TINY, fill=FAINT, anchor="rm")
        for i, (d, v) in enumerate(zip(ds, vals)):
            bx = lx + i * bw
            if v:
                vh = hh * v / mx
                off, t = slot(bw)
                c.bar(bx + off, y0 + hh - vh, bx + off + t, y0 + hh, BLUE if d.weekday() < 5 else mix(SURFACE, BLUE, 0.45))
            if i == 0 or d.weekday() == 0:
                c.text(bx + bw / 2, y0 + hh + 4, f"{d.month}/{d.day}", T_TINY, i == 0, FG if i == 0 else FAINT, anchor="ma")


# ================= 今日の流れ (席 × 時刻) =================
def flow_model(data):
    """席ごとに 作業の帯・待たせた帯・指示と返事の時刻 を作る。
    最後が返事のまま終わっている席は、質問している席 (ask) だけを「いま返事待ち」とし、ほかは終わった席として帯を引かない。"""
    now = time.time()
    asking = {s.get("path") for s in data.get("claude", []) if s.get("state") == "ask"}
    lanes = []
    for s in data.get("timeline") or []:
        ev = sorted(s["ev"])
        if len(ev) < 3:
            continue
        work, cur = [], None
        for t, _k in ev:
            if cur and t - cur[1] <= 180:
                cur[1] = t
            else:
                if cur:
                    work.append(cur)
                cur = [t, t]
        if cur:
            work.append(cur)
        waits, last_reply = [], None
        for t, k in ev:
            if k == "返事":
                last_reply = t
            elif k == "指示" and last_reply is not None:
                waits.append((last_reply, t, True))
                last_reply = None
        open_wait = ev[-1][1] == "返事" and s["path"] in asking
        if open_wait:
            waits.append((ev[-1][0], now, False))
        lanes.append({"title": s["title"], "ev": ev, "work": work, "waits": waits, "first": ev[0][0],
                      "open": open_wait, "last": ev[-1][0]})
    lanes.sort(key=lambda r: r["first"])
    return lanes


def fmt_dur(sec: float) -> str:
    m = int(sec // 60)
    return f"{m // 60}時間{m % 60:02d}分" if m >= 60 else f"{m}分"


def draw_flow(p: Pane, data):
    """今日の流れ。席 1 つを 1 段にして、横軸は今日の時刻。
    見る理由: いくつの席を同時に回せていたか、どこで止まっていたか、返事を返すのにどれだけかかったかを 1 枚で知るため。"""
    lanes = flow_model(data)
    now = time.time()
    day0 = dt.datetime.combine(dt.date.today(), dt.time()).timestamp()
    c = panel(p, "今日の流れ", "席 1 つを 1 段・青 = 作業・灰色 = あなたの返事待ち・黄 = 質問したまま止まっている・白い三角 = 指示・灰の点 = 返事")
    W, H = c.W, c.H
    if not lanes:
        c.text(0, 4, "集計中…", T_SMALL, fill=FAINT)
        return
    # 上: 数字 4 つ
    closed = [b - a for ln in lanes for a, b, done in ln["waits"] if done]
    n_ins = sum(1 for ln in lanes for _t, k in ln["ev"] if k == "指示")
    n_rep = sum(1 for ln in lanes for _t, k in ln["ev"] if k == "返事")
    med = sorted(closed)[len(closed) // 2] if closed else 0
    waiting_now = [ln for ln in lanes if ln["open"]]
    tiles = [("今日の指示", n_ins, "回", None), ("AI の返事", n_rep, "回", None),
             ("返事を返すまで (まん中)", fmt_dur(med), "", None),
             ("いま質問で止まっている席", len(waiting_now), "席", AMBER if waiting_now else None)]
    tw_ = W / len(tiles)
    for i, (lab, val, unit, tone) in enumerate(tiles):
        stat(c, i * tw_, 0, lab, val, unit, tone, size=T_NUM - 2, maxw=tw_ - 10)
    # 横軸
    lab_w = 190
    x0, x1 = lab_w + 8, W - 4
    t_from = day0 + 3600 * int((min(ln["first"] for ln in lanes) - day0) // 3600)
    t_to = day0 + 3600 * (int((now - day0) // 3600) + 1)
    span = max(3600, t_to - t_from)
    X = lambda t: x0 + (x1 - x0) * (min(max(t, t_from), t_to) - t_from) / span
    # 同時に動いた席 (10 分ごと)
    y = 50
    ch = 56
    c.text(0, y + 2, "同時に動いた席", T_SMALL, True, FG)
    step = 600
    nb = int(span // step)
    conc = [0] * nb
    for ln in lanes:
        for a, b in ln["work"]:
            for k in range(int((a - t_from) // step), int((b - t_from) // step) + 1):
                if 0 <= k < nb:
                    conc[k] += 1
    mx = max(conc + [1])
    c.text(0, y + 18, f"最大 {mx} 席", T_SMALL, fill=MUTED)
    pk = conc.index(mx)
    c.text(0, y + 32, f"({time.strftime('%H:%M', time.localtime(t_from + pk * step))} ごろ)", T_SMALL, fill=FAINT)
    bw = (x1 - x0) / nb
    for k, v in enumerate(conc):
        if v:
            vh = ch * v / mx
            c.bar(x0 + k * bw + 0.5, y + ch - vh, x0 + (k + 1) * bw - 0.5, y + ch, BLUE, r=1)
    c.line(x0, y + ch, x1, y + ch, fill=STROKE)
    # 時刻の目盛 (縦線)
    gy0 = y + ch + 6
    hours = int(span // 3600)
    every = 1 if hours <= 14 else 2
    for h_ in range(0, hours + 1, every):
        t = t_from + h_ * 3600
        gx = X(t)
        c.line(gx, gy0 + 14, gx, H, fill=STROKE)
        c.text(gx, gy0, time.strftime("%H時", time.localtime(t)), T_TINY, fill=FAINT, anchor="ma")
    nx = X(now)
    c.line(nx, y, nx, H, fill=FG, width=1)
    # 段
    ly = gy0 + 16
    avail = H - ly
    rh = max(11, min(22, avail / max(1, len(lanes))))
    n = int(avail // rh)
    shown = lanes[-n:] if len(lanes) > n else lanes  # 入りきらないときは新しく始めた席を残す
    for i, ln in enumerate(shown):
        yy = ly + i * rh
        if i % 2 == 0:
            c.rect(-4, yy, W + 4, yy + rh, fill=SURFACE_ALT)
        fs = T_SMALL if rh >= 15 else T_TINY
        c.text(0, yy + rh / 2, clean(ln["title"]), fs, fill=FG if ln["open"] or now - ln["last"] < 600 else MUTED, maxw=lab_w - 4, anchor="lm")
        bh = max(4, rh * 0.5)
        for a, b, done in ln["waits"]:
            long_ = (b - a) > 1800
            c.rrect(X(a), yy + rh / 2 - bh / 2, max(X(b), X(a) + 1.5), yy + rh / 2 + bh / 2, r=2,
                    fill=AMBER if not done else mix(SURFACE, GRAY, 0.55))
        for a, b in ln["work"]:
            c.rrect(X(a), yy + rh / 2 - bh / 2, max(X(b), X(a) + 2), yy + rh / 2 + bh / 2, r=2, fill=BLUE)
        for t, k in ln["ev"]:
            if k == "指示":
                xx = X(t)
                c.d.polygon([c._b(xx - 3, yy + 1, xx + 3, yy + 1)[:2], c._b(xx + 3, yy + 1, xx, yy + 6)[:2],
                             c._b(xx, yy + 6, xx, yy + 6)[:2]], fill=FG)
            elif k == "返事":
                c.dot(X(t), yy + rh - 3, 1.6, MUTED)
    if len(lanes) > len(shown):
        c.text(W, H - 2, f"ほか {len(lanes) - len(shown)} 席 (早い時刻に始めた席)", T_TINY, fill=FAINT, anchor="rb")


# ================= 手を動かした案件・届いた物・空き =================
LEVELS = [(5, 0.25), (30, 0.45), (200, 0.7), (10**12, 1.0)]


def level_color(v):
    if v <= 0:
        return SURFACE_ALT
    for lim, k in LEVELS:
        if v <= lim:
            return mix(SURFACE, GREEN, k)
    return GREEN


def draw_activity(p: Pane, data, with_files=True):
    c = panel(p, "手を動かした案件", "フォルダの更新ファイル数・7 日・色の濃さは件数の桁")
    W = c.W
    anken, acts = data["anken"], data["acts"]
    rows = [a for a in anken if sum(acts.get(a[0], [0])) > 0]
    if not acts:
        c.text(0, 2, "集計中…", T_SMALL, fill=FAINT)
    cell, gap = 11, 3
    hw = 7 * (cell + gap)
    y = 0
    foot = ROW + 4
    files_h = (ROW + 6 + min(4, len(data["downloads"])) * ROW) if with_files else 0
    for i, (root, _mt, last) in enumerate(rows):
        if y > c.H - foot - files_h - ROW:
            break
        if i % 2 == 0:
            c.rrect(-4, y, W + 4, y + ROW, r=4, fill=SURFACE_ALT)
        a = acts[root][-7:]
        c.text(2, y + 2, Path(root).name, T_BODY, fill=FG, maxw=W - hw - 70)
        hx = W - hw - 56
        for k, v in enumerate(a):
            c.rrect(hx + k * (cell + gap), y + 4, hx + k * (cell + gap) + cell, y + 4 + cell, r=2, fill=level_color(v))
        c.text(W - 2, y + 3, f"今日 {short_num(a[-1])}", T_SMALL, bool(a[-1]), GREEN if a[-1] else FAINT, anchor="ra")
        y += ROW
    if with_files and data["downloads"]:
        y += 6
        c.text(0, y + 2, "ダウンロードに届いた物", T_SMALL, True, MUTED)
        y += ROW
        for mt, name, size in data["downloads"]:
            if y > c.H - foot - ROW:
                break
            c.text(2, y + 3, ago_min(mt), T_SMALL, fill=FAINT)
            c.text(62, y + 2, name, T_BODY, fill=MUTED, maxw=W - 62 - 56)
            if size and size > 0:
                c.text(W - 2, y + 3, f"{size / 1e6:.1f}MB" if size >= 1e5 else f"{size // 1000}KB", T_SMALL, fill=FAINT, anchor="ra")
            y += ROW
    if with_files:
        draw_disks(c, c.H - ROW + 4, data["disks"])


def draw_disks(c: Pane, y, disks):
    x = 0
    for name, free, total in disks:
        used = 1 - free / total if total else 0
        col = RED if free < 20 else AMBER if free < 50 else GRAY
        lw = c.text(x, y, f"{name} 空き {free:.0f}GB", T_SMALL, fill=RED if free < 20 else MUTED)
        c.rrect(x + lw + 6, y + 3, x + lw + 66, y + 9, r=3, fill=SURFACE_ALT)
        c.rrect(x + lw + 6, y + 3, x + lw + 6 + 60 * used, y + 9, r=3, fill=col)
        x += lw + 86


# ================= 並べ方 =================
CARD_H = 96
PC_CARDS = 3  # CPU・メモリ・ディスク


def top_cards(pp: Pane, m, data) -> float:
    """数字のカードと更新時刻。返り値は次に描ける y。"""
    W = pp.W
    pp.text(W - MARGIN, 3, freshness(data), T_TINY, fill=FAINT, anchor="ra")
    work = cards_of(m, data)
    n = len(work) + PC_CARDS
    cw = (W - 2 * MARGIN - GAP * (n - 1)) / n
    ww = len(work) * (cw + GAP)
    draw_cards(pp.sub(MARGIN, MARGIN + 2, ww - GAP, CARD_H), work)
    # PC の 3 枚は数秒ごとに変わるので、ここだけ描き直せる区画にする (同じ幅のマス目のまま)
    live("pc", pp.sub(MARGIN + ww, MARGIN + 2, W - 2 * MARGIN - ww, CARD_H))
    return MARGIN + 2 + CARD_H + GAP


def grid(pp: Pane, x, y, w, h, cols, rows=1):
    """同じ大きさのマス目の位置を返す (左上から右へ)。"""
    cw = (w - GAP * (cols - 1)) / cols
    rh = (h - GAP * (rows - 1)) / rows
    return [(x + c * (cw + GAP), y + r * (rh + GAP), cw, rh) for r in range(rows) for c in range(cols)]


# ---- 1 秒ごとに描き直す区画 (AI の状態・ログ・今日の流れ) ----
# 全体を描くときに区画の位置を覚えておき (LIVE)、1 秒ごとにはその位置だけを描き直す (render_partial)。
LIVE: list[tuple[str, tuple[float, float, float, float, float], tuple]] = []
LIVE_DRAW = {}


def live(name: str, p: Pane, *args):
    LIVE.append((name, (p.x0, p.y0, p.w, p.h, p.s), args))
    LIVE_DRAW[name](p, *args)


def layout_main(pp: Pane, data, m):
    """主の画面: 上に数字のカード、下に 3 列 (やること | メールと AI の状態 | AI のログ)。"""
    W, H = pp.W, pp.H
    y = top_cards(pp, m, data)
    h = H - y - MARGIN
    (x1, _, w1, _), (x2, _, w2, _), (x3, _, w3, _) = grid(pp, MARGIN, y, W - 2 * MARGIN, h, 3)
    draw_tasks(pp.sub(x1, y, w1, h), m)
    mh = mail_height(m, h * 0.62)
    draw_mail(pp.sub(x2, y, w2, mh), m, data["mail"].get("note", ""))
    live("status", pp.sub(x2, y + mh + GAP, w2, h - mh - GAP), 3)
    live("log", pp.sub(x3, y, w3, h))


def layout_one(pp: Pane, data, m):
    layout_main(pp, data, m)


def layout_two(pp: Pane, gp: Pane, data, m):
    layout_main(pp, data, m)
    GW, GH = gp.W, gp.H
    inner = GW - 2 * MARGIN - GAP
    gw = inner * 0.62
    draw_projects(gp.sub(MARGIN, MARGIN, gw, GH - 2 * MARGIN), m)
    for (x, y, w, h), which in zip(grid(gp, MARGIN + gw + GAP, MARGIN, inner - gw, GH - 2 * MARGIN, 1, 3),
                                   ("prompts", "seats", "hours")):
        trend_panel(gp.sub(x, y, w, h), data, which)


def layout_three(pp: Pane, rp: Pane, lp: Pane, data, m):
    layout_main(pp, data, m)
    draw_projects(rp.sub(MARGIN, MARGIN, rp.W - 2 * MARGIN, rp.H - 2 * MARGIN), m)
    live("flow", lp.sub(MARGIN, MARGIN, lp.W - 2 * MARGIN, lp.H - 2 * MARGIN))


def scale_for(h: int) -> float:
    return 1.0 + max(0.0, h / 1080 - 1.0) * 0.55  # 1080 で 1.0・1600 で約 1.26


def render(path: Path, monitors, data) -> None:
    """monitors: [(x, y, w, h, primary, wx, wy, ww, wh)] 物理ピクセル。後ろ 4 つはタスクバーを除いた範囲。"""
    render_image(monitors, data).save(path)


_CUR: dict = {}


def render_image(monitors, data) -> Image.Image:
    """全体を描いた絵を返す。1 秒ごとの描き直し (render_partial) のため、区画の位置も覚える。"""
    LIVE.clear()
    m = summarize(data)
    _CUR["m"], _CUR["data"] = m, data
    LIVE_DRAW.update({"status": lambda p, hours: draw_status(p, _CUR["m"], _CUR["data"], hours),
                      "log": lambda p: draw_log(p, _CUR["m"], _CUR["data"]),
                      "flow": lambda p: draw_flow(p, _CUR["data"]),
                      "pc": lambda p: draw_cards(p, pc_cards(_CUR["data"]))})
    minx = min(mo[0] for mo in monitors)
    miny = min(mo[1] for mo in monitors)
    W = max(mo[0] + mo[2] for mo in monitors) - minx
    H = max(mo[1] + mo[3] for mo in monitors) - miny
    col = Image.new("RGB", (1, H))
    px = col.load()
    for y in range(H):
        px[0, y] = mix(BG_TOP, BG_BOT, y / max(H - 1, 1))
    img = col.resize((W, H))
    d = ImageDraw.Draw(img)
    prim = next(mo for mo in monitors if mo[4])
    others = sorted([mo for mo in monitors if not mo[4]], key=lambda mo: mo[0])
    pane = lambda mo: Pane(d, mo[5] - minx, mo[6] - miny, mo[7], mo[8], s=scale_for(mo[3]))
    pp = pane(prim)
    if len(monitors) == 1:
        layout_one(pp, data, m)
    elif len(monitors) == 2:
        layout_two(pp, pane(others[0]), data, m)
    else:
        right = [mo for mo in others if mo[0] > prim[0]]
        left = [mo for mo in others if mo[0] < prim[0]]
        rmon = right[0] if right else left[-1]
        lmon = left[0] if left and left[0] is not rmon else right[1]
        layout_three(pp, pane(rmon), pane(lmon), data, m)
    return img


def render_partial(img: Image.Image, data, names=("status", "log", "flow")) -> list[tuple[int, int, int, int]]:
    """覚えておいた区画だけを、新しいデータで描き直す。描き直した範囲 (左, 上, 右, 下) を返す。"""
    m = summarize(data)
    _CUR["m"], _CUR["data"] = m, data
    d = ImageDraw.Draw(img)
    out = []
    for name, (x0, y0, w, h, sc), args in LIVE:
        if name not in names:
            continue
        box = (int(x0) - 1, int(y0) - 1, int(x0 + w) + 2, int(y0 + h) + 2)
        before = img.crop(box)
        d.rectangle(box, fill=BG_TOP)
        LIVE_DRAW[name](Pane(d, x0, y0, w, h, sc), *args)
        # 画面へ送るのは、前と違う画素を囲む範囲だけ
        diff = ImageChops.difference(before, img.crop(box)).getbbox()
        if diff:
            out.append((box[0] + diff[0], box[1] + diff[1], box[0] + diff[2], box[1] + diff[3]))
    return out
