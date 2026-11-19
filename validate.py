"""Validation Service (validate.md)

크롤 결과가 그 장소가 맞는지 Google 앵커로 **다층 검증**한다.
신호: 전화 · 역/랜드마크 · 위치(주소 일치 강도) · 리뷰 명사 겹침(고유/일반 분리)
      · 임베딩 유사도(옵션이지만 켜면 항상 가산) (+최후 옵션: LLM YES/NO 판정)
- 사이트 내부: raw_data를 글 단위로 쪼개 점수 → 유력 글만 남김(crawl-validate.raw_data)
- place: 유명도 점수(score / score_top3)가 하한 미만이면 버림(low_score)

**버림·유명도 판정은 전부 이 파일이 소유한다.** google.py는 Google API 응답을 적재만 하고
어떤 장소도 거르지 않으며, 위치 신호 배점(_LOC_W)도 여기서 매긴다 →
튜닝값을 바꿔도 재적재가 필요 없다.

계약: POST /?region= → 검증 대기 1건 처리 (drain 계약).
"""
import os
import re
import math
import json
import logging
import threading
import unicodedata
from html import unescape as _unescape
from collections import Counter
from typing import Optional

from fastapi import FastAPI, Body
import uvicorn

import repo
# LLM CLI 어댑터 — 어떤 CLI를 쓰는지는 .env의 LLM_PROVIDER가 정한다 (llm_cli.py 참고).
import llm_cli

# --- Configuration (.env) ---
PORT = int(os.getenv("VALIDATE_PORT", "8109"))
DEFAULT_REGION = os.getenv("REGION_CODE", "jp-tokyo")

# 튜닝 상수 (validate.md §6)
ARTICLE_KEEP_THRESHOLD = int(os.getenv("VALIDATE_KEEP_THRESHOLD", "40"))  # 글 채택 최소 점수
ARTICLE_DELIM = "\n\n---\n\n"
# 채택하려면 **서로 다른 신호가 이 개수 이상** 발화해야 한다(점수 하한과 별개의 조건).
#   신호 단위: phone / station / loc / noun / embed  ← noun은 고유+일반을 합쳐 1개로 센다.
# 점수만으로 거르면 배점이 큰 신호 하나가 단독으로 임계를 넘겨버린다. 실제로 교체 전에는
# 통과 글의 84%가 지역 토큰 하나로 통과했다. 배점을 임계 아래로 낮추는 것만으로도 막을 수
# 있지만, 그러면 강한 신호(전화·주소)까지 같이 눌러야 해서 신호 간 서열이 뭉개진다.
# 개수 조건을 따로 두면 배점은 변별력에 맞게 유지하면서 단독 통과만 막을 수 있다.
MIN_SIGNALS = int(os.getenv("VALIDATE_MIN_SIGNALS", "2"))
# 신호 배점(실측 변별비: phone 13.0 / station 3.1)
W_PHONE = int(os.getenv("VALIDATE_W_PHONE", "50"))
W_STATION = int(os.getenv("VALIDATE_W_STATION", "14"))

# 통합 유명도 점수 2종. 공통항(고정) = A·rating + B·log10(1+userRatingCount).
#   블로그 항만 방식이 다르며, 둘 다 크롤 사이트 수를 늘려도 부풀지 않는다(사이트 수 독립).
#   방법4 score_top3: 통과 블로그 conf 중 상위 M개만 합 → 사이트 수 늘려도 상한 고정.
#   방법7 score(대표): W_COUNT·K + W_SUM·Σconf (K=통과 사이트 수). "몇 개가 인정했나 + 품질".
# 부분 커버리지(N개 중 K개만 통과)를 감점하지 않는다 — 안 맞는 사이트는 중립.
# **rating은 점수에서 뺐다.** 평점은 품질이지 유명도가 아니다 — 오다큐백화점(3.7, 평점수
# 7,959)이 어느 4.7짜리 소형 호텔(평점수 95)보다 훨씬 유명한데, `10·rating`은 반대로 10점을
# 준다. 실측에서 이 항은 26~47점(폭 21)을 차지하면서 하위권 순위를 평점 0.1 차이로 뒤집고
# 있었다. 이제 `VALIDATE_MIN_RATING` 게이트로만 쓴다.
# `log10` 계수는 15 → 40으로 올렸다. 평점수 27~12,802(475배)이 15·log10에서는 22~63점
# (폭 41)으로 뭉개져, 유명도의 가장 직접적인 신호가 가장 약하게 반영되고 있었다.
SCORE_W_REVIEWS = float(os.getenv("SCORE_W_REVIEWS", "40"))
SCORE_TOP3_M = int(os.getenv("SCORE_TOP3_M", "3"))           # 방법4: 상위 M개
SCORE_W_TOP3 = float(os.getenv("SCORE_W_TOP3", "0.25"))      # 방법4: 상위합 계수
SCORE_W_COUNT = float(os.getenv("SCORE_W_COUNT", "6"))       # 방법7(score): 통과 사이트 수 가점
SCORE_W_SUM = float(os.getenv("SCORE_W_SUM", "0.08"))        # 방법7(score): 통과 conf 합 계수
# ---- 버림 게이트 ----
# 점수 하한 하나로 거르지 않고 조건을 나눈다. `google-discard.reason`이 갈려야 어느 조건이
# 얼마나 버리는지 보이고, 그게 임계 튜닝의 근거가 된다(예전엔 전부 low_score 하나였다).
MIN_RATING = float(os.getenv("VALIDATE_MIN_RATING", "3.5"))      # 품질 하한 → low_rating
MIN_URC = int(os.getenv("VALIDATE_MIN_URC", "1000"))             # 유명도 하한 → few_ratings
MIN_BLOG_K = int(os.getenv("VALIDATE_MIN_BLOG_K", "1"))          # 외부 언급 최소 → no_mention
MIN_SCORE = float(os.getenv("VALIDATE_MIN_SCORE", "120"))
MIN_SCORE_TOP3 = float(os.getenv("VALIDATE_MIN_SCORE_TOP3", "120"))
# google 리뷰(본문) 개수 하한 — 이 개수 미만이면 버린다(5면 5개부터 통과).
# **앵커를 만들기 전에** 자른다: 리뷰가 앵커의 핵심 재료(ref_text/ref_proper/ref_common/stations/_ref_vec)라
# 리뷰가 없으면 앵커를 만들어도 검증 신호가 전부 0이 되기 때문.
#   세는 대상은 **본문이 있는 리뷰 수**다. user_rating_count(총 평점 수)는 별점만 준 것도 포함해서
#   앵커 재료의 양을 나타내지 못한다(평점 50개인데 본문 0건일 수 있음).
#   ⚠️ Google API가 reviews를 **최대 5건**만 주므로 실질 상한은 5다. 5를 넘겨 설정하면 전부 탈락한다.
MIN_REVIEW_COUNT = min(int(os.getenv("VALIDATE_MIN_REVIEW_COUNT", "5")), 5)
# 블로그(외부 화제성) 소스 = crawl-site 중 site 제외. google_review도 제외(정답 지문이라 신호 아님).
_NON_BLOG = {"site", "google_review"}

# 옵션 tier
EMBED_ENABLED = os.getenv("VALIDATE_EMBED", "0") == "1"
EMBED_MODEL = os.getenv("VALIDATE_EMBED_MODEL", "intfloat/multilingual-e5-small")
# 유사도 → 점수 티어. **이 모델의 유사도는 좁은 구간에 몰려 있다** — 실측(진짜 1,737쌍 /
# 무관한 place 5,211쌍)에서 평균이 0.837 대 0.818로 겨우 0.019 차이였다. 그래서 임계를
# 낮게 잡으면 아무 글에나 점수를 준다:
#     0.73 → 진짜 99.8% / 가짜 99.6% (변별비 1.00, 완전 무작위)
#     0.78 → 95.0% / 91.6% (1.04)      0.83 → 60.0% / 32.5% (1.85)
#     0.86 →  ~24% /  ~5%  (4.8)       0.88 →  7.9% /  0.5% (15.3)
#     0.90 →  1.7% /  0.1% (30.0)
# 예전 티어(0.88/0.83/0.78/0.73)는 `규칙 점수 < 임계`일 때만 붙어서 하위 티어의 무작위성이
# 가려져 있었다. 항상 가산하도록 바꾸면서 0.86 미만을 전부 잘라냈다.
_EMBED_TIERS = (
    (float(os.getenv("VALIDATE_EMBED_SIM_HI", "0.90")), int(os.getenv("VALIDATE_EMBED_PT_HI", "30"))),
    (float(os.getenv("VALIDATE_EMBED_SIM_MID", "0.88")), int(os.getenv("VALIDATE_EMBED_PT_MID", "16"))),
    (float(os.getenv("VALIDATE_EMBED_SIM_LO", "0.86")), int(os.getenv("VALIDATE_EMBED_PT_LO", "8"))),
)
LLM_JUDGE_ENABLED = os.getenv("VALIDATE_LLM_JUDGE", "0") == "1"
CLI_TIMEOUT = int(os.getenv("VALIDATE_LLM_TIMEOUT", "60"))  # 판정 1건 최대 대기(초)

# 명사 겹침 배점. 실측 변별비:
#   고유 1개 4.1 / 2개 5.1 / 3개 16.8   — 개수가 늘수록 강해진다 → 선형 가점이 맞다
#   일반 1개 1.0 / 2개 1.6 / 3개 1.9 / 4개 3.1
# **일반명사는 첫 1개를 점수에서 뺀다**(`FREE_COMMON`). 변별비 1.0 = 무작위라, 1개 겹침에
# 점수를 주면 아무 글에나 가산하는 것과 같다. 2개째부터 의미가 생긴다.
W_PROPER = int(os.getenv("VALIDATE_W_PROPER", "10"))      # 고유명사 1개당
CAP_PROPER = int(os.getenv("VALIDATE_CAP_PROPER", "30"))  # 고유명사 상한(3개면 만점)
W_COMMON = int(os.getenv("VALIDATE_W_COMMON", "3"))       # 일반명사 1개당
CAP_COMMON = int(os.getenv("VALIDATE_CAP_COMMON", "12"))  # 일반명사 상한
FREE_COMMON = int(os.getenv("VALIDATE_FREE_COMMON", "1")) # 점수를 주지 않는 첫 N개
TOP_PROPER = 20     # 리뷰에서 뽑을 기준 고유명사 수
TOP_COMMON = 20     # 리뷰에서 뽑을 기준 일반명사 수 (합 40 = 기존 TOP_KEYWORDS와 동일)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("validate")

app = FastAPI(title="Validation Service (multi-signal)")

# HTML 태그 제거용 — script/style은 내용까지 통째로 지운다(태그만 지우면 JS 코드가 본문 행세를 한다).
_TAG_RE = re.compile(r"(?is)<(script|style)\b[^>]*>.*?</\1\s*>|<[^>]*>")
# 지역 토큰 접미사(행정단위) — 느슨 매칭용
_ADMIN_SUFFIX = re.compile(r"[都道府県市区町村丁目시도군구읍면동가街]+$")
# 전화번호 모양 토큰
_PHONE_RE = re.compile(r"\d[\d\-\s().]{5,}\d")
# 역/랜드마크: 일본어 ~駅, 한국어 ~역
# **접두를 2자 이상 요구한다(= 토큰 3자 이상).** 1자를 허용하면 `지역`·`미역`·`무역` 같은
# 평범한 한국어 명사와 `の駅`·`も駅` 같은 조사 조각이 역 이름으로 수집된다. 실측에서
# `지역`이 100 place 중 7곳의 앵커에 들어가 있었는데, 이 토큰은 한국어 글 대부분에
# 등장하므로 사실상 +35를 무조건 주는 구멍이었다.
# (긴 조각 `何といっても駅` 등도 같이 수집되지만 그건 무해하다 — 다른 글에 그대로
#  나올 일이 없어 매칭되지 않는다. 해로운 건 짧고 흔한 토큰뿐이다.)
_STATION_RE = re.compile(r"[\w぀-ヿ㐀-鿿]{2,10}駅|[가-힣]{2,10}역")
# 3자 이상이어도 역 이름이 아닌 것들(`자유무역`, `동시통역`, `국제교역`…). 접미 일치로 거른다.
_NOT_STATION_SUFFIX = ("지역", "구역", "영역", "번역", "통역", "면역", "병역",
                       "반역", "무역", "교역", "유역", "해역", "권역", "성역")
# CJK(kana/kanji/hangul) 문자 — 형태소 분석기가 없을 때의 폴백(bigram)용
_CJK = "぀-ヿ㐀-鿿가-힣"
_CJK_RUN = re.compile(f"[{_CJK}]{{2,}}")
_LATIN_TOK = re.compile(r"[A-Za-z0-9]{2,}")

# 명사 추출(next.md) — 남길 품사. 명사만 남기고 조사/어미는 전부 버린다.
_KO_KEEP = ("NNG", "NNP")             # 세종: 일반명사 / 고유명사
_JA_KEEP = ("普通名詞", "固有名詞")   # Sudachi: 보통명사 / 고유명사
_MIN_CJK = 2                          # 1글자 명사(店/区/중)는 범용 노이즈라 버린다

# 형태소 분석기(지연 로딩). Sudachi Tokenizer는 스레드 안전이 아니라 스레드별로 만든다.
# (현재 엔드포인트는 async def라 단일 실행이지만, 동기 def로 바뀌면 스레드풀에서 병렬로 돈다)
_tls = threading.local()
_kiwi_broken = False
_sudachi_broken = False
_sudachi_dict = None                  # Dictionary는 불변 → 프로세스 공유
_sudachi_dict_lock = threading.Lock()

# 임베딩 모델(지연 로딩)
_embed_model = None
_embed_broken = False

# ---------- 위치(LOC) 신호 ----------
# 행정 계층(동30/구25/시20/도8)으로 나누던 것을 **주소 일치 강도** 한 줄기로 합쳤다.
# 등급의 축이 "얼마나 좁은 행정구역인가"에서 "얼마나 확실한 증거인가"로 바뀐 것이다.
#
# 왜 바꿨나 (실데이터 1,737글 측정):
#   1) 옛 등급표의 25점 버킷에 제네릭 타입 `sublocality`가 들어 있었는데, Google은
#      sublocality_level_1~4에 **전부** 이 타입을 같이 달아준다. 그래서 丁目(level_3)·
#      番地(level_4)의 **숫자**가 "구(ward)=25점"으로 새어 들어왔다. `_area_score`는
#      단순 부분문자열 매칭이라 아무 글에나 "1"이 있으면 +25 → 임계 초과 → 단독 통과.
#      통과 글의 32%가 이 경로였다. 타입 집합에서 제네릭을 빼는 것만으로는 부족하고,
#      숫자는 아예 이름 집합에서 분리해 **주소 조합의 재료**로 쓰는 게 맞다.
#   2) 숫자를 버리는 대신 조합하면 강력한 증거가 된다. `原町田6-19-15`는 사실상 유일해서
#      5,211건 대조에서 오탐 0건이었다.
#
# 사다리 (위가 강함). `_loc_score()`가 가장 강한 단계 **하나만** 준다.
#   addr3  지명 + 숫자3개   오탐 0.00%   가장 확실
#   num3   숫자3개만        오탐 0.04%   ← 지명 없이 매칭. 번역 문제 우회(아래 주석)
#   addr2  지명 + 숫자2개   오탐 0.04%   ← 号(끝자리) 생략·불일치 대응
#   dong   동 이름만        오탐 1.27%   발화 9.7%로 실질 주력
#   si     시/구 이름만
#   pref   도/현 이름만     가장 흔함
# 숫자2개만(`6-19`)은 채택하지 않는다 — 진짜 7건 vs 오탐 16건(변별비 1.3)으로 노이즈다.
#
# **번역 문제**: Google은 languageCode=ko로 요청해도 일본 지명을 한글로 주지 않는다.
#   실측 100건 중 98건이 로마자(`Haramachida`), 한자는 ja에서만 온다. 그래서 한국어
#   블로그가 "하라마치다"로 쓰면 대조할 표기가 없다(ja 5.6% vs ko 0.5%로 11배 차이).
#   숫자는 표기 언어와 무관하므로 `num3`이 이 구멍을 메운다(ko 글에서 addr2의 1.8배).
#
# **구주소/신주소**: Google은 현재 주소만 준다. 住居表示 실시 전 地番이나 町名 변경 전
#   표기는 원리적으로 못 맞춘다. 그래서 위치는 **필수가 아니라 보너스**다 — 못 맞아도
#   감점이 없고, 전화·역·명사·임베딩이 커버한다. 정령시 승격처럼 이름 사이에 区가 끼는
#   경우는 `_GAP`(숫자 아닌 문자 12자 이내)이 흡수한다.
# 배점은 실측 변별비(= 진짜 앵커 발화율 ÷ 가짜 앵커 발화율)에 맞춰 매겼다.
#
# **변별비는 가짜 앵커를 어떻게 고르느냐로 2배가 갈린다.** 무작위 다른 place를 쓰면 대부분
# 다른 동네라 너무 쉬운 문제가 된다. 실제로 걸러야 하는 건 "같은 동네의 다른 가게"이므로
# **같은 시/구를 공유하는 place**를 가짜로 써야 한다(hard negative). 두 기준의 차이:
#
#           신호        발화율   hard변별비   (easy변별비)
#           addr3        2.25%      39.0        117.0
#           num3         0.35%       ∞            4.5
#           addr2        0.52%       3.0          9.0
#           dong         7.48%       2.1          6.2   ← 반토막
#           si          22.97%       0.8          1.5   ← 역상관
#           pref         3.91%        —             —
#
# `si`와 `pref`가 **0인 이유는 같다 — 변별비가 1 미만이다.** 가짜 앵커에서 오히려 더 자주
# 발화한다. 같은 시/구를 공유하는 place끼리는 시 이름이 당연히 맞으니 정보가 없고,
# 사다리 구조상 진짜 앵커에선 dong이 먼저 맞아 si까지 내려오지도 않는다.
# 발화율이 23%로 가장 높은 신호였던 만큼 오탐 기여도 가장 컸다(0점 전환으로 오탐 22% 감소).
_LOC_W = {
    "addr3": int(os.getenv("VALIDATE_LOC_ADDR3", "50")),   # 지명 + 丁目·番地·号
    "addr2": int(os.getenv("VALIDATE_LOC_ADDR2", "36")),   # 지명 + 丁目·番地 (号 생략 허용)
    "num3":  int(os.getenv("VALIDATE_LOC_NUM3", "30")),    # 숫자 3개만 (한글 음차 주소 구제)
    "dong":  int(os.getenv("VALIDATE_LOC_DONG", "22")),    # 동/마을 이름만
    "si":    int(os.getenv("VALIDATE_LOC_SI", "0")),       # 시/구 이름만 (역상관 → 점수 없음)
    "pref":  int(os.getenv("VALIDATE_LOC_PREF", "0")),     # 도/현 이름만 (역상관 → 점수 없음)
}

# 이름 토큰의 행정 단계. **제네릭 `sublocality`는 어디에도 넣지 않는다**(위 주석 1번).
_LOC_NAME_TYPES = (
    ("dong", {"sublocality_level_2", "neighborhood"}),
    ("si",   {"sublocality_level_1", "ward", "locality", "administrative_area_level_2"}),
    ("pref", {"administrative_area_level_1"}),
)
# 숫자 재료. 이 순서가 곧 주소 표기 순서다(丁目 → 番地 → 号).
_LOC_NUM_TYPES = ("sublocality_level_3", "sublocality_level_4", "premise")

# 숫자·기호뿐인 토큰 — 이름으로 쓰지 않는다(번지수가 지명 행세하던 버그의 차단막).
_NUM_ONLY = re.compile(r"^[0-9\-\s]+$")
# 주소 표기 흔들림 흡수용
_ADDR_SEP = re.compile(r"[－−ｰー‐–—―]")
_KANJI_NUM = {"一": "1", "二": "2", "三": "3", "四": "4", "五": "5",
              "六": "6", "七": "7", "八": "8", "九": "9", "十": "10"}
# 지명과 숫자열 사이에 낄 수 있는 문자 수(`町田市原町田6-19-15`의 `原町田`, 승격으로 생긴 `区` 등)
_GAP = r"[^0-9]{0,12}"


def _digits(s: str) -> str:
    """토큰에서 숫자만 뽑아 선행 0을 없앤다. `'６丁目'`→`'6'`, `'6-chōme'`→`'6'`. 없으면 ''."""
    n = re.sub(r"[^0-9]", "", unicodedata.normalize("NFKC", s or ""))
    return str(int(n)) if n else ""


def norm_addr(s: str) -> str:
    """주소 표기를 한 형태로 모은다 — 글과 앵커 양쪽에 같은 함수를 쓴다.

        原町田６丁目１９番１５号 ┐
        原町田6-19-15           ├→  原町田6-19-15
        原町田六丁目19-15        ┘

    주의: `番`·`号`를 기계적으로 치환하므로 `一番人気`→`1-人気`처럼 일반 문장도 망가진다.
    이 결과는 **주소 패턴 검색에만** 쓰고 명사 추출 등 다른 신호에는 절대 넘기지 않는다.
    """
    s = unicodedata.normalize("NFKC", s or "")
    s = _ADDR_SEP.sub("-", s)
    for k, v in _KANJI_NUM.items():
        s = s.replace(k + "丁目", v + "丁目")
    s = s.replace("丁目", "-").replace("番地", "-").replace("番", "-").replace("号", "")
    s = re.sub(r"\s*-\s*", "-", s)
    return re.sub(r"-{2,}", "-", s)


def street_key(components: dict) -> dict:
    """address_components(언어별 원본) → 위치 앵커.

        {"dong": {"原町田", "Haramachida"}, "si": {...}, "pref": {...},
         "nums": ["6", "19", "15"]}

    **이름은 언어를 가리지 않고 한 집합에 모은다.** 예전에는 `crawl-site.lang`으로
    글의 언어를 골라 그 언어 토큰하고만 대조했는데, 그러면 한자로 주소를 적은 한국어
    블로그(여행 글에는 지도 캡처·복붙이 흔하다)를 놓친다. 표기가 하나라도 맞으면 되는
    신호라 합집합이 맞고, 덤으로 `lang='en'`이라 한 번도 대조되지 않던 로마자 토큰이
    살아난다(`site`가 `verify_site` 첫 줄에서 단락 처리돼 en은 사실상 죽어 있었다).

    숫자는 표기 언어와 무관하므로 **먼저 나온 언어에서 3개를 채우면 끝낸다.**
    """
    names = {k: set() for k, _ in _LOC_NAME_TYPES}
    nums = []
    for comps in (components or {}).values():
        idx = {}
        for comp in comps or []:
            if not isinstance(comp, dict):
                continue
            for t in comp.get("types", []):
                idx.setdefault(t, []).append(comp)
            # 이름 토큰: longText/shortText 둘 다 후보(`東京都`/`Tokyo`처럼 다를 수 있다)
            types = set(comp.get("types", []))
            for key, want in _LOC_NAME_TYPES:
                if types & want:
                    for f in ("longText", "shortText"):
                        v = (comp.get(f) or "").strip()
                        v = unicodedata.normalize("NFKC", v)
                        # 숫자뿐이거나 1글자면 버린다 — 지명 행세를 못 하게
                        if len(v) >= 2 and not _NUM_ONLY.match(v):
                            names[key].add(v)
                    break
        if len(nums) < 3:
            found = []
            for t in _LOC_NUM_TYPES:
                for comp in idx.get(t, []):
                    d = _digits(comp.get("longText") or comp.get("shortText") or "")
                    if d:
                        found.append(d)
                        break       # 타입당 하나 (premise엔 건물명도 섞여 있다)
            if len(found) > len(nums):
                nums = found
    return {**names, "nums": nums}


# ---------- 텍스트 유틸 ----------
def _phone_core(phone: str) -> str:
    """전화번호 뒤 2토큰(가입자 번호)만 숫자로. 국가/지역번호 앞자리는 무시."""
    groups = [g for g in re.split(r"[^\d]+", (phone or "").strip()) if g]
    if not groups:
        return ""
    return "".join(groups[-2:]) if len(groups) >= 2 else groups[-1]


# ---------- 명사 추출 (next.md) ----------
def _get_kiwi():
    """한국어 분석기(kiwipiepy). 미설치·실패면 None → 해당 구간은 bigram 폴백."""
    global _kiwi_broken
    if _kiwi_broken:
        return None
    kiwi = getattr(_tls, "kiwi", None)
    if kiwi is None:
        try:
            from kiwipiepy import Kiwi
            kiwi = Kiwi()
            _tls.kiwi = kiwi
            logger.info("[validate] 명사 추출(ko)=kiwipiepy 적재")
        except Exception as e:
            _kiwi_broken = True
            logger.warning(f"[validate] kiwipiepy 사용 불가 → ko 구간 bigram 폴백: {e}")
            return None
    return kiwi


def _get_sudachi():
    """일본어 분석기. (tokenizer, mode) 반환. 분해 단위는 mode A(가장 잘게)."""
    global _sudachi_broken, _sudachi_dict
    if _sudachi_broken:
        return None
    tok = getattr(_tls, "sudachi", None)
    if tok is None:
        try:
            from sudachipy import Dictionary, SplitMode
            if _sudachi_dict is None:
                with _sudachi_dict_lock:
                    if _sudachi_dict is None:
                        _sudachi_dict = Dictionary()          # sudachidict-core
            tok = (_sudachi_dict.create(), SplitMode.A)
            _tls.sudachi = tok
            logger.info("[validate] 명사 추출(ja)=SudachiPy(mode A) 적재")
        except Exception as e:
            _sudachi_broken = True
            logger.warning(f"[validate] SudachiPy 사용 불가 → ja 구간 bigram 폴백: {e}")
            return None
    return tok


def _script(ch: str):
    """문자 → "ko"(한글) / "ja"(가나·한자) / None(그 외)."""
    o = ord(ch)
    if 0xAC00 <= o <= 0xD7A3 or 0x1100 <= o <= 0x11FF or 0x3130 <= o <= 0x318F:
        return "ko"
    if (0x3040 <= o <= 0x30FF or 0x31F0 <= o <= 0x31FF
            or 0x3400 <= o <= 0x9FFF or 0xF900 <= o <= 0xFAFF):
        return "ja"
    return None


def _segments(text: str) -> list:
    """스크립트가 같은 문자끼리 묶어 [(lang, 구간)] 로 자른다.

    ref_text는 리뷰 번역문(ko)과 원문(ja)을 **한 문자열에 이어붙인 것**이라 언어가 섞여 있다.
    분석기 둘 다 돌려 합치면, 일본어 분석기가 한글 덩어리를 미등록어로 잡아
    `名詞,普通名詞`(가짜 명사)를 뱉는다 — 지금 없애려는 조사 노이즈가 그대로 재발한다.
    """
    out, buf, cur = [], [], None
    for ch in text:
        s = _script(ch)
        if s is not None and s == cur:
            buf.append(ch)
        else:
            if cur is not None and buf:
                out.append((cur, "".join(buf)))
            buf, cur = ([ch], s) if s is not None else ([], None)
    if cur is not None and buf:
        out.append((cur, "".join(buf)))
    return out


def _bigram_into(kw: Counter, s: str):
    """폴백: 형태소 분석 없이 CJK 문자 bigram (기존 방식)."""
    for run in _CJK_RUN.findall(s):
        for i in range(len(run) - 1):
            kw[run[i:i + 2]] += 1


def _nouns(text: str) -> dict:
    """텍스트 → {"proper": Counter, "common": Counter} (고유명사 / 일반명사).

    조사·어미를 버리는 게 1차 목적이고, 고유명사를 갈라내는 게 2차 목적이다.
    분류는 **기준(리뷰) 쪽에서만** 쓴다 — 글 쪽은 두 집합을 합쳐 "명사인가"만 본다.
    양쪽 다 태그가 맞아야 겹치는 구조로 짜면 태그 오류가 곱해지기 때문이다.

    지명(`固有名詞/地名`)은 고유명사여도 **common으로 내린다.** `渋谷`은 area 신호(+8~30)에서
    이미 점수를 받고 있어, 여기서 또 크게 주면 같은 근거로 두 번 계산된다. 게다가 리뷰엔
    지명이 흔해서, 그대로 두면 "같은 동네의 다른 가게" 글이 고득점으로 통과한다.
    한국어는 Kiwi에 NNP 하위 구분이 없으므로 build_anchor()에서 area 토큰과 대조해 내린다.

    분석기가 없으면 bigram 폴백이며, 태그가 없으므로 **전부 common**이다(배점이 작은 쪽).
    """
    proper, common = Counter(), Counter()
    if not text:
        return {"proper": proper, "common": common}
    text = unicodedata.normalize("NFKC", text)   # 전각영숫자·반각가나 통일

    # 라틴/숫자는 언어 무관(전화·주소 숫자·로마자 상호). 태그가 없으니 보수적으로 common.
    for m in _LATIN_TOK.findall(text):
        common[m.lower()] += 1

    kiwi = _get_kiwi()
    sudachi = _get_sudachi()
    if kiwi is None and sudachi is None:
        _bigram_into(common, text)               # 둘 다 없으면 통째로 폴백
        return {"proper": proper, "common": common}

    for lang, seg in _segments(text):
        try:
            if lang == "ko" and kiwi is not None:
                for t in kiwi.tokenize(seg):
                    if t.tag in _KO_KEEP and len(t.form) >= _MIN_CJK:
                        (proper if t.tag == "NNP" else common)[t.form] += 1
            elif lang == "ja" and sudachi is not None:
                tokenizer, mode = sudachi
                for m in tokenizer.tokenize(seg, mode):
                    pos = m.part_of_speech()
                    if (pos[0] == "名詞" and pos[1] in _JA_KEEP
                            and len(m.surface()) >= _MIN_CJK):
                        # 固有名詞 중 地名은 area 신호와 중복 → common으로 내린다
                        is_proper = pos[1] == "固有名詞" and pos[2] != "地名"
                        (proper if is_proper else common)[m.surface()] += 1
            else:
                _bigram_into(common, seg)        # 그 언어 분석기만 없을 때
        except Exception as e:
            logger.warning(f"[validate] 명사 추출 실패({lang}) → 해당 구간 bigram 폴백: {e}")
            _bigram_into(common, seg)
    return {"proper": proper, "common": common}


# ---------- 신호(anchor 대조) ----------
def _has_phone(text: str, core: str) -> bool:
    if not core or len(core) < 6:
        return False
    for m in _PHONE_RE.findall(text or ""):
        groups = [g for g in re.split(r"[^\d]+", m) if g]
        if not groups:
            continue
        cand = "".join(groups[-2:]) if len(groups) >= 2 else groups[-1]
        if cand == core or cand.endswith(core) or core.endswith(cand):
            return True
    return False


def _name_hit(text: str, names) -> bool:
    """지명이 글에 있나. 행정 접미사를 뗀 형태로도 한 번 더 본다(`町田市`→`町田駅`도 잡히게)."""
    for nm in names or ():
        if not nm:
            continue
        if nm in text:
            return True
        core = _ADMIN_SUFFIX.sub("", nm)
        if len(core) >= 2 and core in text:
            return True
    return False


def _loc_score(text: str, norm_text: str, loc: dict):
    """위치 신호 → (점수, 표시문자열). 사다리의 **가장 강한 단계 하나만** 준다.

    합산하지 않는 이유: 주소가 맞으면 그 안에 지명이 들어 있는 게 정의상 보장되므로
    (실측 92%가 동시 발화) 더하면 같은 근거를 두 번 세게 된다.
    `norm_text`는 호출자가 `norm_addr()`로 만들어 넘긴다 — 글마다 한 번만 정규화하려고.
    """
    nums = loc.get("nums") or []
    named = (loc.get("dong") or set()) | (loc.get("si") or set())

    if len(nums) >= 3:
        p3 = "-".join(re.escape(n) for n in nums[:3])
        if any(re.search(re.escape(nm) + _GAP + p3, norm_text) for nm in named):
            return _LOC_W["addr3"], "loc:addr3"
        # 지명 없이 숫자열만 — 한글 음차로 적힌 주소를 구제한다(모듈 상단 '번역 문제' 참고).
        # 앞뒤에 숫자·하이픈이 붙으면 더 긴 수열의 일부이므로 배제한다.
        if re.search(r"(?<![0-9-])" + p3 + r"(?![0-9-])", norm_text):
            return _LOC_W["num3"], "loc:num3"
    if len(nums) >= 2:
        # 号는 지도마다 다르고 캐주얼 표기에서 자주 생략된다 → 丁目+番地까지만 요구.
        p2 = "-".join(re.escape(n) for n in nums[:2])
        if any(re.search(re.escape(nm) + _GAP + p2, norm_text) for nm in named):
            return _LOC_W["addr2"], "loc:addr2"

    for key in ("dong", "si", "pref"):
        if _name_hit(text, loc.get(key)):
            return _LOC_W[key], f"loc:{key}"
    return 0, ""


def find_stations(text: str) -> set:
    """텍스트에서 역 이름을 뽑는다. 역 이름이 아닌 `~역` 명사는 걸러낸다."""
    return {s for s in _STATION_RE.findall(text or "")
            if not s.endswith(_NOT_STATION_SUFFIX)}


def _station_hit(text: str, stations: set) -> bool:
    return any(s and s in text for s in stations)


def _noun_score(text: str, anchor: dict):
    """명사 겹침 → (점수, 표시문자열). 고유명사는 크게, 일반명사는 작게.

    **총 상한은 교체 전(bigram +0~20)과 같은 20으로 묶어 둔다** — 신호를 둘로 나누되
    키워드 항목이 전체에서 차지하는 비중은 늘리지 않는다.
    """
    ref_p, ref_c = anchor.get("ref_proper") or set(), anchor.get("ref_common") or set()
    if not ref_p and not ref_c:
        return 0, ""
    n = _nouns(text)
    art = set(n["proper"]) | set(n["common"])   # 글 쪽은 태그를 따지지 않는다
    hp, hc = len(ref_p & art), len(ref_c & art)
    sp = min(hp * W_PROPER, CAP_PROPER)
    sc = min(max(hc - FREE_COMMON, 0) * W_COMMON, CAP_COMMON)   # 첫 N개는 무료(위 주석)
    if not (sp or sc):
        return 0, ""
    return sp + sc, f"noun(p{hp}+{sp}/c{hc}+{sc})"


# ---------- 임베딩(옵션) ----------
def _get_embed_model():
    global _embed_model, _embed_broken
    if _embed_broken:
        return None
    if _embed_model is None:
        try:
            from sentence_transformers import SentenceTransformer
            logger.info(f"[embed] loading model {EMBED_MODEL} ...")
            _embed_model = SentenceTransformer(EMBED_MODEL)
        except Exception as e:
            logger.warning(f"[embed] 사용 불가 → tier 비활성 ({e})")
            _embed_broken = True
            return None
    return _embed_model


def _embed_bonus(article: str, anchor: dict) -> int:
    """글 vs 리뷰 임베딩 유사도 → 가산점(0~30). cross-language 대응."""
    m = _get_embed_model()
    if m is None or not anchor.get("ref_text", "").strip():
        return 0
    try:
        if anchor.get("_ref_vec") is None:
            anchor["_ref_vec"] = m.encode("passage: " + anchor["ref_text"][:2000], normalize_embeddings=True)
        av = m.encode("passage: " + article[:2000], normalize_embeddings=True)
        sim = float((anchor["_ref_vec"] * av).sum())
    except Exception as e:
        logger.warning(f"[embed] 인코딩 실패: {e}")
        return 0
    for th, pt in _EMBED_TIERS:
        if sim >= th:
            return pt
    return 0


# ---------- LLM 판정(옵션) ----------
def _llm_judge(article: str, anchor: dict) -> bool:
    """LLM에게 '이 글이 기준 장소에 대한 내용인가?' YES/NO 판정. 애매 band에서만 호출."""
    prompt = (
        f"기준 장소: {anchor.get('summary','')}\n---\n"
        f"글:\n{article[:1500]}\n---\n"
        "위 '글'이 '기준 장소'를 다룬 내용이면 YES, 아니면 NO. 오직 한 단어(YES/NO)로만 답해."
    )
    res = llm_cli.run(prompt, timeout=CLI_TIMEOUT)
    if res.failed_to_run:
        logger.warning(f"[llm-judge] 실패: {res.error}")
        return False
    out = res.stdout.strip().upper()
    return out.startswith("YES") or "YES" in out[:8]


# ---------- anchor 구성 ----------
def parse_reviews(place: dict) -> list:
    """google.reviews(JSON 문자열) → 리뷰 dict 리스트. 없거나 깨졌으면 []."""
    try:
        reviews = json.loads(place.get("reviews") or "[]")
    except Exception:
        return []
    return [rv for rv in reviews if isinstance(rv, dict)]


def review_texts(rv: dict) -> list:
    """리뷰 1건에서 번역문(text)과 원문(originalText)을 **둘 다** 뽑는다. (중복 제거)

    Google 리뷰 객체는 요청 languageCode로 번역된 `text`와 원어 그대로인 `originalText`를
    함께 준다. 한쪽만 쓰면 반대 언어 블로그와 키워드가 통째로 안 겹친다
    (ko 번역만 쓰면 note/ameblo/hatena(ja)가 손해, 원문만 쓰면 naver/tistory(ko)가 손해).
    적재 시 reviews를 원본 JSON으로 저장해 두므로 **추가 API 호출 없이** 둘 다 쓸 수 있다.
    덤으로 stations도 `~駅`(원문)과 `~역`(번역문)을 동시에 확보한다.
    """
    out = []
    for key in ("text", "originalText"):
        obj = rv.get(key)
        t = obj.get("text") if isinstance(obj, dict) else (obj if isinstance(obj, str) else None)
        if t and t not in out:
            out.append(t)
    return out


def build_review_text(place: dict) -> str:
    """리뷰 + editorialSummary → 지문(정답 텍스트). google_review 소스 + 검증 기준으로 공용."""
    parts = []
    es = place.get("editorial_summary")
    if es:
        parts.append(f"[Google 설명] {es}")
    for rv in parse_reviews(place):
        parts.extend(review_texts(rv))
    return ARTICLE_DELIM.join(parts)


def build_anchor(place: dict) -> dict:
    """google 행 → 검증 앵커 (전화·지역토큰·역·리뷰키워드·지문).

    google.address_components는 Google API 응답 원본({"ko":[...], "en":[...], "ja":[...]})이며,
    검증 재료는 여기서 street_key()로 뽑는다. 배점을 바꿔도 재적재가 필요 없다.
    """
    try:
        components = json.loads(place.get("address_components") or "{}")
    except Exception:
        components = {}
    loc = street_key(components)
    loc_names = set()
    for key, _ in _LOC_NAME_TYPES:
        loc_names |= loc.get(key) or set()
    ref_text = build_review_text(place)
    ref_n = _nouns(ref_text)
    # ko는 Kiwi에 NNP 하위 구분이 없어 지명이 고유명사로 남는다. 지명은 LOC 신호에서 이미
    # 점수를 받으므로, 겹치는 것은 common으로 내려 이중 계산을 막는다.
    # (ja는 `固有名詞/地名` 태그로 _nouns() 안에서 이미 걸러졌다.)
    area_cores = set()
    for t in loc_names:
        area_cores.add(t)
        core = _ADMIN_SUFFIX.sub("", t)
        if len(core) >= 2:
            area_cores.add(core)
    for w in [w for w in ref_n["proper"] if any(w == c or w in c for c in area_cores)]:
        ref_n["common"][w] += ref_n["proper"].pop(w)
    ref_proper = set(k for k, _ in ref_n["proper"].most_common(TOP_PROPER))
    ref_common = set(k for k, _ in ref_n["common"].most_common(TOP_COMMON))
    stations = find_stations(ref_text)
    # 지명 토큰(모든 언어)에서도 역명 흡수
    for t in loc_names:
        stations |= find_stations(t)
    summary = f"{place.get('name_ko','')} / {place.get('formattedAddress','')} / {ref_text[:250]}"
    return {
        "phone_core": _phone_core(place.get("phone")),
        "loc": loc,
        "stations": stations,
        "ref_proper": ref_proper,
        "ref_common": ref_common,
        "ref_text": ref_text,
        "summary": summary,
        "_ref_vec": None,
    }


def score_article(text: str, anchor: dict, norm_text: str = None):
    """규칙 점수 → (점수, hits, 발화 신호 수).

    세 번째 반환값이 `MIN_SIGNALS` 게이트의 입력이다. `hits`는 사람이 읽는 디버그
    문자열이라 개수를 세는 용도로 쓰면 안 된다(신호 하나가 여러 항목을 붙일 수 있다).

    `lang` 인자는 없어졌다 — LOC이 언어별 토큰을 합집합으로 대조하고(street_key 참고),
    명사는 _segments()가 문자 코드로 언어를 자동 판별하므로 크롤 사이트의 언어가 필요 없다.
    """
    if not text:
        return 0, [], 0
    score, hits, fired = 0, [], 0
    if _has_phone(text, anchor["phone_core"]):
        score += W_PHONE; hits.append("phone"); fired += 1
    if _station_hit(text, anchor["stations"]):
        score += W_STATION; hits.append("station"); fired += 1
    lc, lh = _loc_score(text, norm_text if norm_text is not None else norm_addr(text), anchor["loc"])
    if lc:
        score += lc; hits.append(f"{lh}+{lc}"); fired += 1
    nb, nh = _noun_score(text, anchor)
    if nb:
        score += nb; hits.append(nh); fired += 1     # 고유+일반을 합쳐 신호 1개로 센다
    return score, hits, fired


def has_content(raw_data: str) -> bool:
    """가시 텍스트가 하나라도 남는가. 빈 문자열과 **빈 HTML 문서**를 함께 거른다.

    404 응답이 본문 없이 상태 코드만 줄 때 브라우저는 `<html><head></head><body></body></html>`
    같은 빈 문서를 만든다. 길이는 39자라 `bool(raw_data)`는 참이 되지만 내용은 없다.
    태그를 걷어내고 남는 글자로 판정하면 이런 응답이 길이와 무관하게 걸린다.
    """
    if not raw_data:
        return False
    return bool(_unescape(_TAG_RE.sub(" ", raw_data)).strip())


def verify_site(site_name: str, raw_data: str, anchor: dict):
    """한 사이트 결과 검증 → (verified, confidence, kept_text)."""
    if site_name == "site":
        ok = has_content(raw_data)
        return (ok, 100 if ok else 0, raw_data if ok else "")
    if not has_content(raw_data):
        return (False, 0, "")

    articles = [a for a in raw_data.split(ARTICLE_DELIM) if a.strip()]
    kept, best = [], 0
    for art in articles:
        sc, hits, fired = score_article(art, anchor, norm_addr(art))
        # 임베딩은 **점수 검사와 무관하게 항상** 더한다(cross-language 보완).
        # 예전에는 `sc < 임계`일 때만 붙는 보강 tier였는데, 그러면 규칙 점수가 이미 높은
        # 글은 의미 유사도가 아무리 높아도 반영되지 않아 conf가 실제 확신도를 못 나타냈다.
        # 대가는 인코딩 횟수 약 1.9배(로컬 추론이라 외부 비용 0, 기준 벡터는 place당 1회 캐시).
        if EMBED_ENABLED:
            b = _embed_bonus(art, anchor)
            if b:
                sc += b; hits.append(f"embed+{b}"); fired += 1
        # 여기까지도 애매 band면 LLM 판정 (기본 OFF, 최후 수단)
        if LLM_JUDGE_ENABLED and (ARTICLE_KEEP_THRESHOLD * 0.4 <= sc < ARTICLE_KEEP_THRESHOLD):
            if _llm_judge(art, anchor):
                sc += ARTICLE_KEEP_THRESHOLD; hits.append("llm:yes"); fired += 1
        # 점수 하한 + 신호 개수 하한을 **둘 다** 넘어야 채택 (MIN_SIGNALS 주석 참고)
        if sc >= ARTICLE_KEEP_THRESHOLD and fired >= MIN_SIGNALS:
            kept.append(art); best = max(best, sc)
    return (len(kept) > 0, min(best, 100), ARTICLE_DELIM.join(kept))


# ---------- Endpoints ----------
@app.post("/")
async def validate_one(payload: Optional[dict] = Body(None)):
    """검증 대기 1건(place) 처리. 통과 부족이면 버림."""
    region = (payload or {}).get("region", DEFAULT_REGION)

    # 대상 1건 + 앵커(google) 값을 한 번에 조회한다.
    place = repo.findReadyToValidate(region)
    if not place:
        return {"status": "done", "message": f"검증 대기 대상 없음 (region: {region})"}

    place_id = place["place_id"]

    # 앵커 없음 = crawl-data는 있는데 google 행이 없다 → 데이터 정합성 파손.
    # **폴백을 두지 않고 즉시 중단한다.** 건너뛰거나 자동 discard하면 파손이 조용히 묻혀 더 위험하다.
    # 사람이 DB를 직접 확인해야 한다. (관제탑 _drain_validate도 error를 받으면 루프를 멈춘다)
    if place.get("google_id") is None:
        logger.error(f"[validate] anchor(google) 없음 — 중단. place_id={place_id}, region={region}")
        return {"status": "error", "place_id": place_id,
                "message": f"앵커(google) 행 없음: place_id={place_id}, region={region} — DB 확인 필요"}

    # ── 리뷰 개수 판정: **앵커를 만들기 전에** 자른다 (google 리뷰가 앵커의 핵심 재료).
    #   본문이 있는 리뷰가 MIN_REVIEW_COUNT 미만이면 버림. editorial_summary만 있는 경우도 0건이라 버려진다.
    review_count = sum(1 for rv in parse_reviews(place) if review_texts(rv))
    if review_count < MIN_REVIEW_COUNT:
        detail = json.dumps({"review_count": review_count, "min_review_count": MIN_REVIEW_COUNT,
                             "user_rating_count": place.get("user_rating_count")}, ensure_ascii=False)
        repo.saveDiscard(place.get("google_id"), "verify", "few_reviews", detail)
        # crawl-validate에 실패 표식을 남긴다. 이 행이 없으면 findReadyToValidate가
        # 같은 place를 계속 다시 내준다("행 존재 = 검증 완료" 불변식 유지).
        repo.saveValidateResult(region, place_id, "google_review", False, 0, "")
        logger.info(f"[discard] place_id={place_id} few_reviews ({review_count} < {MIN_REVIEW_COUNT})")
        return {"status": "discarded", "reason": "few_reviews", "place_id": place_id,
                "review_count": review_count, "min_review_count": MIN_REVIEW_COUNT}

    # 여기 왔으면 리뷰 본문이 최소 MIN_REVIEW_COUNT개 → ref_text는 반드시 비어있지 않다.
    anchor = build_anchor(place)
    rows = repo.getCrawlDataRows(region, place_id)

    verified_sites = 0
    results = []

    # google_review 주입 (정답 지문, conf 100). 위 판정을 통과했으므로 ref_text는 항상 비어있지 않다.
    review_text = anchor["ref_text"]
    repo.saveValidateResult(region, place_id, "google_review", True, 100, review_text)
    verified_sites += 1
    results.append({"site": "google_review", "verified": True, "confidence": 100, "kept_len": len(review_text)})

    for r in rows:
        site = r["site_name"]
        # 크롤 실패 행(status=FALSE)은 raw_data가 "STATUS: FAIL - …"/"No URL" 같은 사유 문자열이라
        # has_content()를 통과해 버린다 → 내용을 보지 않고 미통과로 기록한다.
        if not r.get("status"):
            verified, conf, kept = False, 0, ""
        else:
            verified, conf, kept = verify_site(site, r.get("raw_data") or "", anchor)
        repo.saveValidateResult(region, place_id, site, verified, conf, kept)
        if verified:
            verified_sites += 1
        results.append({"site": site, "verified": verified, "confidence": conf, "kept_len": len(kept)})

    # 블로그(외부 화제성) 통과분 conf 리스트 = site·google_review 제외 & verified.
    blog_confs = [x["confidence"] for x in results if x["verified"] and x["site"] not in _NON_BLOG]
    blog_k = len(blog_confs)                          # 통과 사이트 수 (넓이 신호)
    blog_sum = sum(blog_confs)                         # 통과 conf 합
    top_m = sum(sorted(blog_confs, reverse=True)[:SCORE_TOP3_M])  # 상위 M개 합 (사이트 수 독립)

    rating = float(place.get("rating") or 0.0)
    urc = int(place.get("user_rating_count") or 0)
    fame = SCORE_W_REVIEWS * math.log10(1 + urc)      # 공통항 = Google 평점 '수'만
    score_top3 = round(fame + SCORE_W_TOP3 * top_m, 2)                        # 방법4
    score = round(fame + SCORE_W_COUNT * blog_k + SCORE_W_SUM * blog_sum, 2)  # 방법7(대표)

    repo.updatePlaceScores(region, place_id, score_top3, score)
    logger.info(f"[validate] place_id={place_id} verified_sites={verified_sites} "
                f"blog_k={blog_k} blog_sum={blog_sum} top{SCORE_TOP3_M}={top_m} "
                f"rating={rating} urc={urc} score={score} score_top3={score_top3}")

    # 버림 — 먼저 걸리는 조건의 사유를 기록한다(순서 = 싸고 결정적인 것부터).
    reason = None
    if rating < MIN_RATING:
        reason = "low_rating"
    elif urc < MIN_URC:
        reason = "few_ratings"
    elif blog_k < MIN_BLOG_K:
        reason = "no_mention"
    elif score < MIN_SCORE or score_top3 < MIN_SCORE_TOP3:
        reason = "low_score"
    if reason:
        detail = json.dumps({"reason": reason, "rating": rating, "urc": urc,
                             "score": score, "score_top3": score_top3,
                             "blog_k": blog_k, "blog_sum": blog_sum, "results": results},
                            ensure_ascii=False)
        repo.saveDiscard(place.get("google_id"), "verify", reason, detail)
        logger.info(f"[discard] place_id={place_id} {reason} "
                    f"(rating={rating} urc={urc} blog_k={blog_k} "
                    f"score={score} score_top3={score_top3})")
        return {"status": "discarded", "reason": reason, "place_id": place_id,
                "rating": rating, "urc": urc, "blog_k": blog_k,
                "score": score, "score_top3": score_top3, "results": results}

    return {"status": "success", "place_id": place_id, "verified_sites": verified_sites,
            "score": score, "score_top3": score_top3, "results": results}


@app.get("/status")
def get_status():
    return {
        "service": "validate",
        "port": PORT,
        "status": "running",
        "keep_threshold": ARTICLE_KEEP_THRESHOLD,
        "min_signals": MIN_SIGNALS,
        "min_review_count": MIN_REVIEW_COUNT,
        "place_gates": {"min_rating": MIN_RATING, "min_urc": MIN_URC,
                        "min_blog_k": MIN_BLOG_K,
                        "min_score": MIN_SCORE, "min_score_top3": MIN_SCORE_TOP3},
        "score_weights": {"reviews": SCORE_W_REVIEWS,
                          "top3_m": SCORE_TOP3_M, "w_top3": SCORE_W_TOP3,
                          "w_count": SCORE_W_COUNT, "w_sum": SCORE_W_SUM},
        "signal_weights": {"phone": W_PHONE, "station": W_STATION, "loc": _LOC_W,
                           "embed_tiers": [list(t) for t in _EMBED_TIERS]},
        "noun_extractor": {"ko": "kiwipiepy" if _get_kiwi() else "bigram(fallback)",
                           "ja": "sudachipy" if _get_sudachi() else "bigram(fallback)"},
        "noun_weights": {"w_proper": W_PROPER, "cap_proper": CAP_PROPER,
                         "w_common": W_COMMON, "cap_common": CAP_COMMON},
        # 위치 신호는 행정 계층이 아니라 '주소 일치 강도' 사다리다. 위가 강하며 하나만 준다.
        "loc_ladder": [{"level": k, "weight": _LOC_W[k]}
                       for k in ("addr3", "num3", "addr2", "dong", "si", "pref")],
        "signals": ["phone", "station", "loc", "noun_overlap"]
                   + (["embedding(always)"] if EMBED_ENABLED else [])
                   + (["llm_judge"] if LLM_JUDGE_ENABLED else []),
        "embed_model": EMBED_MODEL if EMBED_ENABLED else None,
    }


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=PORT)
