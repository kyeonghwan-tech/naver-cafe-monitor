"""
네이버 쿠키(NID_AUT, NID_SES) 갱신 도우미
값을 붙여넣으면 .env에 저장하고, 로그인 확인 후 모니터를 다시 시작합니다.
"""
import os
import re
import subprocess
import sys

import requests

BASE = os.path.dirname(os.path.abspath(__file__))
ENV_PATH = os.path.join(BASE, ".env")
STARTUP_LNK = os.path.join(
    os.environ["APPDATA"], r"Microsoft\Windows\Start Menu\Programs\Startup\NaverCafeMonitor.lnk"
)


def ask(name: str) -> str:
    value = input(f"{name} 값을 붙여넣고 Enter: ").strip().strip('"')
    if not value:
        sys.exit("값이 비어 있어 중단합니다.")
    return value


def is_logged_in(aut: str, ses: str) -> bool:
    sys.path.insert(0, BASE)
    from scraper import fetch_article_list, CAFE_ID, BOARDS, HEADERS
    latest = fetch_article_list(BOARDS[0]["id"], page=1, per_page=5)
    resp = requests.get(
        f"https://apis.naver.com/cafe-web/cafe-articleapi/v2.1/cafes/{CAFE_ID}/articles/{latest[0]['id']}",
        params={"useCafeId": "true"}, headers=HEADERS,
        cookies={"NID_AUT": aut, "NID_SES": ses}, timeout=10,
    )
    return resp.status_code == 200


def save_env(aut: str, ses: str):
    with open(ENV_PATH, encoding="utf-8") as f:
        text = f.read()
    for key, val in (("NAVER_NID_AUT", aut), ("NAVER_NID_SES", ses)):
        line = f"{key}={val}"
        if re.search(rf"^{key}=.*$", text, flags=re.M):
            text = re.sub(rf"^{key}=.*$", lambda _: line, text, flags=re.M)
        else:
            text += f"\n{line}\n"
    with open(ENV_PATH, "w", encoding="utf-8") as f:
        f.write(text)


def restart_monitor():
    # 실행 중인 모니터(main.py)를 끄고 시작프로그램 바로가기로 다시 실행
    subprocess.run(
        ["powershell", "-NoProfile", "-Command",
         "Get-CimInstance Win32_Process -Filter \"Name like 'python%'\" | "
         "? { $_.CommandLine -like '*main.py*' } | % { Stop-Process -Id $_.ProcessId -Force }"],
        check=False,
    )
    subprocess.run(["explorer.exe", STARTUP_LNK], check=False)


if __name__ == "__main__":
    print("Chrome F12 → Application → Cookies → https://cafe.naver.com 에서 값을 복사하세요.\n")
    aut = ask("NID_AUT")
    ses = ask("NID_SES")
    print("\n로그인 확인 중...")
    if not is_logged_in(aut, ses):
        print("이 쿠키로는 로그인이 확인되지 않습니다. 네이버에 로그인된 상태에서 다시 복사해 주세요.")
        input("Enter를 누르면 닫힙니다.")
        sys.exit(1)
    save_env(aut, ses)
    restart_monitor()
    print("\n완료! 쿠키를 저장하고 모니터를 다시 시작했습니다. 1~3분 뒤 대시보드를 새로고침하세요.")
    input("Enter를 누르면 닫힙니다.")
