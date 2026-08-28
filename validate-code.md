# validate-code.md — `validate.py` 코드 정독 가이드

> 이 문서는 **처음 코드를 읽는 사람**을 위한 것이다.
> `validate.md`가 "왜 이렇게 설계했는가"(설계 의도)를 다룬다면,
> 이 문서는 **"코드가 실제로 무엇을 하는가"**를 함수·라인 단위로 따라간다.
>
> 대상 파일: `validate.py` (626줄)
> 함께 읽어야 하는 것: `repo.py`(§12), `crawl.py`(§4.3), `llm_cli.py`(§9.2), `schema.sql`(§3)

---

## 목차

1. [한 문장 요약](#1-한-문장-요약)
2. [파이프라인에서의 위치](#2-파이프라인에서의-위치)
3. [데이터 모델 — 무엇을 읽고 무엇을 쓰는가](#3-데이터-모델--무엇을-읽고-무엇을-쓰는가)
4. [기동과 호출](#4-기동과-호출)
5. [파일 전체 지도](#5-파일-전체-지도)
6. [핵심 개념: 앵커(anchor)](#6-핵심-개념-앵커anchor)
7. [요청 1건의 전체 흐름](#7-요청-1건의-전체-흐름)
8. [신호 계산 — 함수별 상세](#8-신호-계산--함수별-상세)
9. [옵션 tier — 임베딩과 LLM](#9-옵션-tier--임베딩과-llm)
10. [사이트 단위 판정: `verify_site`](#10-사이트-단위-판정-verify_site)
11. [place 단위 판정: 유명도 점수](#11-place-단위-판정-유명도-점수)
12. [`repo.py` 계약 — SQL 하나하나](#12-repopy-계약--sql-하나하나)
13. [설정값 전체 목록](#13-설정값-전체-목록)
14. [불변식과 실패 모드](#14-불변식과-실패-모드)
15. [실측 관측 결과](#15-실측-관측-결과)
16. [읽으면서 걸릴 만한 함정들](#16-읽으면서-걸릴-만한-함정들)

---

> **개정 이력 (2026-08-25)** — §8·§11·§13·§15는 아래 변경을 반영해 갱신됐다.
> 1. **임베딩이 기본 신호가 됨** — 예전엔 `규칙 점수 < 임계`일 때만 붙는 보강 tier였다.
>    같이 유사도 티어를 0.90/0.88/0.86으로 올렸다(옛 0.73 티어는 변별비 1.00 = 무작위였다).
> 2. **지역 토큰 4등급 → 위치(LOC) 사다리 1개** — 행정 계층이 아니라 주소 일치 강도로 등급을
>    매긴다. 제네릭 `sublocality` 타입 때문에 번지 숫자가 25점을 받던 버그가 함께 사라졌다.
> 3. **단독 통과 금지 게이트**(`MIN_SIGNALS=2`) 추가.
> 4. **배점을 실측 변별비로 재산정**, `phone`/`station`/LOC/임베딩 티어를 `.env`로 노출.
> 5. **place 버림이 게이트 4종으로 분리** — `low_rating`/`few_ratings`/`no_mention`/`low_score`.
>    `rating`은 점수에서 빠지고 게이트로만 쓴다.
> 6. `~역` 정규식이 `지역`·`미역` 같은 평범한 명사를 역 이름으로 잡던 버그 수정.
>
> 결과: 글 변별비 **1.42 → 8.10**, place 생존 **78 → 35/100**.

## 1. 한 문장 요약

**크롤러가 긁어온 블로그 글 더미에서 "정말 그 장소를 다룬 글"만 남기고, 그 결과로 장소의 유명도 점수를 매겨 무명 장소를 버리는 FastAPI 서비스.**

두 층의 판정이 있다. 이 둘을 구분하는 게 코드 이해의 출발점이다.

| 층 | 단위 | 질문 | 결과 저장처 |
| :--- | :--- | :--- | :--- |
| **글 판정** | 블로그 글 1건 | "이 글이 그 장소 얘기인가?" | `crawl-validate.raw_data` (통과 글만) |
| **place 판정** | 장소 1건 | "이 장소가 DB에 남을 만큼 유명한가?" | `google.score` / `google-discard` |

---

## 2. 파이프라인에서의 위치

```
nearby.py        격자 스캔으로 후보 장소 수집          → source
     ↓
google.py        Google Places Details 호출·적재       → google
     ↓
crawl.py(관제탑) → naverService / tistoryService /
                   noteService / amebloService /
                   hatenaService / siteService        → crawl-data
     ↓
validate.py      ★ 이 문서                            → crawl-validate, google.score, google-discard
     ↓
llm.py           통과한 글을 LLM으로 요약·분류         → crawl-result
     ↓
repo.exportRegionToPlace()                            → 실서비스 place 테이블
```

### 2.1 설계 원칙 — "버림은 validate만 한다"

`google.py`는 Google API 응답을 **가공 없이 원본 그대로** 컬럼에 담기만 하고 **어떤 장소도 거르지 않는다.**
크롤 서비스들도 **긁어서 저장만** 하고 검증하지 않는다.

버림 판단, 유명도 점수, 검증 가중치는 **전부 `validate.py`가 소유**한다.

> **왜?** 임계·가중치는 실데이터를 보며 계속 튜닝해야 하는 값이다.
> 적재 단계에서 굳혀 저장하면 튜닝할 때마다 **전량 재적재**(= Google API 재호출 = 돈)가 필요해진다.
> 원본만 저장해 두고 파생값은 검증 시점에 계산하면, `.env` 한 줄만 바꿔 즉시 재검증할 수 있다.
>
> 이 원칙 때문에 `google` 테이블에 `reviews`, `address_components`, `types`가 **원본 JSON 문자열**로
> 들어 있다. 보기엔 비정규화처럼 보이지만 의도된 것이다.

---

## 3. 데이터 모델 — 무엇을 읽고 무엇을 쓰는가

### 3.1 읽는 테이블

#### `google` — 앵커(정답 기준)의 원천

validate가 쓰는 컬럼만 추리면:

| 컬럼 | 타입 | validate에서의 용도 |
| :--- | :--- | :--- |
| `id` | BIGINT | `place_id`. `crawl-data.id`, `crawl-validate.place_id`와 같은 값 |
| `google_id` | VARCHAR | `google-discard`의 식별자. **NULL이면 앵커 조인 실패 = 정합성 파손** |
| `name_ko` | VARCHAR | LLM 판정 프롬프트의 `summary`에만 사용 |
| `formattedAddress` | VARCHAR | 위와 동일. **점수 계산에는 안 쓴다** |
| `phone` | VARCHAR | `nationalPhoneNumber` 원본 → `_phone_core()`로 가공 |
| `editorial_summary` | TEXT | `ref_text`의 맨 앞에 `[Google 설명] ...`로 붙음 |
| `reviews` | LONGTEXT | **JSON 문자열**. 앵커의 핵심 재료. 최대 5건 |
| `address_components` | TEXT | **JSON 문자열** `{"ko":[...], "ja":[...], "en":[...]}`. 지역 토큰의 원천 |
| `rating` | FLOAT | 유명도 점수의 `10·rating` 항 |
| `user_rating_count` | INT | 유명도 점수의 `15·log10(1+urc)` 항 |

> `reviews`와 `address_components`는 **Python이 아니라 MySQL에 문자열로** 들어 있다.
> validate가 `json.loads()`로 매번 파싱한다 (`parse_reviews`, `build_anchor`).

#### `crawl-data` — 검증 대상 원문

| 컬럼 | 용도 |
| :--- | :--- |
| `id` | google.id 참조 (= place_id) |
| `site_name` | `naver` / `tistory` / `note` / `ameblo` / `hatena` / `site` |
| `status` | 크롤 성공 여부. **validate는 이 컬럼을 안 본다** (raw_data 유무만 봄) |
| `raw_data` | 글 여러 개를 `\n\n---\n\n`로 이어붙인 문자열 |

PK가 `(id, site_name)`이므로 place당 사이트별 1행이다.

#### `crawl-site` — 사이트별 언어

```sql
INSERT ... VALUES ('naver','ko'), ('tistory','ko'), ('note','ja'),
                  ('ameblo','ja'), ('hatena','ja'), ('site','en');
```

이 `lang`은 **크롤 서비스의 검색 언어**다. 예전엔 validate도 지역 토큰을 이 언어로 골라
대조했지만, 지금은 LOC이 언어를 가리지 않는 합집합 매칭이라 validate는 쓰지 않는다.
`crawl-site`의 **행 수**는 `findReadyToValidate`에서 "모든 사이트 크롤이 끝났나" 판정의 분모로도 쓰인다.

### 3.2 쓰는 테이블

#### `crawl-validate` — 사이트별 검증 결과

```sql
place_id   BIGINT      -- google.id
site_name  VARCHAR(50)
verified   BOOLEAN     -- 통과 글이 1건이라도 있으면 TRUE
confidence INT         -- 통과 글 중 최고 점수 (min(best,100))
raw_data   LONGTEXT    -- 통과한 글만 다시 `\n\n---\n\n`로 join
```

**중요:** 통과하지 못한 사이트도 `verified=FALSE`로 **행을 반드시 남긴다.**
`findReadyToValidate`가 "`crawl-validate`에 행이 없으면 미검증"으로 판단하기 때문에,
행을 안 남기면 같은 place를 무한히 다시 내준다. (§14 불변식)

#### `google` (UPDATE) — 유명도 점수

`updatePlaceScores()`가 `score`, `score_top3` 두 컬럼을 갱신한다. 추천 정렬 키로도 쓰인다.

#### `google-discard` — 버린 대상 격리

```sql
google_id  VARCHAR
stage      VARCHAR(30)  -- 항상 'verify'
reason     VARCHAR(50)  -- 'few_reviews' | 'low_score'
detail     TEXT         -- JSON. 임계 튜닝의 근거 데이터
```

---

## 4. 기동과 호출

### 4.1 서버

```python
PORT = int(os.getenv("VALIDATE_PORT", "8109"))
app = FastAPI(title="Validation Service (multi-signal)")

if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=PORT)
```

`.env`의 `VALIDATE_PORT=8109`.

### 4.2 엔드포인트

| 메서드 | 경로 | 하는 일 |
| :--- | :--- | :--- |
| `POST` | `/` | **검증 대기 1건**을 처리한다 (drain 계약) |
| `GET` | `/status` | 현재 설정값·분석기 상태를 JSON으로 덤프 |

`POST /` 는 **한 번에 한 place만** 처리한다. 배치가 아니다.
요청 바디는 `{"region": "jp-tokyo"}` (생략하면 `REGION_CODE` 기본값).

응답 `status` 값 4가지:

| status | 의미 | 관제탑의 반응 |
| :--- | :--- | :--- |
| `success` | 검증 통과, 살아남음 | 계속 |
| `discarded` | 버림 (`reason` 동봉) | 계속 |
| `done` | 검증 대기 대상이 없음 | 루프 종료 |
| `error` | **앵커 없음 = DB 파손** | **즉시 중단** |

### 4.3 관제탑(`crawl.py`)이 도는 방식

```python
# crawl.py:106  _drain_validate()
for _ in range(cap):
    r = await client.post(VALIDATE_URL, json={"region": region})
    d = r.json()
    if d["status"] == "done":  break        # 대기 없음 → 정상 종료
    if d["status"] not in ("success","discarded"):
        logger.error(...); break            # error → 폴백 없이 중단
    counts[status] += 1
```

`POST /crawl/validate/{region}` 으로 시작하며, 대기가 없어질 때까지(또는 `batch`건까지) 반복 호출한다.

> **`error`에서 왜 멈추는가:** `error` 응답은 DB에 아무것도 기록하지 않는다.
> 계속 돌면 `findReadyToValidate`가 **같은 place를 무한히 다시 내준다.**
> 멈춰서 사람이 DB를 확인하게 하는 게 맞다.

### 4.4 동시성 — 실제로는 단일 실행

엔드포인트가 `async def`인데 **내부 작업은 전부 동기 블로킹**이다
(형태소 분석, 임베딩 인코딩, LLM 서브프로세스, DB 커넥션).

즉 uvicorn 이벤트 루프를 붙잡은 채로 돈다 → **한 번에 한 요청만** 처리된다.
관제탑이 순차 drain하므로 문제가 되지 않지만, 코드에는 미래 대비 흔적이 남아 있다:

```python
_tls = threading.local()   # Sudachi Tokenizer는 스레드 안전이 아님
```

주석에도 명시돼 있다 — *"현재 엔드포인트는 async def라 단일 실행이지만, 동기 def로 바뀌면 스레드풀에서 병렬로 돈다"*.

---

## 5. 파일 전체 지도

`validate.py`를 위에서 아래로 읽을 때의 구역 구분:

| 줄 | 구역 | 내용 |
| :--- | :--- | :--- |
| 1–14 | 모듈 docstring | 설계 요약 |
| 15–30 | import | `repo`(DB), `llm_cli`(LLM 어댑터) |
| 32–120 | **설정 상수** | `.env`에서 읽는 모든 튜닝값 + 임베딩 티어 |
| 122–160 | 정규식 · 전역 상태 | `_STATION_RE`, `_NOT_STATION_SUFFIX`, 분석기 캐시 |
| 162–255 | **위치(LOC) 신호부** | `_LOC_W` 사다리, `norm_addr()`, `street_key()`, `_digits()` |
| 258–264 | `_phone_core()` | 전화번호 정규화 |
| 267–400 | **명사 추출부** | 분석기 로딩, 스크립트 분리, `_nouns()` |
| 402–470 | **신호 계산부** | `_has_phone` `find_stations` `_station_hit` `_loc_score` `_noun_score` |
| 473–500 | 임베딩 | `_get_embed_model` `_embed_bonus` |
| 503–516 | LLM 판정(옵션) | `_llm_judge` |
| 519–615 | **앵커 구성부** | `parse_reviews` `review_texts` `build_review_text` `build_anchor` |
| 662–715 | **판정부** | `score_article` `verify_site` |
| 718–790 | **엔드포인트** | `validate_one` — 전체 오케스트레이션 |
| 793–~ | `/status` | |

> 줄 번호는 개편(2026-08-25) 직후 기준이라 이후 수정으로 어긋날 수 있다. 함수명으로 찾는 편이 안전하다.

### 5.1 전역 가변 상태

지연 로딩 캐시들이다. 프로세스 수명 동안 유지된다.

```python
_tls = threading.local()          # .kiwi, .sudachi (스레드별)
_kiwi_broken = False              # 한 번 실패하면 다시 시도 안 함
_sudachi_broken = False
_sudachi_dict = None              # Dictionary는 불변 → 프로세스 공유
_sudachi_dict_lock = threading.Lock()
_embed_model = None
_embed_broken = False
```

`*_broken` 플래그가 핵심이다. 라이브러리 미설치·로딩 실패 시 **한 번만 경고 로그를 찍고 영구히 폴백**한다.
매 글마다 import를 재시도하면 느려지기 때문.

---

## 6. 핵심 개념: 앵커(anchor)

**앵커 = "정답지"**. Google이 준 데이터로 만든, "이 장소는 이런 장소다"를 나타내는 dict.
place 1건당 1번 만들어(`build_anchor`) 그 place의 모든 글 채점에 재사용한다.

```python
{
  "phone_core":  "12345678",          # 전화번호 뒤 2블록만 숫자로
  "area":        {"ko": [{"t":"原町田","w":30}, ...],
                  "ja": [...], "en": [...]},   # 언어별 지역 토큰
  "stations":    {"町田駅", "마치다역"},        # 역 이름 집합
  "ref_proper":  {"一蘭", "大星ビル", ...},     # 리뷰 top-20 고유명사
  "ref_common":  {"ラーメン", "とんこつ", ...},  # 리뷰 top-20 일반명사
  "ref_text":    "[Google 설명] ...\n\n---\n\n리뷰1번역\n\n---\n\n리뷰1원문\n\n---\n\n...",
  "summary":     "이치란 마치다 / 일본 〒194-... / (ref_text 앞 250자)",
  "_ref_vec":    None,                # 임베딩 벡터 캐시 (첫 사용 시 채워짐)
}
```

### 6.1 앵커의 재료는 사실상 "리뷰"다

`ref_text`, `ref_proper`, `ref_common`, `stations`, `_ref_vec` — 전부 **리뷰 텍스트에서 파생**된다.
그래서 리뷰가 없으면 앵커를 만들어도 모든 신호가 0이 된다.
→ 그래서 §7.3의 리뷰 개수 게이트가 **앵커 생성보다 먼저** 실행된다.

### 6.2 `ref_text`는 번역문과 원문을 **둘 다** 담는다

```python
def review_texts(rv: dict) -> list:
    out = []
    for key in ("text", "originalText"):
        obj = rv.get(key)
        t = obj.get("text") if isinstance(obj, dict) else (obj if isinstance(obj, str) else None)
        if t and t not in out:
            out.append(t)
    return out
```

Google 리뷰 객체는 요청 `languageCode`로 번역된 `text`와 원어 그대로인 `originalText`를 함께 준다.

- `text`(ko 번역)만 쓰면 → note/ameblo/hatena(ja)와 키워드가 통째로 안 겹친다
- `originalText`(ja 원문)만 쓰면 → naver/tistory(ko)가 손해

그래서 **둘 다 담는다.** 적재 시 `reviews`를 원본 JSON으로 저장해 뒀으므로 **추가 API 호출 0회**.
덤으로 `stations`도 `~駅`(원문)과 `~역`(번역문)을 동시에 확보한다.

> 방어적 파싱에 주목: `obj`가 dict일 수도 str일 수도 있다고 보고 둘 다 처리한다.
> Google API 응답 형태 변화에 대한 대비다.

### 6.3 `build_anchor()` 라인별

```python
def build_anchor(place: dict) -> dict:
    # ① addressComponents 파싱 → 언어별 지역 토큰
    components = json.loads(place.get("address_components") or "{}")
    area = {lang: area_tokens(comps) for lang, comps in components.items()}

    # ② 리뷰 + editorialSummary → 지문(ref_text)
    ref_text = build_review_text(place)

    # ③ 지문에서 명사 추출 (고유/일반 분리)
    ref_n = _nouns(ref_text)

    # ④ ★ 지명 강등 — 이중 계산 방지
    area_cores = set()
    for toks in area.values():
        for tk in toks:
            t = tk.get("t", "")
            area_cores.add(t)
            core = _ADMIN_SUFFIX.sub("", t)       # '町田市' → '町田'
            if len(core) >= 2:
                area_cores.add(core)
    for w in [w for w in ref_n["proper"] if any(w == c or w in c for c in area_cores)]:
        ref_n["common"][w] += ref_n["proper"].pop(w)   # 고유 → 일반으로 이동

    # ⑤ 상위 N개만 집합으로
    ref_proper = set(k for k, _ in ref_n["proper"].most_common(TOP_PROPER))   # 20
    ref_common = set(k for k, _ in ref_n["common"].most_common(TOP_COMMON))   # 20

    # ⑥ 역 이름: 지문 + 지역 토큰 양쪽에서 수집
    stations = set(_STATION_RE.findall(ref_text))
    for toks in area.values():
        for tk in toks:
            for st in _STATION_RE.findall(tk.get("t", "")):
                stations.add(st)
    ...
```

**④번 지명 강등이 왜 있는가:**
`渋谷`/`시부야` 같은 지명은 **area 신호에서 이미 +8~30을 받고 있다.**
고유명사로 또 세면 같은 근거를 두 번 계산한다. 게다가 리뷰엔 지명이 흔해서,
그대로 두면 *"같은 동네의 다른 가게"* 글이 고득점으로 통과한다.

- **ja**: Sudachi가 `固有名詞/地名` 태그를 주므로 `_nouns()` 안에서 이미 걸러진다
- **ko**: Kiwi에는 `NNP` 하위 구분이 없어서 지명이 고유명사로 남는다 → 여기서 area 토큰과 대조해 강등

**버리지 않고 강등만 한다.** 배점이 작은 쪽(`W_COMMON=2`)으로 옮길 뿐이다.

---

## 7. 요청 1건의 전체 흐름

`validate_one()` (513–597줄)을 순서대로 따라간다.

### 7.1 대상 조회

```python
region = (payload or {}).get("region", DEFAULT_REGION)
place = repo.findReadyToValidate(region)
if not place:
    return {"status": "done", ...}
place_id = place["place_id"]
```

`findReadyToValidate`가 **대상 1건 + 앵커 원본을 한 쿼리로** 가져온다 (§12.1).

### 7.2 앵커 정합성 검사 — 폴백을 두지 않는다

```python
if place.get("google_id") is None:
    logger.error(f"[validate] anchor(google) 없음 — 중단. place_id={place_id}, ...")
    return {"status": "error", ...}
```

`google.google_id`는 스키마상 `NOT NULL`이다. 그러니 여기서 `None`이면
**`crawl-data`는 있는데 `google` 행이 없다** = 데이터 정합성 파손이다.

건너뛰거나 자동 discard하지 **않는다.** 그러면 파손이 조용히 묻혀 더 위험하다.
사람이 DB를 직접 확인해야 한다. (`repo`가 `INNER JOIN`이 아니라 `LEFT JOIN`을 쓰는 이유도 이것 — §12.1)

### 7.3 리뷰 개수 게이트 — 앵커 **생성 전에** 자른다

```python
review_count = sum(1 for rv in parse_reviews(place) if review_texts(rv))
if review_count < MIN_REVIEW_COUNT:
    repo.saveDiscard(place.get("google_id"), "verify", "few_reviews", detail)
    repo.saveValidateResult(region, place_id, "google_review", False, 0, "")   # ★ 실패 표식
    return {"status": "discarded", "reason": "few_reviews", ...}
```

**세는 대상은 "본문이 있는 리뷰 수"다.** `user_rating_count`(총 평점 수)가 아니다.
평점이 50개여도 본문은 0건일 수 있고, 앵커 재료가 되는 건 본문뿐이다.

```python
MIN_REVIEW_COUNT = min(int(os.getenv("VALIDATE_MIN_REVIEW_COUNT", "5")), 5)
#                  ^^^^ 5로 clamp
```

> **왜 5로 clamp하는가:** Google Places API가 `reviews`를 **최대 5건**만 준다.
> 6 이상으로 설정하면 **모든 place가 탈락**한다. 그래서 코드가 강제로 막는다.
> 즉 `5` = "리뷰 5개 이상"과 동치이며 이게 최대 엄격 설정이다.

`repo.saveValidateResult(..., "google_review", False, 0, "")` 줄이 중요하다.
`google-discard`에만 기록하고 `crawl-validate`에 아무 행도 안 남기면
`findReadyToValidate`가 이 place를 **영원히 다시 내준다.** (§14 불변식 1)

### 7.4 앵커 구성 및 부속 데이터 조회

```python
anchor = build_anchor(place)
rows = repo.getCrawlDataRows(region, place_id)   # 사이트별 원문
```

### 7.5 `google_review` 주입 — 정답 지문을 소스로

```python
review_text = anchor["ref_text"]
repo.saveValidateResult(region, place_id, "google_review", True, 100, review_text)
verified_sites += 1
```

리뷰·설명 자체를 **검증 통과한 소스 하나로 취급**해 `crawl-validate`에 넣는다.
`llm.py`가 이걸 최우선 자료로 쓴다. `conf=100` 고정.

`google_review`는 `crawl-site` 테이블에 **없는** 가상 사이트 이름이다.
그래서 `findReadyToValidate`의 `COUNT(DISTINCT site_name) >= total_site_count` 판정에도 영향이 없다.

§7.3 게이트를 통과했으므로 `ref_text`는 **반드시 비어있지 않다.**

### 7.6 사이트별 검증 루프

```python
for r in rows:
    site = r["site_name"]
    verified, conf, kept = verify_site(site, r.get("raw_data") or "", anchor)
    repo.saveValidateResult(region, place_id, site, verified, conf, kept)
    if verified: verified_sites += 1
    results.append({"site": site, "verified": verified, "confidence": conf, "kept_len": len(kept)})
```

`saveValidateResult`가 **사이트마다 DB 커넥션을 새로 연다.** place 1건당 커넥션 6~7개.

### 7.7 유명도 점수 산출 → 버림 판정

§11에서 상세히 다룬다.

---

## 8. 신호 계산 — 함수별 상세

`score_article()`이 4개 규칙 신호를 합산한다.

```python
def score_article(text: str, anchor: dict, norm_text: str = None):
    """규칙 점수 → (점수, hits, 발화 신호 수)."""
    if not text:
        return 0, [], 0
    score, hits, fired = 0, [], 0
    if _has_phone(text, anchor["phone_core"]):
        score += W_PHONE; hits.append("phone"); fired += 1
    if _station_hit(text, anchor["stations"]):
        score += W_STATION; hits.append("station"); fired += 1
    lc, lh = _loc_score(text, norm_text or norm_addr(text), anchor["loc"])
    if lc:
        score += lc; hits.append(f"{lh}+{lc}"); fired += 1
    nb, nh = _noun_score(text, anchor)
    if nb:
        score += nb; hits.append(nh); fired += 1
    return score, hits, fired
```

세 번째 반환값 `fired`가 **단독 통과 금지 게이트**(`MIN_SIGNALS`)의 입력이다.
`hits`는 사람이 읽는 디버그 문자열이라 개수를 세는 데 쓰면 안 된다.

`hits`는 **사람이 읽는 디버그 문자열 리스트**다 (`["phone", "area+25", "noun(p2+8/c3+6)"]`).
점수 계산에는 쓰이지 않고 로그와 `google-discard.detail`에만 들어간다.

> 배점 50/35/30/20은 코드에 **하드코딩**돼 있다 (명사 배점만 `.env` 노출).
> 튜닝하려면 소스를 고쳐야 한다.

### 8.1 전화번호 — `_phone_core()` / `_has_phone()`

```python
_PHONE_RE = re.compile(r"\d[\d\-\s().]{5,}\d")

def _phone_core(phone: str) -> str:
    """전화번호 뒤 2토큰(가입자 번호)만 숫자로. 국가/지역번호 앞자리는 무시."""
    groups = [g for g in re.split(r"[^\d]+", (phone or "").strip()) if g]
    if not groups:
        return ""
    return "".join(groups[-2:]) if len(groups) >= 2 else groups[-1]
```

`"042-123-4567"` → `groups = ["042","123","4567"]` → 뒤 2개 → `"1234567"`

**앞자리를 버리는 이유:** 표기가 제각각이다.
`+81 42-...` / `042-...` / `81-42-...` — 국가·지역번호는 신뢰할 수 없다.
가입자 번호(뒤 2블록)만 맞으면 사실상 유일하다.

```python
def _has_phone(text: str, core: str) -> bool:
    if not core or len(core) < 6:      # 6자리 미만이면 우연 일치 위험 → 포기
        return False
    for m in _PHONE_RE.findall(text or ""):
        groups = [g for g in re.split(r"[^\d]+", m) if g]
        cand = "".join(groups[-2:]) if len(groups) >= 2 else groups[-1]
        if cand == core or cand.endswith(core) or core.endswith(cand):
            return True
    return False
```

글에서 "전화번호 모양"을 다 뽑아 같은 방식으로 정규화한 뒤, **양방향 접미사 매칭**한다.
`endswith`를 양쪽으로 보는 건 한쪽에 지역번호가 더 붙어 있는 경우를 잡기 위해서다.

### 8.2 위치(LOC) — 주소 일치 강도 사다리

예전엔 행정 계층 4등급(동30/구25/시20/도8)을 `max`로 취했다. 지금은 **얼마나 확실한
증거인가**로 등급을 매긴다. 축이 바뀐 것이지 신호가 늘어난 게 아니다 — 여전히 LOC 하나다.

#### 왜 바꿨나

옛 25점 버킷이 `{"sublocality_level_1", "ward", "sublocality"}`였는데, Google은
**`sublocality_level_1~4` 전부에 제네릭 `sublocality`를 같이 달아준다.**

```
'原町田'  ['sublocality_level_2','sublocality']  → 30  ✓
'６丁目'  ['sublocality_level_3','sublocality']  → 25  ✗ 숫자가 '구' 취급
'１９'    ['sublocality_level_4','sublocality']  → 25  ✗
'町田市'  ['locality']                           → 20  ✓
```

`_area_score`가 `t in text` 단순 부분문자열 매칭이라 **아무 글에나 `"1"`이 있으면 +25**,
임계 20을 넘겨 단독 통과했다. 실측에서 통과 글의 32%가 이 경로였다.

숫자를 버리는 대신 **조합해서 쓰면** 강력한 증거가 된다 — `原町田6-19-15`는 사실상
유일해서 5,211건 대조에서 오탐 0건이었다.

#### 사다리

| 단계 | 조건 | 점수 | 발화율 | 오탐율 | 변별비 |
| :--- | :--- | ---: | ---: | ---: | ---: |
| `addr3` | 지명 + 丁目·番地·号 | 50 | 2.25% | 0.02% | **117.0** |
| `addr2` | 지명 + 丁目·番地 | 36 | 0.52% | 0.06% | 9.0 |
| `num3` | 숫자 3개만 | 30 | 0.35% | 0.08% | 4.5 |
| `dong` | 동/마을 이름만 | 22 | 7.48% | 1.21% | 6.2 |
| `si` | 시/구 이름만 | 6 | 22.97% | 15.37% | 1.5 |
| `pref` | 도/현 이름만 | **0** | 3.91% | 10.13% | **0.4** |

**`pref`가 0점인 이유**: 변별비가 1 미만 — 무관한 앵커에서 **오히려 더 자주** 발화한다.
사다리 구조 탓이다. 진짜 앵커에선 `dong`/`si`가 먼저 맞아 `pref`까지 내려오지 않는데,
가짜 앵커에선 앞 단계가 다 실패해 `pref`만 남고 `東京都`는 어차피 맞는다. 정보가 없다.

**숫자 2개만**(`6-19`)은 사다리에 아예 없다 — 진짜 7건 vs 오탐 16건(변별비 1.3)으로
날짜·가격·페이지 번호에 다 걸린다. **숫자 3개가 안전과 노이즈의 경계선이다.**

#### `street_key()` — 앵커 재료

```python
{"dong": {"原町田", "Haramachida"},        # sublocality_level_2, neighborhood
 "si":   {"町田市", "Machida"},            # sublocality_level_1, ward, locality, admin_area_2
 "pref": {"東京都", "Tokyo"},              # administrative_area_level_1
 "nums": ["6", "19", "15"]}               # sublocality_level_3, _4, premise(숫자만)
```

- **이름은 언어를 가리지 않고 한 집합에 모은다.** 예전엔 `crawl-site.lang`으로 글의 언어를
  골라 그 언어 토큰하고만 대조했는데, 그러면 한자로 주소를 적은 한국어 블로그를 놓친다.
  덤으로 `lang='en'`이라 한 번도 대조되지 않던 로마자 토큰이 살아났다.
- 숫자·1글자 토큰은 이름 집합에서 **제외**한다(`_NUM_ONLY`) — 번지수가 지명 행세하던 버그의 차단막.
- `premise`엔 건물명(`大星ビル`)도 섞여 있어 숫자가 나오는 것만 고른다.

#### `norm_addr()` — 표기 흔들림 흡수

```
NFKC(전각→반각) → [－−ー‐] 통일 → 한자숫자丁目 변환
                → 丁目/番地/番 → '-' → 号 삭제 → 중복 하이픈 정리

原町田６丁目１９番１５号 ┐
原町田6-19-15           ├→  原町田6-19-15
原町田六丁目19-15        ┘
```

⚠️ `番`·`号`를 기계적으로 치환하므로 `一番人気`→`1-人気`처럼 일반 문장도 망가진다.
**주소 패턴 검색에만** 쓰고 명사 추출 등에는 절대 넘기지 않는다.

#### 세 가지 실무 문제와 대응

| 문제 | 대응 | 근거 |
| :--- | :--- | :--- |
| **끝자리(号) 차이** — 지도마다 다르고 캐주얼 표기에서 생략 | `addr2`로 丁目+番地까지만 요구 | 号를 빼면 37→44건(+19%), 오탐은 0→2건뿐 |
| **번역** — Google이 `ko`로도 지명을 로마자로만 준다(100건 중 98건) | `num3`(숫자만 매칭)로 우회 | ja 5.6% vs ko 0.5%로 11배 차이. `num3`는 ko에서 `addr2`의 1.8배 |
| **구주소/신주소** — 住居表示 실시 전 地番, 町名 변경 | **원리적으로 불가.** 위치를 필수가 아닌 보너스로 둔다 | 못 맞아도 감점 없음. 정령시 승격 등은 `_GAP`이 흡수 |


### 8.3 역/랜드마크 — `_station_hit()`

```python
_STATION_RE = re.compile(r"[\w぀-ヿ㐀-鿿]{1,10}駅|[가-힣]{1,10}역")

def _station_hit(text: str, stations: set) -> bool:
    return any(s and s in text for s in stations)
```

앵커 만들 때 `ref_text`와 지역 토큰에서 `~駅` / `~역` 패턴을 정규식으로 긁어 집합으로 모아 두고,
글에 그 문자열이 있으면 통과. 불리언이라 **몇 개가 맞든 +35 한 번**이다.

> `\w`는 Python3에서 유니코드 단어 문자를 포함하므로 이 정규식은 꽤 넓게 잡는다.
> `"新宿駅"`뿐 아니라 `"JR町田駅"` 같은 것도 잡힌다.

### 8.4 명사 겹침 — 이 파일에서 가장 복잡한 부분

#### 8.4.1 왜 형태소 분석이 필요한가

원래는 CJK **bigram**(2글자씩 잘라 겹침 세기)이었다. 문제는 조사·어미가 노이즈로 들어가는 것.
`"라멘을"` → `["라멘", "멘을"]` 에서 `"멘을"`은 아무 의미 없는데 카운트된다.

→ 형태소 분석기로 **명사만** 남긴다.

| 언어 | 분석기 | 남기는 품사 |
| :--- | :--- | :--- |
| 한국어 | `kiwipiepy` | `NNG`(일반명사), `NNP`(고유명사) |
| 일본어 | `SudachiPy` (mode A) | `普通名詞`, `固有名詞` |
| 폴백 | — | CJK bigram, **전부 일반명사 취급** |

```python
_KO_KEEP = ("NNG", "NNP")
_JA_KEEP = ("普通名詞", "固有名詞")
_MIN_CJK = 2      # 1글자 명사(店/区/중)는 범용 노이즈라 버린다
```

#### 8.4.2 분석기 지연 로딩

```python
def _get_kiwi():
    global _kiwi_broken
    if _kiwi_broken:
        return None                 # 한 번 실패했으면 재시도 안 함
    kiwi = getattr(_tls, "kiwi", None)
    if kiwi is None:
        try:
            from kiwipiepy import Kiwi
            kiwi = Kiwi()
            _tls.kiwi = kiwi
        except Exception as e:
            _kiwi_broken = True
            logger.warning(f"... bigram 폴백: {e}")
            return None
    return kiwi
```

```python
def _get_sudachi():
    """일본어 분석기. (tokenizer, mode) 반환. 분해 단위는 mode A(가장 잘게)."""
    ...
    if _sudachi_dict is None:
        with _sudachi_dict_lock:        # 더블 체크 락
            if _sudachi_dict is None:
                _sudachi_dict = Dictionary()
    tok = (_sudachi_dict.create(), SplitMode.A)
    _tls.sudachi = tok
```

- `Dictionary`(사전, ~72MB)는 **불변이라 프로세스 공유**, 더블 체크 락으로 1회만 로드
- `Tokenizer`는 **스레드 안전이 아니라 스레드별**(`_tls`)로 생성
- **mode A** = 가장 잘게 분해. `"東京国際空港"` → `["東京","国際","空港"]`

> `requirements.txt`에서 `sudachidict-core==20260723`을 **날짜 버전으로 핀**한 이유:
> 사전이 바뀌면 추출 결과가 바뀌어 점수가 소리 없이 변한다.

#### 8.4.3 스크립트 분리 — `_script()` / `_segments()`

이게 이 부분에서 제일 중요한 아이디어다.

```python
def _script(ch: str):
    """문자 → "ko"(한글) / "ja"(가나·한자) / None(그 외)."""
    o = ord(ch)
    if 0xAC00 <= o <= 0xD7A3 or 0x1100 <= o <= 0x11FF or 0x3130 <= o <= 0x318F:
        return "ko"
    if (0x3040 <= o <= 0x30FF or 0x31F0 <= o <= 0x31FF
            or 0x3400 <= o <= 0x9FFF or 0xF900 <= o <= 0xFAFF):
        return "ja"
    return None
```

```python
def _segments(text: str) -> list:
    """스크립트가 같은 문자끼리 묶어 [(lang, 구간)] 로 자른다."""
```

**왜 필요한가:** `ref_text`는 리뷰 번역문(ko)과 원문(ja)을 **한 문자열에 이어붙인 것**이라 언어가 섞여 있다.
여기에 분석기 둘을 그냥 다 돌려 합치면, **일본어 분석기가 한글 덩어리를 미등록어로 잡아
`名詞,普通名詞`(가짜 명사)를 뱉는다** — 없애려던 조사 노이즈가 그대로 재발한다.

그래서 한글 구간은 Kiwi에만, 가나·한자 구간은 Sudachi에만 준다.

> 이 방식의 부작용: 문장 중간에 언어가 바뀌면 **문맥이 잘려** 분석 정확도가 약간 떨어진다.
> 가짜 명사가 생기는 것보다는 낫다는 판단.

#### 8.4.4 `_nouns()` 본체

```python
def _nouns(text: str) -> dict:
    proper, common = Counter(), Counter()
    if not text:
        return {"proper": proper, "common": common}
    text = unicodedata.normalize("NFKC", text)   # 전각영숫자·반각가나 통일

    # ① 라틴/숫자는 언어 무관 → 보수적으로 common
    for m in _LATIN_TOK.findall(text):           # [A-Za-z0-9]{2,}
        common[m.lower()] += 1

    kiwi = _get_kiwi()
    sudachi = _get_sudachi()
    if kiwi is None and sudachi is None:
        _bigram_into(common, text)               # ② 둘 다 없으면 통째로 폴백
        return {"proper": proper, "common": common}

    # ③ 스크립트 구간별로 해당 분석기에 넘김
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
                        # ④ 固有名詞 중 地名은 area 신호와 중복 → common으로 강등
                        is_proper = pos[1] == "固有名詞" and pos[2] != "地名"
                        (proper if is_proper else common)[m.surface()] += 1
            else:
                _bigram_into(common, seg)        # ⑤ 그 언어 분석기만 없을 때
        except Exception as e:
            logger.warning(...)
            _bigram_into(common, seg)            # ⑥ 런타임 예외도 구간 단위 폴백
    return {"proper": proper, "common": common}
```

**폴백이 3중이다** (②전체 / ⑤언어별 / ⑥구간별 예외). 분석기가 어떤 이유로 죽어도 서비스는 돈다.

**NFKC 정규화**는 전각 `１２３` ↔ 반각 `123`, 반각 가나 ↔ 전각 가나를 통일한다.
`_loc_score`의 **이름 매칭**은 이 정규화를 하지 않는다 — 숫자열 매칭만 `norm_addr()`이 통일한다 (§16.2).

#### 8.4.5 `_noun_score()` — 점수화

```python
def _noun_score(text: str, anchor: dict):
    ref_p, ref_c = anchor.get("ref_proper") or set(), anchor.get("ref_common") or set()
    if not ref_p and not ref_c:
        return 0, ""
    n = _nouns(text)
    art = set(n["proper"]) | set(n["common"])   # ★ 글 쪽은 태그를 따지지 않는다
    hp, hc = len(ref_p & art), len(ref_c & art)
    sp = min(hp * W_PROPER, CAP_PROPER)         # 4점씩, 최대 12
    sc = min(hc * W_COMMON, CAP_COMMON)         # 2점씩, 최대 8
    if not (sp or sc):
        return 0, ""
    return sp + sc, f"noun(p{hp}+{sp}/c{hc}+{sc})"
```

**핵심: 고유/일반 분류는 "기준(리뷰) 쪽에서만" 쓴다.**
글 쪽은 두 집합을 합쳐(`|`) "명사인가"만 본다.

> **왜?** 양쪽 다 태그가 맞아야 겹치는 구조로 짜면 **태그 오류가 곱해진다.**
> 리뷰에서 `固有名詞`로 잡힌 단어가 블로그 글에서는 `普通名詞`로 잡히면 겹침이 사라진다.
> 한쪽만 분류하면 오류가 선형으로만 누적된다.

**총 상한은 20(12+8)으로 묶여 있다.** 교체 전 bigram 방식(+0~20)과 같은 값이다.
주석에 명시돼 있다 — *"신호를 둘로 나눈 것이지 키워드 항목의 비중을 늘린 게 아니다.
늘리려면 임계도 같이 올려야 한다."*

`Counter`를 쓰지만 **빈도는 최종적으로 안 쓴다.** `most_common(20)`으로 상위를 고를 때만 쓰고,
그 뒤엔 `set`으로 바꿔 **종류 수**만 센다.

---

## 9. 옵션 tier — 임베딩과 LLM

규칙 점수가 애매할 때만 도는 **비용이 큰 보강 단계**들이다.
`verify_site()` 안에서 이 순서로 배치돼 있다:

```
규칙 점수 → (미달이면) 임베딩 → (여전히 애매 band면) LLM → 최종 판정
```

### 9.1 임베딩 — `_embed_bonus()`

**규칙 점수와 무관하게 항상 계산해 더한다.** (예전엔 `sc < 임계`일 때만 붙는 보강 tier)

```python
sim = float((anchor["_ref_vec"] * av).sum())   # 정규화했으므로 내적 = 코사인
for th, pt in _EMBED_TIERS:
    if sim >= th:
        return pt
return 0
```

| 유사도 | 점수 | 진짜 통과 | 가짜 통과 | 변별비 |
| ---: | ---: | ---: | ---: | ---: |
| ≥ 0.90 | 30 | 1.7% | 0.1% | 30.0 |
| ≥ 0.88 | 16 | 7.9% | 0.5% | 15.3 |
| ≥ 0.86 | 8 | ~24% | ~5% | 4.3 |

**옛 티어(0.88/0.83/0.78/0.73)의 하위 3개는 전부 무의미했다.** 이 모델은 유사도가 좁은
구간에 몰려 있어서 — 실측 평균이 진짜 0.837 대 무관 0.818로 겨우 0.019 차이다:

```
0.73 → 진짜 99.8% / 가짜 99.6%  (변별비 1.00, 완전 무작위)
0.78 → 95.0% / 91.6%  (1.04)
0.83 → 60.0% / 32.5%  (1.85)
```

`sc < 임계`일 때만 붙던 시절엔 이 무작위성이 가려져 있었다. 항상 가산으로 바꾸자마자
발화율이 99.8%가 되고 변별비가 4.04 → 1.39로 무너져서 티어를 다시 잡았다.

- 모델은 `intfloat/multilingual-e5-small` — **다국어**라 ko 리뷰 ↔ ja 블로그를 이어준다
- `"passage: "` 접두는 **e5 계열의 규약**이다. 빠뜨리면 성능이 떨어진다
- `anchor["_ref_vec"]`에 캐시 → 기준 텍스트는 place당 1회만 인코딩
- 글은 앞 **2000자만**. **로컬 추론**이라 외부 API 비용은 0
- 항상 켜지면서 인코딩 횟수가 약 1.9배로 늘었다(예전엔 규칙 미달 52%만)


### 9.2 LLM 판정 — `_llm_judge()`

```python
LLM_JUDGE_ENABLED = os.getenv("VALIDATE_LLM_JUDGE", "0") == "1"
CLI_TIMEOUT = int(os.getenv("VALIDATE_LLM_TIMEOUT", "60"))
```

```python
def _llm_judge(article: str, anchor: dict) -> bool:
    prompt = (
        f"기준 장소: {anchor.get('summary','')}\n---\n"
        f"글:\n{article[:1500]}\n---\n"
        "위 '글'이 '기준 장소'를 다룬 내용이면 YES, 아니면 NO. 오직 한 단어(YES/NO)로만 답해."
    )
    res = llm_cli.run(prompt, timeout=CLI_TIMEOUT)
    if res.failed_to_run:
        logger.warning(f"[llm-judge] 실패: {res.error}")
        return False                    # ★ 실패 = NO (보수적)
    out = res.stdout.strip().upper()
    return out.startswith("YES") or "YES" in out[:8]
```

`llm_cli.run()`은 **서브프로세스를 띄운다** (`claude --model ... --no-session-persistence -p "<프롬프트>"`).
`.env`의 `LLM_PROVIDER`가 `claude` / `agy` 중 어떤 CLI를 쓸지 결정하며,
이 어댑터는 `llm.py`, `siteService.py`와 공유한다.

- **호출 1건당 프로세스 1개, 최대 60초.** 애매 band 글이 많으면 처리량이 급락한다
- 실패 시 `False`(NO) — 보수적으로 버린다
- 응답 파싱이 관대하다: `startswith("YES")` 또는 앞 8자에 `"YES"` 포함

---

## 10. 사이트 단위 판정: `verify_site()`

```python
def verify_site(site_name: str, raw_data: str, anchor: dict):
    # ① 'site'는 공식 홈페이지 직접 크롤 → 검증 없이 통과
    if site_name == "site":
        return (bool(raw_data), 100 if raw_data else 0, raw_data or "")
    if not raw_data:
        return (False, 0, "")

    articles = [a for a in raw_data.split(ARTICLE_DELIM) if a.strip()]
    kept, best = [], 0
    for art in articles:
        # ② 규칙 점수 + 발화 신호 수
        sc, hits, fired = score_article(art, anchor, norm_addr(art))
        # ③ 임베딩은 조건 없이 항상 가산
        if EMBED_ENABLED:
            b = _embed_bonus(art, anchor)
            if b:
                sc += b; hits.append(f"embed+{b}"); fired += 1
        # ④ 애매 band면 LLM (기본 OFF, 최후 수단)
        if LLM_JUDGE_ENABLED and (ARTICLE_KEEP_THRESHOLD * 0.4 <= sc < ARTICLE_KEEP_THRESHOLD):
            if _llm_judge(art, anchor):
                sc += ARTICLE_KEEP_THRESHOLD; hits.append("llm:yes"); fired += 1
        # ⑤ 점수 하한 + 신호 개수 하한을 둘 다 넘어야 채택
        if sc >= ARTICLE_KEEP_THRESHOLD and fired >= MIN_SIGNALS:
            kept.append(art); best = max(best, sc)
    return (len(kept) > 0, min(best, 100), ARTICLE_DELIM.join(kept))
```

짚어야 할 것들:

- **`lang` 인자가 없어졌다.** LOC이 언어별 토큰을 합집합으로 대조하고, 명사는 `_segments()`가
  문자 코드로 언어를 자동 판별하므로 `crawl-site.lang`이 필요 없다.
- **`ARTICLE_DELIM = "\n\n---\n\n"`** — 크롤 서비스가 이 구분자로 join해 저장하고,
  여기서 split해 다시 join한다. 포맷이 유지되므로 `llm.py`도 같은 방식으로 쪼갤 수 있다.
- **`site`는 검증하지 않는다.** 공식 홈페이지를 직접 방문한 결과라 신원이 이미 확실하다.
- **⑤의 두 조건 중 `fired >= MIN_SIGNALS`가 단독 통과 금지 게이트다.**
  점수만으로 거르면 배점이 큰 신호 하나가 단독으로 임계를 넘긴다. 배점을 전부 임계 아래로
  낮춰도 막을 수 있지만, 그러면 강한 신호(전화·주소)까지 눌러야 해서 서열이 뭉개진다.
  개수 조건을 따로 두면 **배점은 변별력에 맞게 유지하면서 단독 통과만** 막을 수 있다.
- **`confidence` = 채택 글 중 최고 점수**, `min(..., 100)` clamp.
  평균이 아니라 **최고**다. 서로 다른 글의 신호는 절대 합쳐지지 않는다.
- **`kept_text`에는 통과 글만** 들어간다. 이게 `crawl-validate.raw_data`이고 `llm.py`가 읽는다.


## 11. place 단위 판정: 유명도 점수

### 11.1 블로그 항 집계

```python
_NON_BLOG = {"site", "google_review"}

blog_confs = [x["confidence"] for x in results if x["verified"] and x["site"] not in _NON_BLOG]
blog_k   = len(blog_confs)                                   # 통과 사이트 수 (넓이)
blog_sum = sum(blog_confs)                                   # 통과 conf 합 (품질)
top_m    = sum(sorted(blog_confs, reverse=True)[:SCORE_TOP3_M])   # 상위 M개 합
```

**`site`와 `google_review`를 제외하는 이유:**
- `google_review`는 **정답 지문 자체**다. 항상 통과하니 신호가 아니다
- `site`는 **공식 홈페이지**다. 외부인의 화제성이 아니다

남는 건 `naver` / `tistory` / `note` / `ameblo` / `hatena` — **외부 블로그**뿐이고,
이게 "얼마나 회자되는가"를 나타낸다는 게 설계 의도다.

### 11.2 점수 공식

```python
fame       = SCORE_W_REVIEWS * math.log10(1 + urc)          # 40·log10(1+평점수)
score      = fame + SCORE_W_COUNT * blog_k + SCORE_W_SUM * blog_sum   # + 6·K + 0.08·Σconf
score_top3 = fame + SCORE_W_TOP3 * top_m                              # + 0.25·(상위3 합)
```

**`rating`이 공식에서 빠졌다.** 평점은 품질이지 유명도가 아니다 — 오다큐백화점(3.7,
평점수 7,959)이 어느 4.7짜리 소형 호텔(평점수 95)보다 훨씬 유명한데 `10·rating`은 반대로
10점을 준다. 실측에서 이 항은 26~47점(폭 21)을 차지하며 하위권 순위를 평점 0.1 차이로
뒤집고 있었다. 이제 `MIN_RATING` 게이트로만 쓴다.

**`log10` 계수를 15 → 40으로 올렸다.** 평점수 27~12,802(475배)이 `15·log10`에서는
22~63점(폭 41)으로 뭉개져, 유명도의 가장 직접적인 신호가 가장 약하게 반영되고 있었다.
반대로 블로그 항은 0~107점(폭 107)을 차지해 **크롤 운이 유명도 순위를 지배**했다.
그래서 블로그 계수도 같이 낮췄다(8→6, 0.15→0.08, 0.4→0.25).

> 블로그 항을 두 방식으로 나눈 이유는 그대로다. 둘 다 **크롤 사이트 수에 독립**이어야
> 사이트를 6개→10개로 늘려도 점수가 부풀지 않는다. 부분 커버리지도 감점하지 않는다.

### 11.3 버림 — 게이트 4종

```python
reason = None
if   rating   < MIN_RATING:   reason = "low_rating"     # 3.5
elif urc      < MIN_URC:      reason = "few_ratings"    # 1000
elif blog_k   < MIN_BLOG_K:   reason = "no_mention"     # 1
elif score < MIN_SCORE or score_top3 < MIN_SCORE_TOP3:
                              reason = "low_score"      # 120
if reason:
    repo.saveDiscard(place.get("google_id"), "verify", reason, detail)
```

예전엔 전부 `low_score` 하나였다. **조건을 나눠야 어느 게이트가 얼마나 버리는지 보이고,
그게 임계 튜닝의 근거가 된다.** 순서는 싸고 결정적인 것부터이며, 먼저 걸리는 사유가 기록된다.

- **`updatePlaceScores`가 버림 판정보다 앞에 있다** — 버려진 place도 `google.score`를 갖는다.
  임계를 낮췄을 때 재크롤 없이 재평가할 수 있게.
- `google` 행 자체는 지우지 않는다. `google-discard`에 격리 기록만 남긴다.
- `detail`에 `results` 전체(사이트별 conf)를 JSON으로 넣는다.

> ⚠️ **`MIN_URC`은 지역마다 다시 잡아야 한다.** 측정에 쓴 町田/川崎는 도쿄 교외라
> 평점수 최댓값이 12,802, p90이 1,946이다. 시부야·아사쿠사면 10,000+가 흔하므로 같은
> 절대 하한을 쓰면 교외는 전멸하고 도심은 전원 통과한다.


### 11.4 로그 한 줄

```python
logger.info(f"[validate] place_id={place_id} verified_sites={verified_sites} "
            f"blog_k={blog_k} blog_sum={blog_sum} top{SCORE_TOP3_M}={top_m} "
            f"rating={rating} urc={urc} score={score} score_top3={score_top3}")
```

운영 중 이 로그만 봐도 점수 구성을 역산할 수 있다.

---

## 12. `repo.py` 계약 — SQL 하나하나

validate가 호출하는 함수는 6개다. 전부 **호출마다 커넥션을 새로 열고 닫는다.**

### 12.1 `findReadyToValidate(region)` → dict | None

```sql
SELECT r.place_id,
       g.from_id AS source_id, g.google_id, g.name_ko, g.name_en, g.name_jp,
       g.formattedAddress, g.webSiteUri, g.phone, g.editorial_summary,
       g.reviews, g.address_components, g.rating, g.user_rating_count
FROM (
    SELECT cd.id AS place_id
    FROM `crawl-data` cd
    LEFT JOIN `crawl-validate` v ON cd.id = v.place_id
    WHERE cd.region = %s AND v.place_id IS NULL          -- ① 아직 검증 안 됨
    GROUP BY cd.id
    HAVING COUNT(DISTINCT cd.site_name) >= %s            -- ② 전 사이트 크롤 완료
    ORDER BY cd.id ASC
    LIMIT 1
) r
LEFT JOIN `google` g ON g.id = r.place_id AND g.region = %s   -- ③ 앵커
```

세 가지가 중요하다:

**① `v.place_id IS NULL` = "미검증"**
`crawl-validate`에 행이 하나라도 있으면 검증 완료로 본다. (§14 불변식 1의 근거)

**② `COUNT(DISTINCT site_name) >= total_site_count`**
`total_site_count`는 직전에 `SELECT COUNT(*) FROM crawl-site`로 구한다.
**모든 사이트의 크롤 시도가 끝나야** 검증 대상이 된다 (성공/실패 무관 — 실패도 `crawl-data` 행은 남으므로).

> 부작용: **버려질 무명 장소도 전 사이트를 크롤한 뒤에야 버려진다.** 크롤 비용이 먼저 나간다.

**③ `google`이 `LEFT JOIN`인 것은 의도적이다**
`INNER JOIN`이면 앵커 없는 place가 결과에서 **조용히 빠져** 정합성 파손이 묻힌다(암묵적 스킵).
`LEFT JOIN`으로 행은 가져오되 앵커 컬럼이 `NULL`이면 호출자가 `error`로 **중단**시킨다.

> 서브쿼리로 대상을 먼저 확정한 뒤 앵커를 붙이는 구조인 이유:
> `GROUP BY` 결과에 다른 테이블 컬럼을 섞지 않아 MySQL `ONLY_FULL_GROUP_BY` 모드에서도 안전하다.

### 12.2 `getCrawlDataRows(region, place_id)` → list[dict]

```sql
SELECT site_name, status, raw_data FROM `crawl-data` WHERE id = %s AND region = %s
```

place의 사이트별 원문 전부. `status`는 가져오지만 validate가 **쓰지는 않는다**.

### 12.3 ~~`getSiteLangs()`~~ — **더 이상 호출하지 않는다**

```sql
SELECT name, lang FROM `crawl-site`
```

예전엔 글의 언어를 골라 그 언어의 지역 토큰하고만 대조하는 데 썼다. LOC이 언어를 가리지
않는 합집합 매칭으로 바뀌면서 validate에서는 쓰지 않는다.
`crawl-site.lang`은 여전히 **크롤 서비스의 검색 언어**로 쓰이므로 컬럼 자체는 유효하다.


### 12.4 `saveValidateResult(region, place_id, site_name, verified, confidence, raw_data)`

```sql
INSERT INTO `crawl-validate` (region, place_id, site_name, verified, confidence, raw_data)
VALUES (%s, %s, %s, %s, %s, %s)
```

**단순 INSERT다.** UPSERT가 아니고 `crawl-validate`에 UNIQUE 제약도 없다
(PK는 AUTO_INCREMENT `id`). 같은 place를 두 번 검증하면 행이 **중복 생성**된다.
정상 흐름에서는 §12.1 ①이 막아주지만, 수동으로 재검증하려면 기존 행을 먼저 지워야 한다.

### 12.5 `updatePlaceScores(region, place_id, score_top3, score)`

```sql
UPDATE `google` SET score = %s, score_top3 = %s WHERE id = %s AND region = %s
```

> ⚠️ 인자 순서 주의: 함수 시그니처는 `(..., score_top3, score)`인데
> SQL 바인딩은 `(score, score_top3, ...)`다. 함수 내부에서 순서를 바로잡고 있다.
> 호출부(`validate.py:581`)도 `repo.updatePlaceScores(region, place_id, score_top3, score)`로 맞춰져 있다.

### 12.6 `saveDiscard(google_id, stage, reason, detail)`

```sql
INSERT INTO `google-discard` (google_id, stage, reason, detail) VALUES (%s, %s, %s, %s)
```

`stage`는 항상 `'verify'`. `region`은 두지 않는다 — `google`을 조인하면 얻어지고,
`google`의 `UNIQUE(region, google_id)`가 인덱스 seek을 보장한다.

---

## 13. 설정값 전체 목록

### 13.1 `.env`로 조정 가능

| 키 | 기본값 | 의미 |
| :--- | :---: | :--- |
| `VALIDATE_PORT` | 8109 | 서비스 포트 |
| `REGION_CODE` | jp-tokyo | 기본 region |
| **글 판정** | | |
| `VALIDATE_KEEP_THRESHOLD` | **25** | 글 채택 최소 점수 |
| `VALIDATE_MIN_SIGNALS` | **2** | 채택에 필요한 최소 발화 신호 수(단독 통과 금지) |
| `VALIDATE_W_PHONE` | **50** | 전화번호 (변별비 13.0) |
| `VALIDATE_W_STATION` | **14** | 역/랜드마크 (3.1) |
| `VALIDATE_LOC_ADDR3` | **50** | 지명+丁目·番地·号 (117.0) |
| `VALIDATE_LOC_ADDR2` | **36** | 지명+丁目·番地 (9.0) |
| `VALIDATE_LOC_NUM3` | **30** | 숫자 3개만 (4.5) |
| `VALIDATE_LOC_DONG` | **22** | 동 이름만 (6.2) |
| `VALIDATE_LOC_SI` | **6** | 시/구 이름만 (1.5) |
| `VALIDATE_LOC_PREF` | **0** | 도/현 이름만 (0.4 — 역상관) |
| `VALIDATE_W_PROPER` / `_CAP_PROPER` | **10 / 30** | 고유명사 1개당 / 상한 |
| `VALIDATE_W_COMMON` / `_CAP_COMMON` | **3 / 12** | 일반명사 1개당 / 상한 |
| `VALIDATE_FREE_COMMON` | **1** | 일반명사 첫 N개 무점수 (1개 겹침은 변별비 1.0) |
| `VALIDATE_EMBED` | 1 | 1이면 임베딩 사용. **켜면 항상 가산** |
| `VALIDATE_EMBED_SIM_HI/MID/LO` | **0.90/0.88/0.86** | 유사도 티어 |
| `VALIDATE_EMBED_PT_HI/MID/LO` | **30/16/8** | 티어별 점수 |
| `VALIDATE_LLM_JUDGE` | 0 | 1이면 애매 band에서 LLM 판정 |
| `VALIDATE_LLM_TIMEOUT` | 60 | 판정 1건 최대 대기(초) |
| **place 판정** | | |
| `VALIDATE_MIN_REVIEW_COUNT` | 5 | 리뷰 본문 개수 하한 (코드에서 5로 clamp) |
| `VALIDATE_MIN_RATING` | **3.5** | 미만 → `low_rating` |
| `VALIDATE_MIN_URC` | **1000** | 미만 → `few_ratings` ⚠️ 지역별 재조정 필요 |
| `VALIDATE_MIN_BLOG_K` | **1** | 미만 → `no_mention` |
| `VALIDATE_MIN_SCORE` / `_TOP3` | **120** | 미만 → `low_score` |
| `SCORE_W_REVIEWS` | **40** | `log10(1+urc)` 계수 |
| `SCORE_W_COUNT` / `SCORE_W_SUM` | **6 / 0.08** | 블로그 K 가점 / conf 합 계수 |
| `SCORE_TOP3_M` / `SCORE_W_TOP3` | 3 / **0.25** | 상위 M개 / 상위합 계수 |
| `VALIDATE_MIN_SITES` | — | **미사용.** 코드에서 읽지 않는다 |
| ~~`SCORE_W_RATING`~~ | — | **삭제됨.** rating은 게이트로만 쓴다 |

### 13.2 소스 하드코딩 (바꾸려면 코드 수정)

배점은 전부 `.env`로 나왔다. 남은 하드코딩은 구조 상수뿐이다.

| 상수 | 값 | 의미 |
| :--- | :---: | :--- |
| `ARTICLE_DELIM` | `"\n\n---\n\n"` | 글 구분자 |
| LLM band 하한 | `임계 × 0.4` | `verify_site` |
| `TOP_PROPER` / `TOP_COMMON` | 20 / 20 | 리뷰에서 뽑을 기준 명사 수 |
| `_MIN_CJK` | 2 | 1글자 명사 제외 |
| `_NON_BLOG` | `{"site","google_review"}` | 블로그 항 제외 소스 |
| `_GAP` | `[^0-9]{0,12}` | 지명과 숫자열 사이 허용 간격 |
| `_NOT_STATION_SUFFIX` | `지역`, `무역`… | 역 이름이 아닌 `~역` 명사 |
| conf clamp | 100 | `min(best, 100)` |
| 임베딩 입력 길이 | 2000자 | `_embed_bonus` |
| LLM 프롬프트 글 길이 | 1500자 | `_llm_judge` |


### 13.3 `/status`로 현재 값 확인

```bash
curl -s localhost:8109/status | python -m json.tool
```

```json
{
  "service": "validate", "port": 8109, "status": "running",
  "keep_threshold": 20, "min_review_count": 5,
  "min_score": 100.0, "min_score_top3": 100.0,
  "score_weights": {"rating": 10.0, "reviews": 15.0, "top3_m": 3,
                    "w_top3": 0.4, "w_count": 8.0, "w_sum": 0.15},
  "noun_extractor": {"ko": "kiwipiepy", "ja": "sudachipy"},
  "noun_weights": {"w_proper": 4, "cap_proper": 12, "w_common": 2, "cap_common": 8},
  "signals": ["phone", "station", "area", "noun_overlap", "embedding"],
  "embed_model": "intfloat/multilingual-e5-small"
}
```

> ⚠️ `/status`는 `_get_kiwi()` / `_get_sudachi()`를 **직접 호출**한다.
> 즉 조회하는 것만으로 형태소 분석기 로딩이 트리거된다 (첫 호출은 몇 초 걸릴 수 있음).

---

## 14. 불변식과 실패 모드

### 불변식 1 — "`crawl-validate` 행 존재 = 검증 완료"

`findReadyToValidate`가 `LEFT JOIN crawl-validate ... WHERE v.place_id IS NULL`로 대상을 고른다.
따라서 **어떤 경로로 끝나든 `crawl-validate`에 행을 최소 1개는 남겨야 한다.**

코드에서 이 불변식을 지키는 지점:

| 종료 경로 | 남기는 행 |
| :--- | :--- |
| `few_reviews` 버림 | `saveValidateResult(..., "google_review", False, 0, "")` ← 이것만 |
| 정상 처리 | `google_review`(True) + 사이트별 행 전부 |
| `low_score` 버림 | 정상 처리와 동일 (행은 이미 다 남긴 뒤 판정) |
| `error` (앵커 없음) | **아무것도 안 남긴다** → 의도적. 관제탑이 루프를 멈춘다 |

`error` 경로에서 행을 안 남기는 것은 **일부러 무한 반복을 만들어 놓고,
관제탑이 그걸 감지해 멈추게** 하는 구조다. 조용히 넘어가지 않게 하려는 것.

### 불변식 2 — 게이트 통과 시 `ref_text`는 비어있지 않다

`review_count >= MIN_REVIEW_COUNT`(≥1)를 통과했다는 건 본문 있는 리뷰가 최소 1건 있다는 뜻이므로,
`build_review_text()`의 결과가 반드시 비어있지 않다.
그래서 §7.5의 `google_review` 주입에 별도 검사가 없다.

### 실패 모드 정리

| 상황 | 동작 |
| :--- | :--- |
| kiwipiepy 미설치 | ko 구간 bigram 폴백, 경고 1회, 계속 동작 |
| SudachiPy 미설치 | ja 구간 bigram 폴백, 경고 1회, 계속 동작 |
| 둘 다 미설치 | 전체 bigram 폴백. 모든 명사가 `common`(배점 2점) 취급 |
| sentence-transformers 미설치 | 임베딩 tier 영구 비활성 (`_embed_broken`) |
| LLM CLI 미설치/타임아웃 | 해당 글 `NO` 판정 (보수적으로 버림) |
| `reviews` JSON 파싱 실패 | `parse_reviews`가 `[]` 반환 → `few_reviews`로 버려짐 |
| `address_components` 파싱 실패 | `{}` → area 신호 전부 0 |
| `google` 행 없음 | `status: error`, 파이프라인 **중단** |
| DB 커넥션 실패 | `repo`가 `None`/`[]`/`False` 반환 → 대부분 조용히 진행 |

---

## 15. 실측 관측 결과

> `jp-tokyo` 실데이터 **100 place / 1,737글**로 측정(2026-08).
> 변별력 지표는 **같은 글을 진짜 앵커와 무작위 다른 place 앵커 3개로 채점**해 비교한 것이다.
> 좋은 배점이면 진짜에선 통과하고 남의 것엔 통과하지 않는다.
> **변별비 = 통과율 ÷ 오탐율** (1.0 = 무작위)
> 표본이 町田/川崎 한 지역이므로 절대 수치는 다른 지역에서 달라질 수 있다.

### 15.1 개편 전후

| | 개편 전 | 개편 후 |
| :--- | ---: | ---: |
| 글 통과율 | 47.7% | 21.8% |
| 글 오탐율 | 33.7% | 2.7% |
| **변별비** | **1.42** | **8.10** |
| 단독 통과 | 통과 글의 84% | **0건** |
| place 생존 | 78/100 | **35/100** |

개편 전 변별비 1.42는 **무관한 장소의 앵커로 채점해도 33.7%가 통과**했다는 뜻이다.
거의 무작위였다.

### 15.2 신호별 변별력 (배점의 근거)

| 신호 | 발화율 | 오탐율 | 변별비 |
| :--- | ---: | ---: | ---: |
| `loc:addr3` (지명+丁目番地号) | 2.25% | 0.02% | **117.0** |
| `embed >= 0.90` | 1.73% | 0.06% | 30.0 |
| 고유명사 3개 겹침 | 1.61% | 0.10% | 16.8 |
| `phone` | 0.75% | 0.06% | 13.0 |
| `embed >= 0.88` | 6.22% | 0.56% | 11.2 |
| `loc:addr2` | 0.52% | 0.06% | 9.0 |
| `loc:dong` | 7.48% | 1.21% | 6.2 |
| 고유명사 2개 | 3.91% | 0.77% | 5.1 |
| `loc:num3` | 0.35% | 0.08% | 4.5 |
| `embed >= 0.86` | 16.93% | 3.93% | 4.3 |
| 고유명사 1개 | 20.96% | 5.16% | 4.1 |
| `station` | 5.70% | 1.86% | 3.1 |
| 일반명사 4개 | 20.73% | 6.72% | 3.1 |
| 일반명사 2개 | 17.62% | 11.28% | 1.6 |
| `loc:si` | 22.97% | 15.37% | **1.5** |
| 일반명사 1개 | 20.26% | 21.21% | **1.0** |
| `loc:pref` | 3.91% | 10.13% | **0.4** |

세 개가 문제였다:
- **`loc:pref` 0.4** — 가짜 앵커에서 더 자주 발화. 정보가 음수 → **0점**
- **일반명사 1개 1.0** — 완전 무작위 → **첫 1개 무점수**(`FREE_COMMON`)
- **`loc:si` 1.5** — 거의 무작위인데 발화율은 23%로 가장 높았다 → 20점에서 **6점**으로

### 15.3 임베딩 유사도 분포

| 분위 | 진짜 | 가짜 |
| :--- | ---: | ---: |
| p10 | 0.797 | 0.783 |
| p50 | 0.838 | 0.819 |
| p90 | 0.875 | 0.850 |
| 평균 | **0.837** | **0.818** |

두 분포가 거의 겹친다(평균 차이 0.019). 그래서 임계를 낮게 잡으면 아무 글에나 점수를 준다.
옛 최하 티어 0.73은 진짜 99.8% / 가짜 99.6%로 **변별비 1.00**이었다.

### 15.4 주소 매칭 사다리

| 단계 | 발화 | 발화율 | 오탐 | 오탐율 | 변별비 |
| :--- | ---: | ---: | ---: | ---: | ---: |
| 지명+3숫자 | 37 | 2.13% | 0 | 0.00% | ∞ |
| 시+3숫자 | 39 | 2.25% | 0 | 0.00% | ∞ |
| 지명+2숫자 | 44 | 2.53% | 2 | 0.04% | 66.0 |
| 숫자3만 | 44 | 2.53% | 2 | 0.04% | 66.0 |
| 동이름만 | 169 | 9.73% | 66 | 1.27% | 7.7 |
| **숫자2만** | 7 | 0.40% | 16 | 0.31% | **1.3** |

**숫자 3개가 경계선이다.** `6-19-15`는 우연히 안 나오지만 `6-19`는 날짜·가격에 다 걸린다.

언어별 (번역 문제의 근거):

| | ja 글 693건 | ko 글 1,044건 |
| :--- | ---: | ---: |
| 지명+2숫자 | 39 (5.6%) | 5 (0.5%) |
| **숫자3만** | 35 | **9** |

한국어 블로그에서 지명 매칭은 11배 낮다. Google이 `ko`로도 지명을 로마자로만 주기 때문
(100건 중 98건). `num3`가 이 구멍을 메운다.

### 15.5 place 버림 사유

| 사유 | 건수 |
| :--- | ---: |
| `few_ratings` (평점수 < 1000) | 47 |
| `low_rating` (평점 < 3.5) | 11 |
| `no_mention` (블로그 통과 0) | 7 |
| `low_score` | 0 |
| **생존** | **35** |

`low_score`가 0인 것은 정상이다 — `urc >= 1000` 게이트를 통과하면
`fame = 40·log10(1001) ≈ 120`이라 `MIN_SCORE=120`을 이미 넘긴다. **실질 필터는 게이트고,
`score`는 추천 정렬 키 역할이다.**

`few_reviews`(리뷰 본문 5건 미만)는 한 번도 발화하지 않았다 — Google이 이 표본의 모든
place에 리뷰를 5건씩 줬다.


## 16. 읽으면서 걸릴 만한 함정들

### 16.1 `hits`는 디버그용, 점수·개수는 별개

`hits.append(f"loc:dong+22")` 같은 문자열은 **로그와 `google-discard.detail`용**이다.
점수는 `score`, 게이트 입력은 `fired`로 따로 센다. **`len(hits)`로 신호 개수를 세면 안 된다** —
신호 하나가 여러 항목을 붙일 수 있다.

### 16.2 NFKC 정규화 범위가 신호마다 다르다

| 함수 | NFKC |
| :--- | :---: |
| `_nouns()` | ✅ |
| `norm_addr()` (LOC 숫자 매칭) | ✅ |
| `_loc_score()`의 이름 매칭 | ❌ (원문 `text`를 그대로 본다) |
| `_has_phone()` | ❌ (숫자만 뽑으므로 대체로 무해) |
| `_station_hit()` | ❌ |

전각 `１９`와 반각 `19`는 이름 매칭·역 매칭에서 서로 다른 문자열이다.
숫자열 매칭은 `norm_addr()`이 통일하므로 영향이 없다.

### 16.3 `norm_addr()`의 출력은 주소 검색 전용이다

`番`·`号`를 기계적으로 치환하므로 `一番人気` → `1-人気`처럼 일반 문장이 망가진다.
**절대 명사 추출이나 다른 신호에 넘기지 말 것.**

### 16.4 `conf`는 평균이 아니라 최고점

한 사이트에서 좋은 글 1건 + 쓰레기 9건이 통과해도 `conf`는 좋은 글의 점수다.
`crawl-validate.raw_data`에는 통과한 10건이 **전부** 들어간다.

### 16.5 `google_review`는 `crawl-site`에 없는 가상 사이트

`crawl-validate`에만 존재한다. 그래서 `findReadyToValidate`의
`COUNT(DISTINCT site_name) >= total_site_count`(= `crawl-data` 기준) 판정에 영향이 없다.

### 16.6 재검증하려면 행을 지워야 한다

`saveValidateResult`는 단순 INSERT다. `.env`를 바꾸고 다시 돌리려면:

```sql
DELETE FROM `crawl-validate` WHERE region = 'jp-tokyo';
DELETE FROM `google-discard` WHERE stage = 'verify';
UPDATE `google` SET score = NULL, score_top3 = NULL WHERE region = 'jp-tokyo';
```

**`google-discard`를 빠뜨리면 이전 임계로 버려진 기록이 새 결과에 섞인다.**

### 16.7 버려진 place도 점수를 갖고 있다

`updatePlaceScores`가 버림 판정 **앞에** 있다. 임계를 낮췄을 때 재크롤 없이 재평가할 수 있다.

### 16.8 `crawl-data.status` 컬럼은 안 쓴다

조회는 하지만 판정에 쓰지 않는다. `raw_data`가 비었는지만 본다.

### 16.9 `/status` 조회가 모델 로딩을 유발한다

`_get_kiwi()` / `_get_sudachi()`를 직접 호출하므로 첫 조회는 몇 초 걸린다.

### 16.10 `loc:pref`가 0점인 건 버그가 아니다

배점 0은 "아직 안 정했다"가 아니라 **실측 결과 정보가 없다**는 뜻이다(변별비 0.4).
`_loc_score`는 여전히 `pref` 단계를 매칭하고 `"loc:pref"` hit을 남기지만 점수는 0이라
신호 개수에도 안 잡힌다(`if lc:` 조건).


## 부록 A — 최소 실행 방법

```bash
# 1) 의존성
pip install -r requirements.txt

# 2) 서비스 기동
python validate.py            # :8109

# 3) 상태 확인
curl -s localhost:8109/status | python -m json.tool

# 4) 1건 검증
curl -s -X POST localhost:8109/ \
     -H 'Content-Type: application/json' \
     -d '{"region":"jp-tokyo"}' | python -m json.tool

# 5) 관제탑으로 전량 처리
curl -s -X POST localhost:8102/validate/jp-tokyo
```

## 부록 B — 점수 이론상 범위

| 항목 | 최소 | 최대 |
| :--- | ---: | ---: |
| 글 점수 (규칙만) | 0 | 144 (phone 50 + station 14 + loc 50 + noun 30+12) |
| 글 점수 (임베딩 포함) | 0 | 174 |
| `confidence` (clamp 후) | 0 | 100 |
| `fame` = 40·log10(1+urc) — urc 1,000 / 12,802 / 100,000 | 0 | 120 / 164 / 200 |
| `score` = fame + 6K + 0.08Σ (K≤5, Σ≤500) | fame | fame + 70 |
| `score_top3` = fame + 0.25·top3 (top3 ≤ 300) | fame | fame + 75 |

**실측 최고점은 이론치보다 훨씬 낮다.** phone은 0.75%, `loc:addr3`는 2.25%밖에 발화하지
않아 둘이 같이 터지는 글은 거의 없다. 통과 글의 대부분은 `loc + noun + embed` 조합이다.

## 부록 C — 관련 문서

| 파일 | 내용 |
| :--- | :--- |
| `validate.md` | 설계 의도·배경 (왜 이렇게 만들었나) |
| `schema.sql` | 테이블 정의 + 각 테이블의 존재 이유 주석 |
| `project.md` | 전체 프로젝트 개요 |
| `todo.md` | 미해결 과제 |
| `repo.py` §2-b | 검증용 DB 함수 (440–547줄) |
| `crawl.py` `_drain_validate` | 관제탑의 호출 루프 (106–143줄) |
| `llm_cli.py` | LLM CLI 어댑터 (프로바이더 추상화) |
