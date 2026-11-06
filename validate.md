# validate.md — 크롤링 검증(Validation) 설계

## 1. 배경 & 목표
- 검색 기반 크롤(naver/note/ameblo/hatena/…)은 결과가 **그 장소가 맞는지 자동 확신 불가**.
  크롤 사이트가 계속 늘어 **전화/지역 규칙만으로는 커버가 안 됨**(전화는 자주 부재, 지역은 언어 불일치).
- 대전제: **DB엔 유명 장소만 남으면 됨.** 검증이 어려우면 버려도 된다.
- 정답 기준(anchor) = `google` 테이블. 특히 **reviews / editorialSummary = 이 장소의 풍부한 지문**(정답 텍스트).
  그 외 phone, address_components(ko/ja/en), name, address.

## 2. 파이프라인
`google(적재) → crawl(수집) → validate(검증) → llm(분석)`
- **google.py는 Google API 호출·적재까지만** 한다. 어떤 장소도 거르지 않고, 판정용 파생값도 만들지 않는다.
  (응답 원본을 그대로 컬럼에 담을 뿐 — `reviews`, `editorial_summary`, `phone`, `address_components`)
- crawl 서비스는 **크롤 + 저장만**(`---` 구분자로 글 join). 검증 안 함.
- **버림·유명도 판정·검증 가중치는 전부 validate.py가 소유**한다.
  글별 필터 + place 통과 판정 + 점수 산출이 모두 여기서 일어난다.

> **왜 validate가 다 갖는가**: 임계·가중치는 실데이터를 보며 계속 튜닝해야 하는 값이다.
> 적재 단계에서 굳혀 저장하면 **튜닝할 때마다 전량 재적재**가 필요해진다.
> 원본만 저장해 두고 파생은 검증 시점에 계산하면, `.env`나 상수만 바꿔 즉시 재검증할 수 있다.

## 3. 검증 신호 (다층)
`google` 앵커로 각 글의 "이 장소가 맞는가" 점수를 매긴다. (모두 적재 시 저장된 값에서 파생, 추가 API 없음)

| 신호 | 근거 | 언어 | 가중치 | 비고 |
| :--- | :--- | :--- | :---: | :--- |
| **phone** | `phone` 뒤 2토큰(가입자 번호) | 무관 | +50 | 강. 블로그에 자주 부재 |
| **station/랜드마크** | 리뷰·주소에서 뽑은 `~駅`/`~역` | 무관성↑ | +35 | 구체적, 블로그 빈출 |
| **area token** | `address_components` → `area_tokens()` (crawl-site.lang) | 언어별 | +8~30 | 느슨 매칭(접미사 제거+부분포함) |
| **명사 겹침 — 고유** | 리뷰 top-N 고유명사 (ko=Kiwi `NNP`, ja=Sudachi `固有名詞`) | 같은언어 강 | +0~12 | 상호·브랜드. 지명은 제외(아래) |
| **명사 겹침 — 일반** | 리뷰 top-N 일반명사 (`NNG` / `普通名詞`) | 같은언어 강 | +0~8 | 흔한 말이라 약하게 |
| **(옵션) embedding 유사도** | 글 vs 리뷰 의미 유사도(다국어 모델) | **cross-language** | +0~30 | 규칙 애매할 때만 |
| **(옵션) LLM 판정(LLM)** | {이름·주소·리뷰요약}+{글}→YES/NO | 무관 | 통과/탈락 | 최후, 애매 band만 |

> **지명은 고유명사에서 뺀다.** `渋谷`/`시부야`는 area 신호(+8~30)에서 이미 점수를 받으므로,
> 고유명사로 또 세면 같은 근거를 두 번 계산하게 된다. 리뷰엔 지명이 흔해서 그대로 두면
> "같은 동네의 다른 가게" 글이 고득점으로 통과한다. ja는 `固有名詞/地名` 태그로, ko는
> `_ADMIN_SUFFIX`를 뗀 area 토큰과 대조해 **일반명사로 강등**한다(버리진 않는다).
>
> 형태소 분석기(kiwipiepy·SudachiPy)가 없으면 **CJK bigram으로 자동 폴백**하며,
> 이때는 태그가 없으므로 전부 일반명사로 취급한다(배점이 작은 쪽).

**지역 토큰 가중치(`_AREA_LEVELS`)는 validate.py가 소유**한다.
`google.address_components`(Google 응답 원본, 언어별)를 `area_tokens()`가 `[{t, w}]`로 환산한다.

| 행정 단계 (addressComponents types) | w |
| :--- | :---: |
| `sublocality_level_2`, `neighborhood` (동/마을) | 30 |
| `sublocality_level_1`, `ward`, `sublocality` (구) | 25 |
| `locality`, `administrative_area_level_2` (시) | 20 |
| `administrative_area_level_1` (도/현) | 8 |

## 3-b. 앵커 조회 — 폴백을 두지 않는다
`findReadyToValidate`가 **검증 대상 1건과 앵커 값을 한 쿼리로** 가져옵니다(`google`을 `LEFT JOIN`).

- 앵커가 없다(= `crawl-data`는 있는데 `google` 행이 없다) → **데이터 정합성 파손**입니다.
- 이때 **건너뛰거나 자동 discard하지 않고 `status: error`로 즉시 중단**합니다. 관제탑(`crawl.py _drain_validate`)도
  `success`/`discarded` 외의 status를 받으면 루프를 **break** 합니다.
- 폴백을 두면 파손된 상태가 조용히 묻혀 더 위험하므로, 멈춰서 사람이 DB를 직접 확인하게 합니다.

> `INNER JOIN`으로 붙였다면 그 place가 결과에서 아예 빠져 **암묵적 스킵**이 됩니다 — 그래서 `LEFT JOIN`입니다.

## 3-c. 리뷰 개수 게이트 — 앵커 생성 **전에** 자른다
google 리뷰는 앵커의 **핵심 재료**입니다(`ref_text`·`ref_keywords`·`stations`·`_ref_vec`가 전부 여기서 파생).
리뷰가 없으면 앵커를 만들어도 검증 신호가 전부 0이므로, **앵커를 만들기 전에** 판정해 버립니다.

**본문이 있는 리뷰가 `VALIDATE_MIN_REVIEW_COUNT`(기본 5)개 미만이면 버립니다** → `few_reviews`.
5면 5개부터 통과입니다. `editorial_summary`만 있는 place도 리뷰 0건이라 여기서 버려집니다.

> **세는 대상은 리뷰 본문 수입니다.** `user_rating_count`(총 평점 수)는 별점만 준 것도 포함해서
> 앵커 재료의 양을 나타내지 못합니다 — 평점이 50개라도 본문은 0건일 수 있습니다.
> Google API가 `reviews`를 **최대 5건**만 주므로 실질 상한은 5이고, `5`는 "리뷰 5개 이상"과 동치입니다.
> (5를 넘겨 설정하면 전부 탈락하므로 코드에서 5로 clamp합니다.)

버릴 때 `google-discard`와 함께 **`crawl-validate`에 실패행(`verified=FALSE`)도 남깁니다.**
그 행이 없으면 "행 존재 = 검증 완료" 불변식이 깨져 `findReadyToValidate`가 같은 place를 계속 다시 내줍니다.

이 게이트를 통과하면 `ref_text`가 반드시 비어있지 않으므로, `google_review` 소스는 **항상 주입**됩니다.

### `ref_text`는 번역문과 원문을 모두 담는다
Google 리뷰 객체는 요청 `languageCode`로 번역된 `text`와 원어 그대로인 `originalText`를 **둘 다** 줍니다.
한쪽만 쓰면 반대 언어 블로그와 키워드가 통째로 안 겹칩니다 — ko 번역만 쓰면 note/ameblo/hatena(ja)가,
원문만 쓰면 naver/tistory(ko)가 손해입니다. 그래서 **둘 다 담습니다**(중복 제거).

적재 시 `reviews`를 원본 JSON으로 저장해 두므로 **추가 API 호출이 0회**이고 재적재도 필요 없습니다.
덤으로 `stations`도 `~駅`(원문)과 `~역`(번역문)을 동시에 확보합니다.

## 4. 판정 (tiered) — 비용 최소화
글마다:
1. **규칙 점수** = phone + station + area + keyword.
2. 규칙 점수 `< KEEP` & **embedding ON** → 리뷰와 임베딩 유사도로 보강(+).
3. 여전히 애매 band & **LLM ON** → LLM에게 YES/NO 판정(통과시 가산).
4. 최종 점수 `>= KEEP` 이면 **유력 글로 채택**, 아니면 폐기.

특수 소스:
- `site` = 공식 URL 직접 → **내용 있으면 자동 통과(conf 100)**.
- `google_review` = 리뷰+설명을 **검증 통과 소스로 주입(conf 100)** → llm이 최우선 사용.
- 둘 다 **블로그 항 계산에서는 제외**(`_NON_BLOG`) — 외부 화제성 신호가 아니므로.

## 5. 사이트 내부 / place 판정
- 사이트별 raw_data를 `---`로 쪼개 글별 판정 → **임계 넘는 유력 글만** `crawl-validate.raw_data`에 저장.
  confidence = 그 사이트 채택 글 중 최고 점수. **미통과 사이트도 행을 남긴다**(재검증 방지).
- place는 **통합 유명도 점수 2종**으로 판정한다. 공통항은 Google 자체 신호:

  ```
  fixed      = 10·rating + 15·log10(1 + user_rating_count)
  score      = fixed + 8·K + 0.15·Σconf     (방법7, 대표)   K = 통과 블로그 사이트 수
  score_top3 = fixed + 0.4·(상위 3개 conf 합) (방법4)
  ```

- **`score` 또는 `score_top3` 중 하나라도 하한 미만이면 버림** → `google-discard(stage=verify, reason=low_score)`.
- 두 점수 모두 **크롤 사이트 수에 독립**이다(사이트를 늘려도 점수가 부풀지 않음).
  부분 커버리지(N개 중 K개만 통과)는 감점하지 않는다 — 안 맞는 사이트는 중립.
- 산출된 점수는 `google.score` / `google.score_top3`에 UPDATE되어 **추천 정렬 키**로도 쓰인다.
  이 두 컬럼이 정본이며 사본을 두지 않는다 — back 적재가 어차피 `google`을 join한다.

> google_review가 거의 항상 통과시키므로 "통과 사이트 수" 자체로는 잘 걸러지지 않는다.
> → 실제 버림 기준은 **점수 하한**이고, 검증의 나머지 역할은 **블로그 글 필터링**이다.

## 6. 튜닝 (.env)
| 키 | 기본 | 의미 |
| :--- | :---: | :--- |
| `VALIDATE_KEEP_THRESHOLD` | 20 | 글 채택 최소 점수(시 매치=20) |
| `VALIDATE_W_PROPER` / `VALIDATE_CAP_PROPER` | 4 / 12 | 고유명사 1개당 점수 / 상한 |
| `VALIDATE_W_COMMON` / `VALIDATE_CAP_COMMON` | 2 / 8 | 일반명사 1개당 점수 / 상한 |
| `VALIDATE_MIN_REVIEW_COUNT` | 5 | **리뷰 본문 개수 하한**. 미만이면 앵커 생성 전 버림. API 상한이 5라 최대 5 |
| `VALIDATE_MIN_SCORE` | 100 | place 버림 하한 — `score` |
| `VALIDATE_MIN_SCORE_TOP3` | 100 | place 버림 하한 — `score_top3` |
| `SCORE_W_RATING` | 10 | 공통항 rating 계수 |
| `SCORE_W_REVIEWS` | 15 | 공통항 log10(1+urc) 계수 |
| `SCORE_W_COUNT` | 8 | 방법7: 통과 사이트 수(K) 가점 |
| `SCORE_W_SUM` | 0.15 | 방법7: 통과 conf 합 계수 |
| `SCORE_TOP3_M` | 3 | 방법4: 상위 M개 |
| `SCORE_W_TOP3` | 0.4 | 방법4: 상위합 계수 |
| `VALIDATE_EMBED` | 0 | 1이면 임베딩 유사도 tier 사용 |
| `VALIDATE_EMBED_MODEL` | intfloat/multilingual-e5-small | 임베딩 모델 |
| `VALIDATE_LLM_JUDGE` | 0 | 1이면 애매 band에서 LLM 판정 |
| `LLM_PROVIDER` | claude | 어떤 LLM CLI를 쓸지 (llm.py·siteService와 공유, `llm_cli.py`) |
| `VALIDATE_LLM_TIMEOUT` | 60 | 판정 1건 최대 대기(초) |

> 하한 100은 스타벅스급(≈120)이 넉넉히 통과하는 수준으로 잡은 값이다.
> 임계 조정 근거는 `google-discard` reason 통계 + 사이트별 통과율(§ DB 분석)로 잡는다.

## 7. 한계 & 후속(TODO)
- **cross-language**: `ref_text`가 번역문+원문을 모두 담게 되어(§3-c) ko/ja 양쪽 토큰이 잡히므로 상당 부분 완화됐다.
  다만 리뷰 원문이 한 언어뿐인 place는 여전히 반대 언어 블로그와 안 겹치므로 **embedding tier가 보완책**(옵션 ON 권장).
- **Google Maps 링크/place_id 앵커**(최강): 글에 지도 링크 있으면 확정. 단 크롤러가 `inner_text`만 뽑아 **href 유실** → 링크 수집하도록 크롤러 보강 시 도입.
- **무명 장소도 전 사이트를 크롤한 뒤에야 버려진다.** `findReadyToValidate`가 전 사이트 크롤 완료를 요구하기 때문.
  버려질 장소의 크롤 비용을 아끼려면 **크롤 전 1차 게이트**(rating·user_rating_count·리뷰 유무만으로 선판정)가 필요하다. 미구현.
- 신호별 가중치/임계는 실데이터로 계속 튜닝.
