"""
Vercel Python Serverless 진입점.
모든 HTTP 요청이 이 파일로 라우팅됩니다 (vercel.json rewrites 참조).
"""

import sys
import os
from urllib.parse import parse_qsl, urlencode

# 프로젝트 루트를 sys.path에 추가
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from flask_app import app  # noqa: E402 — Vercel이 'app' 객체를 자동 탐지

_flask_wsgi = app.wsgi_app


def _restore_path(environ, start_response):
    # rewrite 후 Flask에는 모든 요청이 /api/index로 들어오므로, vercel.json이 넘겨준 원래 경로로 되돌림
    params = parse_qsl(environ.get("QUERY_STRING", ""), keep_blank_values=True)
    original = [v for k, v in params if k == "__path"]
    if original:
        environ["PATH_INFO"] = "/" + original[0]
        environ["QUERY_STRING"] = urlencode([(k, v) for k, v in params if k != "__path"])
    return _flask_wsgi(environ, start_response)


app.wsgi_app = _restore_path
