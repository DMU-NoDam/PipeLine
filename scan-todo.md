# google Place ID 만료 처리 + 셀 재스캔 (2026-10-02 정리)

## 0. 배경

- `google.py`가 source id **1591**(八王子城址手前絶景)에서 멈춰 있다. 이 source의 `google_id`(`ChIJu8tLEgAZGWAR1NIHgS1-VNk`)로 Place Details를 부르면 **404 NOT_FOUND** — "The provided Place ID is no longer valid".
- `fetch_place_details`가 `raise_for_status()`로 예외만 던지고 skip/user 어디에도 기록하지 않는다 → `findNextSource`가 **같은 1591을 계속 꺼내 같은 404로 실패**한다.
- 격자 스캔(`nearby.py`) 때 받은 Place ID가 시간이 지나 만료된 것. 84·85번째 셀의 미적재 source 22건을 `id` 필드만으로 확인한 결과 **만료 1건(1591), 정상 21건**(ID 변경 0건).
- 진행 상황(2026-10-02): source 5,593건 중 1,290건 처리(23.1%), 스캔 순서 445셀 중 84번째 셀.

## 1. 결정 사항

| 항목 | 결정 |
| :--- | :--- |
| 만료 ID(404) | 그 source를 **expired로 버리고** 다음 source로 진행. skip(사람 판단)·user(사람 확인 대기)와 섞지 않는다. **만료 판정은 404 + 본문 확인**(`error.status == NOT_FOUND`, message에 `no longer valid`). 본문이 다른 404는 실패로 남긴다 |
| 만료 장소 복구 | 나중에 **문제가 있는 셀만 재스캔**해서 새 Place ID로 다시 받는다 |
| 같은 장소 판정 | **Place ID가 바뀌어도 좌표는 동일하다고 가정** → ID가 달라도 좌표가 정확히 같으면 같은 장소 |
| 중복 방지 위치 | **source 저장(`upsertSourcePlaces`) 단계.** 같은 장소면 source id를 유지 → google·크롤·검증·llm은 google 행 기준이라 자동으로 중복이 안 생긴다 |
| 재스캔 전 ID 갱신 호출 | **하지 않음** (좌표 동일 가정 덕분에 불필요) |

## 2. 전체 흐름

```
[google.py 적재]
  Place Details 404(만료) → google-expired에 기록 → 다음 source로 진행

[나중에 문제가 있는 셀만 재스캔 — nearby.py --rescan-expired]
  재스캔 대상 = google-expired source 좌표에서 가장 가까운 셀
  → 해당 셀을 scanned_cells에서 'rescan'으로 UPDATE
  → Nearby 호출 → source 저장 시 좌표 대조
       좌표가 같은 기존 source 있음 → 새 행 없이 기존 행의 google_id만 새 ID로 교체
                                     (그 source가 google-expired면 기록 삭제 → 다시 적재 대상)
                                     (이미 google에 적재돼 있으면 google.google_id도 교체)
       없음                          → 새 source 행
  → 새 'ok' 행 기록 → google.py가 이어서 적재

[크롤·검증·llm] 변경 없음
```

## 3. 경우별 결과 (재스캔 후)

| 재스캔에서 온 장소 | 처리 | 크롤·llm |
| :--- | :--- | :--- |
| 같은 ID | 기존 source 갱신 (현행과 동일) | 다시 안 함 |
| ID가 바뀐 **기존 적재** 장소 | 좌표가 같은 source를 찾아 ID만 교체, google 행 ID도 교체 | 다시 안 함 |
| **만료됐던** 장소가 새 ID로 옴 | 좌표가 같은 source(만료 행)의 ID 교체 + 만료 기록 삭제 | 처음 1번 처리 |
| 새 장소 | 새 source | 처음 1번 처리 |

이후 단계의 "처리했는가" 판정 키는 모두 google 행 id다 — `crawl-data (google.id, site_name)`, `crawl-validate.place_id`, `crawl-result.source_id`.
따라서 **google에 같은 장소가 2행 생기지 않게 하는 것**이 곧 크롤·llm 중복 방지다.

## 4. 수정 항목

- [x] **`schema.sql`** — `google-expired` 신설 (DB 생성 완료. 응답 본문 `message` 컬럼 추가)
  ```sql
  CREATE TABLE IF NOT EXISTS `google-expired` (
      id          BIGINT NOT NULL,          -- source.id
      region      VARCHAR(50) NOT NULL,
      google_id   VARCHAR(255),             -- 만료된 ID (기록용)
      message     VARCHAR(500),             -- 응답 본문 error.message
      expired_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
      PRIMARY KEY (id)
  ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
  ```
- [x] **`google.py`**
  - [x] `fetch_place_details`: 404 + 본문 "no longer valid"면 `PlaceIdExpired`를 던진다 (`_expired_message`로 본문 판정)
  - [x] `process_google_data`(google_id 직접 조회 경로): 만료면 `repo.saveSourceExpired()` 호출 후 `{"status": "expired", "source_id": ...}` 반환
  - [x] "place id 만료는 고려하지 않음" 주석을 실제 처리 내용으로 교체
- [ ] **`repo.py`**
  - [x] `saveSourceExpired(region, source_id, google_id, message)` 신설
  - [x] `findNextSource`: `google-expired`에 있는 source 제외 (skip/user와 같은 LEFT JOIN)
  - [x] `getGoogleStatus`: `expired` 건수 추가, 진행률 완료분에 포함
  - [ ] `upsertSourcePlaces`: 들어온 google_id가 source에 없으면, 같은 region에서 `lat`·`lon`이 **정확히 같은** 행을 찾아 있으면 `google_id`·`name`만 UPDATE (INSERT 안 함)
    - [ ] 그 source가 `google-expired`에 있으면 삭제 (다시 적재되게)
    - [ ] 그 source가 이미 google에 적재돼 있으면 `google.google_id`도 새 ID로 UPDATE
  - [ ] `loadScannedCenters`: 완료 판정에서 `rescan`도 제외 → `status NOT IN ('error','rescan')`
  - [ ] `markCellsForRescan(region, level, centers)` 신설 — 해당 셀 행을 `rescan`으로 **UPDATE** (INSERT 아님: 기존 `ok` 행이 남으면 계속 완료로 판정됨)
- [ ] **`nearby.py`** — `--rescan-expired` 옵션
  - [ ] `google-expired` source 좌표 → 가장 가까운 셀 계산 (격자 생성 코드 재사용)
  - [ ] `markCellsForRescan` → 평소 흐름대로 미완료 셀만 호출 (= rescan 셀만)
  - [ ] 옵션 없이 실행하면 현행과 동일
- [ ] **문서** — `nearby.md`(재스캔 모드·`rescan` 상태·좌표 대조), `project.md`(`google-expired`, `findNextSource` 제외 조건, `google.py` `expired` 응답)

## 5. 바로 적용

- [ ] 위 수정 후 source **1591**을 `google-expired`에 넣어 `google.py` 막힘 해소

## 6. API 호출량

| 작업 | 호출 |
| :--- | :--- |
| expired 처리 | 0 (이미 받은 404를 사용) |
| 셀 재스캔 | 셀당 Nearby 1회 |
| 재스캔 후 적재 | 새로 적재할 장소 1건당 4회 (Details 1 + 이름 ko/en/ja 3, 현행과 동일) |
| 재스캔 전 ID 갱신 | 불필요 |

## 7. 위험 / 확인할 것

- **좌표 동일 가정이 깨지는 경우**: 같은 좌표에 서로 다른 장소가 있으면(같은 건물 매장들이 건물 좌표를 공유 등) 다른 가게의 ID를 덮어쓴다.
  - [ ] 적용 전 확인 (DB만, API 0회): source에서 **좌표가 완전히 같은데 google_id가 다른 쌍**이 몇 개인지
    ```sql
    SELECT a.id, b.id, a.name, b.name, a.lat, a.lon
    FROM `source` a JOIN `source` b
      ON a.region = b.region AND a.lat = b.lat AND a.lon = b.lon AND a.id < b.id
    WHERE a.region = 'jp-tokyo';
    ```
  - 0에 가까우면 가정 그대로 사용. 꽤 있으면 좌표 + 이름 일치(`google.py`의 `name_matches`) 조건을 추가한다.
- **재스캔해도 그 장소가 다시 나온다는 보장은 없다.** Nearby는 셀당 인기순 20개 고정이라, 1591 같은 작은 지점은 안 나올 수 있다.
- `scanned_cells`에는 중복 방지 키가 없다. `rescan` UPDATE → 새 `ok` 행 INSERT 구조라 이력은 쌓이지만 판정에는 문제없다.
