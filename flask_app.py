"""
Flask REST API + 정적 웹 대시보드 서빙
"""

import hmac
import json
import logging
import os
from datetime import datetime, timedelta
from flask import Flask, Response, abort, jsonify, request, send_from_directory

import db
from config import POLL_INTERVAL_MINUTES, BOARDS

logger = logging.getLogger(__name__)

_BASE_DIR = os.path.dirname(os.path.abspath(__file__))
_WEB_DIR  = os.path.join(_BASE_DIR, "web")
_ON_VERCEL = bool(os.environ.get("VERCEL"))

app = Flask(__name__, static_folder=_WEB_DIR, static_url_path="")

_db_initialized = False


@app.before_request
def require_password():
    if request.path == "/healthz":
        return None
    password = os.environ.get("DASHBOARD_PASSWORD", "")
    if not password:
        if _ON_VERCEL:
            # 비밀번호 없이 외부에 리드 정보가 열리지 않도록 막아 둠
            return Response("DASHBOARD_PASSWORD 환경변수를 설정해야 대시보드가 열립니다.", 503)
        return None
    auth = request.authorization
    if auth and hmac.compare_digest((auth.password or "").encode(), password.encode()):
        return None
    return Response(
        "로그인이 필요합니다.", 401,
        {"WWW-Authenticate": 'Basic realm="cafe-monitor", charset="UTF-8"'},
    )

@app.before_request
def ensure_db():
    global _db_initialized
    if not _db_initialized:
        db.init_db()
        _db_initialized = True


@app.after_request
def no_cache(response):
    if request.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
    return response


# ── 정적 파일 ─────────────────────────────────────────────────────

@app.route("/")
def index():
    html_path = os.path.join(_WEB_DIR, "index.html")
    with open(html_path, "r", encoding="utf-8") as f:
        content = f.read()
    from flask import Response
    return Response(content, mimetype="text/html", headers={
        "Cache-Control": "no-cache, no-store, must-revalidate",
        "Pragma": "no-cache",
        "Expires": "0",
    })


# ── API ──────────────────────────────────────────────────────────

@app.route("/api/stats")
def stats():
    date_from = request.args.get("from")
    date_to   = request.args.get("to")
    return jsonify(db.get_stats(date_from=date_from, date_to=date_to))


@app.route("/api/posts")
def posts():
    menu_id = request.args.get("menu_id")
    status  = request.args.get("status")
    limit   = int(request.args.get("limit", 100))
    offset  = int(request.args.get("offset", 0))
    data    = db.get_posts(menu_id=menu_id, status=status, limit=limit, offset=offset)
    return jsonify(data)


@app.route("/api/posts/<article_id>")
def post_detail(article_id):
    post = db.get_post(article_id)
    if not post:
        return jsonify({"error": "Not found"}), 404
    return jsonify(post)


@app.route("/api/posts/<article_id>", methods=["DELETE"])
def delete_post(article_id):
    db.delete_post(article_id)
    return jsonify({"ok": True, "article_id": article_id})


@app.route("/api/posts/<article_id>", methods=["PATCH"])
def update_post(article_id):
    body   = request.get_json(force=True)
    status = body.get("status")
    valid  = {"pending", "comment", "proposal", "done", "irrelevant"}
    if status not in valid:
        return jsonify({"error": f"status must be one of {valid}"}), 400
    db.update_status(article_id, status)
    return jsonify({"ok": True, "article_id": article_id, "status": status})


@app.route("/api/system")
def system():
    times = db.get_scan_times()
    last  = times.get("last_scan")
    nxt   = times.get("next_scan")
    remaining = None
    if nxt:
        try:
            secs = int((datetime.fromisoformat(nxt) - datetime.now()).total_seconds())
            remaining = max(0, secs)
        except Exception:
            pass

    # 쿠키 상태
    cookie_status = db.get_system_state("cookie_status") or "unknown"

    # Cloudflare Tunnel URL (tunnel_manager.py가 저장한 파일)
    tunnel_url = None
    tunnel_url_file = os.path.join(_BASE_DIR, "data", "tunnel_url.txt")
    try:
        with open(tunnel_url_file, encoding="utf-8") as f:
            tunnel_url = f.read().strip() or None
    except FileNotFoundError:
        pass

    return jsonify({
        "running":          True,
        "last_scan":        last,
        "next_scan":        nxt,
        "remaining_secs":   remaining,
        "interval_minutes": POLL_INTERVAL_MINUTES,
        "boards":           BOARDS,
        "cookie_status":    cookie_status,
        "tunnel_url":       tunnel_url,
    })


@app.route("/healthz")
def healthz():
    return "ok"


@app.route("/api/boards")
def boards():
    stored = db.get_system_state("board_list")
    if stored:
        return jsonify(json.loads(stored))
    from scraper import fetch_board_list
    return jsonify(fetch_board_list())


@app.route("/api/cookie-status")
def cookie_status():
    state = db.get_system_state("cookie_status")
    return jsonify({"valid": {"ok": True, "expired": False}.get(state)})


@app.before_request
def block_local_only_routes():
    # 스캔·서버 관리용 경로는 로컬 PC에서만 의미가 있고, 외부에 열리면 위험함
    if _ON_VERCEL and request.path in ("/api/cron", "/api/setup-playwright", "/api/fix-content"):
        abort(404)


@app.route("/api/cron")
def cron():
    cron_secret = os.environ.get("CRON_SECRET", "")
    if cron_secret:
        auth = request.headers.get("Authorization", "")
        if auth != f"Bearer {cron_secret}":
            return jsonify({"error": "Unauthorized"}), 401

    from scraper import scan_all_boards
    from uploader import upload_articles

    articles = scan_all_boards()
    upload_result = {"success": 0, "fail": 0}
    if articles:
        upload_result = upload_articles(articles)

    now = datetime.now()
    db.set_scan_times(last=now, next_=now + timedelta(minutes=POLL_INTERVAL_MINUTES))

    return jsonify({
        "ok":      True,
        "scanned": len(articles),
        "upload":  upload_result,
    })


@app.route("/api/setup-playwright")
def setup_playwright():
    import subprocess, sys
    results = {}
    # git pull
    r1 = subprocess.run(["git", "-C", _BASE_DIR, "pull"], capture_output=True, text=True)
    results["git_pull"] = r1.stdout + r1.stderr
    # pip install playwright
    r2 = subprocess.run([sys.executable, "-m", "pip", "install", "playwright"], capture_output=True, text=True)
    results["pip_install"] = r2.stdout[-500:] + r2.stderr[-500:]
    # playwright install chromium
    r3 = subprocess.run([sys.executable, "-m", "playwright", "install", "chromium"], capture_output=True, text=True)
    results["playwright_install"] = r3.stdout[-500:] + r3.stderr[-500:]
    results["ok"] = r2.returncode == 0 and r3.returncode == 0
    return jsonify(results)


@app.route("/api/fix-content")
def fix_content():
    import subprocess, sys
    script = os.path.join(_BASE_DIR, "fix_content.py")
    r = subprocess.run([sys.executable, script], capture_output=True, text=True, cwd=_BASE_DIR)
    return jsonify({"output": r.stdout[-2000:], "error": r.stderr[-500:], "ok": r.returncode == 0})


def _run_background_scan():
    """백그라운드 자동 스캔 — APScheduler에서 호출됩니다."""
    try:
        from scraper import scan_all_boards
        articles = scan_all_boards()
        now = datetime.now()
        db.set_scan_times(last=now, next_=now + timedelta(minutes=POLL_INTERVAL_MINUTES))
        if articles:
            logger.info("백그라운드 스캔 완료 — 신규 %d건", len(articles))
    except Exception as e:
        logger.error("백그라운드 스캔 오류: %s", e, exc_info=True)


def run(host="0.0.0.0", port=5000, debug=False, with_scheduler=True):
    db.init_db()
    if with_scheduler:
        _start_scheduler()
    app.run(host=host, port=port, debug=debug, use_reloader=False)


def _start_scheduler():
    from apscheduler.schedulers.background import BackgroundScheduler
    scheduler = BackgroundScheduler(timezone="Asia/Seoul")
    scheduler.add_job(
        _run_background_scan, "interval",
        minutes=POLL_INTERVAL_MINUTES,
        id="cafe_monitor",
        coalesce=True, misfire_grace_time=None, max_instances=1,
    )
    scheduler.start()
    logger.info("자동 스캔 스케줄러 시작 — %d분 간격", POLL_INTERVAL_MINUTES)

    # 서버 시작 직후 즉시 1회 스캔
    import threading
    threading.Thread(target=_run_background_scan, daemon=True).start()


if __name__ == "__main__":
    run()
