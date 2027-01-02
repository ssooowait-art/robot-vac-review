#!/usr/bin/env python3
"""야르한 쇼핑정보 — 정적 사이트 빌드 스크립트 (표준 라이브러리만 사용).

content/ + templates/ + static/ + data/products.json  →  dist/

쿠팡 파트너스 API 키(COUPANG_ACCESS_KEY, COUPANG_SECRET_KEY)가 환경변수에 있으면
실시간 상품 정보를 조회하고, 없거나 실패하면 data/products.json 스냅샷으로 빌드한다.
키 값은 어떤 출력물·로그에도 남기지 않는다.
"""
import argparse
import hashlib
import hmac
import html
import json
import os
import re
import shutil
import sys
import time
from email.utils import format_datetime
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONTENT = ROOT / "content"
TEMPLATES = ROOT / "templates"
STATIC = ROOT / "static"
SNAPSHOT = ROOT / "data" / "products.json"
PINS = ROOT / "data" / "model_pins.json"
PIN_LPTAG = "AF1698500"
# 모델명에 숫자가 없거나 상품명이 다른 모델과 겹칠 때, 상품명 속 모델코드로 먼저 찾는다.
MODEL_CODES = {
    "samsung": {"비스포크 AI 스팀 울트라 급배수": "VR90F01AAG"},
    "lg": {"코드제로 M9": "MO972WA"},
    # 무선 V8 행: 'V8' 만으로는 다른 V8 본체가 먼저 잡혀 행이 바뀌므로 플러피를 먼저 찾는다
    "stick-dyson": {"V8 플러피 · V8": "V8 플러피"},
}

GATEWAY = "https://api-gateway.coupang.com"
SEARCH_PATH = "/v2/providers/affiliate_open_api/apis/openapi/v1/products/search"
DISCLOSURE = "이 포스팅은 쿠팡 파트너스 활동의 일환으로, 이에 따른 일정액의 수수료를 제공받습니다."

MIN_PRICE = 150_000
EXCLUDE_WORDS = [
    "소모품", "호환", "부품", "세트", "필터", "브러쉬", "걸레패드", "먼지봉투",
    "세제", "교체", "리필", "윈봇", "창문", "스틱", "핸디",
]
# 무선청소기: '스틱'·'핸디'·'세트'는 본체 이름에 들어가므로 허용하고, 로봇청소기는 막는다.
STICK_EXCLUDE_WORDS = [
    "소모품", "호환", "부품", "필터", "브러쉬", "걸레패드", "먼지봉투",
    "세제", "교체", "리필", "배터리", "로봇", "윈봇", "창문",
]
# 본체 설명에 들어가는 '배터리' 문구(이 부분만 지우고 제외어를 검사)
STICK_KEEP_PHRASES = ["배터리 2개", "배터리2개", "듀얼 배터리", "듀얼배터리", "배터리 포함"]
KST = timezone(timedelta(hours=9))
INDEXNOW_KEY = "e2d93ca5b5eba0204656c3e07fae0951"
# 상품명·모델명 표기 차이(단어 단위, 소문자 → 통일 표기). 표기 차이만 담는다.
ALIASES = {
    "bespoke": "비스포크",
    "deebot": "디봇",
    "pro": "프로",
    "omni": "옴니",
    "ultra": "울트라",
    "plus": "플러스",
    "steam": "스팀",
    "combo": "콤보",
    "aqua": "아쿠아",
    "robo": "로보",
}
# 무선청소기 매칭에만 더하는 표기 차이(로봇청소기 매칭에는 쓰지 않음)
STICK_ALIASES = {
    **ALIASES,
    "dyson": "다이슨",
    "detect": "디텍트",
    "slim": "슬림",
    "fluffy": "플러피",
    "jet": "제트",
    "lite": "라이트",
    "light": "라이트",
    "shark": "샤크",
    "evopower": "에보파워",
    "codezero": "코드제로",
    "cordzero": "코드제로",
}

BADGE_LABELS = {
    "review": "모델 리뷰",
    "spec": "제조사 사양",
    "community": "커뮤니티 반복",
    "single": "한 사용자 사례",
}


def e(text):
    return html.escape(str(text), quote=True)


def load_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def log(msg):
    print(f"[build] {msg}", flush=True)


# ───────────────────────── 쿠팡 파트너스 API ─────────────────────────

def coupang_search(keyword, access_key, secret_key, limit=10):
    """상품 검색. 성공 시 productData 리스트, 실패 시 None. 키는 로그에 남기지 않는다."""
    query = f"keyword={urllib.parse.quote(keyword)}&limit={int(limit)}"
    signed_date = time.strftime("%y%m%dT%H%M%SZ", time.gmtime())
    message = signed_date + "GET" + SEARCH_PATH + query
    signature = hmac.new(
        secret_key.encode("utf-8"), message.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    authorization = (
        f"CEA algorithm=HmacSHA256, access-key={access_key}, "
        f"signed-date={signed_date}, signature={signature}"
    )
    req = urllib.request.Request(
        f"{GATEWAY}{SEARCH_PATH}?{query}",
        headers={
            "Authorization": authorization,
            "Content-Type": "application/json;charset=UTF-8",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        log(f"API 실패 (HTTP {err.code}) — keyword='{keyword}'")
        return None
    except Exception as err:  # 네트워크·파싱 오류 등. 메시지 대신 유형만 기록
        log(f"API 실패 ({type(err).__name__}) — keyword='{keyword}'")
        return None
    if str(body.get("rCode")) != "0":
        log(f"API 응답 오류 rCode={body.get('rCode')} — keyword='{keyword}'")
        return None
    data = body.get("data") or {}
    items = data.get("productData")
    return items if isinstance(items, list) else None


def is_main_unit(product, aliases=None, exclude=None, keep=()):
    """본체만 통과: 카테고리·가격·제외어·(선택)브랜드명 필터."""
    name = str(product.get("productName") or "")
    if product.get("categoryName") != "가전디지털":
        return False
    try:
        if float(product.get("productPrice") or 0) < MIN_PRICE:
            return False
    except (TypeError, ValueError):
        return False
    checked = name
    for phrase in keep:
        checked = checked.replace(phrase, " ")
    if any(word in checked for word in (EXCLUDE_WORDS if exclude is None else exclude)):
        return False
    if aliases:
        lowered = name.lower()
        if not any(alias.lower() in lowered for alias in aliases):
            return False
    return True


def drop_reason(product, aliases, exclude, keep=()):
    """is_main_unit 이 상품을 뺀 이유(로그용)."""
    name = str(product.get("productName") or "")
    if product.get("categoryName") != "가전디지털":
        return f"카테고리 {product.get('categoryName')}"
    try:
        if float(product.get("productPrice") or 0) < MIN_PRICE:
            return f"가격 {product.get('productPrice')}"
    except (TypeError, ValueError):
        return "가격 없음"
    checked = name
    for phrase in keep:
        checked = checked.replace(phrase, " ")
    hit = [w for w in (EXCLUDE_WORDS if exclude is None else exclude) if w in checked]
    if hit:
        return "제외어 " + ",".join(hit)
    return "브랜드명 없음"


def safe_url(url, hosts=None):
    """https 이고 (지정 시) 허용 호스트일 때만 그대로 반환."""
    try:
        parsed = urllib.parse.urlparse(str(url or ""))
    except ValueError:
        return ""
    if parsed.scheme != "https" or not parsed.hostname:
        return ""
    if hosts and not any(
        parsed.hostname == h or parsed.hostname.endswith("." + h) for h in hosts
    ):
        return ""
    return str(url)


# ───────────────────── 모델별 핀(폴백 스냅샷) ─────────────────────

def _host_ok(url, host):
    try:
        parsed = urllib.parse.urlparse(str(url or ""))
    except ValueError:
        return None
    h = parsed.hostname or ""
    if parsed.scheme != "https" or not (h == host or h.endswith("." + host)):
        return None
    return parsed


def pin_problem(key, pin):
    """핀 항목이 쓸 수 없으면 이유, 쓸 수 있으면 None."""
    if not isinstance(pin, dict) or str(key).count("|") != 1:
        return "형식 오류"
    if not _host_ok(pin.get("productImage"), "coupangcdn.com"):
        return "productImage 호스트가 coupangcdn.com 아님"
    parsed = _host_ok(pin.get("productUrl"), "link.coupang.com")
    if not parsed or parsed.hostname != "link.coupang.com":
        return "productUrl 호스트가 link.coupang.com 아님"
    if PIN_LPTAG not in urllib.parse.parse_qs(parsed.query).get("lptag", []):
        return f"productUrl 에 lptag={PIN_LPTAG} 없음"
    try:
        if int(float(pin.get("productPrice") or 0)) <= 0:
            return "productPrice 0 이하"
    except (TypeError, ValueError):
        return "productPrice 숫자 아님"
    if not str(pin.get("productName") or "").strip():
        return "productName 없음"
    return None


def load_pins(path=PINS):
    """data/model_pins.json → {"브랜드키|모델": 상품 dict}. 파일이 없거나 비어도 빈 dict."""
    try:
        data = load_json(path)
    except FileNotFoundError:
        log("모델 핀: 파일 없음 → 핀 없이 빌드")
        return {}
    except (OSError, ValueError) as err:
        log(f"모델 핀: 읽기 실패 ({type(err).__name__}) → 핀 없이 빌드")
        return {}
    raw = data.get("pins") if isinstance(data, dict) else None
    if not isinstance(raw, dict):
        raw = {}
    default_date = str(data.get("updated") or "") if isinstance(data, dict) else ""
    pins = {}
    for key, pin in raw.items():
        why = pin_problem(key, pin)
        if why:
            log(f"모델 핀 제외: {key} — {why}")
            continue
        pins[key] = {
            "model": key.split("|", 1)[1],
            "productName": str(pin["productName"]).strip(),
            "productPrice": int(float(pin["productPrice"])),
            "productImage": str(pin["productImage"]),
            "productUrl": str(pin["productUrl"]),
            "isRocket": bool(pin.get("isRocket")),
            "date": str(pin.get("date") or pin.get("checked") or default_date),
        }
    log(f"모델 핀: {len(pins)}/{len(raw)}건 사용")
    return pins


# ───────────────────── 상품 이미지 경량화 ─────────────────────

THUMB_PREFIX = "https://thumbnail.coupangcdn.com/thumbnails/remote/492x492ex"
_IMAGE_CACHE = {}
IMAGE_STATS = []  # (원본 바이트, 썸네일 바이트) — 크기를 알 수 있는 변환 건만


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _http_head(url, method="HEAD"):
    """(상태 코드, 헤더)만 읽는다. 본문은 읽지 않고 리다이렉트도 따르지 않는다."""
    opener = urllib.request.build_opener(_NoRedirect)
    req = urllib.request.Request(url, method=method, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with opener.open(req, timeout=5) as resp:
            return resp.status, resp.headers
    except urllib.error.HTTPError as err:
        return err.code, err.headers


def _final_url(url):
    """ads-partners 링크는 Location 만 따라가 최종 URL을 얻는다(최대 3회)."""
    for _ in range(3):
        host = urllib.parse.urlparse(url).hostname or ""
        if host != "ads-partners.coupang.com":
            return url
        status, headers = _http_head(url, method="GET")
        loc = headers.get("Location") if headers else None
        if status not in (301, 302, 303, 307, 308) or not loc:
            return url
        url = urllib.parse.urljoin(url, loc)
    return url


def _size(headers):
    try:
        return int(headers.get("Content-Length"))
    except (TypeError, ValueError, AttributeError):
        return None


def light_image(url):
    """쿠팡 CDN 원본을 492px 썸네일 URL로 바꾼다. 확인 실패 시 원래 URL 그대로."""
    if not url:
        return url
    if url in _IMAGE_CACHE:
        return _IMAGE_CACHE[url]
    result = url
    try:
        final = _final_url(url)
        parsed = urllib.parse.urlparse(final)
        host = parsed.hostname or ""
        if (parsed.scheme == "https" and host.endswith(".coupangcdn.com")
                and parsed.path.startswith("/image/")):
            thumb = THUMB_PREFIX + parsed.path
            status, headers = _http_head(thumb, method="GET")
            ctype = (headers.get("Content-Type") or "") if headers else ""
            if status == 200 and ctype.startswith("image/"):
                result = thumb
                try:
                    _, orig_headers = _http_head(final)
                    orig = _size(orig_headers)
                except Exception:
                    orig = None
                IMAGE_STATS.append((orig, _size(headers)))
    except Exception as err:  # 어떤 실패도 빌드를 막지 않는다
        log(f"이미지 변환 건너뜀 ({type(err).__name__})")
        result = url
    _IMAGE_CACHE[url] = result
    return result


def lighten_images(products):
    try:
        for v in products.values():
            for item in v["items"]:
                if item.get("productImage"):
                    item["productImage"] = safe_url(light_image(item["productImage"])) or item["productImage"]
    except Exception as err:
        log(f"이미지 변환 중단 ({type(err).__name__}) — 원본 URL 사용")


def normalize(product):
    return {
        "model": product.get("model", ""),
        "productName": str(product.get("productName") or "").strip(),
        "productPrice": int(float(product.get("productPrice") or 0)),
        "productImage": safe_url(product.get("productImage")),
        "productUrl": safe_url(product.get("productUrl"), hosts=["coupang.com"]),
        "isRocket": bool(product.get("isRocket")),
        "categoryName": product.get("categoryName", ""),
        "rank": product.get("rank", 0),
    }


def load_products(brands, snapshot):
    """브랜드별 상품 목록과 출처 정보를 돌려준다. 브랜드 단위로 스냅샷 폴백."""
    access = os.environ.get("COUPANG_ACCESS_KEY", "").strip()
    secret = os.environ.get("COUPANG_SECRET_KEY", "").strip()
    use_api = bool(access and secret)
    today = datetime.now(KST).strftime("%Y-%m-%d")
    if not use_api:
        log("쿠팡 API 키 없음 → data/products.json 스냅샷으로 빌드")

    result = {}
    for i, brand in enumerate(brands):
        slug = brand.get("key", brand["slug"])
        exclude = brand.get("_exclude")
        keep = brand.get("_keep", ())
        snap = [
            normalize(p) for p in snapshot["brands"].get(slug, [])
            if is_main_unit(p, brand["aliases"], exclude, keep)
        ]
        snap = [p for p in snap if p["productUrl"]]
        live = None
        if use_api:
            if i:
                time.sleep(1.2)
            raw = None
            for j, kw in enumerate([brand["keyword"]] + brand.get("extra_keywords", [])):
                if j:
                    time.sleep(1.2)
                got = coupang_search(kw, access, secret)
                if got is not None:
                    raw = (raw or []) + got
                    if slug.startswith("stick-"):  # 무선: 검색어별 원본 상품명(상품명만, 80자)
                        log(f"  {slug} 검색 '{kw}': {len(got)}건")
                        for p in got:
                            log(f"    원본: {str(p.get('productName'))[:80]} | {p.get('productPrice')}원 | {p.get('categoryName')}")
            if raw is not None:
                live = [normalize(p) for p in raw
                        if is_main_unit(p, brand["aliases"], exclude, keep)]
                live = [p for p in live if p["productUrl"]]
                seen, uniq = set(), []
                for p in (live if slug.startswith("stick-") else []):  # 무선: 여러 검색어의 같은 상품은 한 번만
                    ident = (p["productUrl"], re.sub(r"\s+", "", p["productName"]))
                    if ident[0] in seen or ident[1] in seen:
                        continue
                    seen.update(ident)
                    uniq.append(p)
                if slug.startswith("stick-"):
                    live = uniq
                log(f"{slug}: API {len(raw)}건 → 필터 후 {len(live)}건")
                if slug.startswith("stick-"):
                    for p in raw:
                        if not is_main_unit(p, brand["aliases"], exclude, keep):
                            log(f"  제외: {str(p.get('productName'))[:60]} ({drop_reason(p, brand['aliases'], exclude, keep)})")
        if live:
            for p in live:
                p["date"] = today
            result[slug] = {"items": live, "source": "api", "date": today, "raw": raw or []}
        else:
            if use_api:
                log(f"{slug}: 스냅샷으로 대체")
            for p in snap:
                p["date"] = snapshot["snapshot_date"]
            result[slug] = {
                "items": snap, "source": "snapshot", "date": snapshot["snapshot_date"],
            }
    return result


# ───────────────────────── 렌더링 도우미 ─────────────────────────

def url_of(path):
    """공개 URL 경로: index.html 은 "", 그 밖에는 끝의 .html 만 뗀다(파일 경로는 그대로)."""
    if path == "index.html":
        return ""
    return path[:-5] if path.endswith(".html") else path


def won(price):
    return f"{int(price):,}원"


def render_template(tpl, /, **ctx):
    text = (TEMPLATES / tpl).read_text(encoding="utf-8")
    return re.sub(r"\{\{(\w+)\}\}", lambda m: str(ctx.get(m.group(1), "")), text)


def product_card(p, root, price_date):
    if p["productImage"]:
        img_src = e(p["productImage"])
    else:
        img_src = f"{root}assets/placeholder.svg"
    rocket = '<span class="badge">로켓배송</span>' if p["isRocket"] else ""
    return render_template(
        "product_card.html",
        name=e(p["productName"]),
        price=won(p["productPrice"]),
        price_date=e(p.get("date") or price_date),
        image=img_src,
        url=e(aff_url(p["productUrl"])),
        rocket=rocket,
    )


def product_block(heading, intro, items, root, price_date, source):
    """제휴 링크 블록. 고지문을 블록 위에 그대로 둔다."""
    if not items:
        return ""
    cards = "\n".join(product_card(p, root, price_date) for p in items)
    src_note = (
        "가격과 배송은 쿠팡 파트너스 API로 확인한 때 기준이에요."
        if source == "api"
        else "가격은 적힌 날짜에 확인한 값이에요. 사진은 아직 못 붙였습니다."
    )
    return f"""
<section class="products" aria-labelledby="products-h">
  <h2 id="products-h">{e(heading)}</h2>
  <p class="disclosure">{DISCLOSURE}</p>
  <p>{e(intro)}</p>
  <ul class="product-grid">
{cards}
  </ul>
  <p class="note">{e(src_note)} 가격이랑 재고는 자주 바뀌니까, 결제 전에 쿠팡 상품 페이지에서 한 번 더 보세요.</p>
</section>"""


# 데스크톱(48rem 이상) 고정 열 폭은 CSS(.cols-*)에. colgroup 이 있는 표에만 class="cols cols-이름".
COLS_MODEL = ("model", 4)   # 브랜드 모델 표: 모델 / 가격 / 후기 / 볼 것
COLS_HUB = ("hub", 4)       # 허브 비교 표: 브랜드 / 대표 모델 / 방식·용량 / 불만
COLS_THREE = ("three", 3)   # 3열 표: 브랜드 / 값 / 비고
COLS_ALT = ("alt", 4)       # /alternatives: 이런 집 / 이건 피하고 / 대신 이렇게 / 어디서 봤나


def model_cols(n):
    """모델 표 3열·4열 클래스, 그 밖의 열 수는 열 폭 없음."""
    return {3: "model3", 4: "model4"}.get(n)


def cost_cols(heads):
    """비용 표: 항목/금액(내용)/어디서 → cost, 브랜드 3열 → three, 브랜드 4열 → hub4."""
    if heads and heads[0] == "브랜드":
        return {3: COLS_THREE, 4: "hub4"}.get(len(heads))
    return "cost" if len(heads) == 3 else None


AFF_SUBID = "sajimapagesdev"  # 쿠팡 파트너스 채널 ID: 리포트에서 사지마 유입을 따로 집계


def aff_url(url):
    """제휴 링크 출력 직전 정규화: link.coupang.com 링크에 subid 가 없으면 subid=sajimapagesdev 를 붙인다.

    검색 API·스냅샷·핀(data/model_pins.json, 봇이 계속 갱신) 어디서 온 URL이든 렌더 단계에서 같이 덮인다.
    이미 subid 가 있거나 link.coupang.com 이 아닌 URL은 그대로 둔다.
    """
    if not url:
        return url
    parts = urllib.parse.urlsplit(url)
    if parts.hostname != "link.coupang.com":
        return url
    if any(k.lower() == "subid" for k, _ in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)):
        return url
    query = f"{parts.query}&subid={AFF_SUBID}" if parts.query else f"subid={AFF_SUBID}"
    return urllib.parse.urlunsplit(parts._replace(query=query))


MODEL_LINK_NOTE = ('<p class="note">모델 이름이나 사진을 누르면 그 모델 쿠팡 상품 페이지로 이동해요. '
                   '제휴 링크입니다.</p>')


def compare_note(href, name, count):
    """모델 표 아래: 같은 카테고리 허브(홈)의 #cmp-h 비교 표로 가는 한 줄. 이름·브랜드 수는 content 에서."""
    return (f'<p class="note">다른 브랜드 모델까지 같은 기준으로 보려면 '
            f'<a href="{e(href)}">{e(name)} {count}개 브랜드 비교</a>에서 이어서 볼 수 있어요.</p>')


def model_link(item, inner):
    """모델 표 첫 칸(썸네일+모델명)을 그 행 상품의 productUrl 로 감싼다. 매칭 상품이 없으면 그대로."""
    url = (item or {}).get("productUrl")
    if not url:
        return inner
    return f'<a href="{e(aff_url(url))}" target="_blank" rel="sponsored nofollow noopener">{inner}</a>'


def table(headers, rows, caption, cols=None):
    """cols: 클래스 이름 문자열(열 수는 headers 길이) 또는 (이름, 열 수) 튜플."""
    if isinstance(cols, str):
        cols = (cols, len(headers))
    if cols and cols[1] != len(headers):
        cols = None
    colgroup = ("<colgroup>" + "<col>" * cols[1] + "</colgroup>") if cols else ""
    cls = f' class="cols cols-{cols[0]}"' if cols else ""
    head = "".join(f'<th scope="col">{e(h)}</th>' for h in headers)
    body = ""
    for row in rows:
        cells = "".join(
            (f'<th scope="row">{c}</th>' if i == 0
             else f'<td data-label="{e(headers[i])}">{c}</td>')
            for i, c in enumerate(row)
        )
        body += f"<tr>{cells}</tr>\n"
    return (
        f'<div class="table-wrap" role="region" aria-label="{e(caption)}" tabindex="0">'
        f"<table{cls}><caption>{e(caption)}</caption>{colgroup}<thead><tr>{head}</tr></thead>"
        f"<tbody>\n{body}</tbody></table></div>"
    )


def ul(items, cls=""):
    attr = f' class="{cls}"' if cls else ""
    return f"<ul{attr}>" + "".join(f"<li>{e(i)}</li>" for i in items) + "</ul>"


def jsonld(obj):
    text = json.dumps(obj, ensure_ascii=False).replace("</", "<\\/")
    return f'<script type="application/ld+json">{text}</script>'


class Site:
    def __init__(self, out_dir):
        self.out = out_dir
        self.cfg = load_json(CONTENT / "site.json")
        self.base = self.cfg["base_url"].rstrip("/") + "/"
        self.brands = [
            load_json(CONTENT / "brands" / f"{slug}.json")
            for slug in self.cfg["brand_order"]
        ]
        for b in self.brands:
            b["key"] = b["slug"]
        self.stick = load_json(CONTENT / "stick-vac" / "hub.json")
        self.stick_brands = [
            load_json(CONTENT / "stick-vac" / "brands" / f"{slug}.json")
            for slug in self.stick["brand_order"]
        ]
        for b in self.stick_brands:
            b["key"] = f"stick-{b['slug']}"
            b["_exclude"] = STICK_EXCLUDE_WORDS
            b["_keep"] = STICK_KEEP_PHRASES
        self.snapshot = load_json(SNAPSHOT)
        self.products = load_products(self.brands + self.stick_brands, self.snapshot)
        lighten_images(self.products)
        self.pins = load_pins()
        self.pages = []  # sitemap 용 경로
        self.page_dates = {}
        self.page_images = {}  # 이미지 사이트맵: 경로 → (og:image 주소, 제목)
        self.page_descs = {}   # RSS: 경로 → meta description
        self.home = load_json(CONTENT / "home.json")
        self._token_cache = {}
        self.asset_ver = ""

    # 스냅샷(시드) 가격: 모델 요약 표·대안 매트릭스에서 사용
    def seed_price(self, slug, model):
        for p in self.snapshot["brands"].get(slug, []):
            if p.get("model") == model:
                return p["productPrice"]
        return None

    def tabs(self, root, category, self_page=False):
        home = root or "./"
        cur = "page" if self_page else "true"
        cur_r = f' aria-current="{cur}"' if category == "robot" else ""
        cur_s = f' aria-current="{cur}"' if category == "stick" else ""
        return (f'<nav class="cat-tabs" aria-label="카테고리"><a href="{home}"{cur_r}>로봇청소기</a>'
                f'<a href="{root}stick-vac"{cur_s}>무선청소기</a></nav>')

    def nav(self, root, current, category="robot"):
        if category == "stick":
            links = [("stick-vac.html", "무선청소기 홈")]
            links += [(f"stick-vac/brands/{b['slug']}.html", b["name"]) for b in self.stick_brands]
            links += [("about.html", "소개")]
        else:
            links = [("index.html", "홈")]
            links += [(f"brands/{b['slug']}.html", b["name"]) for b in self.brands]
            links += [
                ("checklist.html", "체크리스트"),
                ("alternatives.html", "피할 조합"),
                ("about.html", "소개"),
            ]
        out = []
        for path, label in links:
            href = (root or "./") if path == "index.html" else root + url_of(path)
            cur = ' aria-current="page"' if path == current else ""
            out.append(f'<a href="{href}"{cur}>{e(label)}</a>')
        return "\n".join(out)

    def write_page(self, path, title, description, body, ld=None, og_type="article",
                   breadcrumb=None, category="robot", og_image=None, updated=None):
        updated = updated or self.updated_for(category)
        depth = path.count("/")
        root = "../" * depth
        canonical = self.base + url_of(path)
        full_title = f"{title} | {self.cfg['name']}"
        ld_items = list(ld or [])
        if breadcrumb:
            ld_items.append({
                "@context": "https://schema.org",
                "@type": "BreadcrumbList",
                "itemListElement": [
                    {"@type": "ListItem", "position": i + 1, "name": name,
                     "item": self.base + url_of(url)}
                    for i, (name, url) in enumerate(breadcrumb)
                ],
            })
        page = render_template(
            "base.html",
            title=e(full_title),
            description=e(description),
            canonical=e(canonical),
            og_type=og_type,
            site_name=e(self.cfg["name"]),
            root=root,
            about_current=' aria-current="page"' if path == "about.html" else "",
            home=root or "./",
            asset_ver=self.asset_ver,
            nav=self.nav(root, path, category),
            tabs=self.tabs(root, category, self_page=path in ("index.html", "stick-vac.html")),
            updated=e(updated),
            content=body,
            disclosure=DISCLOSURE,
            jsonld="\n".join(jsonld(x) for x in self.with_article_image(ld_items, og_image)),
            og_image=self.og_tags(og_image, full_title),
        )
        target = self.out / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(page, encoding="utf-8")
        self.remember_page(path, title, og_image, updated, description)

    def brand_og(self, slug, b):
        """로봇 브랜드: 모델 표 첫 행 사진, 없으면 사진 있는 다음 행, 그래도 없으면 대표 사진."""
        for m in b["models"]:
            url = self.model_shot(slug, m["model"])
            if url:
                return url
        return self.hero_pick(slug)[0]

    def stick_og(self, b):
        """무선 브랜드: 모델 표 첫 행 사진, 없으면 대표 사진."""
        rows = self.stick_rows(b)
        return rows[0][1]["productImage"] if rows else self.stick_pick(b)[0]

    def og_default(self):
        """홈 '브랜드별 대표 모델' 첫 카드 사진(사진 없는 페이지의 og:image)."""
        return self.hero_pick(self.brands[0]["slug"])[0]

    def og_url(self, url):
        """공유·구조화 데이터용 이미지 주소. 쿠팡 썸네일은 크기 경로(492x492ex)를 1200x1200ex 로 바꾼다.

        본문 <img> 는 492 그대로. 크기 경로가 없는 주소는 바꾸지 않는다. 없으면 og_default().
        """
        url = url or self.og_default()
        if not url or not str(url).startswith("https://"):
            return ""
        if urllib.parse.urlsplit(url).hostname == "thumbnail.coupangcdn.com":
            url = re.sub(r"(/thumbnails/remote/)\d+x\d+ex/", r"\g<1>1200x1200ex/", url, count=1)
        return url

    def with_article_image(self, ld_items, og_image):
        """Article JSON-LD 에 image(필수 속성)를 그 페이지 og:image 와 같은 주소로 넣고,
        맨 앞에 사이트 Organization 노드(@id)를 둔다. Article·WebSite 는 이 @id 를 참조한다."""
        url = self.og_url(og_image)
        if url:
            ld_items = [dict(x, image=[url]) if x.get("@type") == "Article" else x for x in ld_items]
        return [self.org_node()] + list(ld_items)

    @property
    def org_id(self):
        return self.base + "#org"

    def org_node(self):
        return {"@context": "https://schema.org", "@id": self.org_id, "@type": "Organization",
                "name": self.cfg["name"], "url": self.base,
                "logo": {"@type": "ImageObject", "url": self.base + "apple-touch-icon.png",
                         "width": 180, "height": 180}}

    def remember_page(self, path, title, og_image, updated, description=""):
        """sitemap·RSS 용: 경로·lastmod·대표 이미지(og:image 와 같은 1200px 주소)·제목(접미어 없는 title)·설명."""
        if path == "404.html":
            return
        self.pages.append(path)
        self.page_dates[path] = updated
        self.page_images[path] = (self.og_url(og_image), title)
        self.page_descs[path] = description

    def og_tags(self, url, alt=""):
        """og:image 메타 태그. 쿠팡 CDN 주소를 1200px 경로로(og_url), 크기는 그 경로에서.
        alt(페이지 전체 제목)가 있으면 og:image:alt·twitter:image:alt 도 붙인다."""
        url = self.og_url(url)
        if not url:
            return ""
        tags = (f'<meta property="og:image" content="{e(url)}">'
                f'\n<meta name="twitter:image" content="{e(url)}">')
        if alt:
            tags += f'\n<meta name="twitter:image:alt" content="{e(alt)}">'
        size = re.search(r"/(\d+)x(\d+)[a-z]*/", url)
        if size:
            tags += (f'\n<meta property="og:image:width" content="{size.group(1)}">'
                     f'\n<meta property="og:image:height" content="{size.group(2)}">')
        ext = urllib.parse.urlparse(url).path.rsplit(".", 1)[-1].lower()
        mime = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png", "webp": "image/webp"}.get(ext)
        if mime:
            tags += f'\n<meta property="og:image:type" content="{mime}">'
        if alt:
            tags += f'\n<meta property="og:image:alt" content="{e(alt)}">'
        return tags

    def updated_for(self, category):
        return self.stick.get("updated", self.cfg["updated"]) if category == "stick" else self.cfg["updated"]

    def article_ld(self, title, description, path, category="robot", updated=None):
        updated = updated or self.updated_for(category)
        return {
            "@context": "https://schema.org",
            "@type": "Article",
            "headline": title,
            "description": description,
            "inLanguage": "ko",
            "dateModified": updated,
            "datePublished": updated,
            "mainEntityOfPage": self.base + url_of(path),
            "author": {"@id": self.org_id},
            "publisher": {"@id": self.org_id},
        }

    def header(self, h1, lead, updated=None):
        updated = updated or self.cfg["updated"]
        return (
            f"<h1>{e(h1)}</h1>\n"
            f'<p class="updated">최종 업데이트: <time datetime="{e(updated)}">'
            f'{e(updated)}</time></p>\n'
            f'<p class="lead">{e(lead)}</p>\n'
        )

    # ───────────── 공통 조각 ─────────────

    def badge(self, b):
        """근거 배지: [모델 리뷰] / [제조사 사양] / [커뮤니티 반복] / [한 사용자 사례]"""
        kind = b["type"]
        label = BADGE_LABELS[kind]
        text = f' <span class="src">· {e(b["text"])}</span>' if b.get("text") else ""
        return f'<span class="evi"><span class="badge b-{kind}">{label}</span>{text}</span>'

    def rating_html(self, r):
        if not r:
            return ('<div class="rating none"><p><strong>별점은 못 셌어요.</strong> '
                    '이 브랜드는 아래 사용기랑 기사에서 본 얘기만 적었습니다.</p></div>')
        segs, total = "", 0
        for label, pct in r["dist"]:
            cls = "s5" if label == "5점" else ("s4" if label == "4점" else "slow")
            segs += f'<span class="{cls}" style="width:{pct}%"></span>'
            total += pct
        if total < 100:
            segs += f'<span class="sx" style="width:{100 - total}%"></span>'
        aria = ", ".join(f"{l} {p}%" for l, p in r["dist"])
        low = r["low"]
        nums = "".join(
            f'<li{" class=\"low\"" if l == low["label"] else ""}>{e(l)} <b>{p}%</b></li>'
            for l, p in r["dist"])
        if low["label"] not in dict(r["dist"]):
            nums += f'<li class="low">{e(low["label"])} <b>{low["pct"]}%</b></li>'
        return (
            f'<div class="rating"><p class="rating-head"><strong>{e(r["model"])}</strong> '
            f'{e(r["source"])}</p>'
            f'<div class="bar" role="img" aria-label="{e(aria)}">{segs}</div>'
            f'<ul class="nums">{nums}</ul>'
            f'<p class="note">{e(r["sample"])} · {e(r["period"])}</p>'
            f'<p class="sample">{e(r["note"])}</p></div>'
        )

    def rating_short(self, r):
        if not r:
            return "못 셌어요", "못 셌어요"
        five = dict(r["dist"]).get("5점")
        return (f'5점 {five}%, {e(r["model"])} 기준 ({e(r["sample_short"])})',
                f'{e(r["low"]["label"])} <b>{r["low"]["pct"]}%</b>')

    # ───────────── 상품 사진 (self.products 의 productImage 만 사용) ─────────────

    @staticmethod
    def _words(text, stick=False):
        """소문자 단어 목록. 별칭으로 표기를 통일한다(무선청소기는 무선 전용 별칭까지)."""
        aliases = STICK_ALIASES if stick else ALIASES
        out = []
        for w in re.findall(r"[0-9a-z가-힣]+", str(text).lower()):
            m = re.fullmatch(r"([a-z]+)(\d\w*)", w)  # Aqua10 → 아쿠아10
            if m and m.group(1) in aliases:
                w = aliases[m.group(1)] + m.group(2)
            out.append(aliases.get(w, w))
        return out

    @classmethod
    def _norm(cls, text, stick=False):
        return "".join(cls._words(text, stick))

    @staticmethod
    def _tokens(model):
        return [tok.strip() for tok in re.split(r"[·/+]", str(model)) if tok.strip()]

    def _known_tokens(self, slug):
        """브랜드에서 언급되는 모델 토큰 → 묶음(같은 행) 목록(정규화, 긴 순).

        로봇청소기 토큰은 토큰 자체가 묶음이라 예전과 같다.
        무선청소기 모델은 표시 이름과 매칭용 이름이 한 묶음("stick:" + 표시 이름)이다.
        """
        if slug in self._token_cache:
            return self._token_cache[slug]
        b = self._brand(slug)
        pairs = {}
        stick = slug.startswith("stick-")
        def add(text, group=None):
            for tok in self._tokens(text):
                n = self._norm(tok, stick)
                if n:
                    pairs.setdefault(n, group or n)
        for m in b.get("models", []):
            if m.get("match"):
                g = self._group(m)
                add(m["match"], g)
                add(m["model"], g)
            else:
                add(m["model"])
        for c in b.get("top3", []):
            add(c["model"])
        if (b.get("rating") or {}).get("model"):
            add(b["rating"]["model"])
        for tp in self.home.get("top5", []):
            if tp["brand"] == slug:
                add(tp["model"])
        self._token_cache[slug] = sorted(pairs.items(), key=lambda kv: len(kv[0]), reverse=True)
        return self._token_cache[slug]

    @staticmethod
    def _group(m):
        return "stick:" + m["model"]

    def _brand(self, key):
        return next(x for x in self.brands + self.stick_brands if x["key"] == key)

    def _owner(self, slug, name_norm):
        """1차 배정: 상품명에 연속으로 들어 있는 가장 긴 알려진 모델 토큰."""
        return next((g for k, g in self._known_tokens(slug) if k in name_norm), None)

    def brand_shot(self, slug):
        """대표 상품(items[0])의 사진 URL. 없으면 빈 문자열."""
        items = self.products[slug]["items"]
        return items[0]["productImage"] if items and items[0].get("productImage") else ""

    def model_match(self, slug, model, group=None):
        """모델에 맞는 상품(dict) 또는 None. 다른 모델 사진으로 대체하지 않는다.

        검색 결과에 없으면 data/model_pins.json 의 그 모델 핀으로 폴백한다.
        핀은 표 썸네일·대표 사진·가격 표시에만 쓰고 후기 문장에는 쓰지 않는다.
        """
        item = self.search_match(slug, model, group)
        return item if item else self.pin_for(slug, model, group)

    def pin_for(self, slug, model, group=None):
        """핀 키는 "브랜드키|content models[i].model". 무선은 match 대신 표시 이름(group)으로도 찾는다."""
        names = [model] + ([group.split(":", 1)[1]] if group else [])
        return next((self.pins[f"{slug}|{n}"] for n in names if f"{slug}|{n}" in self.pins), None)

    def is_pin(self, item):
        return any(item is p for p in self.pins.values())

    def search_match(self, slug, model, group=None):
        """검색 결과(API 또는 스냅샷)에서만 찾은 상품 또는 None.

        group 을 주면(무선청소기) 상품명에서 가장 길게 일치한 이름이 그 묶음일 때 같은 모델로 본다.
        """
        items = [x for x in self.products[slug]["items"] if x.get("productImage")]
        codes = MODEL_CODES.get(slug, {})
        if model in codes:  # 모델코드 우선: 상품명에 코드가 있으면 바로 그 상품
            code = codes[model].lower()
            hit = next((x for x in items if code in x["productName"].lower()), None)
            if hit:
                return hit
        # 다른 행의 모델코드가 상품명에 있으면 그 행 상품이므로 이 행 후보에서 뺀다
        others = [c.lower() for m, c in codes.items() if m != model]
        items = [x for x in items if not any(c in x["productName"].lower() for c in others)]
        st = slug.startswith("stick-")
        for tok in self._tokens(model):
            mine = self._norm(tok, st)
            if not mine:
                continue
            # 1차: 전체 연속 일치 + 가장 긴 모델 토큰에 배정
            for item in items:
                if self._owner(slug, self._norm(item["productName"], st)) == (group or mine):
                    return item
        for tok in self._tokens(model):
            words = self._words(tok, st)
            codes = [w for w in words if re.search(r"\d", w)]
            if not codes:
                continue  # 코드 없는 모델은 연속 일치만 인정
            best = None
            for i, item in enumerate(items):
                name_norm = self._norm(item["productName"], st)
                owner = self._owner(slug, name_norm)
                if owner is not None and owner != (group or self._norm(tok, st)):
                    continue  # 1차에서 다른 모델에 배정된 상품은 가져가지 않음
                lower = " ".join(self._words(item["productName"], st))
                if not all(re.search(rf"(?<![0-9a-z]){re.escape(c)}(?![0-9a-z])", lower) for c in codes):
                    continue
                name_words = self._words(item["productName"], st)
                hit = sum(1 for w in words if w in name_words or w in name_norm)
                rest = sum(1 for w in name_words if w not in words)
                cand = (hit, -rest, -i)
                if best is None or cand > best[0]:
                    best = (cand, item)
            if best:
                return best[1]
        return None

    def why_missing(self, b, model):
        """로봇 모델 표에서 사진이 빠진 사유: 검색에 없음 / 필터 / 이름 불일치."""
        data = self.products[b["key"]]
        if data["source"] != "api":
            return "스냅샷 빌드(API 미사용)"
        words = [w for tok in self._tokens(model) for w in self._words(tok)]
        codes = [w for w in words if re.search(r"\d", w)]
        target = self._norm(model)
        hits = []
        for p in data.get("raw", []):
            name = str(p.get("productName") or "")
            lower = " ".join(self._words(name))
            if target in self._norm(name) or (codes and all(
                    re.search(rf"(?<![0-9a-z]){re.escape(c)}(?![0-9a-z])", lower) for c in codes)):
                hits.append(p)
        if not hits:
            return "검색에 없음"
        kept = {x["productName"] for x in data["items"]}
        for p in hits:
            if str(p.get("productName") or "").strip() in kept:
                return f"이름 불일치 (검색: {str(p.get('productName'))[:40]})"
        p = hits[0]
        return f"필터 ({drop_reason(p, b['aliases'], None)}: {str(p.get('productName'))[:40]})"

    def model_shot(self, slug, model):
        item = self.model_match(slug, model)
        return item["productImage"] if item else ""

    @staticmethod
    def img(src, alt, cls, size, lazy=True, priority=False):
        """사진이 없으면 아무것도 만들지 않는다(플레이스홀더 없음)."""
        if not src:
            return ""
        if lazy:
            attrs = ' loading="lazy" decoding="async"'
        elif priority:
            attrs = ' decoding="sync"'
        else:
            attrs = ' decoding="async"'
        if priority:
            attrs += ' fetchpriority="high"'
        return (f'<img class="{cls}" src="{e(src)}" alt="{e(alt)}" width="{size}" height="{size}"'
                f'{attrs} referrerpolicy="no-referrer">')

    def item_label(self, slug):
        """대표 상품의 표시용 이름(브랜드명 접두어 제외)."""
        items = self.products[slug]["items"]
        if not items:
            return ""
        b = self._brand(slug)
        name = items[0].get("model") or items[0]["productName"]
        for a in [b["name"]] + b["aliases"]:
            if name.lower().startswith(a.lower()):
                name = name[len(a):].strip()
                break
        return name

    def hero_pick(self, slug):
        """(사진 URL, 모델명): 별점 집계 모델 사진 우선, 없으면 대표 상품."""
        b = self._brand(slug)
        if b.get("rating"):
            url = self.model_shot(slug, b["rating"]["model"])
            if url:
                return url, b["rating"]["model"]
        return self.brand_shot(slug), self.item_label(slug)

    def section(self, hid, title, inner, intro=""):
        p = f'<p class="sec-intro">{e(intro)}</p>' if intro else ""
        return f'<section aria-labelledby="{hid}"><h2 id="{hid}">{e(title)}</h2>{p}{inner}</section>'

    FAQ_NOTE = "이 페이지에 적어 둔 출처(상품평·후기, 제조사 사양, 공개 시험·사용기·기사)에서 확인한 것만 적었어요. 숫자는 이 페이지 표와 같은 값이에요."

    def faq_section(self, faq, note=None):
        """'사기 전에 많이 묻는 것': 질문 h3, 답 p. 항상 펼쳐 둔다(접기·스크립트 없음)."""
        if not faq:
            return ""
        items = "".join(f'<h3>{e(x["q"])}</h3><p>{e(x["a"])}</p>' for x in faq)
        return self.section("faq-h", "사기 전에 많이 묻는 것",
                            f'<p class="note">{e(note or self.FAQ_NOTE)}</p><div class="faq">{items}</div>')

    def faq_ld(self, path, faq):
        """FAQPage 노드(@id = 페이지 주소#faq). faq 가 없으면 빈 목록."""
        if not faq:
            return []
        return [{
            "@context": "https://schema.org", "@id": self.base + url_of(path) + "#faq", "@type": "FAQPage",
            "mainEntity": [{"@type": "Question", "name": x["q"],
                            "acceptedAnswer": {"@type": "Answer", "text": x["a"]}} for x in faq],
        }]

    def evi_list(self, items):
        lis = "".join(f'<li><p class="evi-row">{self.badge(i["badge"])}</p><p>{e(i["text"])}</p></li>'
                      for i in items)
        return f'<ul class="evi-list">{lis}</ul>'

    def dont_buy(self, items):
        lis = "".join(
            f'<li><strong>{e(i["who"])}</strong><br><span>{e(i["why"])}</span></li>' for i in items)
        return f'<ul class="callouts">{lis}</ul>'

    # ───────────── 페이지별 빌드 ─────────────

    def build_home(self):
        c = load_json(CONTENT / "home.json")
        names = {b["slug"]: b["name"] for b in self.brands}
        home_updated = c.get("updated") or self.cfg["updated"]  # 홈에는 무선·생활가전 섹션도 있어 따로 둔다
        body = self.header(c["h1"], c["lead"], home_updated)
        body += self.section("sum-h", c.get("summary_heading", "먼저 세 줄로"),
                             '<ol class="summary">' + "".join(f"<li>{e(s)}</li>" for s in c["summary"]) + "</ol>")

        shots = ""
        for i, b in enumerate(self.brands):
            url, label = self.hero_pick(b["slug"])
            shot_alt = f'{b["name"]} {label} 제품 사진'
            box = self.img(url, shot_alt, "shot", 160, lazy=False, priority=(i == 0))
            shots += (
                f'<li><a href="brands/{b["slug"]}">'
                + (f'<span class="shot-box">{box}</span>' if box else "")
                + f'<strong>{e(b["name"])}</strong><span class="shot-model">{e(label)}</span></a></li>'
            )
        body += self.section("shot-h", "브랜드별 대표 모델", f'<ul class="shot-strip">{shots}</ul>')

        cards = ""
        for i, t in enumerate(c["top5"], 1):
            url = self.model_shot(t["brand"], t["model"])
            alt = f'{names[t["brand"]]} {t["model"]} 제품 사진'
            if not url:
                url = self.brand_shot(t["brand"])
                alt = f'{names[t["brand"]]} 대표 상품 사진'
            thumb = (f'<a class="top-thumb" href="brands/{e(t["brand"])}">'
                     f'{self.img(url, alt, "thumb", 120)}</a>') if url else ""
            cards += (
                f'<li class="top{" has-thumb" if url else ""}">{thumb}<div class="top-body"><p class="tags">'
                f'<a class="tag" href="brands/{e(t["brand"])}">{e(names[t["brand"]])}</a> '
                f'<span class="tag model">{e(t["model"])}</span></p>'
                f'<h3>{e(t["title"])}</h3><p>{e(t["context"])}</p>'
                f'<p class="evi-row">{self.badge(t["badge"])}</p></div></li>'
            )
        body += self.section("top-h", "1~3점에서 제일 많이 나온 얘기 다섯 개",
                             f'<ol class="tops">{cards}</ol>', c["top5_intro"])

        rows = []
        for b in self.brands:
            dist, low = self.rating_short(b.get("rating"))
            thumb = self.img(self.brand_shot(b["slug"]), f'{b["name"]} 대표 상품 사진', "tbl-thumb", 40)
            rows.append([f'{thumb}<a href="brands/{b["slug"]}">{e(b["name"])}</a>',
                         e(b["rep"]), dist, low])
        body += self.section("cmp-h", "다섯 브랜드 나란히 보기",
                             table(["브랜드", "제일 많이 나온 불만", "별점", "1~3점 비율"], rows, "브랜드마다 많이 나온 불만과 별점", "home1"),
                             c["compare_intro"])

        a = c["as_stats"]
        rows = [[e(r["brand"]), e(r["count"]), e(r["neg"]), e(r["note"])] for r in a["rows"]]
        body += self.section("as-h", "AS 얘기는 브랜드마다 달라요",
                             table(["브랜드", "분석한 글", "부정 비율", "주로 나온 불만"], rows, "브랜드마다 AS 얘기", "home2")
                             + f'<p class="note">{e(a["source"])}</p>', a["intro"])

        body += self.section("no-h", "이런 집은 사지 마세요", self.dont_buy(c["dont_buy"]))
        body += self.faq_section(c.get("faq"))

        links = "".join(
            f'<li><a href="brands/{b["slug"]}"><strong>{e(b["h1"])}</strong><span class="sep">. </span>'
            f'<span>{e(b["tagline_short"])}</span></a></li>' for b in self.brands)
        hook_check = load_json(CONTENT / "checklist.json")["h1"]
        hook_alt = load_json(CONTENT / "alternatives.json")["h1"]
        links += (f'<li><a href="checklist"><strong>{e(hook_check)}</strong><span class="sep">. </span>'
                  '<span>놓친 사람이 실제로 겪은 일도 적었어요</span></a></li>'
                  f'<li><a href="alternatives"><strong>{e(hook_alt)}</strong><span class="sep">. </span>'
                  '<span>우리 집 조건으로 찾아보세요</span></a></li>')
        body += self.section("br-h", "브랜드 하나씩 보기", f'<ul class="links">{links}</ul>')

        hs = self.stick["home_section"]
        body += self.section(
            "stick-h", hs["title"],
            self.stick_cards("") + f'<p><a href="stick-vac">{e(hs["link_label"])}</a></p>', hs["intro"])

        picks = [self.products[b["slug"]]["items"][0] for b in self.brands
                 if self.products[b["slug"]]["items"]]
        sources = {self.products[b["slug"]]["source"] for b in self.brands}
        source = "api" if sources == {"api"} else "snapshot"
        dates = sorted({self.products[b["slug"]]["date"] for b in self.brands})
        body += product_block(c["products_heading"], c["products_intro"], picks, "",
                              dates[0], source)
        ld = [{
            "@context": "https://schema.org", "@type": "WebSite",
            "name": self.cfg["name"], "url": self.base, "inLanguage": "ko",
            "description": c["description"], "dateModified": home_updated,
            "publisher": {"@id": self.org_id},
        }] + self.faq_ld("index.html", c.get("faq"))
        self.write_page("index.html", c["title"], c["description"], body, ld, og_type="website",
                        og_image=self.og_default(), updated=home_updated)

    def build_brand(self, b):
        slug = b["slug"]
        path = f"brands/{slug}.html"
        root = "../"
        body = f'<nav class="crumb" aria-label="위치"><a href="{root}">홈</a> › {e(b["name"])}</nav>'
        bu = b.get("brand_updated")
        body += self.header(b["h1"], b["tagline"], bu)
        url, label = self.hero_pick(slug)
        if url:
            hero_alt = f'{b["name"]} {label} 제품 사진'
            body += (
                '<div class="hero-top"><figure class="hero-shot">'
                f'<a href="#products-h">{self.img(url, hero_alt, "hero-img", 240, lazy=False, priority=True)}</a>'
                f'<figcaption><strong>{e(label)}</strong><span>사진: 쿠팡 상품 이미지</span>'
                '<a href="#products-h">가격은 맨 아래에 있어요</a></figcaption></figure>'
                f'{self.rating_html(b.get("rating"))}</div>'
            )
        else:
            body += self.rating_html(b.get("rating"))

        cards = ""
        for i, c in enumerate(b["top3"], 1):
            cards += (
                f'<li class="top"><p class="tags">'
                f'<span class="tag model">{e(c["model"])}</span></p>'
                f'<h3>{e(c["title"])}</h3><p>{e(c["context"])}</p>'
                f'<p class="evi-row">{self.badge(c["badge"])}</p>'
                f'<p class="mycheck"><strong>우리 집은?</strong> {e(c["check"])}</p></li>'
            )
        body += self.section("top-h", "1~3점에서 반복된 불만 셋", f'<ol class="tops">{cards}</ol>',
                             b["top3_intro"])

        rows = []
        for m in b["models"]:
            price = self.seed_price(slug, m["model"])
            item = self.model_match(slug, m["model"])
            thumb = self.img(item["productImage"] if item else "", f'{b["name"]} {m["model"]} 제품 사진',
                             "tbl-thumb", 40)
            rows.append([model_link(item, thumb + e(m["model"])), won(price) if price else "—", e(m["said"]), e(m["check"])])
        body += self.section(
            "m-h", "모델별로 보면",
            table(["모델", f'확인한 가격({self.snapshot["snapshot_date"]})', "후기에서 나온 말", "사기 전에 볼 것"],
                  rows, f'{b["name"]} 모델별 후기와 가격', COLS_MODEL)
            + MODEL_LINK_NOTE
            + '<p class="note">가격은 적힌 날짜에 본 거라 지금은 다를 수 있어요. 크기나 성능 숫자는 제조사 표기입니다.</p>'
            + compare_note(f"{root}#cmp-h", self.home["category_name"], len(self.brands)))

        if b.get("more"):
            body += self.section("x-h", "그 밖에 눈에 걸린 것", self.evi_list(b["more"]))
        body += self.section("no-h", "이런 집은 사지 마세요", self.dont_buy(b["dont_buy"]))
        body += self.section(
            "do-h", "그래도 산다면, 사기 전에 이 셋",
            '<ol class="steps">' + "".join(f"<li>{e(s)}</li>" for s in b["first3"]) + "</ol>")
        body += self.faq_section(b.get("faq"))

        prod = self.products[slug]
        body += product_block(f'{b["name"]} 가격 보기', b["cta"], prod["items"][:6], root,
                              prod["date"], prod["source"])
        self.write_page(path, b["title"], b["description"], body,
                        [self.article_ld(b["title"], b["description"], path, updated=bu)]
                        + self.faq_ld(path, b.get("faq")),
                        breadcrumb=[("홈", ""), (b["name"], path)],
                        og_image=self.brand_og(slug, b), updated=bu)

    def build_checklist(self):
        c = load_json(CONTENT / "checklist.json")
        path = "checklist.html"
        body = '<nav class="crumb" aria-label="위치"><a href="./">홈</a> › 체크리스트</nav>'
        body += self.header(c["h1"], c["lead"], c.get("updated"))
        body += '<p class="progress" id="progress" aria-live="polite" hidden></p><ol class="checklist">'
        for i, q in enumerate(c["items"], 1):
            body += (
                f'<li id="{e(q["id"])}"><h2>{e(q["q"])}</h2>'
                f'<p><strong>이렇게 보세요</strong> {e(q["how"])}</p>'
                f'<p class="miss"><strong>놓치면 이랬어요</strong> {e(q["miss"])}</p>'
                f'<p class="evi-row">{self.badge(q["badge"])}</p>'
                f'<label class="check"><input type="checkbox" data-check="{e(q["id"])}"> 봤어요</label></li>'
            )
        body += "</ol>"
        body += '<p><button type="button" id="reset-checks" class="btn-plain" hidden>체크 다 지우기</button></p>'
        cats = [("stick-vac", "무선청소기"), ("food-waste", "음식물처리기"), ("dishwasher", "식기세척기"),
                ("dryer", "건조기"), ("clothing-care", "의류관리기"), ("air-purifier", "공기청정기")]
        body += self.section(
            "more-h", "이 체크리스트는 로봇청소기 기준이에요",
            '<p>무선청소기랑 음식물처리기·식기세척기·건조기·의류관리기·공기청정기도 같은 방식으로 '
            '쿠팡 후기와 제조사 사양, 공개 사용기·시험을 읽고 정리했어요.</p><ul class="cat-links">'
            + "".join(f'<li><a href="{h}">{e(n)}</a></li>' for h, n in cats) + "</ul>")
        body += f'<p class="note">{e(c["footnote"])}</p>'
        body += self.faq_section(c.get("faq"), c.get("faq_note"))
        self.write_page(path, c["title"], c["description"], body,
                        [self.article_ld(c["title"], c["description"], path, updated=c.get("updated"))]
                        + self.faq_ld(path, c.get("faq")),
                        breadcrumb=[("홈", ""), ("체크리스트", path)], updated=c.get("updated"))

    def build_alternatives(self):
        c = load_json(CONTENT / "alternatives.json")
        path = "alternatives.html"
        body = '<nav class="crumb" aria-label="위치"><a href="./">홈</a> › 피할 조합</nav>'
        body += self.header(c["h1"], c["lead"], c.get("updated"))
        rows = []
        for r in c["rows"]:
            rows.append([
                e(r["who"]),
                f'<a href="brands/{e(r["brand"])}">{e(r["avoid"])}</a>',
                e(r["instead"]),
                self.badge(r["badge"]),
            ])
        body += table(["이런 집이라면", "이건 피하고", "대신 이렇게", "어디서 봤나"], rows, "피하면 좋은 조합", COLS_ALT)
        body += f'<p class="note">{e(c["footnote"])}</p>'
        body += self.faq_section(c.get("faq"), c.get("faq_note"))
        self.write_page(path, c["title"], c["description"], body,
                        [self.article_ld(c["title"], c["description"], path, updated=c.get("updated"))]
                        + self.faq_ld(path, c.get("faq")),
                        breadcrumb=[("홈", ""), ("피할 조합", path)], updated=c.get("updated"))

    def build_about(self):
        c = load_json(CONTENT / "about.json")
        path = "about.html"
        body = '<nav class="crumb" aria-label="위치"><a href="./">홈</a> › 소개</nav>'
        body += self.header(c["h1"], c["lead"], c.get("updated"))
        for s in c["sections"]:
            body += f'<section><h2>{e(s["title"])}</h2>'
            for p in s.get("paragraphs", []):
                body += f"<p>{e(p)}</p>"
            if s.get("list"):
                body += ul(s["list"])
            if s.get("badges"):
                body += '<ul class="evi-list">' + "".join(
                    f'<li><p class="evi-row">{self.badge({"type": k})}</p><p>{e(v)}</p></li>' for k, v in s["badges"]) + "</ul>"
            if s.get("sources"):
                rows = [[e(x[0]), e(x[1]), e(x[2])] for x in s["sources"]]
                body += table(["무엇을", "얼마나", "언제"], rows, "읽은 자료와 날짜", "about")
            if s.get("link"):
                body += (f'<p><a href="{e(s["link"]["href"])}" rel="noopener">'
                         f'{e(s["link"]["label"])}</a></p>')
            body += "</section>"
        body += self.faq_section(c.get("faq"), c.get("faq_note"))
        self.write_page(path, c["title"], c["description"], body,
                        [self.article_ld(c["title"], c["description"], path, updated=c.get("updated"))]
                        + self.faq_ld(path, c.get("faq")),
                        breadcrumb=[("홈", ""), ("소개", path)], updated=c.get("updated"))

    # ───────────── 무선청소기 ─────────────

    def stick_rows(self, b):
        """사진이 확인된 모델만 (모델 dict, 상품) 목록으로. 한 상품은 한 행에만."""
        rows, used = [], set()
        for m in b["models"]:
            item = self.model_match(b["key"], m.get("match") or m["model"], self._group(m))
            if not item or not item.get("productImage") or item["productUrl"] in used:
                continue
            used.add(item["productUrl"])
            rows.append((m, item))
        return rows

    @staticmethod
    def known(v):
        return bool(v) and v.strip() not in ("—", "-")

    def stick_rep(self, b):
        """대표 모델 (모델 dict, 상품): 사진이 있고 무게까지 아는 첫 모델, 없으면 사진 있는 첫 모델."""
        rows = self.stick_rows(b)
        for m, item in rows:
            if self.known(m.get("weight")):
                return m, item
        return rows[0] if rows else (None, None)

    def stick_pick(self, b):
        """(사진 URL, 표시 이름, 모델 dict 또는 None): 대표 모델, 없으면 검색 첫 상품."""
        m, item = self.stick_rep(b)
        if m:
            return item["productImage"], m["model"], m
        return self.brand_shot(b["key"]), self.item_label(b["key"]), None

    def stick_items(self, b):
        """제품 카드 순서: 대표 모델 → 표의 다른 모델 → 나머지 검색 상품."""
        rep_m, rep_item = self.stick_rep(b)
        first = [rep_item] if rep_item else []
        rows = [it for _, it in self.stick_rows(b) if it is not rep_item]
        used = {id(x) for x in first + rows}
        rest = [x for x in self.products[b["key"]]["items"] if id(x) not in used]
        return first + rows + rest

    def stick_rating_html(self, b):
        r = b.get("rating")
        if not r:
            return f'<div class="rating none"><p>{e(b["rating_none"])}</p></div>'
        total = sum(n for _, n in r["counts"]) or 1
        segs = "".join(
            f'<span class="{"s5" if l == "5점" else ("s4" if l == "4점" else "slow")}" '
            f'style="width:{n * 100 / total:.2f}%"></span>' for l, n in r["counts"])
        aria = ", ".join(f"{l} {n:,}건" for l, n in r["counts"])
        nums = "".join(f"<li>{e(l)} <b>{n:,}건</b></li>" for l, n in r["counts"])
        nums += f'<li class="low">{e(r["low_label"])} <b>{e(r["low_value"])}</b></li>'
        return (
            f'<div class="rating"><p class="rating-head"><strong>{e(r["source"])}</strong></p>'
            f'<div class="bar" role="img" aria-label="{e(aria)}">{segs}</div>'
            f'<ul class="nums">{nums}</ul>'
            f'<p class="note">{e(r["total"])}, 평균 {e(r["avg"])}, {e(r["period"])}</p>'
            f'<p class="sample">{e(r["note"])}</p></div>'
        )

    def stick_cards(self, root, eager_first=False):
        """브랜드 카드(사진 + 불만 키워드)."""
        cards = ""
        for i, b in enumerate(self.stick_brands):
            url, label, _ = self.stick_pick(b)
            first = eager_first and i == 0
            box = self.img(url, f'{b["name"]} {label} 제품 사진', "shot", 160, lazy=not first, priority=first)
            cards += (
                f'<li><a href="{root}stick-vac/brands/{b["slug"]}">'
                + (f'<span class="shot-box">{box}</span>' if box else "")
                + f'<strong>{e(b["name"])}</strong><span class="shot-model">{e(b["tagline_short"])}</span></a></li>'
            )
        return f'<ul class="shot-strip four">{cards}</ul>'

    def build_stick_hub(self):
        c = self.stick
        path = "stick-vac.html"
        body = '<nav class="crumb" aria-label="위치"><a href="./">홈</a> › 무선청소기</nav>'
        hub_updated = c.get("hub_updated") or self.updated_for("stick")
        body += self.header(c["h1"], c["lead"], hub_updated)
        body += self.section("card-h", c["cards_title"], self.stick_cards("", eager_first=True))

        picks = [(b, *self.stick_pick(b)) for b in self.stick_brands]
        show_weight = all(m and self.known(m.get("weight")) for _, _, _, m in picks)
        rows = []
        for b, url, label, m in picks:
            thumb = self.img(url, f'{b["name"]} {label} 제품 사진', "tbl-thumb", 40)
            row = [f'{thumb}<a href="stick-vac/brands/{b["slug"]}">{e(b["name"])}</a>', e(label)]
            if show_weight:
                row.append(e(m["weight"]))
            row.append(e(b["rep"]))
            rows.append(row)
        heads = ["브랜드", "대표 모델"] + (["무게(제조사 표기)"] if show_weight else []) + ["제일 많이 나온 불만"]
        rated = [f'{b["name"]}({b["rating"]["source_short"]}, 평균 {b["rating"]["avg"]})'
                 for b in self.stick_brands if b.get("rating")]
        score_note = (f'<p class="note">후기 별점은 {", ".join(rated)}만 셌어요.</p>' if rated else "")
        body += self.section(
            "cmp-h", c["compare_title"],
            table(heads, rows, "무선청소기 브랜드 비교", COLS_HUB if len(heads) == 4 else None) + score_note,
            c["compare_intro"])

        cards = "".join(
            f'<li class="top"><div class="top-body"><h3>{e(x["title"])}</h3><p>{e(x["text"])}</p>'
            f'<p class="evi-row">{self.badge(x["badge"])}</p></div></li>' for x in c["common"])
        body += self.section("common-h", c["common_title"], f'<ol class="tops">{cards}</ol>')

        ba = c["battery_as"]
        rows = [[e(x) for x in r] for r in ba["rows"]]
        body += self.section(
            "bat-h", ba["title"],
            table(["브랜드", "정품 배터리 1개", "AS 방식"], rows, "브랜드별 배터리값과 AS", COLS_THREE)
            + f'<p class="note">{e(ba["note"])}</p>', ba["intro"])

        body += self.section("no-h", "이런 집은 사지 마세요", self.dont_buy(c["dont_buy"]))
        body += self.faq_section(c.get("faq"))

        picks = [self.stick_items(b)[0] for b in self.stick_brands if self.stick_items(b)]
        sources = {self.products[b["key"]]["source"] for b in self.stick_brands}
        dates = sorted({self.products[b["key"]]["date"] for b in self.stick_brands})
        body += product_block(c["products_heading"], c["products_intro"], picks, "",
                              dates[0], "api" if sources == {"api"} else "snapshot")
        self.write_page(path, c["title"], c["description"], body,
                        [self.article_ld(c["title"], c["description"], path, "stick", hub_updated)]
                        + self.faq_ld(path, c.get("faq")),
                        breadcrumb=[("홈", ""), ("무선청소기", path)], category="stick",
                        og_image=self.stick_pick(self.stick_brands[0])[0], updated=hub_updated)

    def build_stick_brand(self, b):
        key, slug = b["key"], b["slug"]
        path = f"stick-vac/brands/{slug}.html"
        root = "../../"
        body = (f'<nav class="crumb" aria-label="위치"><a href="{root}">홈</a> › '
                f'<a href="{root}stick-vac">무선청소기</a> › {e(b["name"])}</nav>')
        bu = b.get("brand_updated") or self.updated_for("stick")
        body += self.header(b["h1"], b["tagline"], bu)

        url, label, _ = self.stick_pick(b)
        if url:
            hero_alt = f'{b["name"]} {label} 제품 사진'
            body += (
                '<div class="hero-top"><figure class="hero-shot">'
                f'<a href="#products-h">{self.img(url, hero_alt, "hero-img", 240, lazy=False, priority=True)}</a>'
                f'<figcaption><strong>{e(label)}</strong><span>사진: 쿠팡 상품 이미지</span>'
                '<a href="#products-h">가격은 맨 아래에 있어요</a></figcaption></figure>'
                f'{self.stick_rating_html(b)}</div>'
            )
        else:
            body += self.stick_rating_html(b)

        found = self.stick_rows(b)
        cols = [("weight", "무게"), ("battery", "사용시간")]
        keep = [(k, lab) for k, lab in cols if found and all(self.known(m.get(k)) for m, _ in found)]
        rows = []
        for m, item in found:
            thumb = self.img(item["productImage"], f'{b["name"]} {m["model"]} 제품 사진', "tbl-thumb", 40)
            extra = [f"{lab} {m[k]}" for k, lab in cols if (k, lab) not in keep and self.known(m.get(k))]
            if self.known(m.get("spec")):
                extra.append(m["spec"])
            price = won(item["productPrice"])
            if self.is_pin(item) and item.get("date"):
                price += f' ({e(item["date"])})'
            rows.append([model_link(item, thumb + e(m["model"])), price]
                        + [e(m[k]) for k, _ in keep] + [e(", ".join(extra))])
        date = self.products[key]["date"]
        if rows:
            heads = ["모델", f"쿠팡 가격({date})"] + [lab for _, lab in keep] + ["사양과 메모"]
            inner = table(heads, rows, f'{b["name"]} 모델별 사양과 가격', model_cols(len(heads)))
            inner += MODEL_LINK_NOTE
            inner += ('<p class="note">무게, 사용시간, 사양은 제조사 표기예요. '
                      '가격은 적힌 날짜에 본 거라 지금은 다를 수 있습니다.</p>')
            inner += compare_note(f"{root}stick-vac#cmp-h", self.stick["name"], len(self.stick_brands))
        else:
            inner = '<p class="note">쿠팡에서 사진까지 확인된 모델이 아직 없어요.</p>'
        body += self.section("m-h", "모델별로 보면", inner)

        cards = ""
        for i, c in enumerate(b["top"], 1):
            cards += (
                f'<li class="top"><div class="top-body"><p class="tags">'
                f'<span class="tag model">{e(c["model"])}</span></p>'
                f'<h3>{e(c["title"])}</h3><p>{e(c["context"])}</p>'
                f'<p class="evi-row">{self.badge(c["badge"])}</p>'
                f'<p class="mycheck"><strong>우리 집은?</strong> {e(c["check"])}</p></div></li>'
            )
        body += self.section("top-h", b["top_title"], f'<ol class="tops">{cards}</ol>', b["top_intro"])

        co = b["costs"]
        body += self.section(
            "cost-h", "AS랑 배터리 교체비",
            table(["항목", "금액", "어디서, 언제"], [[e(x) for x in r] for r in co["rows"]],
                  f'{b["name"]} AS와 배터리 교체비', "cost"), co["intro"])
        if b.get("more"):
            body += self.section("x-h", "그 밖에 눈에 걸린 것", self.evi_list(b["more"]))
        body += self.section("no-h", "이런 집은 사지 마세요", self.dont_buy(b["dont_buy"]))
        body += self.faq_section(b.get("faq"))

        prod = self.products[key]
        body += product_block(f'{b["name"]} 무선청소기 가격 보기', b["cta"], self.stick_items(b)[:6], root,
                              prod["date"], prod["source"])
        self.write_page(path, b["title"], b["description"], body,
                        [self.article_ld(b["title"], b["description"], path, "stick", bu)]
                        + self.faq_ld(path, b.get("faq")),
                        breadcrumb=[("홈", ""), ("무선청소기", "stick-vac.html"), (b["name"], path)],
                        category="stick",
                        og_image=self.stick_og(b), updated=bu)

    def build_404(self):
        cats = [("", "로봇청소기"), ("stick-vac", "무선청소기"), ("food-waste", "음식물처리기"),
                ("dishwasher", "식기세척기"), ("dryer", "건조기"), ("clothing-care", "의류관리기"),
                ("air-purifier", "공기청정기"), ("checklist", "체크리스트")]
        links = "".join(f'<li><a href="{e(self.base + c)}">{e(n)}</a></li>' for c, n in cats)
        body = ("<h1>이 페이지는 없어요</h1>"
                f'<p><a href="{e(self.base)}">처음 화면으로 가기</a></p>'
                "<p>찾으시는 주소가 바뀌었거나 없어졌을 수 있어요. 아래에서 보고 싶은 품목을 골라 보세요.</p>"
                f'<ul class="cat-links">{links}</ul>')
        canonical = e(self.base + url_of("404.html"))
        # 404는 어느 경로에서든 열리므로 절대 경로 자산을 쓴다
        page = render_template(
            "base.html",
            title=e(f"이 페이지는 없어요 | {self.cfg['name']}"),
            description="찾으시는 페이지가 없어요.",
            canonical=canonical,
            og_type="website",
            site_name=e(self.cfg["name"]),
            root=e(self.base), home=e(self.base), asset_ver=self.asset_ver,
            nav=self.nav(self.base, "404.html"),
            tabs=self.tabs(self.base, "robot"),
            updated=e(self.cfg["updated"]),
            content=body, disclosure=DISCLOSURE, jsonld="",
        ).replace('<meta name="robots" content="index,follow">',
                  '<meta name="robots" content="noindex">'
        ).replace(f'<link rel="canonical" href="{canonical}">\n', ""
        ).replace('<meta name="twitter:card" content="summary_large_image">',
                  '<meta name="twitter:card" content="summary">')
        (self.out / "404.html").write_text(page, encoding="utf-8")

    def build_static(self):
        assets = self.out / "assets"
        assets.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256()
        for f in sorted(STATIC.iterdir()):
            if f.is_file() and f.name not in ("favicon.ico", "apple-touch-icon.png", "site.webmanifest"):
                shutil.copy2(f, assets / f.name)
                digest.update(f.read_bytes())
        self.asset_ver = digest.hexdigest()[:8]
        # 브라우저·구글봇이 기본으로 요청하는 /favicon.ico는 루트에만 둔다(asset_ver 해시에는 넣지 않음)
        ico = STATIC / "favicon.ico"
        if ico.is_file():
            shutil.copy2(ico, self.out / "favicon.ico")
        touch = STATIC / "apple-touch-icon.png"
        if touch.is_file():
            shutil.copy2(touch, self.out / "apple-touch-icon.png")
        manifest = STATIC / "site.webmanifest"
        if manifest.is_file():
            shutil.copy2(manifest, self.out / "site.webmanifest")
        # /favicon.svg도 루트에서 200이 되게(assets 복사·asset_ver 해시는 위 루프 그대로)
        svg = STATIC / "favicon.svg"
        if svg.is_file():
            shutil.copy2(svg, self.out / "favicon.svg")

    def build_meta(self):
        (self.out / ".nojekyll").write_text("", encoding="utf-8")
        (self.out / f"{INDEXNOW_KEY}.txt").write_text(INDEXNOW_KEY, encoding="utf-8")
        (self.out / "robots.txt").write_text(
            f"User-agent: *\nAllow: /\n\nSitemap: {self.base}sitemap.xml\n", encoding="utf-8")
        urls = ""
        for p in self.pages:
            loc = self.base + url_of(p)
            img, title = self.page_images.get(p, ("", ""))
            image = (f"<image:image><image:loc>{e(img)}</image:loc>"
                     f"<image:title>{e(title)}</image:title></image:image>") if img else ""
            urls += (f"  <url><loc>{e(loc)}</loc>"
                     f"<lastmod>{e(self.page_dates.get(p, self.cfg['updated']))}</lastmod>{image}</url>\n")
        (self.out / "sitemap.xml").write_text(
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" '
            'xmlns:image="http://www.google.com/schemas/sitemap-image/1.1">\n'
            f"{urls}</urlset>\n", encoding="utf-8")
        self.build_rss()

    @staticmethod
    def rfc822(day):
        """'2026-12-18' → 'Fri, 18 Dec 2026 00:00:00 +0900'"""
        return format_datetime(datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=KST))

    def build_rss(self):
        """dist/rss.xml: sitemap 과 같은 페이지를 updated 내림차순(같은 날은 sitemap 순서)으로."""
        pages = sorted(self.pages, key=lambda p: self.page_dates.get(p, self.cfg["updated"]), reverse=True)
        items = ""
        for p in pages:
            link = self.base + url_of(p)
            img, title = self.page_images.get(p, ("", ""))
            ext = urllib.parse.urlparse(img).path.rsplit(".", 1)[-1].lower() if img else ""
            mime = {"png": "image/png", "webp": "image/webp", "gif": "image/gif", "svg": "image/svg+xml"}.get(ext, "image/jpeg")
            enclosure = f'<enclosure url="{e(img)}" type="{mime}" length="0"/>' if img else ""
            items += (f"    <item><title>{e(title)}</title><link>{e(link)}</link>"
                      f'<guid isPermaLink="true">{e(link)}</guid>'
                      f"<pubDate>{self.rfc822(self.page_dates.get(p, self.cfg['updated']))}</pubDate>"
                      f"<description>{e(self.page_descs.get(p, ''))}</description>{enclosure}</item>\n")
        latest = self.page_dates.get(pages[0], self.cfg["updated"]) if pages else self.cfg["updated"]
        (self.out / "rss.xml").write_text(
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom">\n  <channel>\n'
            f"    <title>{e(self.cfg['name'])}</title>\n"
            f"    <link>{e(self.base)}</link>\n"
            f"    <description>{e(self.home['description'])}</description>\n"
            "    <language>ko</language>\n"
            f"    <lastBuildDate>{self.rfc822(latest)}</lastBuildDate>\n"
            f'    <atom:link href="{e(self.base)}rss.xml" rel="self" type="application/rss+xml"/>\n'
            f"{items}  </channel>\n</rss>\n", encoding="utf-8")

    def build_pins(self):
        """dist/_pins.json: 로봇·무선 모든 브랜드 모델 표 행의 사진 출처와 상품 스냅샷."""
        today = datetime.now(KST).strftime("%Y-%m-%d")
        rows = []
        for b in self.brands + self.stick_brands:
            slug = b["key"]
            stick = slug.startswith("stick-")
            for m in b["models"]:
                args = (m.get("match") or m["model"], self._group(m)) if stick else (m["model"],)
                item = self.search_match(slug, *args)
                if item:
                    source = self.products[slug]["source"]
                else:
                    item = self.pin_for(slug, *args)
                    source = "pin" if item else "none"
                if not item and self.products[slug]["source"] == "snapshot":
                    # 스냅샷 빌드: 사진이 없어도 스냅샷에 그 모델 상품이 있으면 그대로 기록
                    seed = next((x for x in self.snapshot["brands"].get(slug, [])
                                 if x.get("model") == m["model"]), None)
                    if seed:
                        item = {**normalize(seed), "date": self.snapshot["snapshot_date"]}
                        source = "snapshot"
                item = item or {}
                rows.append({
                    "brand": slug,
                    "model": m["model"],
                    "source": source,
                    "productName": item.get("productName"),
                    "productPrice": item.get("productPrice"),
                    "productImage": item.get("productImage"),
                    "productUrl": item.get("productUrl"),
                    "isRocket": item.get("isRocket"),
                    "checked": (item.get("date") or today) if item else today,
                })
        (self.out / "_pins.json").write_text(
            json.dumps({"generated": today, "rows": rows}, ensure_ascii=False, indent=1) + "\n",
            encoding="utf-8")
        return rows

    def build(self):
        self.build_static()
        self.build_home()
        for b in self.brands:
            self.build_brand(b)
        self.build_checklist()
        self.build_alternatives()
        self.build_about()
        self.build_stick_hub()
        for b in self.stick_brands:
            self.build_stick_brand(b)
        self.build_404()
        self.build_meta()
        self.build_pins()


def main():
    parser = argparse.ArgumentParser(description="야르한 쇼핑정보 빌드")
    parser.add_argument("--out", default="dist", help="출력 디렉터리 (기본: dist)")
    args = parser.parse_args()

    out = Path(args.out)
    if not out.is_absolute():
        out = ROOT / out
    out = out.resolve()
    if out == ROOT or out in ROOT.parents:
        sys.exit("출력 디렉터리가 저장소 루트이거나 그 상위입니다. 다른 경로를 지정하세요.")
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)

    site = Site(out)
    site.build()
    counts = ", ".join(
        f"{slug}={len(v['items'])}({v['source']})" for slug, v in site.products.items())
    log(f"상품: {counts}")
    shots = ", ".join(
        f"{slug}={sum(1 for p in v['items'] if p['productImage'])}/{len(v['items'])}"
        for slug, v in site.products.items())
    log(f"사진 있는 상품: {shots}")
    for b in site.brands:
        rows = [(m["model"], site.model_match(b["slug"], m["model"])) for m in b["models"]]
        hit = sum(1 for _, it in rows if it)
        log(f"모델 표 사진 {b['slug']}: {hit}/{len(rows)}")
        for model, it in rows:
            why = "" if it else f" — {site.why_missing(b, model)}"
            log(f"  {model} → {it['productName'][:40] if it else '(사진 없음)'}{why}")
    for b in site.stick_brands:
        rows = site.stick_rows(b)
        got = {m["model"]: it for m, it in rows}
        log(f"무선 모델 사진 {b['slug']}: {len(rows)}/{len(b['models'])}")
        for it in site.products[b["key"]]["items"]:
            log(f"  후보: {it['productName'][:70]}")
        for m in b["models"]:
            it = got.get(m["model"])
            log(f"  {'O' if it else 'X'} {m['model']} → {it['productName'][:40] if it else '(사진 없음, 표에서 뺌)'}")
    for i, tp in enumerate(site.home["top5"], 1):
        it = site.model_match(tp["brand"], tp["model"])
        log(f"TOP5 #{i} {tp['model']} → {it['productName'][:40] if it else '(브랜드 대표 사진)'}")
    if IMAGE_STATS:
        known = [(o, n) for o, n in IMAGE_STATS if o and n]
        detail = ", ".join(f"{o / 1048576:.1f}MB→{n // 1024}KB" for o, n in sorted(known, reverse=True)[:5])
        log(f"이미지 경량화: {len(IMAGE_STATS)}건 (큰 순 {detail})")
    else:
        log("이미지 경량화: 0건")
    log(f"완료: {len(site.pages)}개 페이지 → {out}")


if __name__ == "__main__":
    main()
