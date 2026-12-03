#!/usr/bin/env python3
"""배포 직후 라이브 사이트 점검: sitemap 의 모든 URL 이 HTTP 200 이고, 받은 <title> 이 방금 빌드한 dist 와 같은지.

사용: python3 tools/live_check.py dist   (GitHub Actions 에서 Cloudflare 배포 뒤 실행)
"""
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

SHOW = ["", "food-waste", "air-purifier", "about"]


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "site-live-check", "Cache-Control": "no-cache"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as err:
        return err.code, ""
    except Exception as err:  # noqa: BLE001
        return f"오류 {err.__class__.__name__}", ""


def title(html):
    m = re.search(r"<title>(.*?)</title>", html, re.S)
    return m.group(1).strip() if m else ""


def brand(html):
    m = re.search(r'class="brand"[^>]*>([^<]*)<', html)
    return m.group(1).strip() if m else ""


def local_file(dist, base, url):
    rel = url[len(base):].strip("/")
    return dist / ("index.html" if not rel else f"{rel}.html")


def main():
    dist = Path(sys.argv[1])
    urls = re.findall(r"<loc>([^<]+)</loc>", (dist / "sitemap.xml").read_text(encoding="utf-8"))
    base = urls[0] if urls[0].endswith("/") else urls[0].rsplit("/", 1)[0] + "/"
    bad = []
    for url in urls:
        want = title(local_file(dist, base, url).read_text(encoding="utf-8"))
        for attempt in range(6):  # 배포 반영 대기: 최대 약 1분
            status, html = fetch(url)
            if status == 200 and title(html) == want:
                break
            time.sleep(10)
        ok = status == 200 and title(html) == want
        if not ok:
            bad.append(url)
        rel = url[len(base):]
        if rel in SHOW or not ok:
            print(f"[live] {status} {'O' if ok else 'X'} /{rel} title={title(html)!r} brand={brand(html)!r}", flush=True)
    print(f"[live] HTTP 200·새 제목 {len(urls) - len(bad)}/{len(urls)}", flush=True)
    if bad:
        sys.exit(1)


if __name__ == "__main__":
    main()
