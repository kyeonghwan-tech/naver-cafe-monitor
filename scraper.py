"""
Naver Cafe 스크래퍼
- 게시판 목록 조회: Naver Cafe 내부 API (ArticleListV2.json)
- 게시글 본문 조회: ArticleRead 엔드포인트 (BeautifulSoup 파싱)
- 인증: NID_AUT / NID_SES 쿠키
"""

import json
import os
import re
import logging

import requests
from bs4 import BeautifulSoup

import time

from config import CAFE_ID, CAFE_URL_NAME, BOARDS, EXCLUDE_BOARD_IDS, IT_KEYWORDS, NAVER_COOKIES, BOARD_SPECIAL_RULES
from config import LEADERSHIP_KEYWORDS, LEADERSHIP_TITLE_REQUIRE, NAVER_STATE_PATH
import db

logger = logging.getLogger(__name__)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Referer": "https://cafe.naver.com/",
    "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8",
}

# ── DB 위임 (db.py로 통합) ───────────────────────────────────────

def init_db():
    db.init_db()

def is_seen(article_id: str) -> bool:
    return db.is_seen(article_id)

def mark_seen(article_id: str, menu_id: str, title: str):
    db.mark_seen(article_id, menu_id, title)


# ── 세션 생성 ─────────────────────────────────────────────────────

def _make_session() -> requests.Session:
    session = requests.Session()
    session.headers.update(HEADERS)
    session.cookies.update(NAVER_COOKIES)
    return session


# ── 쿠키 유효성 검사 ─────────────────────────────────────────────

_cookie_cache: dict = {"valid": None, "ts": 0.0}
_COOKIE_CHECK_TTL = 300  # 5분

def check_cookie_valid() -> dict:
    """네이버 쿠키가 유효한지 확인합니다. 5분간 결과를 캐시합니다."""
    now = time.time()
    if _cookie_cache["valid"] is not None and now - _cookie_cache["ts"] < _COOKIE_CHECK_TTL:
        return {"valid": _cookie_cache["valid"], "cached": True}

    if not NAVER_COOKIES.get("NID_AUT") or not NAVER_COOKIES.get("NID_SES"):
        return {"valid": False, "reason": "쿠키 미설정"}

    session = _make_session()
    try:
        # 카페 첫 화면은 로그아웃 상태에서도 열리므로, 로그인이 필요한 본문 API로 판정
        latest = fetch_article_list(BOARDS[0]["id"], page=1, per_page=5)
        if not latest:
            return {"valid": None, "error": "게시글 목록 조회 실패"}
        resp = session.get(
            f"https://apis.naver.com/cafe-web/cafe-articleapi/v2.1/cafes/{CAFE_ID}/articles/{latest[0]['id']}",
            params={"useCafeId": "true"},
            timeout=10,
        )
        if resp.status_code == 200:
            valid = True
        elif "0004" in resp.text:  # errorCode 0004: 로그인하지 않았습니다
            valid = False
        else:
            return {"valid": None, "error": f"HTTP {resp.status_code}"}
        _cookie_cache["valid"] = valid
        _cookie_cache["ts"] = now
        logger.info("쿠키 유효성 검사: %s", "정상" if valid else "만료")
        return {"valid": valid}
    except Exception as e:
        logger.warning("쿠키 유효성 검사 실패: %s", e)
        return {"valid": None, "error": str(e)}


# ── 전체 게시판 동적 조회 ────────────────────────────────────────

_board_cache: dict = {"boards": None, "ts": 0.0}
_BOARD_CACHE_TTL = 3600  # 1시간

def fetch_board_list() -> list[dict]:
    """카페 홈페이지에서 전체 게시판(boardtype=L) 목록을 동적으로 가져옵니다."""
    now = time.time()
    if _board_cache["boards"] and now - _board_cache["ts"] < _BOARD_CACHE_TTL:
        return _board_cache["boards"]

    session = _make_session()
    url = f"https://cafe.naver.com/{CAFE_URL_NAME}"
    try:
        resp = session.get(url, timeout=15)
        resp.encoding = "ms949"
        soup = BeautifulSoup(resp.text, "html.parser")

        boards: dict[str, str] = {}
        for a in soup.select("a[href*=menuid]"):
            href = a.get("href", "")
            if "boardtype=L" not in href:
                continue
            m = re.search(r"menuid=(\d+)", href)
            if not m:
                continue
            mid = m.group(1)
            if mid in EXCLUDE_BOARD_IDS:
                continue
            name = a.get_text(strip=True)
            if name and mid not in boards:
                boards[mid] = name

        result = [{"id": mid, "name": name} for mid, name in boards.items()]
        if result:
            _board_cache["boards"] = result
            _board_cache["ts"] = now
            logger.info("게시판 목록 %d개 동적 로드 완료", len(result))
            return result
    except Exception as e:
        logger.warning("게시판 목록 동적 로드 실패, fallback 사용: %s", e)

    return BOARDS


# ── 게시판 목록 조회 ──────────────────────────────────────────────

def fetch_article_list(menu_id: str, page: int = 1, per_page: int = 20) -> list[dict]:
    session = _make_session()

    json_url = "https://apis.naver.com/cafe-web/cafe2/ArticleListV2.json"
    params = {
        "search.clubid":  CAFE_ID,
        "search.menuid":  menu_id,
        "search.page":    page,
        "search.perPage": per_page,
        "search.boardtype": "L",
        "userType": "",
    }
    try:
        resp = session.get(json_url, params=params, timeout=15)
        if resp.status_code == 200:
            data = resp.json()
            items = (
                data.get("message", {})
                    .get("result", {})
                    .get("articleList", [])
            )
            articles = []
            for item in items:
                articles.append({
                    "id":      str(item.get("articleId", "")),
                    "title":   item.get("subject", ""),
                    "author":  item.get("writerNickname", ""),
                    "date":    item.get("writeDateTimestamp", ""),
                    "menu_id": menu_id,
                })
            if articles:
                return articles
    except Exception as e:
        logger.warning("JSON API failed (menu %s): %s", menu_id, e)

    html_url = "https://cafe.naver.com/ArticleList.nhn"
    params_html = {
        "search.clubid":    CAFE_ID,
        "search.menuid":    menu_id,
        "search.page":      page,
        "search.perPage":   per_page,
        "search.boardtype": "L",
    }
    try:
        resp = session.get(html_url, params=params_html, timeout=15)
        soup = BeautifulSoup(resp.text, "html.parser")
        articles = []
        for tr in soup.select(".article-board tbody tr"):
            a_tag = tr.select_one(".td_article .article")
            if not a_tag:
                continue
            href = a_tag.get("href", "")
            m = re.search(r"articleid=(\d+)", href)
            if not m:
                continue
            article_id = m.group(1)
            title = a_tag.get_text(strip=True)
            author_td = tr.select_one(".td_name")
            date_td   = tr.select_one(".td_date")
            articles.append({
                "id":      article_id,
                "title":   title,
                "author":  author_td.get_text(strip=True) if author_td else "",
                "date":    date_td.get_text(strip=True) if date_td else "",
                "menu_id": menu_id,
            })
        return articles
    except Exception as e:
        logger.error("HTML fallback failed (menu %s): %s", menu_id, e)
        return []


# ── 게시글 본문 조회 ──────────────────────────────────────────────

def fetch_article_content(article_id: str, browser_context=None) -> str:
    """게시글 본문 텍스트를 반환합니다.

    browser_context: scan_all_boards에서 공유 컨텍스트를 전달하면 브라우저를 재사용합니다.
    None이면 단독으로 브라우저를 새로 열고 닫습니다 (API 단독 호출 등).
    """
    url = (
        f"https://cafe.naver.com/ArticleRead.nhn"
        f"?clubid={CAFE_ID}&articleid={article_id}&boardtype=L"
    )

    def _extract(ctx) -> str:
        pg = ctx.new_page()
        try:
            pg.goto(url, wait_until="networkidle", timeout=30000)
            for frame in pg.frames:
                for selector in [".se-main-container", ".article_body", "#tbody", ".ContentRenderer"]:
                    try:
                        el = frame.query_selector(selector)
                        if el:
                            text = el.inner_text()
                            if text and "web-pc" not in text and len(text) > 20:
                                return text
                    except Exception:
                        continue
        finally:
            pg.close()
        return ""

    if browser_context is not None:
        try:
            return _extract(browser_context)
        except Exception as e:
            logger.error("fetch_article_content (shared context) failed (%s): %s", article_id, e)
            return ""

    # 단독 실행 — 브라우저를 새로 열고 닫음
    from playwright.sync_api import sync_playwright
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            ctx = browser.new_context(user_agent=HEADERS["User-Agent"])
            ctx.add_cookies([
                {"name": "NID_AUT", "value": NAVER_COOKIES.get("NID_AUT", ""),
                 "domain": ".naver.com", "path": "/"},
                {"name": "NID_SES", "value": NAVER_COOKIES.get("NID_SES", ""),
                 "domain": ".naver.com", "path": "/"},
            ])
            result = _extract(ctx)
            browser.close()
            return result
    except Exception as e:
        logger.error("fetch_article_content (playwright) failed (%s): %s", article_id, e)
        return ""


# ── 키워드 매칭 ───────────────────────────────────────────────────

# 단어 경계 매칭이 필요한 영문 약자 — "email"에서 "ai"를 오탐하는 등의 문제 방지
_ACRONYM_KWS = {"AI", "GPT", "LLM", "RPA", "DX", "AX"}

def contains_it_keyword(text: str) -> list[str]:
    text_lower = text.lower()
    matched = []
    for kw in IT_KEYWORDS:
        kw_lower = kw.lower()
        if kw in _ACRONYM_KWS:
            # 앞뒤에 영문자가 없는 경우만 매칭
            if re.search(r'(?<![a-zA-Z])' + re.escape(kw_lower) + r'(?![a-zA-Z])', text_lower):
                matched.append(kw)
        else:
            if kw_lower in text_lower:
                matched.append(kw)
    return matched


def match_leadership_request(title: str, content: str) -> list[str]:
    """리더십 교육 의뢰 글이면 매칭된 리더십 키워드 반환."""
    matched = [kw for kw in LEADERSHIP_KEYWORDS if kw in title or kw in content]
    if matched and any(w in title for w in LEADERSHIP_TITLE_REQUIRE):
        return matched
    return []


# ── 전체 모니터링 실행 ────────────────────────────────────────────

def _match_special_rule(rule: dict, author: str, title: str, content: str) -> list[str]:
    """게시판 특수 규칙 적용. 탐지된 키워드 목록 반환, 빈 리스트면 제외."""
    # 제외 작성자 확인 (부분 일치)
    for excl in rule.get("exclude_authors", []):
        if excl in author:
            return []

    # 교육 문의/요청 키워드 확인
    require_kws = rule.get("require_keywords", [])
    combined = (title + " " + content).lower()
    matched = [kw for kw in require_kws if kw in combined]
    if not matched or not rule.get("require_it_keyword"):
        return matched
    it_matched = contains_it_keyword(title + " " + content)
    return it_matched + matched if it_matched else []


def _open_browser_context(p):
    """저장된 로그인 파일(naver_login.py가 만든 것)이 있으면 그 로그인으로, 없으면 .env 쿠키로 컨텍스트를 만든다.

    네이버 로그인 쿠키는 '브라우저 닫으면 삭제'되는 세션 쿠키라 브라우저 프로필에는 남지 않으므로
    파일(storage_state)로 보존하고, 스캔이 끝날 때 갱신된 쿠키를 다시 저장한다.
    반환: (context, browser)
    """
    browser = p.chromium.launch(headless=True)
    if os.path.isfile(NAVER_STATE_PATH):
        ctx = browser.new_context(storage_state=NAVER_STATE_PATH, user_agent=HEADERS["User-Agent"])
        found = {c["name"]: c["value"] for c in ctx.cookies("https://naver.com")
                 if c["name"] in ("NID_AUT", "NID_SES")}
        if len(found) == 2:
            NAVER_COOKIES.update(found)  # 목록·로그인 확인용 requests에도 같은 로그인 사용
            _cookie_cache["valid"] = None
        return ctx, browser

    ctx = browser.new_context(user_agent=HEADERS["User-Agent"])
    ctx.add_cookies([
        {"name": "NID_AUT", "value": NAVER_COOKIES.get("NID_AUT", ""), "domain": ".naver.com", "path": "/"},
        {"name": "NID_SES", "value": NAVER_COOKIES.get("NID_SES", ""), "domain": ".naver.com", "path": "/"},
    ])
    return ctx, browser


def _record_cookie_status():
    cookie_status = check_cookie_valid()
    if cookie_status.get("valid") is False:
        # 게시글 목록은 로그인 없이도 보이므로 제목 기준 탐지는 계속하고, 본문만 못 읽음
        logger.error("네이버 로그인 만료 — 본문 없이 제목으로만 탐지합니다. 바탕화면 '카페모니터 네이버 로그인'을 실행하세요.")
        db.set_system_state("cookie_status", "expired")
    elif cookie_status.get("valid") is True:
        db.set_system_state("cookie_status", "ok")


def scan_all_boards() -> list[dict]:
    init_db()
    results = []

    seen_ids, seen_titles = db.get_seen_sets()

    def mark(article_id: str, menu_id: str, title: str):
        mark_seen(article_id, menu_id, title)
        seen_ids.add(article_id)
        seen_titles.add(title)

    boards = fetch_board_list()
    # 대시보드(Vercel)는 네이버에 직접 접속하지 않고 이 목록을 DB에서 읽음
    db.set_system_state("board_list", json.dumps(boards, ensure_ascii=False))

    from playwright.sync_api import sync_playwright
    try:
        with sync_playwright() as p:
            bctx, browser = _open_browser_context(p)
            _record_cookie_status()

            for board in boards:
                menu_id    = board["id"]
                board_name = board["name"]
                logger.info("[%s] 게시판 스캔 시작...", board_name)

                articles = fetch_article_list(menu_id, page=1, per_page=30)
                rule     = BOARD_SPECIAL_RULES.get(menu_id)

                for article in articles:
                    article_id = article["id"]
                    title      = article["title"]
                    author     = article.get("author", "")

                    if article_id in seen_ids:
                        continue

                    if title in seen_titles:
                        mark(article_id, menu_id, title)
                        continue

                    if rule:
                        # 제외 작성자는 본문 fetch 없이 즉시 처리
                        if any(excl in author for excl in rule.get("exclude_authors", [])):
                            mark(article_id, menu_id, title)
                            continue
                        content     = fetch_article_content(article_id, browser_context=bctx)
                        all_matched = _match_special_rule(rule, author, title, content)
                    else:
                        matched_in_title   = contains_it_keyword(title)
                        content            = fetch_article_content(article_id, browser_context=bctx)
                        matched_in_content = contains_it_keyword(content)
                        all_matched        = list(dict.fromkeys(matched_in_title + matched_in_content))

                    all_matched = list(dict.fromkeys(all_matched + match_leadership_request(title, content)))

                    if all_matched:
                        article_url = (
                            f"https://cafe.naver.com/ArticleRead.nhn"
                            f"?clubid={CAFE_ID}&articleid={article_id}"
                        )
                        logger.info(
                            "[%s] 매칭 게시글: %s | 키워드: %s",
                            board_name, title, ", ".join(all_matched),
                        )
                        post = {
                            **article,
                            "board_name": board_name,
                            "keywords":   all_matched,
                            "content":    content,
                            "url":        article_url,
                        }
                        results.append(post)
                        db.save_post(post)

                    mark(article_id, menu_id, title)

            if os.path.isfile(NAVER_STATE_PATH) and _cookie_cache["valid"]:
                bctx.storage_state(path=NAVER_STATE_PATH)  # 네이버가 갱신한 쿠키를 보존
            bctx.close()
            browser.close()
    except Exception as e:
        logger.error("scan_all_boards playwright 오류: %s", e, exc_info=True)

    return results
