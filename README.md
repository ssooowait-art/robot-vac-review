# 로봇청소기 단점 리포트

로봇청소기 사기 전 꼭 봐야 할 단점·실사용 불만 요약 (쿠팡 파트너스)

- 사이트: https://ssooowait-art.github.io/robot-vac-review/
- 스택: 순수 HTML/CSS + 최소 바닐라 JS, 파이썬 표준 라이브러리 빌드 스크립트 (의존성 없음)

## 구조

```
content/      페이지 본문(JSON) — site.json, home.json, brands/*.json, checklist.json, alternatives.json, about.json
templates/    base.html, product_card.html
static/       style.css, app.js, favicon.svg, placeholder.svg → dist/assets/
data/         products.json — 쿠팡 조회 가격 스냅샷(API 키가 없을 때 사용)
tools/        build.py — content + templates → dist
.github/workflows/pages.yml   main 푸시 시 빌드·GitHub Pages 배포
```

## 로컬 실행

```bash
python3 tools/build.py --out dist
```

```bash
python3 -m http.server 8000 --directory dist
```

키 없이 실행하면 `data/products.json` 스냅샷으로 빌드됩니다. 쿠팡 파트너스 API로 실시간 상품을 조회하려면 환경변수를 설정한 뒤 빌드합니다.

```bash
cp .env.example .env   # 값을 채운 뒤
set -a; . ./.env; set +a; python3 tools/build.py --out dist
```

## 시크릿 위치

- 배포용: GitHub 저장소 **Settings → Secrets and variables → Actions** 의 `COUPANG_ACCESS_KEY`, `COUPANG_SECRET_KEY`
- 로컬용: `.env` (`.gitignore` 에 포함, 커밋 금지)
- 키는 `tools/build.py` 가 환경변수에서만 읽으며 로그·HTML·JS·JSON 에 기록하지 않습니다.

## 상품 노출 규칙

- 브랜드별 검색 API 1회 호출(총 5회/빌드). 실패하거나 필터 후 결과가 없으면 해당 브랜드만 스냅샷으로 대체
- 본체만 노출: 카테고리 `가전디지털`, 150,000원 이상, 소모품·부품류 키워드 제외, 브랜드명이 상품명에 포함된 것만
- 제휴 고지문은 상품 링크 블록 위와 페이지 하단에 표시

## 콘텐츠 수정

- 최종 업데이트 날짜: `content/site.json` 의 `updated`
- 브랜드 추가: `content/brands/<slug>.json` 작성 → `site.json` 의 `brand_order` 와 `data/products.json` 에 추가
