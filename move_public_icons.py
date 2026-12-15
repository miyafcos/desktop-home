"""共通デスクトップ (C:/Users/Public/Desktop) のショートカットを、自分の「9_しまった物」へ移す。
管理者の権限で動かす (共通デスクトップは管理者でないと書けない)。消さずに移すだけ。
戻すときは moves.jsonl の to → from に移し直す。
"""
import datetime
import json
import shutil
from pathlib import Path

SRC = Path(r"C:/Users/Public/Desktop")
DST = Path.home() / "Desktop" / "9_しまった物" / "共通デスクトップのアイコン"
LEDGER = Path.home() / "_work" / "desktop-seiri-261214" / "moves.jsonl"


def main():
    DST.mkdir(parents=True, exist_ok=True)
    moved = 0
    with LEDGER.open("a", encoding="utf-8") as f:
        for p in sorted(SRC.glob("*.lnk")):
            d = DST / p.name
            if d.exists():
                print("同じ名前があるので飛ばします:", d)
                continue
            shutil.move(str(p), str(d))
            f.write(json.dumps({"t": datetime.datetime.now().isoformat(), "from": str(p), "to": str(d)}, ensure_ascii=False) + "\n")
            moved += 1
    print(f"{moved} 個をしまいました: {DST}")
    input("Enter で閉じます")


if __name__ == "__main__":
    main()
