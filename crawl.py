import os
import asyncio
import logging
from typing import Optional
import httpx
from fastapi import FastAPI, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware
import uvicorn

# 모든 DB 접근은 repo.py 경유 (자체 DB_CONFIG 없음)
import repo

# --- 1. Configuration (.env) ---
PORT = int(os.getenv("CRAWL_PORT", "8102"))
DEFAULT_REGION = os.getenv("REGION_CODE", "jp-tokyo")
DEFAULT_RETRY = 2  # 각 대상 크롤 총 시도 횟수 (마지막까지 실패하면 fail로 DB 기록)

# 크롤링 서비스: 각 서비스의 POST / 는 site_name별로 "다음 1건"을 크롤링한다.
#   입력: ?region= & ?retry=  / 응답 status: done|success|fail|skipped (계약 통일됨)
#   "어떤 사이트를 돌릴지" 목록은 crawl-site 테이블(repo.getCrawlSites)이 단일 출처.
#   포트만 여기서 name→port로 매핑(.env). 사이트 추가 = crawl-site insert + 아래 맵에 포트 한 줄.
SERVICE_PORTS = {
    "naver":  os.getenv("NAVER_PORT", "8105"),
    "site":   os.getenv("SITE_PORT", "8106"),
    "note":   os.getenv("NOTE_PORT", "8107"),
    "ameblo": os.getenv("AMEBLO_PORT", "8108"),
    "hatena": os.getenv("HATENA_PORT", "8112"),
    "tistory": os.getenv("TISTORY_PORT", "8113"),
}

def service_url(site_name: str) -> Optional[str]:
    """site_name → 크롤 서비스 URL. 포트 맵에 없으면 None(교착 예방용 경고)."""
    port = SERVICE_PORTS.get(site_name)
    if not port:
        return None
    return f"http://localhost:{port}/"
# 검증 서비스: POST / {"region": ...} 로 "검증 대기 1건" 처리, status "done"이면 종료.
VALIDATE_URL = f"http://localhost:{os.getenv('VALIDATE_PORT', '8109')}/"
# LLM 분석 서비스: POST / {"region": ...} 로 "분석 대기 1건" 처리, status "done"이면 종료.
LLM_URL = f"http://localhost:{os.getenv('LLM_PORT', '8110')}/"

# LLM CLI / Playwright 는 한 건에 수십 초가 걸릴 수 있으므로 넉넉히.
SERVICE_TIMEOUT = 600.0
# 안전장치: 한 단계에서 무한 루프 방지용 상한
MAX_ITER = 100000

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("crawl")

app = FastAPI(title="Crawl Control Tower")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# 프론트 표시용 진행 상태(크롤 전용, 상호 배제 아님).
# services: 크롤 병렬 실행 시 서비스별 상태 {name: {"status": pending|running|done|error, ...counts}}
run_state = {"running": False, "region": None, "phase": "idle", "services": {}}


# --- 2. Orchestration Helpers ---

async def _drain_service(client: httpx.AsyncClient, site_name: str, url: str,
                         region: str, retry: int, limit: Optional[int]) -> dict:
    """한 크롤링 서비스를 대상이 없어질 때까지(또는 limit건까지) 1건씩 반복 호출한다.

    재시도는 각 서비스 내부(retry 파라미터)에서 수행하며, 최종 실패건도 fail로 DB에
    기록되므로 이 루프는 status로만 진행/종료를 판단한다.
    """
    counts = {"success": 0, "fail": 0, "skipped": 0}
    cap = limit if limit is not None else MAX_ITER
    for _ in range(cap):
        try:
            r = await client.post(url, params={"region": region, "retry": retry})
        except Exception as e:
            logger.error(f"[{site_name}] 호출 실패(네트워크): {e}")
            break

        # 서비스가 DB 저장 없이 non-200(예: note 브라우저 미오픈)을 내면 같은 대상을
        # 무한히 다시 받게 되므로 즉시 중단한다.
        if r.status_code != 200:
            logger.error(f"[{site_name}] HTTP {r.status_code} — 중단: {r.text[:200]}")
            break

        try:
            d = r.json()
        except Exception as e:
            logger.error(f"[{site_name}] 응답 파싱 실패: {e}")
            break

        status = d.get("status")
        if status == "done":
            logger.info(f"[{site_name}] 대상 없음 — 완료")
            break

        if status in counts:
            counts[status] += 1
        logger.info(f"[{site_name}] {status} (place_id={d.get('place_id')}) "
                    f"[s{counts['success']}/f{counts['fail']}/sk{counts['skipped']}]")

    return counts


async def _drain_validate(client: httpx.AsyncClient, region: str, limit: Optional[int]) -> dict:
    """검증 대기 대상을 없어질 때까지(또는 limit건까지) validate.py로 검증한다."""
    counts = {"success": 0, "discarded": 0}
    cap = limit if limit is not None else MAX_ITER
    for _ in range(cap):
        try:
            r = await client.post(VALIDATE_URL, json={"region": region})
        except Exception as e:
            logger.error(f"[validate] 호출 실패(네트워크): {e}")
            break

        if r.status_code != 200:
            logger.error(f"[validate] HTTP {r.status_code} — 중단: {r.text[:200]}")
            break

        try:
            d = r.json()
        except Exception as e:
            logger.error(f"[validate] 응답 파싱 실패: {e}")
            break

        status = d.get("status")
        if status == "done":
            logger.info("[validate] 검증 대기 없음 — 완료")
            break

        # success/discarded 외(= error 등)는 **폴백 없이 즉시 중단**한다.
        # 그런 응답은 DB에 아무것도 기록하지 않으므로, 계속 돌면 findReadyToValidate가
        # 같은 place를 무한히 다시 내준다. 멈춰서 사람이 DB를 확인하게 하는 게 맞다.
        if status not in counts:
            logger.error(f"[validate] 중단 — status={status}, place_id={d.get('place_id')}: {d.get('message')}")
            break

        counts[status] += 1
        logger.info(f"[validate] {status} (place_id={d.get('place_id')}, "
                    f"verified_sites={d.get('verified_sites')}) [ok{counts['success']}/버림{counts['discarded']}]")

    return counts


async def _drain_llm(client: httpx.AsyncClient, region: str, limit: Optional[int]) -> int:
    """분석 대기 대상을 없어질 때까지(또는 limit건까지) LLM 분석한다."""
    processed = 0
    cap = limit if limit is not None else MAX_ITER
    for _ in range(cap):
        try:
            r = await client.post(LLM_URL, json={"region": region})
        except Exception as e:
            logger.error(f"[llm] 호출 실패(네트워크): {e}")
            break

        if r.status_code != 200:
            logger.error(f"[llm] HTTP {r.status_code} — 중단: {r.text[:200]}")
            break

        try:
            d = r.json()
        except Exception as e:
            logger.error(f"[llm] 응답 파싱 실패: {e}")
            break

        if d.get("status") == "done":
            logger.info("[llm] 분석 대기 없음 — 완료")
            break

        processed += 1
        logger.info(f"[llm] 분석 완료 (place_id={d.get('place_id')}) [{processed}건째]")

    return processed


async def _run_one_service(client: httpx.AsyncClient, name: str, url: str,
                           region: str, retry: int, batch: Optional[int]):
    """서비스 1개를 독립 실행하며 run_state["services"][name]에 진행상태를 갱신한다.

    각 서비스는 자기 태스크로 돌아 서로 대기하지 않는다(느린 site가 naver를 막지 않음).
    """
    run_state["services"][name] = {"status": "running"}
    try:
        counts = await _drain_service(client, name, url, region, retry, batch)
        run_state["services"][name] = {"status": "done", **counts}
        logger.info(f"[run_crawl] {name} 완료: {counts}")
        return counts
    except Exception as e:
        run_state["services"][name] = {"status": "error", "error": str(e)}
        logger.error(f"[run_crawl] {name} 예외: {e}")
        return e


async def run_crawl(region: str, retry: int, batch: Optional[int], site_specs: Optional[list] = None):
    """크롤링 단계: 선택된(기본=전체) 서비스를 **서비스별 독립 태스크로 병렬** 실행.

    - 각 서비스는 findNextPlace로 자율 선택, 서로 대기하지 않음(논블로킹 I/O + 별도 프로세스).
    - 서비스별 진행상태는 run_state["services"]에 실시간 반영(GET /status에서 노출).
    - site_specs: [(name, batch), ...] (site별 개수). None이면 crawl-site 전체에 batch 적용.
    """
    run_state.update(running=True, region=region, phase="crawling")
    all_sites = repo.getCrawlSites()
    if site_specs:
        specs = [(n, b) for (n, b) in site_specs if n in all_sites]
        unknown = [n for (n, _) in site_specs if n not in all_sites]
        if unknown:
            logger.error(f"[run_crawl] 미등록 사이트 요청 무시: {unknown} (crawl-site: {all_sites})")
    else:
        specs = [(s, batch) for s in all_sites]

    # 포트 맵에 있는 것만 실제 호출 대상 (없으면 경고 후 제외 → 교착 예방)
    runnable = []  # (name, url, sbatch)
    for name, sbatch in specs:
        url = service_url(name)
        if not url:
            logger.error(f"[run_crawl] '{name}' 포트 미등록(SERVICE_PORTS) — 제외. .env/포트 맵 추가 필요.")
            continue
        runnable.append((name, url, sbatch))

    run_state["phase"] = ("crawling:" + ",".join(n for n, _, _ in runnable)) if runnable else "crawling"
    run_state["services"] = {n: {"status": "pending"} for n, _, _ in runnable}
    logger.info(f"[run_crawl] 시작(병렬) region={region}, retry={retry}, specs={[(n, b) for n, _, b in runnable]}")
    try:
        async with httpx.AsyncClient(timeout=SERVICE_TIMEOUT) as client:
            # 서비스마다 독립 태스크(각자 자기 개수까지). 한 서비스가 느리거나 실패해도 나머지 계속.
            await asyncio.gather(
                *[_run_one_service(client, name, url, region, retry, sbatch) for name, url, sbatch in runnable],
                return_exceptions=True,
            )
    except Exception as e:
        logger.error(f"[run_crawl] 예외 종료: {e}")
    finally:
        run_state.update(running=False, region=region, phase="idle")
        logger.info(f"[run_crawl] 종료 region={region}")


async def run_validate(region: str, batch: Optional[int]):
    """검증 단계: 검증 대기 대상을 소진(또는 batch건)까지 validate.py로 처리.

    상호 배제/상태 저장 없음(크롤과 동시 실행 가능). 진행 수치는 DB(getCrawlStatus)로 조회.
    """
    logger.info(f"[run_validate] 시작 region={region}, batch={batch}")
    try:
        async with httpx.AsyncClient(timeout=SERVICE_TIMEOUT) as client:
            c = await _drain_validate(client, region, batch)
            logger.info(f"[run_validate] 검증 완료: {c}")
    except Exception as e:
        logger.error(f"[run_validate] 예외 종료: {e}")
    logger.info(f"[run_validate] 종료 region={region}")


async def run_analyze(region: str, batch: Optional[int]):
    """분석 단계: 분석 대기 대상을 소진(또는 batch건)까지 llm.py로 처리.

    상호 배제/상태 저장 없음(다른 단계와 동시 실행 가능). 진행 수치는 DB로 조회.
    """
    logger.info(f"[run_analyze] 시작 region={region}, batch={batch}")
    try:
        async with httpx.AsyncClient(timeout=SERVICE_TIMEOUT) as client:
            n = await _drain_llm(client, region, batch)
            logger.info(f"[run_analyze] 분석 {n}건 처리")
    except Exception as e:
        logger.error(f"[run_analyze] 예외 종료: {e}")
    logger.info(f"[run_analyze] 종료 region={region}")


# --- 3. Endpoints ---

@app.get("/status/{region}")
async def get_status(region: str):
    """크롤링/분석 진행 상황(대시보드 조회 전용, 읽기만 함)."""
    stat = repo.getCrawlStatus(region) or {"region": region}
    stat["running"] = bool(run_state["running"] and run_state["region"] == region)
    stat["phase"] = run_state["phase"] if stat["running"] else "idle"
    stat["services"] = run_state["services"] if stat["running"] else {}
    return stat


@app.get("/services")
async def services_health():
    """각 크롤링 서비스의 /status를 대신 핑해서 up/down을 종합한다. (front 대시보드용)

    front는 개별 서비스에 직접 접근하지 않는다(대부분 CORS 미개방) — 관제탑에 이 한 번만 물어본다.
    대상 목록은 crawl-site 테이블(getCrawlSites) 기준이라 완료 판정 기준과 일치한다.
    """
    sites = repo.getCrawlSites()
    results = []
    async with httpx.AsyncClient(timeout=3.0) as client:
        for name in sites:
            url = service_url(name)
            entry = {"name": name, "port": SERVICE_PORTS.get(name), "up": False}
            if not url:
                entry["error"] = "포트 미등록(SERVICE_PORTS)"
                results.append(entry)
                continue
            try:
                r = await client.get(url + "status")
                entry["up"] = (r.status_code == 200)
                if entry["up"]:
                    try:
                        info = r.json()
                        entry["info"] = info
                        # 브라우저 서비스(site/note/ameblo)만 gui_mode 존재 → front 토글용으로 노출
                        if "gui_mode" in info:
                            entry["gui_mode"] = info["gui_mode"]
                    except Exception:
                        pass
            except Exception as e:
                entry["error"] = type(e).__name__
            results.append(entry)
    return {
        "services": results,
        "count": len(results),
        "up_count": sum(1 for s in results if s["up"]),
    }


@app.post("/gui/{site_name}")
async def set_gui(site_name: str, on: bool):
    """브라우저 서비스(site/note/ameblo)의 GUI 모드를 켜고/끈다. (관제탑 프록시)

    front는 개별 서비스(CORS 없음)에 직접 못 붙으므로 관제탑이 대신 그 서비스의
    POST /restart?gui= 를 호출한다. on=false면 headless(창 안 뜸)로 재시작.
    """
    url = service_url(site_name)
    if not url:
        return {"status": "error", "message": f"'{site_name}' 포트 미등록(SERVICE_PORTS)"}
    try:
        async with httpx.AsyncClient(timeout=120.0) as client:
            r = await client.post(url + "restart", params={"gui": "true" if on else "false"})
            return {"status": "ok", "site": site_name, "result": r.json()}
    except Exception as e:
        logger.error(f"[gui] {site_name} GUI 제어 실패: {e}")
        return {"status": "error", "site": site_name, "error": str(e)}


@app.post("/crawl/{region}")
async def start_crawl(region: str, background_tasks: BackgroundTasks,
                      batch: Optional[int] = None, retry: int = DEFAULT_RETRY,
                      sites: Optional[str] = None):
    """크롤링 단계만 백그라운드로 시작한다. (분석은 별도 /analyze)

    batch: 각 서비스 기본 처리 건수. 생략 시 대상 소진까지.
    retry: 각 대상 크롤 총 시도 횟수. 마지막까지 실패하면 서비스가 fail로 DB 기록.
    sites: 돌릴 서비스들(콤마 구분). **site별 개수 지정 가능**: `naver:10,note:5,site`
           (`:N` 없으면 batch 적용). 생략 시 crawl-site 전체.
    """
    # 상호 배제 없음: 크롤/검증/분석 동시 실행 허용. DB 동시성은 repo가 책임지고,
    # 어떤 조합을 동시에 돌릴지는 실행하는 사용자가 판단한다.
    site_specs = None
    if sites:
        site_specs = []
        for part in sites.split(","):
            part = part.strip()
            if not part:
                continue
            if ":" in part:
                n, b = part.split(":", 1)
                try:
                    b = int(b)
                except ValueError:
                    b = batch
                site_specs.append((n.strip(), b))
            else:
                site_specs.append((part, batch))

    background_tasks.add_task(run_crawl, region, retry, batch, site_specs)
    return {"status": "started", "stage": "crawl", "region": region, "batch": batch,
            "retry": retry, "sites": site_specs or "all"}


@app.post("/validate/{region}")
async def start_validate(region: str, background_tasks: BackgroundTasks,
                         batch: Optional[int] = None):
    """검증 단계만 백그라운드로 시작한다. (크롤과 분석 사이: google→crawl→검증→llm)"""
    background_tasks.add_task(run_validate, region, batch)
    return {"status": "started", "stage": "validate", "region": region, "batch": batch}


@app.post("/analyze/{region}")
async def start_analyze(region: str, background_tasks: BackgroundTasks,
                        batch: Optional[int] = None):
    """분석 단계만 백그라운드로 시작한다. (검증 통과분만 분석됨)"""
    background_tasks.add_task(run_analyze, region, batch)
    return {"status": "started", "stage": "analyze", "region": region, "batch": batch}


@app.post("/export/{region}")
async def start_export(region: str):
    """분석 완료된 crawl-result를 실서비스 place 테이블로 export(UPSERT)한다.

    동기 실행(수십~수백 건, 빠름) — 결과를 즉시 반환해 front가 표시.
    region.code가 없으면 repo가 status=error로 즉시 중단(부분 반영 없음).
    """
    result = repo.exportRegionToPlace(region)
    if result.get("status") == "error":
        logger.error(f"[export] 중단: {result.get('message')}")
    else:
        logger.info(f"[export] 완료 region={region}: exported={result.get('exported')}")
    return result


@app.get("/back-source/{region}/status")
async def back_source_status(region: str):
    """앱 생성(CREATED) place의 크롤 편입 현황(대시보드 조회 전용)."""
    return repo.getBackSourceStatus(region)


@app.post("/back-source/{region}")
async def back_source_ingest(region: str):
    """앱 생성(CREATED) place를 크롤 대상 source로 편입한다. region.code 없으면 중단.

    앱이 만든 place(status=CREATED)를 crawl `source`(+back-source 마커)로 편입 → 이후
    정상 파이프라인(source→google→…→export)이 돌면 export가 google_id UPSERT로 CRAWLED로 갱신.
    """
    result = repo.ingestBackSource(region)
    if result.get("status") == "error":
        logger.error(f"[back-source] 편입 중단: {result.get('message')}")
    else:
        logger.info(f"[back-source] 편입 완료 region={region}: {result.get('ingested')}건")
    return result


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=PORT)
