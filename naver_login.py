"""
카페 모니터 전용 브라우저에 네이버 로그인 (한 번만 하면 로그인이 유지됨)
열린 창에서 직접 로그인하면 자동으로 확인 후 닫히고, 모니터를 다시 시작합니다.
"""
import os
import sys
import time

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
os.chdir(BASE)

from config import BROWSER_PROFILE_DIR, CAFE_ID, CAFE_URL_NAME  # noqa: E402
from update_cookie import restart_monitor  # noqa: E402

LOGIN_URL = f"https://nid.naver.com/nidlogin.login?url=https://cafe.naver.com/{CAFE_URL_NAME}"
CHECK_URL = f"https://apis.naver.com/cafe-web/cafe-articleapi/v2.1/cafes/{CAFE_ID}/articles/"
TIMEOUT_SEC = 10 * 60


def stop_monitor():
    # 스캔 중인 모니터가 같은 프로필을 쓰고 있으면 열리지 않으므로 잠시 끔
    import subprocess
    subprocess.run(
        ["powershell", "-NoProfile", "-Command",
         "Get-CimInstance Win32_Process -Filter \"Name like 'python%'\" | "
         "? { $_.CommandLine -like '*main.py*' } | % { Stop-Process -Id $_.ProcessId -Force }"],
        check=False,
    )


def logged_in(ctx, article_id: str) -> bool:
    resp = ctx.request.get(CHECK_URL + article_id, params={"useCafeId": "true"})
    return resp.status == 200


def main():
    from playwright.sync_api import sync_playwright
    from scraper import fetch_article_list
    from config import BOARDS

    article_id = fetch_article_list(BOARDS[0]["id"], page=1, per_page=5)[0]["id"]
    stop_monitor()
    time.sleep(2)
    os.makedirs(BROWSER_PROFILE_DIR, exist_ok=True)

    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(BROWSER_PROFILE_DIR, headless=False)
        if logged_in(ctx, article_id):
            print("이미 로그인되어 있습니다.")
        else:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.goto(LOGIN_URL)
            print("열린 창에서 네이버에 로그인해 주세요. ('로그인 상태 유지'를 켜 주세요)")
            deadline = time.time() + TIMEOUT_SEC
            while not logged_in(ctx, article_id):
                if time.time() > deadline:
                    ctx.close()
                    print("10분 안에 로그인이 확인되지 않아 종료합니다. 다시 실행해 주세요.")
                    restart_monitor()
                    return
                time.sleep(3)
            print("로그인 확인 완료!")
        ctx.close()

    restart_monitor()
    print("모니터를 다시 시작했습니다. 1~3분 뒤 대시보드를 새로고침하세요.")


if __name__ == "__main__":
    try:
        main()
    finally:
        input("Enter를 누르면 닫힙니다.")
