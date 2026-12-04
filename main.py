"""
네이버 카페 IT 교육 게시글 모니터 — 진입점

사용법:
    python main.py            # 스케줄러 + 웹 대시보드 동시 실행
    python main.py --once     # 즉시 1회 스캔 후 종료
    python main.py --no-web   # 웹 서버 없이 스캔만 실행
    python main.py --port 8080  # 웹 서버 포트 변경 (기본 5000)
"""

import argparse
import logging
import os
import subprocess
import sys
import threading
from datetime import datetime, timedelta

from apscheduler.schedulers.background import BackgroundScheduler

import db
from config import POLL_INTERVAL_MINUTES
from scraper import scan_all_boards
from uploader import upload_articles

# ── 로깅 설정 ─────────────────────────────────────────────────────
logging.basicConfig(
    # 공개 저장소의 GitHub Actions 로그에 게시글 제목이 남지 않도록 클라우드에선 WARNING으로 실행
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    handlers=[
        logging.StreamHandler(
            open(sys.stdout.fileno(), mode="w", encoding="utf-8", closefd=False)
        ),
        logging.FileHandler("monitor.log", encoding="utf-8"),
    ],
)
logger = logging.getLogger("main")


# ── 환경 검증 ─────────────────────────────────────────────────────
def validate_config() -> bool:
    from config import NAVER_COOKIES
    if not NAVER_COOKIES.get("NID_AUT") or not NAVER_COOKIES.get("NID_SES"):
        logger.error(".env 파일에 NAVER_NID_AUT, NAVER_NID_SES 를 입력해 주세요.")
        return False
    return True


# ── 단일 스캔 ────────────────────────────────────────────────────
_SCAN_TIMEOUT_SEC = 25 * 60


_DLL_INIT_FAILED = 0xC0000142
_fallback_thread: threading.Thread | None = None


def run_scan():
    # Playwright 상태가 장기 실행 프로세스 안에서 깨지는 문제가 있어 스캔마다 새 프로세스로 격리
    script = os.path.abspath(__file__)
    try:
        # 절전 복귀 후 부모 콘솔이 깨지면 자식이 0xC0000142로 죽으므로 콘솔을 물려주지 않음
        proc = subprocess.Popen(
            [sys.executable, script, "--once"],
            cwd=os.path.dirname(script),
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except OSError as e:
        logger.error("스캔 프로세스 실행 실패: %s — 서버 안에서 스캔합니다.", e)
        _run_scan_in_thread()
        return
    try:
        proc.wait(timeout=_SCAN_TIMEOUT_SEC)
    except subprocess.TimeoutExpired:
        logger.error("스캔이 %d분 안에 끝나지 않아 강제 종료합니다.", _SCAN_TIMEOUT_SEC // 60)
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
        proc.wait()
    if proc.returncode == _DLL_INIT_FAILED:
        logger.error("스캔 프로세스 시작 실패 (0xC0000142) — 서버 안에서 스캔합니다.")
        _run_scan_in_thread()
    elif proc.returncode:
        logger.error("스캔 프로세스 비정상 종료 (code %s)", proc.returncode)


def _run_scan_in_thread():
    global _fallback_thread
    if _fallback_thread and _fallback_thread.is_alive():
        logger.error("이전 스캔이 아직 끝나지 않아 이번 스캔을 건너뜁니다.")
        return
    # 새 스레드마다 Playwright 이벤트 루프를 새로 만들게 해서 이전 스캔의 깨진 상태를 피함
    _fallback_thread = threading.Thread(target=scan_once, daemon=True)
    _fallback_thread.start()
    _fallback_thread.join(timeout=_SCAN_TIMEOUT_SEC)


def scan_once():
    logger.info("=" * 55)
    logger.info("스캔 시작: %s", datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    logger.info("=" * 55)

    articles = scan_all_boards()

    from config import GITHUB_TOKEN
    if not articles:
        logger.info("IT 교육 관련 신규 게시글 없음.")
    elif not GITHUB_TOKEN:
        logger.info("발견: %d건", len(articles))
    else:
        logger.info("발견: %d건 → GitHub 업로드 시작", len(articles))
        result = upload_articles(articles)
        logger.info("GitHub 완료 — 성공: %d / 실패: %d", result["success"], result["fail"])

    # 다음 스캔 시간 업데이트 (API 서버에 공유)
    try:
        import db
        db.set_scan_times(
            last=datetime.now(),
            next_=datetime.now() + timedelta(minutes=POLL_INTERVAL_MINUTES),
        )
    except Exception:
        pass


# ── 진입점 ───────────────────────────────────────────────────────
def main():
    parser = argparse.ArgumentParser(description="네이버 카페 IT 교육 게시글 모니터")
    parser.add_argument("--once",    action="store_true", help="1회 실행 후 종료")
    parser.add_argument("--no-web",  action="store_true", help="웹 서버 없이 실행")
    parser.add_argument("--port",    type=int, default=5000, help="웹 서버 포트 (기본 5000)")
    parser.add_argument("--interval",type=int, default=POLL_INTERVAL_MINUTES, help="폴링 주기(분)")
    args = parser.parse_args()

    if sys.platform == "win32":
        import ctypes
        # SEM_FAILCRITICALERRORS | SEM_NOGPFAULTERRORBOX — 자식 프로세스 실패 시 오류 대화상자가 떠서 멈추지 않게 함
        ctypes.windll.kernel32.SetErrorMode(0x0001 | 0x0002)

    if not validate_config():
        sys.exit(1)

    db.init_db()

    # ── 1회 실행 모드 ─────────────────────────────────────────
    if args.once:
        scan_once()
        return

    # ── 웹 서버 백그라운드 실행 ───────────────────────────────
    if not args.no_web:
        import flask_app
        web_thread = threading.Thread(
            target=flask_app.run,
            kwargs={"host": "0.0.0.0", "port": args.port, "debug": False, "with_scheduler": False},
            daemon=True,
        )
        web_thread.start()
        logger.info("웹 대시보드 시작: http://localhost:%d", args.port)

    # ── 스케줄러 시작 ─────────────────────────────────────────
    interval = args.interval
    logger.info("스케줄러 시작 — %d분 간격. 종료: Ctrl+C", interval)

    run_scan()  # 즉시 1회 실행

    scheduler = BackgroundScheduler(timezone="Asia/Seoul")
    scheduler.add_job(
        run_scan, "interval", minutes=interval, id="cafe_monitor",
        coalesce=True, misfire_grace_time=None, max_instances=1,
    )
    scheduler.start()

    try:
        # 메인 스레드 유지
        import time
        while True:
            time.sleep(1)
    except (KeyboardInterrupt, SystemExit):
        scheduler.shutdown()
        logger.info("모니터 종료.")


if __name__ == "__main__":
    main()
