#!/usr/bin/env python3
"""dist/_pins.json 의 API 확인 행을 data/model_pins.json 에 핀으로 더한다.

- 이미 있는 키(브랜드키|모델)는 절대 덮어쓰지 않는다.
- source=="api" 이고 build.py 의 핀 검증(pin_problem)을 통과한 행만 더한다.
- 파일 내용이 실제로 바뀔 때만 저장한다.
"""
import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build import KST, PINS, ROOT, pin_problem  # noqa: E402

FIELDS = ("productName", "productPrice", "productImage", "productUrl", "isRocket")


def log(msg):
    print(f"[pins] {msg}", flush=True)


def dump(data):
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def main():
    parser = argparse.ArgumentParser(description="API 확인 행을 모델 핀에 추가")
    parser.add_argument("--src", default=str(ROOT / "dist" / "_pins.json"))
    parser.add_argument("--pins", default=str(PINS))
    args = parser.parse_args()

    src, dst = Path(args.src), Path(args.pins)
    if not src.exists():
        log(f"{src} 없음 → 변경 없음")
        return
    rows = json.loads(src.read_text(encoding="utf-8")).get("rows", [])

    old_text = dst.read_text(encoding="utf-8") if dst.exists() else ""
    data = json.loads(old_text) if old_text.strip() else {}
    if not isinstance(data, dict):
        data = {}
    data.setdefault("note", "쿠팡 파트너스 API로 확인한 모델별 상품 스냅샷. "
                            "API 검색에 그 모델이 없을 때 표·대표 사진 폴백으로만 씁니다.")
    pins = data.get("pins") if isinstance(data.get("pins"), dict) else {}
    data["pins"] = pins

    added = 0
    for r in rows:
        if r.get("source") != "api" or not r.get("brand") or not r.get("model"):
            continue
        key = f"{r['brand']}|{r['model']}"
        if key in pins:
            continue
        pin = {"model": r["model"], **{k: r.get(k) for k in FIELDS}, "checked": r.get("checked")}
        why = pin_problem(key, pin)
        if why:
            log(f"건너뜀: {key} — {why}")
            continue
        pins[key] = pin
        added += 1
        log(f"추가: {key} → {str(pin['productName'])[:40]}")

    if added:
        data["updated"] = datetime.now(KST).strftime("%Y-%m-%d")
    new_text = dump(data)
    if added and new_text != old_text:
        dst.write_text(new_text, encoding="utf-8")
        log(f"{added}건 추가, 전체 {len(pins)}건 → {dst}")
    else:
        log(f"변경 없음 (전체 {len(pins)}건)")


if __name__ == "__main__":
    main()
