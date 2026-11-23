"""Site Crawling Service — 공식 사이트(webSiteUri) 크롤러. 설계: site.md

크롤은 코드(Playwright)가 한다: 로드 → 팝업·광고 처리 → sub uri 추출 → 정리·추출.
AI는 "어디를 열지/클릭할지"만 고른다: 하위 페이지 선택(sub, 항상) + 예외 상황(overlay / not_rendered).
클릭 후보 목록을 단발 호출(llm_cli, agentic=False)로 보내고 번호만 받는다. MCP는 쓰지 않는다.
"""
import argparse
import asyncio
import json
import logging
import os
import re
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Optional
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit

from fastapi import FastAPI
import uvicorn
from playwright.async_api import async_playwright

# repo.py 임포트 (.env 로드 포함)
import repo
# LLM CLI 어댑터 — 어떤 CLI를 쓰는지는 .env의 LLM_PROVIDER가 정한다 (llm_cli.py 참고).
import llm_cli


# --- 1. Configuration (.env) — 모든 값은 시작값. 실측 후 조정 (site.md §12) ---
def _int(key: str, default: int) -> int:
    return int(os.getenv(key, str(default)))


def _float(key: str, default: float) -> float:
    return float(os.getenv(key, str(default)))


def _bool(key: str, default: bool) -> bool:
    return os.getenv(key, str(default)).strip().lower() in ("1", "true", "yes", "on")


DEFAULT_REGION = os.getenv("REGION_CODE", "jp-tokyo")
SITE_SERVICE_PORT = int(os.getenv("SITE_PORT", "8106"))
SOURCE_NAME = "site"
DEFAULT_RETRY = 2  # 총 시도 횟수. 예외(타임아웃 등)일 때만 다시 시도한다.

GOTO_TIMEOUT = _int("SITE_GOTO_TIMEOUT", 20000)          # ms
IDLE_WAIT = _int("SITE_IDLE_WAIT", 5000)                 # ms
MAX_SUBPAGES = _int("SITE_MAX_SUBPAGES", 10)
MIN_CHARS = _int("SITE_MIN_CHARS", 300)
MAX_PAGE_CHARS = _int("SITE_MAX_PAGE_CHARS", 15000)
MAX_TOTAL_CHARS = _int("SITE_MAX_TOTAL_CHARS", 40000)
OVERLAY_COVER = _float("SITE_OVERLAY_COVER", 0.3)
OVERLAY_ZINDEX = _int("SITE_OVERLAY_ZINDEX", 999)
EXTERNAL_LINK_RATIO = _float("SITE_EXTERNAL_LINK_RATIO", 0.7)
HIDDEN_TEXT_RATIO = _float("SITE_HIDDEN_TEXT_RATIO", 0.2)
MIN_BODY_CHILDREN = _int("SITE_MIN_BODY_CHILDREN", 3)
AI_ENABLED = _bool("SITE_AI_ENABLED", True)
AI_MODEL = os.getenv("SITE_AI_MODEL", "").strip()
AI_MAX_CALLS = _int("SITE_AI_MAX_CALLS", 3)
AI_MAX_CANDIDATES = _int("SITE_AI_MAX_CANDIDATES", 150)
AI_TIMEOUT = _int("SITE_AI_TIMEOUT", 120)                # 초

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36")

# Logging Setup
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(name)s: %(message)s'
)
logger = logging.getLogger("SiteService")


# --- 2. 키워드·규칙 상수 (site.md §5~§8) ---
# sub uri 매칭: 링크 텍스트와 URI 둘 다 대조한다.
SUB_KW = re.compile(
    r"about|concept|story|menu|price|fee|plan|course|access|guide|facility|service|room|spa|onsen|"
    r"概要|について|こだわり|コンセプト|メニュー|料金|価格|プラン|コース|アクセス|施設|設備|ご案内|案内|サービス|客室|温泉|季節",
    re.I)
# 노이즈(채용·공지 등): 링크 제외 + 섹션 제거에 공통. IR은 대문자 단어만(first 등 오탐 방지).
NOISE_KW_I = (r"採用|求人|リクルート|募集|お知らせ|ニュース|news|プライバシー|個人情報|サイトマップ|会社概要|"
              r"recruit|privacy|sitemap|cookie")
NOISE_KW_CS = r"\bIR\b"
_NOISE_I = re.compile(NOISE_KW_I, re.I)
_NOISE_CS = re.compile(NOISE_KW_CS)
# URI 경로 세그먼트 노이즈: IR, 공지·뉴스 목록/상세 (`info`로 잡히던 /information/… 등)
_NOISE_URI_SEG = re.compile(r"(^|/)(ir|information|topics|whats_?new|news|press)(/|\.|_|$)")
FILE_EXT = re.compile(r"\.(pdf|jpe?g|png|gif|webp|svg|zip|lzh|docx?|xlsx?|pptx?|csv|mp4|mp3)$", re.I)
ERROR_TITLE = re.compile(r"404|Not Found|お探しのページ|ページが見つかりません", re.I)
# webSiteUri가 이 경로 하나뿐이면 사이트 루트로 본다 (경로 제한을 걸지 않음)
GENERIC_TOP_DIRS = {"top", "home", "index", "main", "hp", "web", "site", "www"}

# ① 알려진 동의 배너
CMP_SELECTORS = [
    "#onetrust-accept-btn-handler",
    "#CybotCookiebotDialogBodyLevelButtonLevelOptinAllowAll",
    "#didomi-notice-agree-button",
    "#truste-consent-button",
    ".qc-cmp2-summary-buttons button[mode=primary]",
]
# ② 동의·닫기 버튼 텍스트 (전체 일치)
CONSENT_RE = (r"同意|同意する|すべて許可|すべて同意|承諾|OK|閉じる|×|✕|Accept|Accept all|Agree|"
              r"Allow all|Close|ENTER|入場|入る|はい|Yes")
# ④ 광고 class·id 토큰. 부분 문자열(`[class*=ad-]`)은 head-·load- 등을 잘못 잡아서 토큰 단위로 본다.
#    pr은 Tailwind `pr-4`(padding-right)와 겹쳐서 단독 또는 pr-area류만.
AD_TOKEN = (r"^(ad|ads|advert|advertisement|adsense|adsbygoogle|sponsor|sponsored|banner|recommend|sns|share)([-_].*)?$"
            r"|[-_](ad|ads|banner|sponsor|sns|share)([-_]|$)"
            r"|^pr$|^pr[-_](area|box|block|banner|link|list)$")
# B. 노이즈 태그. form은 빼고 컨트롤만 지운다 — ASP.NET 사이트는 body 전체를 <form>으로 감싼다.
DROP_TAGS = ("style,link,script,noscript,svg,canvas,iframe,video,audio,template,object,embed,"
             "button,select,input,textarea,nav,header,footer,aside")

# 요청 차단: 이미지·폰트·미디어 + 광고·트래커. CSS는 숨김·오버레이 판별에 필요해서 막지 않는다.
BLOCK_RESOURCE_TYPES = {"image", "font", "media"}
BLOCK_EXT = re.compile(r"\.(png|jpe?g|gif|webp|avif|svg|ico|bmp|woff2?|ttf|otf|eot|mp4|webm|mp3|m4a|mov)(\?|$)", re.I)
AD_HOSTS = (
    "doubleclick.net", "googlesyndication.com", "googleadservices.com", "adservice.google.",
    "google-analytics.com", "googletagmanager.com", "criteo.", "taboola.com", "outbrain.com",
    "facebook.net", "amazon-adsystem.com", "adnxs.com", "ads.yahoo.co.jp", "yimg.jp/images/listing",
)


