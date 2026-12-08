#!/usr/bin/env python3
"""dist 를 로컬 서버로 띄워 PAGES 의 8개 페이지(홈, 식기세척기 LG, 음식물처리기·의류관리기·공기청정기 허브,
무선청소기 다이슨, 소개, 로보락)를 390px·1280px 두 폭으로 찍는다 → docs/screenshots/<이름>-<폭>.png 16장(로보락·다이슨은 모델 표 링크, 390px 은 탭 4+3 두 줄 확인용).

사용: python3 tools/screenshots.py dist docs/screenshots   (GitHub Actions 에서 실행)
"""
import functools
import http.server
import sys
import threading
from pathlib import Path

from playwright.sync_api import sync_playwright

PAGES = [("home", "index.html"), ("dw-lg", "dishwasher/brands/lg.html"), ("food-waste", "food-waste.html"),
         ("clothing-care", "clothing-care.html"), ("air-purifier", "air-purifier.html"),
         ("stick-dyson", "stick-vac/brands/dyson.html"), ("about", "about.html"),
         ("roborock", "brands/roborock.html")]
WIDTHS = [(390, 844), (1280, 900)]


def main():
    dist, out = Path(sys.argv[1]).resolve(), Path(sys.argv[2])
    out.mkdir(parents=True, exist_ok=True)
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(dist))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}/"
    with sync_playwright() as p:
        browser = p.chromium.launch()
        for w, h in WIDTHS:
            page = browser.new_page(viewport={"width": w, "height": h}, device_scale_factor=1)
            for name, path in PAGES:
                page.goto(base + path, wait_until="networkidle")
                page.evaluate("document.querySelectorAll('img[loading=lazy]').forEach(i => i.loading = 'eager')")
                page.wait_for_load_state("networkidle")
                page.wait_for_function("[...document.images].every(i => i.complete)", timeout=30000)
                broken = page.evaluate("[...document.images].filter(i => !i.naturalWidth).length")
                tabs = page.evaluate(
                    "(() => { const a = [...document.querySelectorAll('.cat-tabs a')];"
                    " return [a.length, new Set(a.map(x => Math.round(x.getBoundingClientRect().top))).size,"
                    " document.documentElement.scrollWidth]; })()")
                target = out / f"{name}-{w}.png"
                page.screenshot(path=str(target), full_page=True)
                print(f"[shots] {target} (깨진 이미지 {broken}개, 탭 {tabs[0]}개 {tabs[1]}줄, "
                      f"페이지 폭 {tabs[2]}px)", flush=True)
        browser.close()
    server.shutdown()


if __name__ == "__main__":
    main()
