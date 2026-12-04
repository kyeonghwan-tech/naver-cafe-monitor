"""
Vercel Python Serverless 진입점.
모든 HTTP 요청이 이 파일로 라우팅됩니다 (vercel.json rewrites 참조).
"""

import sys
import os

# 프로젝트 루트를 sys.path에 추가
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from flask_app import app  # noqa: F401 — Vercel이 'app' 객체를 자동 탐지
