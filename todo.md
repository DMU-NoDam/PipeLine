# todo.md — validate 신호 개편 계획

## 0. 배경

현재 글 판정(`score_article`)의 키워드 항이 **형태소 분석 없이 CJK 문자 bigram**을 쓴다.
빈도 상위 40개를 뽑으므로 `です`·`ました`·`습니`·`니다` 같은 **조사/어미 조각이 상위를 점령**한다.

배점 구조상 이게 치명적이다:

```
ov = 교집합 개수 → b = min(ov * 4, 20)
ARTICLE_KEEP_THRESHOLD = 20
```

**조사 조각 5개만 겹치면 +20 → 단독으로 채택 임계를 넘는다.** 전화·지역이 하나도 안 맞아도
같은 언어 블로그면 사실상 전부 통과하고 있을 가능성이 높다.

→ 키워드 단위를 **명사**로 바꾸고, 그 김에 놀고 있던 신호(장소 이름)를 살리고,
근거가 부실한 신호(station)를 버린다.

---

## 1. 결정 사항 (확정)

| 항목 | 결정 |
| :--- | :--- |
| 키워드 단위 | 문자 bigram → **형태소 분석 기반 명사** |
| 고유명사 | **별도 가중치**로 분리 (NNP / 固有名詞) |
| 장소 이름 | **신규 신호로 도입** — 임베딩이 아니라 **토큰 커버리지** |
| `station` (+35) | **삭제** (`_STATION_RE` 포함 전부) |
| 임베딩 | **폴백 tier → 상시 신호**, 배점 확대 |
| 임베딩 방식 | **2종 병행** — ① 원문 전체 ② 명사별 MaxSim |
| `ref_vec` | **DB 저장** (무효화 키 포함) |
| 전 사이트 글 전역 경쟁 | **진행 안 함** — 사이트별 독립 판정 유지 |
| 언어별 `ref_vec` 분리 | **불필요** — 다언어 모델이 흡수 |

### 왜 이름은 임베딩이 아닌가

임베딩은 **의미 유사도**를 재므로 "같은 대상"과 "비슷한 대상"을 구분하지 못한다.
`스타벅스 시부야점`과 `스타벅스 신주쿠점`은 벡터가 거의 같은 점이다.

토큰 커버리지는 원하는 동작을 정확히 준다:

```
기준: "도쿄 타워" → {도쿄, 타워}
  "일본 도쿄 타워"    {일본,도쿄,타워} ⊇ 기준  → 히트
  "도쿄의 타워"       {도쿄,타워}      ⊇ 기준  → 히트
  "일본 타워"         {일본,타워}      ⊉ 도쿄  → 미스
```

조사·띄어쓰기·수식어는 토큰 비교라 자동 흡수되고, 빠진 토큰은 정확히 걸러진다.
`name_ko`/`name_jp`/`name_en`이 이미 3개국어로 있으므로 번역도 불필요하다.

---

## 2. 명사 추출

### 2-a. 분석기

| 언어 | 후보 | 고유명사 태그 |
| :--- | :--- | :--- |
| ko | `kiwipiepy` (권장) / konlpy-Okt | `NNP` (고유) vs `NNG` (일반) |
| ja | `fugashi` + `unidic-lite` (권장) / SudachiPy | `名詞,固有名詞` vs `名詞,普通名詞` |

- 선정 기준: 설치 용이성(사전 포함), 속도, 고유명사 태그 품질
- **결정 필요**: 실제로 설치해 리뷰 샘플에 돌려보고 확정

### 2-b. 언어 분기 — `languageCode`를 살려야 한다

`review_texts()`(`validate.py:243`)가 현재 **`languageCode`를 버리고 있다**:

```python
t = obj.get("text") if isinstance(obj, dict) else ...   # languageCode 유실
```

Google 리뷰의 `text`/`originalText`는 `{text, languageCode}` 형태다.
`originalText`가 항상 ja라는 보장이 없으므로, **이 필드를 살려 언어별로 그룹핑**한 뒤
해당 언어 분석기를 돌린다. 이 수정이 명사 추출의 **선행 조건**이다.

글(article) 쪽은 `crawl-site.lang`이 이미 있으므로 그걸로 분석기를 고른다.

### 2-c. 산출 형태

```python
{"proper": set[str], "common": set[str]}   # 언어 무관 통합 집합
```

- 길이 1인 명사는 버린다 (`区`, `중` 등 노이즈)
- 상한: `proper` 전량 + `common` 빈도 상위 N (N은 튜닝, 기존 TOP_KEYWORDS=40 참고)

---

## 3. 신호별 변경

### 3-a. 삭제

- `_STATION_RE` 및 `_station_hit()` — 리뷰 산문에서 정규식으로 긁던 것.
  +35점짜리 강한 신호인데 **전용 Google 필드 근거가 없었다.**
- `_keywords()` 문자 bigram 로직 — 명사 추출로 대체
- `anchor["stations"]`, `anchor["ref_keywords"]` — 대체됨

### 3-b. 신설 — 장소 이름 커버리지

```
기준 이름 = site lang에 맞는 name_ko / name_jp / name_en
기준 토큰 = 그 이름을 명사 추출한 집합
히트 조건 = 기준 토큰이 글 토큰에 전부 포함
```

**결정 필요**: 긴 이름(`도쿄 스카이트리 타운 소라마치`)에 전량 일치를 요구하면 가혹하다.
→ 비율 기준(예: 80% 이상 커버) 또는 토큰 수에 따른 차등 중 택일.

### 3-c. 신설 — 명사 정확 일치 (고유/일반 분리)

```python
proper_hit = len(ref.proper & art.proper)   # 큰 배점
common_hit = len(ref.common & art.common)   # 작은 배점
```

고유명사 태그를 쓰면 IDF 없이도 흔한 명사 문제가 상당 부분 해결된다.
(IDF는 필요해지면 4-c 참조)

### 3-d. 임베딩 2종 — 둘 다 도입

| | 입력 | 잡는 것 | 저장 |
| :--- | :--- | :--- | :--- |
| **E1 문서** | `ref_text` 원문 2000자 vs 글 원문 2000자 | 주제·문맥 수준 유사 | place당 벡터 1개 |
| **E2 MaxSim** | ref 명사별 벡터 vs 글 명사별 벡터 | 고유명사 정밀 일치 (cross-language) | 명사 사전 캐시 |

E1은 현행 `_embed_bonus` 구조를 유지하되 **상시 실행**으로 바꾼다.
(기존: 규칙 점수 < 임계일 때만 → 변경: 항상)

E2:

```python
for a in art_nouns:
    best[a] = max(cos(vec[a], vec[r]) for r in ref_nouns)
sim = mean(best)      # 또는 상위 k 평균
```

**E2는 명사 사전 캐시 없이는 현실성이 없다.** place당 글 50개 × 명사 수십 개면
인코딩이 수천 회다. `渋谷`의 벡터는 어디서든 같으므로 전역 캐시로 재사용한다
(어휘가 수렴하므로 초반만 느리고 갈수록 빨라진다).

### 3-e. 모델 선정 — 저장 전에 확정해야 한다

현재 `intfloat/multilingual-e5-small`(384dim). ko↔ja cross-language 성능이 제한적.

| 후보 | dim | 특징 |
| :--- | :---: | :--- |
| multilingual-e5-base | 768 | 같은 계열 성능 상향 |
| **LaBSE** | 768 | 번역쌍 학습 → **cross-lingual 문장 정렬 특화** |
| BGE-M3 | 1024 | 다국어 강함, dense+sparse |

**벡터를 DB에 저장하기로 했으므로 모델을 먼저 정해야 한다.** 나중에 바꾸면 전량 재계산이다.

> 참고: E5 계열은 대칭 유사도 과제에 **양쪽 `query:` 프리픽스**를 권장한다.
> 현재 코드는 양쪽 `passage:`(`validate.py:200-201`)로 모델 카드와 다르다.
> 임계값(0.73~0.88)이 이 프리픽스 기준으로 잡혔으므로, 프리픽스를 바꾸면 임계도 함께 재조정.

---

## 4. 스키마 변경

### 4-a. 신규 `embed-noun` — 명사 벡터 전역 캐시

```sql
CREATE TABLE IF NOT EXISTS `embed-noun` (
    noun   VARCHAR(64) NOT NULL,
    model  VARCHAR(100) NOT NULL,          -- 무효화 키
    dim    SMALLINT NOT NULL,
    vec    BLOB NOT NULL,                  -- float16 리틀엔디언 (float32의 절반)
    time   DATETIME DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (noun, model)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
```

### 4-b. 신규 `google-vec` — place 앵커 파생물

```sql
CREATE TABLE IF NOT EXISTS `google-vec` (
    place_id     BIGINT NOT NULL,          -- google.id
    model        VARCHAR(100) NOT NULL,    -- 무효화 키
    extractor    VARCHAR(50) NOT NULL,     -- 형태소 분석기 + 버전 (무효화 키)
    dim          SMALLINT NOT NULL,
    doc_vec      BLOB,                     -- E1: ref_text 원문 임베딩
    nouns_proper TEXT,                     -- 고유명사 목록 JSON
    nouns_common TEXT,                     -- 일반명사 목록 JSON
    time         DATETIME DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (place_id, model, extractor)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
```

**무효화는 모델명만으론 부족하다** — 분석기를 바꿔도 입력 명사가 달라진다.
`model` + `extractor` + `dim`이 현재 설정과 다르면 그 행을 무시하고 재계산한다.

> `google`은 API 원본 저장소라는 원칙을 지키기 위해 **별도 테이블**로 뺀다.
> (`score`/`score_top3`는 이미 예외로 얹혀 있으므로 더 늘리지 않는다)

### 4-c. (조건부) `embed-idf` — 명사 문서빈도

E2의 MaxSim은 흔한 명사도 `1.0`이 나와 "같은 업종이면 다 높음"으로 수렴한다.
고유명사 가중(3-c)으로 부족하면 IDF를 도입한다.

전체 `google.reviews`를 1회 배치로 훑어 명사별 문서빈도를 쌓으면 된다.
**우선 3-c로 돌려보고, 필요할 때 추가한다.**

---

## 5. 점수 재배분

station(+35)이 빠지고 신호가 늘어나므로 **임계도 함께 올려야 한다.**
현재 임계 20은 "시 매치=20" 기준으로 잡힌 값이라, 신호가 늘어난 상태에서 그대로 두면
아무 신호나 하나 걸려도 통과한다.

제안 (전부 **실데이터 튜닝 대상**):

| 신호 | 현재 | 제안 |
| :--- | :---: | :---: |
| phone | +50 | +50 |
| **name coverage** | — | **+40** (신설) |
| station | +35 | **삭제** |
| area | +8~30 | +8~30 |
| 고유명사 겹침 | — | +0~25 |
| 일반명사 겹침 | (bigram +0~20) | +0~10 |
| E1 문서 임베딩 | +0~30 (조건부) | +0~20 (상시) |
| E2 MaxSim | — | +0~20 |
| **`ARTICLE_KEEP_THRESHOLD`** | **20** | **40 전후** |

`.env` 키 추가: `VALIDATE_W_NAME`, `VALIDATE_W_PROPER`, `VALIDATE_W_COMMON`,
`VALIDATE_W_EMBED_DOC`, `VALIDATE_W_EMBED_NOUN`, `VALIDATE_NOUN_EXTRACTOR`

---

## 6. 작업 순서

단계마다 통과율을 비교해 **무엇이 효과를 냈는지 분리**한다. 한꺼번에 넣으면 원인 규명이 불가능하다.

- [ ] **Phase 0 — 준비**
  - [ ] 실제 `reviews` JSON 1건을 떠서 `text`/`originalText`의 `languageCode` 형태 확인
  - [ ] `addressComponents` 실제 매핑 확인 (일본에서 `区`가 `locality`인지 `ward`인지 — 7-② 참조)
  - [ ] 형태소 분석기 2종 설치 후 리뷰 샘플로 고유명사 태그 품질 비교 → 확정
  - [ ] 임베딩 모델 3종 벤치 (ko 블로그 ↔ ja 리뷰 유사도) → 확정
  - [ ] **재검증 경로 확보** (7-① — 이게 없으면 튜닝 자체가 불가능)
- [ ] **Phase 1 — 명사 추출 + 정확 일치**
  - [ ] `review_texts()`가 `languageCode` 보존하도록 수정
  - [ ] `extract_nouns(text, lang) -> {"proper","common"}` 신설
  - [ ] `_keywords()` / bigram 로직 제거, 정확 일치를 명사 기반으로 교체
  - [ ] 통과율 비교 (여기서 조사 오염 개선분이 드러난다)
- [ ] **Phase 2 — 이름 신호 + station 제거**
  - [ ] `_name_coverage()` 신설, `score_article`에 편입
  - [ ] `_STATION_RE` / `_station_hit` / `anchor["stations"]` 삭제
  - [ ] 통과율 비교
- [ ] **Phase 3 — 벡터 저장 + E1 상시화**
  - [ ] `embed-noun` / `google-vec` 테이블 생성
  - [ ] `repo.getPlaceVec` / `savePlaceVec` (무효화 키 검사 포함)
  - [ ] E1을 조건부 → 상시로 변경, `VALIDATE_EMBED` 플래그 제거
- [ ] **Phase 4 — E2 MaxSim**
  - [ ] `repo.getNounVecs` / `saveNounVecs` (배치 조회/삽입)
  - [ ] MaxSim 계산 + 배점
  - [ ] 통과율 비교 (E2 단독 기여분 확인)
- [ ] **Phase 5 — 튜닝**
  - [ ] 배점/임계 확정, `.env` 반영
  - [ ] 필요 시 IDF(4-c) 도입 판단
- [ ] **문서 갱신** — `validate.md` §3 신호 표, §6 튜닝 표, `project.md`, `schema.sql` 주석

---

## 7. 선행 과제 / 미해결

### ① 재검증 경로가 없다 (**차단 요소**)

`findReadyToValidate`는 "`crawl-validate`에 행 없음"을 검증 대기 조건으로 쓴다.
즉 **한 번 검증한 place는 다시 검증되지 않는다.** 배점을 바꿔도 재적용할 방법이 없다.

Phase 0에서 반드시 만들어야 한다:

```sql
DELETE FROM `crawl-validate` WHERE region = ?;
DELETE FROM `google-discard` WHERE ...;   -- low_score로 버린 것 복구
```

- `POST /validate/reset/{region}` 같은 엔드포인트 또는 관리 스크립트
- `google.score`/`score_top3`도 함께 NULL로 되돌릴지 결정
- **크롤 데이터(`crawl-data`)는 절대 지우지 않는다** — 재크롤은 비용이 크다

### ② `_AREA_LEVELS`가 일본 주소와 어긋날 가능성

가중치 표가 한국식 계층(동/구/시/도)을 전제한다. Google이 일본 주소를 매핑하는 방식은 다를 수 있다:

- `渋谷区`가 `ward`가 아니라 **`locality`**로 오면 → 25점이 아니라 20점
- `1丁目`이 **`sublocality_level_2`**로 오면 → **최고 가중치 30점**

`1丁目`은 어느 동네에나 있는 표기라 최고점을 줄 근거가 없다. Phase 0에서 확인:

```sql
SELECT JSON_EXTRACT(address_components, '$.ja') FROM `google`
WHERE region = 'jp-tokyo' LIMIT 1;
```

### ③ 언어별 신호 불균형은 이번 범위 밖

ja 사이트와 ko 사이트가 같은 임계를 넘어야 하는데, 잡히는 신호의 양은 언어마다 다르다.
전 사이트 전역 경쟁(원래 2번 안건)은 진행하지 않기로 했으므로 이번엔 다루지 않는다.
Phase 5에서 사이트별 통과율 격차가 크면 재론.

### ④ 크롤 전 1차 게이트 (기존 미구현 항목)

무명 장소도 전 사이트를 크롤한 뒤에야 버려진다. `rating`·`user_rating_count`·리뷰 유무만으로
크롤 전에 선판정하면 크롤 비용을 아낄 수 있다. (`validate.md` §7)

---

## 8. 효과 확인 쿼리

각 Phase 전후로 비교한다.

```sql
-- 사이트별 통과율 + confidence 분포
SELECT site_name,
       COUNT(*)                                   AS n,
       SUM(verified)                              AS passed,
       ROUND(100 * SUM(verified) / COUNT(*), 1)   AS pass_pct,
       ROUND(AVG(CASE WHEN verified THEN confidence END), 1) AS avg_conf,
       MIN(CASE WHEN verified THEN confidence END) AS min_conf
FROM `crawl-validate` WHERE region = 'jp-tokyo'
GROUP BY site_name ORDER BY site_name;

-- 버림 사유 분포 (임계 튜닝 근거)
SELECT reason, COUNT(*) FROM `google-discard` GROUP BY reason;
```

`avg_conf`가 임계 바로 위에 몰려 있으면 **단일 신호로 간신히 통과한 글들**이라는 뜻이다.
현재(개편 전) 값을 먼저 기록해 두고 시작할 것.
