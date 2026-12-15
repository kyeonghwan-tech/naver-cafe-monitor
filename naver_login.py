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

from config import BROWSER_PROFILE_DIR, CAFE_ID, CAFE_URL_NAME, NAVER_STATE_PATH  # noqa: E402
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

    with sync_playwright() as p:
        # 자동화 브라우저로 보이면 네이버가 '로그인 상태 유지'를 무시하고 1시간짜리 로그인만 주므로
        # PC에 설치된 일반 Chrome으로 열고 자동화 표시를 끔
        ctx = p.chromium.launch_persistent_context(
            BROWSER_PROFILE_DIR + "_chrome", headless=False, channel="chrome",
            ignore_default_args=["--enable-automation"],
            args=["--disable-blink-features=AutomationControlled"],
        )
        if logged_in(ctx, article_id):
            print("이미 로그인되어 있습니다.")
        else:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.goto(LOGIN_URL)
            # '로그인 상태 유지'를 켜지 않으면 1시간 남짓 만에 로그인이 끊기므로 미리 체크해 둠
            for sel in ("label[for='loginStay']", "#loginStay"):
                try:
                    box = page.locator(sel).first
                    if box.count() and box.get_attribute("type") == "checkbox":
                        box.check(timeout=2000)
                    elif box.count():
                        box.click(timeout=2000)
                    break
                except Exception:
                    continue
            print("열린 창에서 네이버에 로그인해 주세요. ('로그인 상태 유지'가 켜져 있는지 꼭 확인)")
            deadline = time.time() + TIMEOUT_SEC
            while not logged_in(ctx, article_id):
                if time.time() > deadline:
                    ctx.close()
                    print("10분 안에 로그인이 확인되지 않아 종료합니다. 다시 실행해 주세요.")
                    restart_monitor()
                    return
                time.sleep(3)
        # 네이버 로그인 쿠키는 창을 닫으면 지워지는 세션 쿠키라 파일로 따로 저장
        ctx.storage_state(path=NAVER_STATE_PATH)
        keep = any(c["name"] == "NID_AUT" and c.get("expires", -1) > 0 for c in ctx.cookies())
        ctx.close()
        if not keep:
            print("\n※ '로그인 상태 유지' 없이 로그인되었습니다. 이렇게 하면 1시간쯤 뒤 로그인이 끊깁니다.")
            print("  바탕화면 아이콘을 다시 실행해 '로그인 상태 유지'를 켜고 로그인해 주세요.\n")

        # 저장한 파일만으로 로그인이 되는지 새 브라우저에서 다시 확인
        browser = p.chromium.launch(headless=True)
        check = browser.new_context(storage_state=NAVER_STATE_PATH)
        ok = logged_in(check, article_id)
        browser.close()
        if not ok:
            print("로그인 정보를 저장했지만 다시 확인이 안 됩니다. 한 번 더 실행해 주세요.")
            restart_monitor()
            return
        print("로그인 확인 및 저장 완료!")

    restart_monitor()
    print("모니터를 다시 시작했습니다. 1~3분 뒤 대시보드를 새로고침하세요.")


if __name__ == "__main__":
    try:
        main()
    finally:
        input("Enter를 누르면 닫힙니다.")
