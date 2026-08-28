# 지역(도도부현) key 정리본 — `nearby.py` 입력용

`japan_prefectures.geojson`에 들어 있는 일본 47개 도도부현 목록입니다.
`nearby.py`의 `PREFECTURE_KEY`에 **아래 `key(nam)` 열의 값을 그대로** 넣으면 해당 지역만 스캔합니다.
(대소문자는 무시하지만 철자·띄어쓰기는 그대로 — 예: `Tokyo To`)

> ✅ **현재는 `Tokyo To`(도쿄)만 입력 가능**합니다. 다른 지역을 열려면 `nearby.py`의 `ALLOWED_KEYS`에 해당 key를 추가하세요.

## 관동(kanto) — 현 파이프라인 대상 권역

| id | key (`nam`) | 지역명 | 입력 가능 |
| :--- | :--- | :--- | :--- |
| 13 | `Tokyo To` | 東京都 도쿄 | ✅ |
| 14 | `Kanagawa Ken` | 神奈川県 가나가와 (요코하마·가마쿠라·하코네) | ⛔ (미개방) |
| 12 | `Chiba Ken` | 千葉県 치바 | ⛔ |
| 11 | `Saitama Ken` | 埼玉県 사이타마 | ⛔ |
| 9 | `Tochigi Ken` | 栃木県 도치기 (닛코) | ⛔ |
| 10 | `Gunma Ken` | 群馬県 군마 | ⛔ |
| 8 | `Ibaraki Ken` | 茨城県 이바라키 | ⛔ |

## 전체 47 도도부현

| id | key (`nam`) | 지역명 (`nam_ja`) |
| :--- | :--- | :--- |
| 1 | `Hokkai Do` | 北海道 |
| 2 | `Aomori Ken` | 青森県 |
| 3 | `Iwate Ken` | 岩手県 |
| 4 | `Miyagi Ken` | 宮城県 |
| 5 | `Akita Ken` | 秋田県 |
| 6 | `Yamagata Ken` | 山形県 |
| 7 | `Fukushima Ken` | 福島県 |
| 8 | `Ibaraki Ken` | 茨城県 |
| 9 | `Tochigi Ken` | 栃木県 |
| 10 | `Gunma Ken` | 群馬県 |
| 11 | `Saitama Ken` | 埼玉県 |
| 12 | `Chiba Ken` | 千葉県 |
| 13 | `Tokyo To` | 東京都 |
| 14 | `Kanagawa Ken` | 神奈川県 |
| 15 | `Niigata Ken` | 新潟県 |
| 16 | `Toyama Ken` | 富山県 |
| 17 | `Ishikawa Ken` | 石川県 |
| 18 | `Fukui Ken` | 福井県 |
| 19 | `Yamanashi Ken` | 山梨県 |
| 20 | `Nagano Ken` | 長野県 |
| 21 | `Gifu Ken` | 岐阜県 |
| 22 | `Shizuoka Ken` | 静岡県 |
| 23 | `Aichi Ken` | 愛知県 |
| 24 | `Mie Ken` | 三重県 |
| 25 | `Shiga Ken` | 滋賀県 |
| 26 | `Kyoto Fu` | 京都府 |
| 27 | `Osaka Fu` | 大阪府 |
| 28 | `Hyogo Ken` | 兵庫県 |
| 29 | `Nara Ken` | 奈良県 |
| 30 | `Wakayama Ken` | 和歌山県 |
| 31 | `Tottori Ken` | 鳥取県 |
| 32 | `Shimane Ken` | 島根県 |
| 33 | `Okayama Ken` | 岡山県 |
| 34 | `Hiroshima Ken` | 広島県 |
| 35 | `Yamaguchi Ken` | 山口県 |
| 36 | `Tokushima Ken` | 徳島県 |
| 37 | `Kagawa Ken` | 香川県 |
| 38 | `Ehime Ken` | 愛媛県 |
| 39 | `Kochi Ken` | 高知県 |
| 40 | `Fukuoka Ken` | 福岡県 |
| 41 | `Saga Ken` | 佐賀県 |
| 42 | `Nagasaki Ken` | 長崎県 |
| 43 | `Kumamoto Ken` | 熊本県 |
| 44 | `Oita Ken` | 大分県 |
| 45 | `Miyazaki Ken` | 宮崎県 |
| 46 | `Kagoshima Ken` | 鹿児島県 |
| 47 | `Okinawa Ken` | 沖縄県 |

> **참고**: `region`(DB 컬럼, back region 테이블의 code — 도쿄=`jp-tokyo`)과 `PREFECTURE_KEY`(스캔 경계, 예: `Tokyo To`)는 별개 변수입니다.
> 현재는 도쿄 경계를 스캔하고 결과의 `region`도 도쿄 code(`jp-tokyo`)로 저장합니다. 둘 다 도쿄를 가리키므로 정합합니다.
