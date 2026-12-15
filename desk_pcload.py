"""PC の負荷 (CPU・メモリ・ディスク) を軽く測る (2026-12-15)。標準ライブラリ (ctypes) だけで、Windows の API を直接呼ぶ。

- CPU とメモリの全体: GetSystemTimes・GlobalMemoryStatusEx。1 回 数十マイクロ秒なので 2 秒ごとに測る
- 何が使っているか: NtQuerySystemInformation (タスクマネージャーと同じ取り方) を 1 回呼ぶだけで、
  全部のプロセスの名前・メモリ (専用ワーキングセット)・CPU 時間がそろう。プロセスを 1 つずつ開かない
  (psutil で 1 つずつ開くと 800 プロセスで約 7 秒かかった・12/15 測定)。15 秒ごと
- 推移は 3 分ごとの平均を 20 本 (60 分)。常駐の中だけに持つ
  ponytail: 常駐を立て直すと推移は空から始まる。困るなら 3 分ごとに小さな JSON へ書き出して起動時に読む
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
import shutil
import struct
import time
from collections import defaultdict, deque

BUCKET = 180        # 推移の 1 本 = 3 分
BUCKETS = 20        # 60 分
SAMPLE_EVERY = 2.0  # 全体の CPU・メモリ (秒)
PROC_EVERY = 15.0   # プロセスごと (秒)
DRIVES = ("C:\\", "D:\\")

_k32 = ctypes.windll.kernel32
_ntdll = ctypes.windll.ntdll
_ntdll.NtQuerySystemInformation.restype = ctypes.c_long
_NCPU = os.cpu_count() or 1


class _MEMSTAT(ctypes.Structure):
    _fields_ = [("dwLength", wt.DWORD), ("dwMemoryLoad", wt.DWORD), ("ullTotalPhys", ctypes.c_uint64),
                ("ullAvailPhys", ctypes.c_uint64), ("ullTotalPageFile", ctypes.c_uint64),
                ("ullAvailPageFile", ctypes.c_uint64), ("ullTotalVirtual", ctypes.c_uint64),
                ("ullAvailVirtual", ctypes.c_uint64), ("ullAvailExtendedVirtual", ctypes.c_uint64)]


def _ft(f: wt.FILETIME) -> int:
    return (f.dwHighDateTime << 32) | f.dwLowDateTime


def system_times() -> tuple[int, int]:
    """(空いていた時間, 全部の時間)。単位 100 ナノ秒・全コアの合計。"""
    idle, kern, user = wt.FILETIME(), wt.FILETIME(), wt.FILETIME()
    _k32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kern), ctypes.byref(user))
    return _ft(idle), _ft(kern) + _ft(user)  # kernel には idle が含まれる


def memory() -> tuple[float, float]:
    """(使っている GB, 全部の GB)。"""
    ms = _MEMSTAT()
    ms.dwLength = ctypes.sizeof(_MEMSTAT)
    _k32.GlobalMemoryStatusEx(ctypes.byref(ms))
    return (ms.ullTotalPhys - ms.ullAvailPhys) / 2**30, ms.ullTotalPhys / 2**30


# SYSTEM_PROCESS_INFORMATION (64 bit) の中の位置
_OFF_PRIV_WS, _OFF_USER, _OFF_KERN, _OFF_CREATE = 8, 40, 48, 32
_OFF_NAME_LEN, _OFF_NAME_PTR, _OFF_PID = 56, 64, 80
_STATUS_INFO_LENGTH_MISMATCH = -1073741820  # 0xC0000004


_buf = ctypes.create_string_buffer(4 << 20)  # 使い回す (800 プロセスで 2 MB ほど要る)


def process_table() -> list[tuple[int, int, str, int, int]]:
    """全部のプロセスの (pid, 作られた時刻, 名前, 専用ワーキングセットのバイト, CPU 時間)。1 回の呼び出しで取る。"""
    global _buf
    for _ in range(4):
        need = wt.ULONG(0)
        st = _ntdll.NtQuerySystemInformation(5, _buf, len(_buf), ctypes.byref(need))
        if st == _STATUS_INFO_LENGTH_MISMATCH:
            _buf = ctypes.create_string_buffer(max(len(_buf) * 2, need.value + (1 << 20)))
            continue
        break
    if st != 0 or not need.value:
        return []
    raw = ctypes.string_at(_buf, need.value)
    out, off = [], 0
    while True:
        nxt = struct.unpack_from("<I", raw, off)[0]
        priv = struct.unpack_from("<q", raw, off + _OFF_PRIV_WS)[0]
        create, user, kern = struct.unpack_from("<qqq", raw, off + _OFF_CREATE)
        nlen = struct.unpack_from("<H", raw, off + _OFF_NAME_LEN)[0]
        nptr = struct.unpack_from("<Q", raw, off + _OFF_NAME_PTR)[0]
        pid = struct.unpack_from("<Q", raw, off + _OFF_PID)[0]
        name = ctypes.wstring_at(nptr, nlen // 2) if nptr and nlen else ""
        if pid:  # 0 は「アイドル」(空き時間) なので数えない
            out.append((pid, create, name, priv, user + kern))
        if not nxt:
            return out
        off += nxt


def _short(name: str) -> str:
    return name[:-4] if name.lower().endswith(".exe") else name


def drives() -> list[tuple[str, float, float]]:
    """[(ドライブ, 空き GB, 全部の GB)]。"""
    out = []
    for d in DRIVES:
        try:
            u = shutil.disk_usage(d)
            out.append((d[:2], u.free / 2**30, u.total / 2**30))
        except OSError:
            pass
    return out


class PcLoad:
    """常駐の 1 秒ごとの流れから tick() を呼ぶ。測るのは決めた間隔のときだけ。"""

    def __init__(self):
        self.cpu_hist: deque = deque(maxlen=BUCKETS)   # [(3 分の区切り, CPU 平均, メモリ平均)]
        self._cur = [0, 0.0, 0.0, 0]                     # 区切り・CPU の合計・メモリの合計・回数
        self._recent: deque = deque(maxlen=5)          # 直近 10 秒の CPU
        self._sys = system_times()
        self._next_sample = 0.0
        self._next_proc = 0.0
        self._procs: dict = {}
        self._proc_at = 0.0
        self.mem_now = memory()
        self.top_cpu: list[tuple[str, float]] = []
        self.top_mem: list[tuple[str, float]] = []
        self.disks = drives()

    def tick(self, now: float | None = None) -> None:
        now = time.time() if now is None else now
        if now >= self._next_sample:
            self._next_sample = now + SAMPLE_EVERY
            self._sample(now)
        if now >= self._next_proc:
            self._next_proc = now + PROC_EVERY
            self._sample_procs(now)
            self.disks = drives()

    def _sample(self, now: float) -> None:
        idle, total = system_times()
        di, dt_ = idle - self._sys[0], total - self._sys[1]
        self._sys = (idle, total)
        if dt_ <= 0:
            return
        cpu = max(0.0, min(100.0, 100.0 * (1 - di / dt_)))
        self._recent.append(cpu)
        self.mem_now = memory()
        mem = 100.0 * self.mem_now[0] / self.mem_now[1] if self.mem_now[1] else 0.0
        b = int(now // BUCKET)
        if self._cur[0] != b:
            if self._cur[3]:
                self.cpu_hist.append((self._cur[0], self._cur[1] / self._cur[3], self._cur[2] / self._cur[3]))
            self._cur = [b, 0.0, 0.0, 0]
        self._cur[1] += cpu
        self._cur[2] += mem
        self._cur[3] += 1

    def _sample_procs(self, now: float) -> None:
        rows = process_table()
        if not rows:
            return
        prev, span = self._procs, now - self._proc_at
        cur, cpu, mem = {}, defaultdict(float), defaultdict(float)
        for pid, create, name, priv, t in rows:
            key = (pid, create)
            cur[key] = t
            nm = _short(name)
            mem[nm] += priv / 2**30
            if key in prev and span > 0:
                cpu[nm] += (t - prev[key]) / 1e7 / span / _NCPU * 100
        self._procs, self._proc_at = cur, now
        self.top_mem = sorted(mem.items(), key=lambda x: -x[1])[:3]
        self.top_cpu = sorted(((k, v) for k, v in cpu.items() if v >= 0.5), key=lambda x: -x[1])[:3] if prev else []

    def snapshot(self) -> dict:
        """描く側に渡す値。bars は古い順の 20 本 (記録の無い所は None)。"""
        cur_b = self._cur[0] or int(time.time() // BUCKET)
        got = {b: (c, m) for b, c, m in self.cpu_hist}
        if self._cur[3]:
            got[cur_b] = (self._cur[1] / self._cur[3], self._cur[2] / self._cur[3])
        keys = [cur_b - BUCKETS + 1 + i for i in range(BUCKETS)]
        used, total = self.mem_now
        return {
            "cpu": sum(self._recent) / len(self._recent) if self._recent else None,
            "cpu_bars": [got[k][0] if k in got else None for k in keys],
            "mem_used": used, "mem_total": total,
            "mem_bars": [got[k][1] if k in got else None for k in keys],
            "top_cpu": list(self.top_cpu), "top_mem": list(self.top_mem),
            "disks": list(self.disks),
        }


if __name__ == "__main__":  # 試し: 測る時間と中身を出す
    t = time.perf_counter()
    rows = process_table()
    print(f"process_table {len(rows)} 本 {(time.perf_counter() - t) * 1000:.1f} ms")
    pl = PcLoad()
    for i in range(9):
        pl.tick(time.time())
        time.sleep(2)
    t = time.perf_counter()
    pl._sample_procs(time.time())
    print(f"_sample_procs {(time.perf_counter() - t) * 1000:.1f} ms")
    s = pl.snapshot()
    print({k: (v if k not in ("cpu_bars", "mem_bars") else [round(x) if x is not None else None for x in v]) for k, v in s.items()})
