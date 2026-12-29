#!/usr/bin/env python3
"""생활가전 카테고리(음식물처리기·식기세척기·건조기)까지 포함한 사이트 빌드.

tools/build.py 는 그대로 두고 importlib 로 불러와 Site 를 상속한다.
카테고리 정의: content/categories.json, content/<cat>/hub.json, content/<cat>/brands/<brand>.json
페이지: /<cat> 허브, /<cat>/brands/<brand>
핀 키: "<cat>-<brand>|<모델코드>" (data/model_pins.json, tools/pins_merge.py 그대로 사용)
"""
import argparse
import importlib.util
import json
import os
import re
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("build", HERE / "build.py")
build = importlib.util.module_from_spec(_spec)
sys.modules["build"] = build
_spec.loader.exec_module(build)

from build import (  # noqa: E402
    CONTENT, DISCLOSURE, IMAGE_STATS, KST, MIN_PRICE, ROOT, coupang_search, e, jsonld, lighten_images,
    load_json, log, normalize, product_block, render_template, table, url_of, won,
)

HOME_SECTION_TITLE = "생활가전도 사지 마세요"


# ───────────────────────── 카테고리 상품 조회 ─────────────────────────

def cat_drop_reason(product, flt, aliases):
    """hub.filter 기준으로 본체가 아니면 이유, 본체면 None."""
    name = str(product.get("productName") or "")
    if product.get("categoryName") not in flt.get("categories", []):
        return f"카테고리 {product.get('categoryName')}"
    try:
        if float(product.get("productPrice") or 0) < MIN_PRICE:
            return f"가격 {product.get('productPrice')}"
    except (TypeError, ValueError):
        return "가격 없음"
    missing = [w for w in flt.get("require", []) if w not in name]
    if missing:
        return "필수어 없음 " + ",".join(missing)
    hit = [w for w in flt.get("exclude", []) if w in name]
    if hit:
        return "제외어 " + ",".join(hit)
    lowered = name.lower()
    if not any(a.lower() in lowered for a in aliases):
        return "브랜드명 없음"
    return None


def load_category_products(cats):
    """카테고리 브랜드별 상품. 스냅샷이 없으니 API 가 없거나 실패하면 빈 목록."""
    access = os.environ.get("COUPANG_ACCESS_KEY", "").strip()
    secret = os.environ.get("COUPANG_SECRET_KEY", "").strip()
    use_api = bool(access and secret)
    today = datetime.now(KST).strftime("%Y-%m-%d")
    if not use_api:
        log("카테고리: 쿠팡 API 키 없음 → 상품 없이 빌드(사진 0건이 정상)")
    result = {}
    for hub in cats:
        flt = hub["filter"]
        for b in hub["brands"]:
            key = b["key"]
            raw = None
            if use_api:
                for kw in [b["keyword"]] + b.get("extra_keywords", []):
                    time.sleep(1.5)
                    got = coupang_search(kw, access, secret)
                    if got is not None:
                        raw = (raw or []) + got
            live = []
            if raw is not None:
                seen = set()
                for p in raw:
                    if cat_drop_reason(p, flt, b["aliases"]):
                        continue
                    n = normalize(p)
                    if not n["productUrl"]:
                        continue
                    ident = (n["productUrl"], re.sub(r"\s+", "", n["productName"]))
                    if ident[0] in seen or ident[1] in seen:
                        continue
                    seen.update(ident)
                    n["date"] = today
                    live.append(n)
                log(f"{key}: API {len(raw)}건 → 필터 후 {len(live)}건")
                codes = [m["model"].lower() for m in b["models"]]
                for p in raw:
                    name = str(p.get("productName") or "")
                    why = cat_drop_reason(p, flt, b["aliases"])
                    if why and any(c in name.lower() for c in codes):
                        log(f"  제외(모델코드 포함): {name[:60]} ({why})")
            if live:
                result[key] = {"items": live, "source": "api", "date": today, "raw": raw}
            else:
                if use_api:
                    log(f"{key}: 쓸 상품 없음")
                result[key] = {"items": [], "source": "snapshot", "date": hub["updated"]}
    return result


# ───────────────────────── 사이트 ─────────────────────────

class CategorySite(build.Site):
    def __init__(self, out_dir):
        self.cat_brands = []
        self.cat_map = {}
        super().__init__(out_dir)
        self.cat_cfg = load_json(CONTENT / "categories.json")
        self.cats = []
        for cslug in self.cat_cfg["order"]:
            hub = load_json(CONTENT / cslug / "hub.json")
            hub["brands"] = [load_json(CONTENT / cslug / "brands" / f"{s}.json") for s in hub["brand_order"]]
            for b in hub["brands"]:
                b["key"] = f"{cslug}-{b['slug']}"
                b["_cat"] = cslug
            self.cats.append(hub)
        self.cat_map = {h["slug"]: h for h in self.cats}
        self.cat_brands = [b for h in self.cats for b in h["brands"]]
        cat_products = load_category_products(self.cats)
        lighten_images(cat_products)
        self.products.update(cat_products)

    # ───────────── 공통 틀 ─────────────

    def _brand(self, key):
        return next(x for x in self.brands + self.stick_brands + self.cat_brands if x["key"] == key)

    def updated_for(self, category):
        if category in self.cat_map:
            return self.cat_map[category].get("updated", self.cat_cfg["updated"])
        return super().updated_for(category)

    def tabs(self, root, category, self_page=False):
        home = root or "./"
        cur_val = "page" if self_page else "true"

        def cur(c):
            return f' aria-current="{cur_val}"' if category == c else ""
        html = (f'<nav class="cat-tabs" aria-label="카테고리"><a href="{home}"{cur("robot")}>로봇청소기</a>'
                f'<a href="{root}stick-vac"{cur("stick")}>무선청소기</a>')
        for h in self.cats:
            html += f'<a href="{root}{h["slug"]}"{cur(h["slug"])}>{e(h["nav_label"])}</a>'
        return html + "</nav>"

    def nav(self, root, current, category="robot"):
        hub = self.cat_map.get(category)
        if not hub:
            return super().nav(root, current, category)
        cat = hub["slug"]
        links = [(f"{cat}.html", f"{hub['name']} 홈")]
        links += [(f"{cat}/brands/{b['slug']}.html", b["name"]) for b in hub["brands"]]
        links += [("about.html", "소개")]
        out = []
        for path, label in links:
            cur = ' aria-current="page"' if path == current else ""
            out.append(f'<a href="{root + url_of(path)}"{cur}>{e(label)}</a>')
        return "\n".join(out)

    def write_page(self, path, title, description, body, ld=None, og_type="article",
                   breadcrumb=None, category="robot", og_image=None, updated=None):
        hub = self.cat_map.get(category)
        if not hub:
            return super().write_page(path, title, description, body, ld, og_type, breadcrumb, category,
                                      og_image, updated)
        # build.Site.write_page 와 같고, 제목 접미어는 사이트 이름
        updated = updated or self.updated_for(category)
        root = "../" * path.count("/")
        ld_items = list(ld or [])
        if breadcrumb:
            ld_items.append({
                "@context": "https://schema.org",
                "@type": "BreadcrumbList",
                "itemListElement": [
                    {"@type": "ListItem", "position": i + 1, "name": name, "item": self.base + url_of(url)}
                    for i, (name, url) in enumerate(breadcrumb)
                ],
            })
        full_title = f"{title} | {self.cfg['name']}"
        page = render_template(
            "base.html",
            title=e(full_title),
            description=e(description),
            canonical=e(self.base + url_of(path)),
            og_type=og_type,
            site_name=e(self.cfg["name"]),
            root=root,
            home=root or "./",
            asset_ver=self.asset_ver,
            nav=self.nav(root, path, category),
            tabs=self.tabs(root, category, self_page=(path == f"{hub['slug']}.html")),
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

    # ───────────── 모델·사진 ─────────────

    @staticmethod
    def alt(*parts):
        """사진 alt: 빈 조각은 빼고 이어 붙인다(두 칸 공백 방지)."""
        return " ".join(str(x).strip() for x in parts if str(x or "").strip()) + " 제품 사진"

    @staticmethod
    def label(m):
        return m.get("label") or m["model"]

    def unit_ok(self, model, item):
        """숫자로 시작하는 토큰(9kg, 20kg)은 상품명에 단어로 있어야 한다(19kg 의 9kg 방지)."""
        words = " ".join(self._words(item["productName"]))
        return all(re.search(rf"(?<![0-9a-z]){re.escape(w)}(?![0-9a-z])", words)
                   for w in self._words(model) if w[:1].isdigit())

    def row_ok(self, b, m, item):
        """이 행에 써도 되는 상품인가.

        - 숫자로 시작하는 토큰(9kg)은 상품명에 단어로 있어야 한다
        - 같은 브랜드 다른 행의 모델코드(영문+숫자 5자 이상)가 상품명에 있으면 그 행 상품이다
        - 행의 "not" 단어가 상품명에 있으면 안 된다(예: 5벌 행에 3벌 상품)
        """
        if not self.unit_ok(m["model"], item):
            return False
        name = self._norm(item["productName"])
        for x in b["models"]:
            code = self._norm(x["model"])
            if (x is not m and not re.search(r"\s", x["model"]) and re.search(r"\d", code)
                    and re.search(r"[a-z]", code) and len(code) >= 5 and code in name):
                return False
        return not any(w in item["productName"] for w in m.get("not", []))

    def cat_match(self, b, m):
        """모델 행의 상품(검색 결과 → 핀). row_ok 에 걸리면 걸리지 않는 상품만으로 다시 찾는다."""
        item = self.model_match(b["key"], m["model"])
        if item and not self.row_ok(b, m, item):
            data = self.products[b["key"]]
            keep = data["items"]
            data["items"] = [x for x in keep if self.row_ok(b, m, x)]
            try:
                item = self.search_match(b["key"], m["model"])
            finally:
                data["items"] = keep
            if not item:
                pin = self.pin_for(b["key"], m["model"])
                item = pin if pin and self.row_ok(b, m, pin) else None
        return item

    def cat_rows(self, b):
        """사진이 확인된 모델만 (모델 dict, 상품). 한 상품(링크 또는 상품명)은 한 행에만."""
        rows, used = [], set()
        for m in b["models"]:
            item = self.cat_match(b, m)
            if not item or not item.get("productImage"):
                continue
            ident = (item["productUrl"], self._norm(item["productName"]))
            if ident[0] in used or ident[1] in used:
                continue
            used.update(ident)
            rows.append((m, item))
        return rows

    def cat_pick(self, b):
        """(사진 URL, 표시 이름, 모델 dict 또는 None, 상품 또는 None)."""
        rows = self.cat_rows(b)
        if rows:
            m, item = rows[0]
            return item["productImage"], self.label(m), m, item
        item = next((x for x in self.products[b["key"]]["items"] if x.get("productImage")), None)
        if item:
            return item["productImage"], "", None, item
        return "", "", None, None

    def cat_items(self, b):
        """제품 카드: 표의 모델 → 나머지 검색 상품. 사진 있는 상품만."""
        first = [it for _, it in self.cat_rows(b)]
        used = {id(x) for x in first}
        rest = [x for x in self.products[b["key"]]["items"] if id(x) not in used and x.get("productImage")]
        return first + rest

    def price_cell(self, item, shown_date=None):
        price = won(item["productPrice"])
        if self.is_pin(item) and item.get("date") and item["date"] != shown_date:
            price += f' ({e(item["date"])})'
        return price

    def top_cards(self, items):
        return "".join(
            f'<li class="top"><div class="top-body"><p class="tags">'
            f'<span class="tag model">{e(c["model"])}</span></p>'
            f'<h3>{e(c["title"])}</h3><p>{e(c["context"])}</p>'
            f'<p class="evi-row">{self.badge(c["badge"])}</p>'
            f'<p class="mycheck"><strong>우리 집은?</strong> {e(c["check"])}</p></div></li>'
            for c in items)

    # ───────────── 페이지 ─────────────

    def cat_cards(self, hub, root):
        cards = ""
        for i, b in enumerate(hub["brands"]):
            url, label, _, _ = self.cat_pick(b)
            box = self.img(url, self.alt(b["name"], label or hub["name"]), "shot", 160, lazy=(i != 0), priority=(i == 0))
            cards += (
                f'<li><a href="{root}{hub["slug"]}/brands/{b["slug"]}">'
                + (f'<span class="shot-box">{box}</span>' if box else "")
                + f'<strong>{e(b["name"])}</strong><span class="shot-model">{e(b["tagline_short"])}</span></a></li>'
            )
        return f'<ul class="shot-strip four">{cards}</ul>'

    def build_cat_hub(self, hub):
        cat = hub["slug"]
        path = f"{cat}.html"
        body = f'<nav class="crumb" aria-label="위치"><a href="./">홈</a> › {e(hub["name"])}</nav>'
        hub_updated = hub.get("hub_updated") or self.updated_for(cat)
        body += self.header(hub["h1"], hub["lead"], hub_updated)
        body += self.section("card-h", hub["cards_title"], self.cat_cards(hub, ""))

        rows = []
        for b in hub["brands"]:
            url, label, m, item = self.cat_pick(b)
            thumb = self.img(url, self.alt(b["name"], label or hub["name"]), "tbl-thumb", 40)
            model = "—"
            if m:
                date = item.get("date") or self.products[b["key"]]["date"]
                model = (f'{e(label)}<br><span class="note">{self.price_cell(item, date)}, '
                         f'쿠팡 {e(date)} 확인</span>')
            rows.append([f'{thumb}<a href="{cat}/brands/{b["slug"]}">{e(b["name"])}</a>', model,
                         e(m["kind"] if m else b["kind"]), e(b["rep"])])
        body += self.section(
            "cmp-h", hub["compare_title"],
            table(["브랜드", "대표 모델", "방식·용량", "제일 많이 나온 불만"], rows, f'{hub["name"]} 브랜드 비교', build.COLS_HUB),
            hub["compare_intro"])

        cards = "".join(
            f'<li class="top"><div class="top-body"><h3>{e(x["title"])}</h3><p>{e(x["text"])}</p>'
            f'<p class="evi-row">{self.badge(x["badge"])}</p></div></li>' for x in hub["common"])
        body += self.section("common-h", hub["common_title"], f'<ol class="tops">{cards}</ol>')

        co = hub["costs"]
        note = f'<p class="note">{e(co["note"])}</p>' if co.get("note") else ""
        body += self.section(
            "cost-h", co["title"],
            table(co["heads"], [[e(x) for x in r] for r in co["rows"]], f'{hub["name"]} {co["title"]}',
                  build.cost_cols(co["heads"])) + note,
            co.get("intro", ""))

        body += self.section("no-h", "이런 집은 사지 마세요", self.dont_buy(hub["dont_buy"]))
        body += self.faq_section(hub.get("faq"))

        picks = [self.cat_items(b)[0] for b in hub["brands"] if self.cat_items(b)]
        sources = {self.products[b["key"]]["source"] for b in hub["brands"]}
        dates = sorted({self.products[b["key"]]["date"] for b in hub["brands"]})
        body += product_block(hub["products_heading"], hub["products_intro"], picks, "",
                              dates[0], "api" if sources == {"api"} else "snapshot")
        self.write_page(path, hub["title"], hub["description"], body,
                        [self.article_ld(hub["title"], hub["description"], path, cat, hub_updated)]
                        + self.faq_ld(path, hub.get("faq")),
                        breadcrumb=[("홈", ""), (hub["name"], path)], category=cat,
                        og_image=self.cat_pick(hub["brands"][0])[0], updated=hub_updated)

    def build_cat_brand(self, hub, b):
        cat, key, slug = hub["slug"], b["key"], b["slug"]
        path = f"{cat}/brands/{slug}.html"
        root = "../../"
        body = (f'<nav class="crumb" aria-label="위치"><a href="{root}">홈</a> › '
                f'<a href="{root}{cat}">{e(hub["name"])}</a> › {e(b["name"])}</nav>')
        bu = b.get("brand_updated") or self.updated_for(cat)
        body += self.header(b["h1"], b["tagline"], bu)

        url, label, _, _ = self.cat_pick(b)
        if url:
            hero_alt = self.alt(b["name"], label or hub["name"])
            body += (
                '<div class="hero-top"><figure class="hero-shot">'
                f'<a href="#products-h">{self.img(url, hero_alt, "hero-img", 240, lazy=False, priority=True)}</a>'
                f'<figcaption><strong>{e(label or b["name"])}</strong><span>사진: 쿠팡 상품 이미지</span>'
                '<a href="#products-h">가격은 맨 아래에 있어요</a></figcaption></figure>'
                f'{self.stick_rating_html(b)}</div>'
            )
        else:
            body += self.stick_rating_html(b)

        found = self.cat_rows(b)
        date = self.products[key]["date"]
        rows = []
        for m, item in found:
            thumb = self.img(item["productImage"], self.alt(b["name"], self.label(m)), "tbl-thumb", 40)
            row = [build.model_link(item, thumb + e(self.label(m))), self.price_cell(item, date), e(m.get("kind", ""))]
            rows.append(row + [e(m.get("memo", ""))])
        show_memo = any(m.get("memo") for m, _ in found)
        if not show_memo:
            rows = [r[:-1] for r in rows]
        if rows:
            heads = ["모델", f"쿠팡 가격({date} 확인)", "방식·용량"] + (["메모"] if show_memo else [])
            inner = table(heads, rows, f'{b["name"]} 모델별 가격', "cat3" if len(heads) == 3 else build.model_cols(len(heads)))
            inner += build.MODEL_LINK_NOTE
            inner += ('<p class="note">방식과 용량은 제조사 표기와 쿠팡 상품명 기준이에요. '
                      '가격은 적힌 날짜에 본 거라 지금은 다를 수 있습니다.</p>')
            inner += build.compare_note(f"{root}{hub['slug']}#cmp-h", hub["name"], len(hub["brands"]))
        else:
            inner = '<p class="note">쿠팡에서 사진까지 확인된 모델이 아직 없어요.</p>'
        body += self.section("m-h", "모델별로 보면", inner)

        body += self.section("top-h", b["top_title"], f'<ol class="tops">{self.top_cards(b["top"])}</ol>',
                             b["top_intro"])
        co = b["costs"]
        body += self.section(
            "cost-h", co.get("title", "비용과 AS"),
            table(co.get("heads", ["항목", "금액", "어디서, 언제"]), [[e(x) for x in r] for r in co["rows"]],
                  f'{b["name"]} {co.get("title", "비용과 AS")}',
                  build.cost_cols(co.get("heads", ["항목", "금액", "어디서, 언제"]))), co.get("intro", ""))
        if b.get("more"):
            body += self.section("x-h", "그 밖에 눈에 걸린 것", self.evi_list(b["more"]))
        body += self.section("no-h", "이런 집은 사지 마세요", self.dont_buy(b["dont_buy"]))
        body += self.faq_section(b.get("faq"))

        prod = self.products[key]
        body += product_block(f'{b["name"]} {hub["name"]} 가격 보기', b["cta"], self.cat_items(b)[:6], root,
                              prod["date"], prod["source"])
        self.write_page(path, b["title"], b["description"], body,
                        [self.article_ld(b["title"], b["description"], path, cat, bu)]
                        + self.faq_ld(path, b.get("faq")),
                        breadcrumb=[("홈", ""), (hub["name"], f"{cat}.html"), (b["name"], path)],
                        category=cat, og_image=found[0][1]["productImage"] if found else self.cat_pick(b)[0],
                        updated=bu)

    def home_cat_section(self):
        cards = ""
        for hub in self.cats:
            box = ""
            for b in hub["brands"]:
                url, label, _, _ = self.cat_pick(b)
                if url:
                    box = self.img(url, self.alt(hub["name"], label or b["name"]), "shot", 160)
                    break
            cls = "" if box else ' class="no-shot"'
            cards += (f'<li><a href="{hub["slug"]}"{cls}>'
                      + (f'<span class="shot-box">{box}</span>' if box else "")
                      + f'<strong>{e(hub["name"])}</strong>'
                      f'<span class="cat-line">{e(hub["home_section"]["intro"])}</span></a></li>')
        return self.section("cat-h", HOME_SECTION_TITLE, f'<ul class="cat-cards">{cards}</ul>')

    def build_home(self):
        super().build_home()
        target = self.out / "index.html"
        html = target.read_text(encoding="utf-8")
        marker = '\n<section class="products"'
        if html.count(marker) != 1:
            raise SystemExit("index.html 에서 제품 블록 위치를 못 찾았어요")
        target.write_text(html.replace(marker, self.home_cat_section() + marker), encoding="utf-8")

    def build_pins(self):
        rows = super().build_pins()
        today = datetime.now(KST).strftime("%Y-%m-%d")
        for b in self.cat_brands:
            for m in b["models"]:
                item = self.cat_match(b, m)
                if not item:
                    source = "none"
                elif self.is_pin(item):
                    source = "pin"
                else:
                    source = self.products[b["key"]]["source"]
                item = item or {}
                rows.append({
                    "brand": b["key"], "model": m["model"], "source": source,
                    "productName": item.get("productName"), "productPrice": item.get("productPrice"),
                    "productImage": item.get("productImage"), "productUrl": item.get("productUrl"),
                    "isRocket": item.get("isRocket"),
                    "checked": (item.get("date") or today) if item else today,
                })
        (self.out / "_pins.json").write_text(
            json.dumps({"generated": today, "rows": rows}, ensure_ascii=False, indent=1) + "\n",
            encoding="utf-8")
        return rows

    def build(self):
        super().build()
        for hub in self.cats:
            self.build_cat_hub(hub)
            for b in hub["brands"]:
                self.build_cat_brand(hub, b)
        self.build_meta()   # 새 페이지까지 sitemap 에
        self.build_pins()   # 새 행까지 _pins.json 에


def main():
    parser = argparse.ArgumentParser(description="로봇·무선·생활가전 사이트 빌드")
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

    site = CategorySite(out)
    site.build()
    log("상품: " + ", ".join(f"{k}={len(v['items'])}({v['source']})" for k, v in site.products.items()))
    for b in site.brands:
        rows = [(m["model"], site.model_match(b["slug"], m["model"])) for m in b["models"]]
        log(f"모델 표 사진 {b['slug']}: {sum(1 for _, it in rows if it)}/{len(rows)}")
        for model, it in rows:
            why = "" if it else f" — {site.why_missing(b, model)}"
            log(f"  {model} → {it['productName'][:40] if it else '(사진 없음)'}{why}")
    for b in site.stick_brands:
        got = {m["model"]: it for m, it in site.stick_rows(b)}
        log(f"무선 모델 사진 {b['slug']}: {len(got)}/{len(b['models'])}")
        for m in b["models"]:
            it = got.get(m["model"])
            log(f"  {'O' if it else 'X'} {m['model']} → {it['productName'][:40] if it else '(사진 없음, 표에서 뺌)'}")
    for hub in site.cats:
        for b in hub["brands"]:
            got = {m["model"]: it for m, it in site.cat_rows(b)}
            log(f"{hub['name']} 모델 사진 {b['key']}: {len(got)}/{len(b['models'])}")
            for m in b["models"]:
                it = got.get(m["model"])
                log(f"  {'O' if it else 'X'} {m['model']} → {it['productName'][:40] if it else '(사진 없음, 표에서 뺌)'}")
            if len(got) < len(b["models"]):
                for x in site.products[b["key"]]["items"][:10]:
                    log(f"    후보: {str(x.get('productName'))[:60]}")
    if IMAGE_STATS:
        log(f"이미지 경량화: {len(IMAGE_STATS)}건")
    log(f"완료: {len(site.pages)}개 페이지 → {out}")


if __name__ == "__main__":
    main()
