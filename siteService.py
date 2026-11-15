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


# --- 3. 페이지에서 실행하는 JS ---
# 판정 재료 (site.md §8). 오버레이 강제 제거(③) 뒤에 다시 잰다.
DIAG_JS = r"""() => {
  const r = { title: document.title || '' };
  const b = document.querySelector('body');
  r.frameset = !b && !!document.querySelector('frameset');
  const m = document.querySelector('meta[http-equiv="refresh" i]');
  if (m) {
    const mm = /url\s*=\s*['"]?([^'";]+)/i.exec(m.content || '');
    if (mm) { try { r.refresh = new URL(mm[1].trim(), location.href).href; } catch (e) {} }
  }
  if (!b) return r;
  const vis = (b.innerText || '').replace(/\s+/g, ' ').trim();
  let all = 0;
  const w = document.createTreeWalker(b, NodeFilter.SHOW_TEXT, { acceptNode: n =>
    n.parentElement && n.parentElement.closest('script,style,noscript,template,svg')
      ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT });
  while (w.nextNode()) all += w.currentNode.nodeValue.replace(/\s+/g, ' ').trim().length;
  r.visibleLen = vis.length;
  r.allLen = all;
  r.hiddenRatio = all ? vis.length / all : 1;
  const isOv = e => getComputedStyle(e).position === 'fixed' || e.matches('[role=dialog],[aria-modal=true],dialog[open]');
  let hits = 0;
  for (const [x, y] of [[.5, .5], [.3, .3], [.7, .3], [.3, .7], [.7, .7]]) {
    for (let e = document.elementFromPoint(innerWidth * x, innerHeight * y);
         e && e !== b && e !== document.documentElement; e = e.parentElement) {
      if (isOv(e)) { hits++; break; }
    }
  }
  r.centerHits = hits;
  r.scrollLocked = [document.documentElement, b].some(e => /hidden|clip/.test(getComputedStyle(e).overflowY));
  r.modalVisible = [...document.querySelectorAll('[role=dialog],[aria-modal=true],dialog[open]')].some(e => {
    const rr = e.getBoundingClientRect(), cs = getComputedStyle(e);
    return rr.width > 0 && rr.height > 0 && cs.visibility !== 'hidden' && cs.display !== 'none';
  });
  r.bodyChildren = [...b.children].filter(e => !/^(SCRIPT|STYLE|NOSCRIPT|TEMPLATE|LINK)$/.test(e.tagName)).length;
  r.spaEmpty = ['#app', '#root', '#__next', '#__nuxt'].some(s => {
    const e = document.querySelector(s);
    return e && (e.innerText || '').trim().length < 50;
  });
  r.noscriptLen = [...document.querySelectorAll('noscript')].map(n => n.textContent).join(' ')
    .replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim().length;
  r.links = b.querySelectorAll('a[href]').length;
  r.imgs = b.querySelectorAll('img').length;
  return r;
}"""

# §7 sub uri 후보: 정리 전에 모든 <a href>를 문서 순서대로 수집.
LINKS_JS = r"""() => [...document.querySelectorAll('a[href]')].map(a => {
  let t = (a.innerText || a.textContent || '').replace(/\s+/g, ' ').trim();
  if (!t) {
    const img = a.querySelector('img[alt]');
    t = (img && img.getAttribute('alt')) || a.getAttribute('title') || a.getAttribute('aria-label') || '';
  }
  return { href: a.href, text: t.slice(0, 80) };
})"""

# ② 동의·닫기 버튼 표시. 오버레이 안의 버튼만 — 본문 링크("OK" 등)를 잘못 눌러 페이지를 떠나지 않도록.
#    ENTER·入場만은 본문이 짧은 스플래시 페이지에서 오버레이 밖이어도 허용.
CONSENT_JS = r"""(opt) => {
  const M = 'data-nodam-btn';
  document.querySelectorAll('[' + M + ']').forEach(e => e.removeAttribute(M));
  const b = document.body;
  if (!b) return 0;
  const re = new RegExp('^(?:' + opt.re + ')$', 'i');
  const enterRe = /^(?:ENTER|入場|入る)$/i;
  const short = (b.innerText || '').trim().length < opt.minChars;
  const named = /cookie|consent|gdpr|modal|popup|overlay/i;
  const inOverlay = el => {
    for (let e = el; e && e !== b; e = e.parentElement) {
      const cs = getComputedStyle(e);
      if (cs.position === 'fixed' || cs.position === 'sticky'
          || e.matches('[role=dialog],[aria-modal=true],dialog[open]')
          || named.test((e.id || '') + ' ' + (typeof e.className === 'string' ? e.className : ''))) return true;
    }
    return false;
  };
  let n = 0;
  for (const el of document.querySelectorAll('button,a,[role=button],input[type=button],input[type=submit]')) {
    const t = (el.innerText || el.value || el.getAttribute('aria-label') || '').replace(/\s+/g, ' ').trim();
    if (!t || t.length > 20 || !re.test(t)) continue;
    const r = el.getBoundingClientRect();
    if (r.width === 0 || r.height === 0) continue;
    if (!inOverlay(el) && !(short && enterRe.test(t))) continue;
    el.setAttribute(M, String(n));
    el.removeAttribute('target');
    if (++n >= opt.max) break;
  }
  return n;
}"""

# ③ 오버레이 강제 제거 (CSS가 살아 있을 때). 페이지 텍스트 절반 이상을 품은 요소는
#    fullpage류 레이아웃의 본문 컨테이너일 수 있어 지우지 않는다.
OVERLAY_JS = r"""(opt) => {
  const b = document.body;
  if (!b) return 0;
  const vw = innerWidth, vh = innerHeight;
  const named = /cookie|consent|gdpr|modal|popup|overlay|banner/i;
  const bodyLen = (b.innerText || '').length || 1;
  let removed = 0;
  for (const el of [...b.querySelectorAll('*')]) {
    if (!el.isConnected) continue;
    if (el.shadowRoot) {
      const fixed = [...el.shadowRoot.querySelectorAll('*')].some(c => getComputedStyle(c).position === 'fixed');
      if (fixed) { el.remove(); removed++; continue; }
    }
    const cs = getComputedStyle(el);
    const dialog = el.matches('[role=dialog],[aria-modal=true],dialog[open]');
    if (!dialog && cs.position !== 'fixed' && cs.position !== 'sticky') continue;
    if (cs.display === 'none' || cs.visibility === 'hidden') continue;
    const r = el.getBoundingClientRect();
    const w = Math.max(0, Math.min(r.right, vw) - Math.max(r.left, 0));
    const h = Math.max(0, Math.min(r.bottom, vh) - Math.max(r.top, 0));
    const cover = (w * h) / (vw * vh);
    const z = parseInt(cs.zIndex, 10) || 0;
    const isNamed = named.test((el.id || '') + ' ' + (typeof el.className === 'string' ? el.className : ''));
    if (!(dialog || cover >= opt.cover || z > opt.zindex || isNamed)) continue;
    if ((el.innerText || '').length > bodyLen * 0.5) continue;
    el.remove();
    removed++;
  }
  for (const e of [document.documentElement, b]) {
    e.style.overflow = 'auto';
    if (getComputedStyle(e).position === 'fixed') e.style.position = 'static';
  }
  return removed;
}"""

# AI 후보 수집 + data-nodam-cand 표시 (site.md §9). 클릭은 코드가 이 표시로 한다.
CANDIDATES_JS = r"""(opt) => {
  const M = 'data-nodam-cand';
  document.querySelectorAll('[' + M + ']').forEach(e => e.removeAttribute(M));
  const b = document.body;
  if (!b) return [];
  const shown = el => {
    const r = el.getBoundingClientRect(), cs = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && cs.visibility !== 'hidden' && cs.display !== 'none';
  };
  const isOv = el => getComputedStyle(el).position === 'fixed' || el.matches('[role=dialog],[aria-modal=true],dialog[open]');
  let roots = [b];
  if (opt.mode === 'overlay') {
    const ov = [...b.querySelectorAll('*')].filter(e => isOv(e) && shown(e));
    if (ov.length) roots = ov;
  }
  const SEL = 'a, button, [role=button], [role=menuitem], [onclick], input[type=submit], input[type=button]';
  const seen = new Set(), list = [];
  const push = el => { if (!seen.has(el)) { seen.add(el); list.push(el); } };
  for (const r of roots) {
    r.querySelectorAll(SEL).forEach(push);
    if (opt.mode === 'overlay') continue;
    for (const el of r.querySelectorAll('div,span,li,img,p')) {
      if (seen.has(el) || el.closest(SEL)) continue;
      if (getComputedStyle(el).cursor !== 'pointer') continue;
      const p = el.parentElement;
      if (p && getComputedStyle(p).cursor === 'pointer') continue;  // 상속된 pointer는 부모만
      push(el);
    }
  }
  const out = [];
  for (const el of list) {
    const tag = el.tagName.toLowerCase();
    const rawHref = tag === 'a' ? (el.getAttribute('href') || '').trim() : '';
    // sub에서 링크는 클릭하지 않고 URL로 바로 여므로 숨은 메뉴(햄버거) 링크도 받는다.
    if (!shown(el) && !(opt.mode === 'sub' && rawHref)) continue;
    let text = (el.innerText || el.value || el.textContent || '').replace(/\s+/g, ' ').trim();
    if (!text) { const img = el.querySelector('img[alt]'); text = (img && img.getAttribute('alt')) || ''; }
    const label = (el.getAttribute('aria-label') || el.getAttribute('title')
                   || (tag === 'img' ? el.getAttribute('alt') : '') || '').trim();
    if (!text && !label) continue;
    const nav = el.closest('nav,header,[role=navigation]') ? 0 : 1;
    out.push({ el, tag, text: text.slice(0, 40), label: label.slice(0, 40),
               href: rawHref ? el.href : '', rawHref, nav });
  }
  if (opt.mode === 'sub') out.sort((x, y) => x.nav - y.nav);   // 메뉴 영역 우선 (안정 정렬)
  return out.slice(0, opt.limit).map((c, i) => {
    c.el.setAttribute(M, String(i));
    c.el.removeAttribute('target');
    return { i, tag: c.tag, text: c.text, label: c.label, href: c.href, rawHref: c.rawHref };
  });
}"""

# §6 정리·추출. A(숨김 표시)만 라이브 DOM에서 하고 나머지는 body 사본에서 한다
# → 라이브 DOM이 남아 있어 추출 뒤에도 후보 클릭이 가능하다.
# 출력이 텍스트라 C(속성 제거)는 텍스트 변환 단계(F)에서 자연히 처리된다.
EXTRACT_JS = r"""(opt) => {
  const body = document.body;
  if (!body || body.tagName !== 'BODY') return null;
  const norm = s => (s || '').replace(/\s+/g, ' ').trim();
  const noiseI = new RegExp(opt.noiseI, 'i'), noiseCS = new RegExp(opt.noiseCS);
  const isNoise = s => noiseI.test(s) || noiseCS.test(s);
  const adToken = new RegExp(opt.adToken, 'i');
  const host = h => (h || '').toLowerCase().replace(/^www\./, '');
  const myHost = host(location.hostname);

  // 헤더 수집
  const meta = { title: norm(document.title) };
  const desc = document.querySelector('meta[name="description" i]');
  if (desc && desc.content) meta.description = norm(desc.content);
  for (const m of document.querySelectorAll('meta[property^="og:"]')) {
    const k = m.getAttribute('property');
    if (!/^og:(image|url)/.test(k) && m.content) meta[k] = norm(m.content);
  }

  // A. 숨김 요소 표시 (CSS가 살아 있을 때만 판별 가능)
  const HIDE = 'data-nodam-hide';
  for (const el of body.querySelectorAll('*')) {
    const cs = getComputedStyle(el);
    if (cs.display === 'none' || cs.visibility === 'hidden' || el.getAttribute('aria-hidden') === 'true')
      el.setAttribute(HIDE, '');
  }
  const root = body.cloneNode(true);
  body.querySelectorAll('[' + HIDE + ']').forEach(el => el.removeAttribute(HIDE));
  root.querySelectorAll('[' + HIDE + ']').forEach(el => el.remove());

  // ④ 광고 요소 (class·id가 남아 있을 때)
  root.querySelectorAll('ins.adsbygoogle, [id^="google_ads"]').forEach(el => el.remove());
  for (const el of [...root.querySelectorAll('*')]) {
    const toks = [...el.classList];
    if (el.id) toks.push(el.id);
    if (toks.some(t => adToken.test(t))) el.remove();
  }
  // ④ 외부 링크 위주 블록 (제휴 배너·SNS 위젯). 본문이 긴 블록은 링크 텍스트 비율로 보호.
  for (const el of [...root.querySelectorAll('div,ul,ol,section,table,p')].reverse()) {
    if (!root.contains(el)) continue;
    const as = [...el.querySelectorAll('a[href]')];
    if (as.length < 3) continue;
    let ext = 0, linkText = 0;
    for (const a of as) {
      linkText += norm(a.textContent).length;
      try {
        const u = new URL(a.getAttribute('href'), location.href);
        if (/^https?:$/.test(u.protocol) && host(u.hostname) !== myHost) ext++;
      } catch (e) {}
    }
    const total = norm(el.textContent).length;
    if (ext / as.length >= opt.extRatio && (total <= 20 || linkText / total >= 0.5)) el.remove();
  }

  // U3. 경로 표시(breadcrumb) — class·id·aria로 판별 (pankuzu·topicpath는 일본 사이트 관용명)
  root.querySelectorAll('[class*=breadcrumb i],[id*=breadcrumb i],[aria-label*=breadcrumb i],'
    + '[class*=pankuzu i],[id*=pankuzu i],[class*=topicpath i],[id*=topicpath i]').forEach(el => el.remove());
  // U1. 폼 블록: 입력 컨트롤만 지우면 라벨(チェックイン日·大人 1 등)이 남는다 → 컨트롤을 품은
  //     작은 블록(텍스트 200자 미만)을 통째로. body 전체를 감싼 <form>(ASP.NET)은 200자에서 멈춘다.
  for (const c of [...root.querySelectorAll('input:not([type=hidden]),select,textarea')]) {
    if (!root.contains(c)) continue;
    let blk = c;
    while (blk.parentElement && blk.parentElement !== root && norm(blk.parentElement.textContent).length < 200)
      blk = blk.parentElement;
    blk.remove();
  }

  // B. 노이즈 태그 + 이미지 → alt 텍스트
  root.querySelectorAll(opt.dropTags).forEach(el => el.remove());
  root.querySelectorAll('img').forEach(img => {
    const alt = norm(img.getAttribute('alt'));
    img.replaceWith(alt ? ' [img: ' + alt + '] ' : '');
  });

  // D. 섹션 노이즈: 제목(h1~h3)에 노이즈 키워드 → 같은 부모 안에서 다음 동급 이상 제목 전까지 제거
  for (const h of [...root.querySelectorAll('h1,h2,h3')]) {
    if (!root.contains(h) || !isNoise(norm(h.textContent))) continue;
    const lvl = +h.tagName[1];
    let head = h;   // 제목만 감싼 래퍼(<div><h2>NEWS</h2></div>)는 래퍼 단위로 본다
    while (head.parentElement && head.parentElement !== root && head.parentElement.children.length === 1)
      head = head.parentElement;
    const stop = n => /^H[1-3]$/.test(n.tagName)
      ? +n.tagName[1] <= lvl
      : [...n.querySelectorAll('h1,h2,h3')].some(x => +x.tagName[1] <= lvl);
    let n = head.nextElementSibling;
    while (n && !stop(n)) { const nx = n.nextElementSibling; n.remove(); n = nx; }
    head.remove();
  }

  // E·F. 텍스트화: 블록 경계에서 줄바꿈, 제목은 '# ', 표 칸은 ' | '
  const BLOCK = new Set(['ADDRESS', 'ARTICLE', 'BLOCKQUOTE', 'DD', 'DIV', 'DL', 'DT', 'FIGCAPTION', 'FIGURE',
    'FORM', 'FIELDSET', 'H1', 'H2', 'H3', 'H4', 'H5', 'H6', 'HR', 'LI', 'MAIN', 'OL', 'P', 'PRE', 'SECTION',
    'TABLE', 'TR', 'UL', 'CAPTION', 'SUMMARY', 'DETAILS']);
  // 화면 조각 줄 제거: U2 링크로만 된 짧은 줄(詳細を見る·もっと見る·메뉴 글자), U4 숫자·기호만
  // (슬라이더 번호, 지도 ＋/ー, 50m — 시각 15:00은 남김), U5 한 줄 전체가 이미지 alt(로고·배너)
  const SYMBOLS = /^[\d\s０-９.,、。/／\-–—~～+＋ー−×<>＜＞|・…※()（）\[\]]+$/;
  const SCALE = /^\d+\s*(m|km)$/i;
  const IMG_ONLY = /^(\[img: [^\]]*\]\s*)+$/;
  const out = [];
  let line = '', plain = 0;   // plain: 이 줄에서 링크 밖에 있던 글자 수
  const flush = () => {
    const t = norm(line).replace(/^\|\s*/, '');
    const linkOnly = plain === 0;
    line = ''; plain = 0;
    if (!t || /^#+$/.test(t)) return;
    const body = t.replace(/^#+\s*/, '');
    if (linkOnly && body.length <= 15) return;
    // 숫자·기호 줄은 6자 이하만 (슬라이더 번호·지도 ＋/ー). 전화번호(03-5708-0108)·시각(15:00)은 남긴다.
    if ((SYMBOLS.test(body) && body.length <= 6 && !/[:：]/.test(body)) || SCALE.test(body) || IMG_ONLY.test(body)) return;
    out.push(t);
  };
  const walk = (n, inA) => {
    if (n.nodeType === 3) { line += n.nodeValue; if (!inA) plain += norm(n.nodeValue).length; return; }
    if (n.nodeType !== 1) return;
    const tag = n.tagName;
    if (tag === 'BR') { flush(); return; }
    const block = BLOCK.has(tag);
    if (block) flush();
    if (/^H[1-6]$/.test(tag)) line += '#'.repeat(+tag[1]) + ' ';
    else if (tag === 'TD' || tag === 'TH') line += ' | ';
    // tel:·mailto: 링크는 내용(전화번호 등)이라 링크로 치지 않는다
    const nav = tag === 'A' && !/^\s*(tel|mailto):/i.test(n.getAttribute('href') || '');
    for (const c of n.childNodes) walk(c, inA || nav);
    if (block) flush();
  };
  walk(root, false);
  flush();
  return { meta, text: out.join('\n') };
}"""

SCROLL_JS = "() => window.scrollBy(0, window.innerHeight * 2)"
SCROLL_TOP_JS = "() => window.scrollTo(0, 0)"
CLICK_FALLBACK_JS = "(i) => { const e = document.querySelector('[data-nodam-cand=\"' + i + '\"]'); if (e) { e.click(); return true; } return false; }"


# --- 4. URL 규칙 (site.md §7) ---
def _host(url: str) -> str:
    try:
        h = urlsplit(url).hostname or ""
    except ValueError:
        return ""
    return h.lower().removeprefix("www.")


def _link_key(url: str) -> str:
    """중복 비교용 키: 호스트(www 무시) + 끝 / 제거한 경로 + 정렬한 쿼리. 앵커는 버린다."""
    try:
        p = urlsplit(url)
    except ValueError:
        return url
    q = urlencode(sorted(parse_qsl(p.query)))
    return f"{_host(url)}{p.path.rstrip('/') or '/'}" + (f"?{q}" if q else "")


def _scope_prefix(url: str) -> str:
    """경로 제한 기준. brand.jp/shop/shibuya(/) → /shop/shibuya/, 루트·generic 1단(/top/) → /"""
    path = urlsplit(url).path or "/"
    if not path.endswith("/"):
        head, _, last = path.rpartition("/")
        path = f"{head}/" if "." in last else f"{path}/"
    segs = [s for s in path.split("/") if s]
    if not segs or (len(segs) == 1 and segs[0].lower() in GENERIC_TOP_DIRS):
        return "/"
    return path


def _is_noise(s: str) -> bool:
    return bool(s) and bool(_NOISE_I.search(s) or _NOISE_CS.search(s))


def _uri_text(url: str) -> str:
    p = urlsplit(url)
    return unquote(p.path + (f"?{p.query}" if p.query else ""))


def _excluded(url: str, text: str, scope_url: str, hosts: set) -> bool:
    """§7 후보 제외 규칙. 키워드 매칭과는 별개."""
    try:
        p = urlsplit(url)
    except ValueError:
        return True
    if p.scheme not in ("http", "https") or _host(url) not in hosts:
        return True
    if FILE_EXT.search(p.path) or _link_key(url) == _link_key(scope_url):
        return True
    prefix = _scope_prefix(scope_url)
    if prefix != "/" and not (p.path or "/").startswith(prefix):
        return True
    uri = _uri_text(url)
    return _is_noise(text) or _is_noise(uri) or bool(_NOISE_URI_SEG.search(uri.lower()))


def _path_key(url: str) -> Optional[str]:
    """쿼리를 뺀 경로 키. 쿼리가 페이지를 구분하는 경우(사이트 루트, *.php, ?page_id=·?p=)는 None
    → 이 키로 묶지 않는다. 그 외 같은 경로의 쿼리 차이(floor-guide.html?area=7/8/9)는 같은 페이지의 탭으로 본다."""
    p = urlsplit(url)
    path = p.path.rstrip("/") or "/"
    keys = {k.lower() for k, _ in parse_qsl(p.query)}
    if not keys or path == "/" or path.endswith(".php") or keys & {"page_id", "p"}:
        return None
    return f"{_host(url)}{path}"


def select_subs(links: list, scope_url: str, hosts: set) -> list:
    """키워드에 걸린 링크를 문서 순서대로 최대 MAX_SUBPAGES개. AI가 꺼졌거나 실패했을 때의 대체 경로."""
    picked, seen, seen_path = [], {_link_key(scope_url)}, set()
    for ln in links:
        url, text = ln.get("href") or "", ln.get("text") or ""
        key = _link_key(url)
        if key in seen or _excluded(url, text, scope_url, hosts):
            continue
        pkey = _path_key(url)
        if pkey and pkey in seen_path:
            continue
        if SUB_KW.search(text) or SUB_KW.search(_uri_text(url)):
            seen.add(key)
            if pkey:
                seen_path.add(pkey)
            picked.append(url.split("#")[0])
            if len(picked) >= MAX_SUBPAGES:
                break
    return picked


def classify(status: Optional[int], diag: dict) -> str:
    """§8 판정. 처음 걸리는 것 하나 (no_sub는 sub 선택 후 따로 판정)."""
    if (status and status >= 400) or ERROR_TITLE.search(diag.get("title") or ""):
        return "error_page"
    if diag.get("frameset"):
        return "frameset"
    vis = diag.get("visibleLen", 0)
    hits = diag.get("centerHits", 0)
    # 스크롤 잠금은 본문을 내부 스크롤 컨테이너에 두는 정상 사이트도 걸려서, 중앙 덮임과 함께일 때만 본다.
    if ((diag.get("allLen", 0) >= MIN_CHARS and diag.get("hiddenRatio", 1) < HIDDEN_TEXT_RATIO)
            or hits >= 3 or diag.get("modalVisible")
            or (diag.get("scrollLocked") and hits >= 1)):
        return "overlay"
    if vis < MIN_CHARS and (
            diag.get("bodyChildren", 0) <= MIN_BODY_CHILDREN
            or diag.get("spaEmpty")
            or (diag.get("noscriptLen", 0) > 0 and vis < 50)
            or (vis < 100 and diag.get("links", 0) <= 2 and diag.get("imgs", 0) >= 1)):
        return "not_rendered"
    return "ok"


# --- 5. AI: 후보를 주고 번호를 고르게 한다 (site.md §9) ---
AI_PROMPT = """너는 웹페이지 조작 보조다. 아래는 일본/영어 웹사이트에서 클릭할 수 있는 요소 목록이다.
상황: {situation}
목표: {goal}
답은 JSON 한 줄만 출력한다. 설명 금지. 형식: {fmt}

장소: {name}
사이트: {url}
페이지 제목: {title}
후보:
{cands}
"""

AI_TASKS = {
    "overlay": ("팝업이나 동의 창이 본문을 가리고 있다.",
                "창을 닫거나 동의해서 본문이 보이게 할 요소 1개를 고른다. 없으면 null.",
                '{"click": 0} 또는 {"click": null}'),
    "not_rendered": ("본문이 나오지 않는다 (스플래시, 연령 확인, 언어 선택 등).",
                     "본문으로 들어가는 요소 1개를 고른다. 언어 선택이면 일본어. 없으면 null.",
                     '{"click": 3} 또는 {"click": null}'),
    "sub": ("이 장소 공식 사이트의 첫 화면이다. 장소 정보를 더 모으려고 열어 볼 하위 페이지를 고른다.",
            f"이 장소를 설명하는 페이지(소개·콘셉트·메뉴·요금·객실·시설·서비스·체험·이용 안내·접근·영업시간)를 "
            f"중요한 순서로 최대 {MAX_SUBPAGES}개 고른다. "
            "고르지 말 것: 공지·뉴스·보도자료·채용·회사 정보, 예약·로그인·회원, 다른 지점·다른 장소, "
            "다른 언어 버전, 같은 페이지의 탭·지도·경로 전환. 해당하는 것이 없으면 빈 배열.",
            '{"click": [2, 5]} 또는 {"click": []}'),
}


def parse_click(text: str, n: int, limit: int) -> Optional[list]:
    """AI 응답 → 후보 번호 리스트. 응답 형식이 깨지면 None(= AI 실패), 범위 밖 번호는 버린다."""
    m = re.search(r"\{.*?\}", text or "", re.S)
    if not m:
        return None
    try:
        v = json.loads(m.group(0)).get("click")
    except (ValueError, AttributeError):
        return None
    out = []
    for x in (v if isinstance(v, list) else [v]):
        if isinstance(x, int) and not isinstance(x, bool) and 0 <= x < n and x not in out:
            out.append(x)
    return out[:limit]


@dataclass
class CrawlResult:
    ok: bool
    raw: str
    reason: str = "ok"
    ai_calls: int = 0
    pages: int = 0
    trace: list = field(default_factory=list)   # /debug용: 판정·후보·AI 응답


@dataclass
class _Run:
    """1회 크롤 동안의 상태."""
    ai_calls: int = 0
    trace: list = field(default_factory=list)

    def can_ask(self) -> bool:
        return AI_ENABLED and self.ai_calls < AI_MAX_CALLS


# --- 6. 크롤러 ---
async def _route(route):
    req = route.request
    url = req.url
    if (req.resource_type in BLOCK_RESOURCE_TYPES or BLOCK_EXT.search(url)
            or any(h in url for h in AD_HOSTS)):
        await route.abort()
    else:
        await route.continue_()


async def _eval(frame, script: str, arg=None):
    """evaluate 실패(네비게이션으로 컨텍스트 파괴 등)는 None. 판정 재료가 빠질 뿐 건을 죽이지 않는다."""
    try:
        return await (frame.evaluate(script, arg) if arg is not None else frame.evaluate(script))
    except Exception as e:
        logger.debug(f"[eval] {type(e).__name__}: {e}")
        return None


class SiteCrawler:
    def __init__(self, gui: bool = False):
        self.gui = gui
        self.pw = None
        self.browser = None

    # 브라우저는 1개를 띄워 두고 재사용, 장소마다 context만 새로 만든다.
    async def start(self):
        if not self.pw:
            self.pw = await async_playwright().start()
        if self.browser:
            try:
                await self.browser.close()
            except Exception:
                pass
        self.browser = await self.pw.chromium.launch(headless=not self.gui)
        if self.gui:
            # launch()는 창을 만들지 않고, 크롤 context는 건마다 닫힌다 → 대기 중엔 창이 안 보인다.
            # GUI 모드에선 대기용 창을 하나 띄워 둔다 (browser.close() 때 같이 닫힘).
            idle = await (await self.browser.new_context()).new_page()
            await idle.set_content("<title>siteService</title><p>siteService GUI 대기 중 — 크롤 시 새 창이 열립니다.</p>")
        logger.info(f"[Browser] launched (GUI={self.gui}, headless={not self.gui})")

    async def stop(self):
        try:
            if self.browser:
                await self.browser.close()
            if self.pw:
                await self.pw.stop()
        except Exception:
            pass
        self.browser = self.pw = None

    def browser_up(self) -> bool:
        return bool(self.browser and self.browser.is_connected())

    async def _ensure_browser(self):
        if not self.browser_up():
            await self.start()

    # --- 단계 1: 로드 ---
    async def _settle(self, page):
        try:
            await page.wait_for_load_state("domcontentloaded", timeout=GOTO_TIMEOUT)
        except Exception:
            pass
        try:
            await page.wait_for_load_state("networkidle", timeout=IDLE_WAIT)
        except Exception:
            pass  # networkidle은 시간이 넘어도 진행

    async def _scroll(self, frame):
        """지연 로딩 유도: 2~3회 나눠 끝까지 → 맨 위로."""
        for _ in range(3):
            if await _eval(frame, SCROLL_JS) is None and frame.is_detached():
                return
            await asyncio.sleep(0.3)
        await _eval(frame, SCROLL_TOP_JS)

    @staticmethod
    def _targets(page, diag: dict) -> list:
        """frameset이면 같은 사이트의 frame들, 아니면 main frame 하나."""
        if not diag.get("frameset"):
            return [page.main_frame]
        hosts = {_host(page.url)}
        return [f for f in page.frames
                if f is not page.main_frame and f.url.startswith("http") and _host(f.url) in hosts]

    # --- 단계 2: 팝업·광고 ---
    async def _dismiss(self, page, frame):
        for sel in CMP_SELECTORS:                                   # ① 알려진 동의 배너
            try:
                loc = frame.locator(sel).first
                if await loc.is_visible():
                    await loc.click(timeout=500)
            except Exception:
                pass
        n = await _eval(frame, CONSENT_JS, {"re": CONSENT_RE, "minChars": MIN_CHARS, "max": 3}) or 0
        for i in range(n):                                          # ② 텍스트로 찾은 버튼
            try:
                await frame.click(f'[data-nodam-btn="{i}"]', timeout=500)
            except Exception:
                pass
        if n:
            await self._settle(page)
        await _eval(frame, OVERLAY_JS, {"cover": OVERLAY_COVER, "zindex": OVERLAY_ZINDEX})   # ③ 강제 제거

    async def _prepare(self, page, hops: int = 0):
        """현재 페이지 기준: meta refresh 추적 → 링크 수집(정리 전) → 2단계 → 판정 재료.

        링크는 ③보다 먼저 모은다 — 고정 헤더(fixed)의 메뉴 링크가 ③에서 지워지기 때문.
        """
        await self._settle(page)
        diag = await _eval(page.main_frame, DIAG_JS) or {}
        refresh = diag.get("refresh")
        if refresh and hops < 2 and _link_key(refresh) != _link_key(page.url):
            logger.info(f"[site] meta refresh → {refresh}")
            await page.goto(refresh, wait_until="domcontentloaded", timeout=GOTO_TIMEOUT)
            return await self._prepare(page, hops + 1)
        targets = self._targets(page, diag)
        links = []
        for t in targets:
            await self._scroll(t)
            links += await _eval(t, LINKS_JS) or []
        for t in targets:
            await self._dismiss(page, t)
        if not diag.get("frameset"):
            diag = await _eval(page.main_frame, DIAG_JS) or diag   # ③ 이후 재측정
        return targets, links, diag

    # --- 단계 3: 정리·추출 ---
    async def _extract(self, targets: list):
        """→ (meta, text). frameset은 frame들을 main 본문 하나로 합친다.
        JSON-LD는 넣지 않는다 — 실측에서 대부분 WebSite·Breadcrumb 같은 사이트 구조 정보였다."""
        opt = {"noiseI": NOISE_KW_I, "noiseCS": NOISE_KW_CS, "adToken": AD_TOKEN,
               "extRatio": EXTERNAL_LINK_RATIO, "dropTags": DROP_TAGS}
        meta, texts = {}, []
        for t in targets:
            r = await _eval(t, EXTRACT_JS, opt)
            if not r:
                continue
            if not meta.get("title"):
                meta = r.get("meta") or {}
            if r.get("text"):
                texts.append(r["text"])
        return meta, "\n".join(texts)

    async def _open_extract(self, page, url: str) -> Optional[str]:
        """sub 페이지: 1→2→3. sub에서 sub는 뽑지 않는다(링크는 버림)."""
        resp = await page.goto(url, wait_until="domcontentloaded", timeout=GOTO_TIMEOUT)
        if resp and resp.status >= 400:
            logger.info(f"[site] sub skip (HTTP {resp.status}): {url}")
            return None
        targets, _, _ = await self._prepare(page)
        _, text = await self._extract(targets)
        return text

    # --- AI ---
    async def _candidates(self, page, mode: str, scope_url: str, hosts: set, links: list = None) -> list:
        """AI 후보. sub 모드의 링크는 ③(오버레이 제거) **전에** 모은 links로 만든다 —
        고정(fixed) 헤더의 메뉴 링크가 ③에서 지워져 라이브 DOM에는 없기 때문.
        라이브 DOM(CANDIDATES_JS)에서는 href 없는 클릭 요소(JS 메뉴)만 받는다."""
        raw = await _eval(page.main_frame, CANDIDATES_JS, {"mode": mode, "limit": 200}) or []
        if mode != "sub":
            return [{**c, "kind": "click"} for c in raw][:AI_MAX_CANDIDATES]

        out, by_key, seen_path = [], {}, set()
        for ln in links or []:
            url, text = ln.get("href") or "", (ln.get("text") or "")[:40]
            if _excluded(url, text, scope_url, hosts):
                continue
            key, pkey = _link_key(url), _path_key(url)
            if key in by_key:   # 같은 링크가 여러 번(READ MORE / 客室) → 다른 글자를 label로 합쳐 뜻을 살린다
                c = by_key[key]
                if text and text != c["text"] and text not in c["label"]:
                    c["label"] = f'{c["label"]} / {text}'.strip(" /")[:60]
                continue
            if pkey and pkey in seen_path:
                continue
            if pkey:
                seen_path.add(pkey)
            c = {"i": None, "tag": "a", "text": text, "label": "", "href": url, "kind": "link"}
            by_key[key] = c
            out.append(c)
        for c in raw:   # href 없는 클릭 요소만 (링크는 위에서 처리)
            rh = c.get("rawHref") or ""
            if rh and not rh.startswith("#") and not rh.lower().startswith("javascript:"):
                continue
            t = c["text"] or c["label"]
            if _is_noise(t) or re.fullmatch(r"[\d\s.,/／\-–~～+＋ー<>＜＞|・…]+|prev|next|page top", t, re.I):
                continue   # 슬라이더 번호·이전/다음 버튼은 하위 페이지가 아니다
            out.append({**c, "kind": "click"})
        return out[:AI_MAX_CANDIDATES]

    async def _ask(self, run: _Run, reason: str, url: str, title: str, cands: list, name: str = ""):
        """→ (picks, ok). ok=False면 호출·응답 형식 실패 — 호출부가 대체 경로를 탄다."""
        lines = []
        for k, c in enumerate(cands):
            s = f'[{k}] {c["tag"]} "{c["text"]}"'
            if c["label"] and c["label"] != c["text"]:
                s += f' ({c["label"]})'
            if c["kind"] == "link":
                s += f" → {_uri_text(c['href'])}"
            lines.append(s)
        situation, goal, fmt = AI_TASKS[reason]
        prompt = AI_PROMPT.format(situation=situation, goal=goal, fmt=fmt, name=name or "(미상)",
                                  url=url, title=title, cands="\n".join(lines))
        run.ai_calls += 1
        res = await llm_cli.run_async(prompt, agentic=False, timeout=AI_TIMEOUT, model=AI_MODEL or None)
        reply = res.stdout.strip() if res.ok else ""
        if not res.ok:
            logger.error(f"[site-ai] {reason} 호출 실패: {res.error or res.stderr.strip()[:300]}")
        picks = parse_click(reply, len(cands), MAX_SUBPAGES if reason == "sub" else 1)
        ok = picks is not None
        picks = picks or []
        logger.info(f"[site-ai] {reason} 후보 {len(cands)}개 → {picks if ok else '응답 실패'} ({res.duration:.1f}s)")
        run.trace.append({"step": "ai", "reason": reason, "candidates": lines,
                          "reply": reply[:500], "picked": picks, "ok": ok})
        return picks, ok

    async def _click(self, frame, i: int) -> bool:
        try:
            await frame.click(f'[data-nodam-cand="{i}"]', timeout=3000)
            return True
        except Exception:
            return bool(await _eval(frame, CLICK_FALLBACK_JS, i))   # 가려진 요소 등은 JS click

    # --- 한 건 ---
    async def crawl(self, url: str, name: str = "") -> CrawlResult:
        await self._ensure_browser()
        ctx = await self.browser.new_context(
            user_agent=UA, locale="ja-JP", viewport={"width": 1280, "height": 900},
            extra_http_headers={"Accept-Language": "ja,en;q=0.8"},
            ignore_https_errors=True,   # 인증서가 깨진 구형 사이트가 많다
        )
        await ctx.route("**/*", _route)
        page = await ctx.new_page()
        run = _Run()
        try:
            return await self._crawl(page, url, run, name)
        finally:
            await ctx.close()

    async def _crawl(self, page, url: str, run: _Run, name: str = "") -> CrawlResult:
        resp = await page.goto(url, wait_until="domcontentloaded", timeout=GOTO_TIMEOUT)
        status = resp.status if resp else None
        targets, links, diag = await self._prepare(page)
        reason = first = classify(status, diag)
        run.trace.append({"step": "diag", "url": page.url, "status": status, "reason": reason, "diag": diag})

        if reason == "error_page":
            return CrawlResult(False, f"STATUS: FAIL - error_page (HTTP {status})", reason, run.ai_calls, 0, run.trace)

        hosts = {_host(url), _host(page.url)}   # 리다이렉트로 도메인이 바뀐 경우까지 같은 사이트

        # 2·3: 오버레이 / 미렌더 → AI가 고른 요소를 클릭하고 다시 판정
        if reason == "not_rendered":
            await page.wait_for_timeout(3000)   # 느린 SPA는 기다리면 풀린다 — AI 전에 한 번
            targets, more, diag = await self._prepare(page)
            links += more
            reason = classify(None, diag)
        while reason in ("overlay", "not_rendered") and run.can_ask():
            cands = await self._candidates(page, reason, page.url, hosts)
            if not cands:
                break
            picks, _ = await self._ask(run, reason, page.url, diag.get("title", ""), cands, name)
            if not picks or not await self._click(page.main_frame, cands[picks[0]]["i"]):
                break
            await asyncio.sleep(1.0)
            targets, more, diag = await self._prepare(page)
            links += more
            hosts.add(_host(page.url))
            reason = classify(None, diag)
            run.trace.append({"step": "diag", "url": page.url, "reason": reason, "diag": diag})

        # 4: sub uri — AI가 링크 목록을 보고 고른다. AI가 꺼졌거나 실패하면 키워드 규칙(select_subs).
        #    AI가 빈 배열을 주면 한 페이지짜리 사이트로 보고 main만 쓴다.
        #    (frameset은 main frame에 후보가 없어 키워드 규칙으로 간다)
        scope_url = page.url
        kw_subs = select_subs(links, scope_url, hosts)
        if not kw_subs and not diag.get("frameset") and first == "ok":
            first = "no_sub"   # 기록용: 키워드로는 못 찾은 사이트
        subs, clicks, ai_ok = [], [], False
        if not diag.get("frameset") and run.can_ask():
            cands = await self._candidates(page, "sub", scope_url, hosts, links)
            if cands:
                picks, ai_ok = await self._ask(run, "sub", page.url, diag.get("title", ""), cands, name)
                for k in picks:
                    c = cands[k]
                    if c["kind"] == "link":
                        subs.append(c["href"].split("#")[0])
                    else:
                        clicks.append(c)
        if not ai_ok:
            subs = kw_subs

        # 3: main 정리·추출 (라이브 DOM은 보존되므로 이후 후보 클릭 가능)
        meta, main_text = await self._extract(targets)
        if not meta.get("title"):
            meta["title"] = diag.get("title", "")
        pages = [(page.url, main_text)]

        # AI가 고른 클릭 요소: 클릭 → URL이 바뀌면 새 페이지, 그대로면 바뀐 DOM을 sub로
        for n, c in enumerate(clicks):
            try:
                if n > 0:   # 이전 클릭으로 떠났으니 main으로 돌아와 후보를 다시 표시하고 같은 요소를 찾는다
                    await page.goto(scope_url, wait_until="domcontentloaded", timeout=GOTO_TIMEOUT)
                    await self._settle(page)
                    await self._dismiss(page, page.main_frame)
                    again = await _eval(page.main_frame, CANDIDATES_JS, {"mode": "sub", "limit": 200}) or []
                    same = next((a for a in again if (a["tag"], a["text"], a["label"]) == (c["tag"], c["text"], c["label"])), None)
                    if not same:
                        logger.info(f"[site] 클릭 후보 재발견 실패: {c['text']}")
                        continue
                    c = {**c, "i": same["i"]}
                before = page.url
                if not await self._click(page.main_frame, c["i"]):
                    continue
                await asyncio.sleep(1.0)
                moved = _link_key(page.url) != _link_key(before)
                if moved:
                    tg, _, _ = await self._prepare(page)
                else:
                    tg = [page.main_frame]
                _, text = await self._extract(tg)
                pages.append((page.url if moved else f"{before} [click: {c['text'] or c['label']}]", text))
            except Exception as e:
                logger.info(f"[site] 클릭 sub 실패 ({c['text']}): {type(e).__name__}: {e}")

        # sub 페이지: 1→2→3. 하나가 실패해도 건너뛴다.
        for sub in subs:
            try:
                text = await self._open_extract(page, sub)
                if text:
                    pages.append((page.url, text))
            except Exception as e:
                logger.info(f"[site] sub 실패 {sub}: {type(e).__name__}: {e}")

        raw, body_len, n_pages = compose(meta, pages)
        if body_len < MIN_CHARS:
            return CrawlResult(False, f"STATUS: FAIL - {first} (len={body_len})", first, run.ai_calls, n_pages, run.trace)
        return CrawlResult(True, raw, first, run.ai_calls, n_pages, run.trace)


def compose(meta: dict, pages: list):
    """§10 raw_data 형식. 앞 페이지에 나온 줄(공통 문구)은 뒤 페이지에서 뺀다.
    같은 페이지 안에서는 30자 이상 긴 줄의 반복(플랜마다 붙는 예약 규정 등)만 뺀다.
    짧은 반복(가격·시간)은 항목마다 의미가 있어 둔다.
    → (raw, 본문 길이 합, 실린 페이지 수)
    """
    seen, parts, body_len = set(), [], 0
    for url, text in pages:
        lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
        kept, here = [], set()
        for ln in lines:
            if ln in seen or (len(ln) >= 30 and ln in here):
                continue
            here.add(ln)
            kept.append(ln)
        seen.update(lines)
        body = "\n".join(kept)[:MAX_PAGE_CHARS]
        if body:
            parts.append(f"=== {url} ===\n{body}")
            body_len += len(body)
    head = ["=== META ==="] + [f"{k}: {v}" for k, v in meta.items() if v]
    raw = "\n".join(head + parts)[:MAX_TOTAL_CHARS]
    return raw, body_len, len(parts)


# --- 7. FastAPI App Setup ---
service = SiteCrawler(gui=False)


@asynccontextmanager
async def lifespan(app: FastAPI):
    if AI_ENABLED:
        llm_cli.check()  # AI 개입용 CLI가 PATH에 있는지 기동 시 1회 확인
    try:
        await service.start()
    except Exception as e:
        logger.error(f"[Startup] 브라우저 실행 실패: {e}")
    yield
    await service.stop()


app = FastAPI(title="Site Crawling Service", lifespan=lifespan)


async def _crawl_with_retry(url: str, retry: int, name: str = "") -> CrawlResult:
    """예외(타임아웃·브라우저 오류)일 때만 retry 횟수 안에서 다시 시도한다."""
    attempts = max(1, retry)
    for attempt in range(1, attempts + 1):
        start = time.time()
        try:
            r = await service.crawl(url, name)
            logger.info(f"[site] {'success' if r.ok else 'fail'} reason={r.reason} ai={r.ai_calls} "
                        f"pages={r.pages} len={len(r.raw)} ({time.time() - start:.1f}s) {url}")
            return r
        except Exception as e:
            logger.error(f"[site] exception {attempt}/{attempts} ({time.time() - start:.1f}s) {url}: {type(e).__name__}: {e}")
            if attempt == attempts:
                return CrawlResult(False, f"STATUS: FAIL - exception: {type(e).__name__}: {e}"[:1000], "exception")
    raise AssertionError("unreachable")


@app.post("/")
async def crawl_one(region: str = DEFAULT_REGION, retry: int = DEFAULT_RETRY):
    """다음 대상을 찾아 1건 크롤링합니다. (통일 계약)

    입력: region, retry(총 시도 횟수)
    출력: {status: done|success|fail|skipped, place_id, site_name, display_name, length, reason, ai_calls, pages}
    URL 없으면 skipped(fail 기록).
    """
    place = repo.findNextPlace(region, SOURCE_NAME)  # site=이름 미사용(webSiteUri). 언어는 crawl-site.lang

    if not place:
        logger.info(f"[Task] No more places to crawl in {region}")
        return {"status": "done", "message": "No more places"}

    place_id = place['id']
    display_name = place['displayName']
    url = place.get('webSiteUri')

    if not url or url.lower() == 'none' or url == '':
        logger.info(f"[Task] Skipping place_id {place_id} (No URL)")
        repo.saveCrawlData(region, place_id, SOURCE_NAME, False, "No URL")
        return {"status": "skipped", "place_id": place_id, "site_name": SOURCE_NAME,
                "display_name": display_name, "length": 0}

    r = await _crawl_with_retry(url, retry, display_name or "")
    repo.saveCrawlData(region, place_id, SOURCE_NAME, r.ok, r.raw or "")

    return {"status": "success" if r.ok else "fail", "place_id": place_id,
            "site_name": SOURCE_NAME, "display_name": display_name, "length": len(r.raw or ""),
            "reason": r.reason, "ai_calls": r.ai_calls, "pages": r.pages}


@app.post("/debug")
async def debug_one(url: str, retry: int = 1, name: str = ""):
    """DB 저장 없이 URL 1개 처리 → raw_data·reason·판정 재료·AI 후보/응답 반환 (튜닝용)."""
    r = await _crawl_with_retry(url, retry, name)
    return {"ok": r.ok, "reason": r.reason, "ai_calls": r.ai_calls, "pages": r.pages,
            "length": len(r.raw), "raw": r.raw, "trace": r.trace}


@app.post("/restart")
async def restart_browser(gui: bool = None):
    """브라우저를 GUI/headless로 다시 띄웁니다. (crawl.py /gui/{site_name} 프록시가 호출)"""
    if gui is not None:
        service.gui = gui
    logger.info(f"[Control] Restarting browser. GUI Mode: {service.gui}")
    await service.start()
    return {"message": "Browser restarted", "gui": service.gui}


@app.get("/status")
def get_status():
    return {
        "service": "site-service",
        "port": SITE_SERVICE_PORT,
        "gui_mode": service.gui,
        "ai_enabled": AI_ENABLED,
        "browser_up": service.browser_up(),
    }


# --- 8. Main Entry Point ---
if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Site Crawling Service (Playwright)")
    parser.add_argument("--gui", action="store_true", help="Show browser GUI (Playwright)")
    args = parser.parse_args()

    service.gui = args.gui
    logger.info(f"Starting SiteService on port {SITE_SERVICE_PORT}...")
    uvicorn.run(app, host="0.0.0.0", port=SITE_SERVICE_PORT)
