#!/usr/bin/env python3
"""dist/sitemap.xml 의 URL 을 IndexNow(Bing·Naver·Yandex 등)에 제출한다. 표준 라이브러리만 사용.

키 파일(dist/{INDEXNOW_KEY}.txt)이 사이트 루트에 배포된 뒤에 실행한다.
실패해도 예외로 끝내지 않고 결과만 출력한다(배포를 막지 않기 위해).
"""
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build import INDEXNOW_KEY  # noqa: E402

ENDPOINT = "https://api.indexnow.org/indexnow"


def main():
    sitemap = Path(sys.argv[1] if len(sys.argv) > 1 else "dist/sitemap.xml")
    urls = re.findall(r"<loc>([^<]+)</loc>", sitemap.read_text(encoding="utf-8"))
    if not urls:
        print("[indexnow] sitemap 에 URL 이 없습니다")
        return
    host = urllib.parse.urlparse(urls[0]).hostname
    base = f"https://{host}/"
    payload = {
        "host": host,
        "key": INDEXNOW_KEY,
        "keyLocation": f"{base}{INDEXNOW_KEY}.txt",
        "urlList": urls,
    }
    req = urllib.request.Request(
        ENDPOINT,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    print(f"[indexnow] {host} URL {len(urls)}개 제출")
    for u in urls:
        print(f"[indexnow]   {u}")
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            print(f"[indexnow] 응답 HTTP {resp.status} (200·202 = 접수됨)")
    except urllib.error.HTTPError as err:
        body = err.read(300).decode("utf-8", "replace")
        print(f"[indexnow] 응답 HTTP {err.code}: {body}")
    except Exception as err:
        print(f"[indexnow] 제출 실패 ({type(err).__name__})")


if __name__ == "__main__":
    main()
