import os
import json
import logging
import re
from fastapi import FastAPI, HTTPException, Body
from typing import Optional
import uvicorn

# repo.py 임포트
import repo
# LLM CLI 어댑터 — 어떤 CLI를 쓰는지는 .env의 LLM_PROVIDER가 정한다 (llm_cli.py 참고).
import llm_cli

# --- Configuration Variables (.env) ---
PORT = int(os.getenv("LLM_PORT", "8110"))
DEFAULT_REGION = os.getenv("REGION_CODE", "jp-tokyo")
CLI_TIMEOUT = int(os.getenv("LLM_CLI_TIMEOUT", "300"))  # 1회 호출 최대 대기(초)
# 상주 REPL이 아니라 매 요청 1회성(`<cli> -p "<프롬프트>"`) 호출이다.
SYSTEM_PROMPT = """
You are a travel data analyzer. I will provide you with text collected from various sources about a place.
Your task is to extract the following 7 attributes and return them in a strict JSON format.
Enum values MUST be one of the UPPERCASE tokens listed, or null (do not translate, do not lowercase):
- place_type: (RESTAURANT, CAFE, SIGHT, SHOP, HOTEL) or null   # NEVER "AIRPORT" (managed manually)
- price_type: (CHEEP, NORMAL, LUXURY) or null                  # CHEEP = budget/가성비 (spelling is intentional)
- recommend_trip_theme_type: (FOOD, HEALING, LANDMARK) or null
- recommend_season_type: (SPRING, SUMMER, FALL, WINTER) or null
- recommend_weather_type: (SUNNY, RAINY, SNOWY) or null
- summary: a one-line Korean intro that conveys WHY the place is worth visiting or WHAT you do
           there (its appeal/highlight), not just a bare category. Free text, or null.
- time: average time to spend at the place, as an INTEGER number of HOURS (e.g. 2), or null

Rules:
1. Return ONLY the JSON object with exactly these 7 keys.
2. If information is missing, use null (do NOT fabricate values).
3. Enum fields must be EXACTLY one of the UPPERCASE tokens above, or null — nothing else.
4. `time` must be an integer (hours) or null — not a string, not a range.
5. `summary` must be a single short line (no line breaks), and describe the SPECIFIC place named
   at the top ("PLACE UNDER ANALYSIS"). Do not summarize a different place.
6. A line `google type : [...]` may appear next to the place name — Google's own raw type tags
   for THIS place (e.g. ["coffee_shop","cafe","store","point_of_interest","establishment"]).
   Treat it as a HINT for `place_type` ONLY, never for the other fields. Your reading of the
   sources wins when they disagree. Ignore generic tags that carry no meaning
   ("point_of_interest", "establishment", "food"); the leftmost tags are the most specific.
   The line may be absent — then judge from the sources alone.
7. Sources are labeled "--- Site: <name> (confidence: N) ---" and ordered by confidence (high→low).
   Higher confidence = more reliable; weigh sources accordingly. `google_review` is Google's
   reviews/description of THIS exact place — treat it as the MOST reliable. When sources conflict,
   prefer higher-confidence / `google_review`; use blog sources only to supplement.
"""

# 실서비스 place enum과 동일한 허용값(대문자). LLM 오출력 시 이 화이트리스트로 null 정규화한다.
# (매핑 레이어 없이 값 그대로 export하되, 오염된 값이 place enum insert를 깨지 않게 하는 가드)
_ALLOWED = {
    "place_type": {"RESTAURANT", "CAFE", "SIGHT", "SHOP", "HOTEL"},  # AIRPORT 제외(개발자 수동)
    "price_type": {"CHEEP", "NORMAL", "LUXURY"},
    "recommend_trip_theme_type": {"FOOD", "HEALING", "LANDMARK"},
    "recommend_season_type": {"SPRING", "SUMMER", "FALL", "WINTER"},
    "recommend_weather_type": {"SUNNY", "RAINY", "SNOWY"},
}

def _normalize(result: dict) -> dict:
    """enum 필드는 대문자화 후 화이트리스트 밖이면 null. time은 정수(or null)로 강제."""
    if not isinstance(result, dict):
        return result
    for key, allowed in _ALLOWED.items():
        v = result.get(key)
        result[key] = v.strip().upper() if isinstance(v, str) and v.strip().upper() in allowed else None
    t = result.get("time")
    if isinstance(t, bool):
        result["time"] = None
    elif isinstance(t, int):
        pass
    elif isinstance(t, float):
        result["time"] = int(t)
    elif isinstance(t, str):
        m = re.search(r"\d+", t)
        result["time"] = int(m.group()) if m else None
    else:
        result["time"] = None
    return result

# Logging Setup
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

app = FastAPI(title="Persistent LLM Analysis Service")

class LLMAnalyzer:
    """LLM CLI를 매 요청마다 1회성(`<cli> -p "<프롬프트>"`)으로 호출해 분석한다. (상주 REPL 아님)"""
    def __init__(self):
        pass

    def start(self):
        # 1회성 호출이라 상주 프로세스 없음 — CLI 존재만 확인.
        llm_cli.check()

    def _extract_json(self, text: str) -> dict:
        """텍스트에서 JSON 블록을 추출하여 파싱합니다."""
        try:
            json_match = re.search(r'```(?:json)?\s*(\{.*?\})\s*```', text, re.DOTALL)
            if json_match:
                json_str = json_match.group(1)
            else:
                start = text.find('{')
                end = text.rfind('}')
                if start != -1 and end != -1:
                    json_str = text[start:end+1]
                else:
                    json_str = text.strip()
            
            return json.loads(json_str)
        except Exception as e:
            logger.error(f"[-] JSON Parsing error: {e}")
            return None

    def analyze(self, combined_text: str) -> dict:
        """LLM CLI를 1회성으로 호출해 분석 결과(JSON dict)를 반환합니다. 실패 시 None."""
        # 매 호출마다 시스템 프롬프트(추출 규칙) + 원문을 하나의 프롬프트로 합쳐 전달.
        prompt = f"{SYSTEM_PROMPT}\n---\nAnalyze the following text and return ONLY the JSON object described above:\n{combined_text}\n"

        logger.info(f"--- [LLM INPUT] len={len(combined_text)} ---")
        logger.info(combined_text[:1000] + ("..." if len(combined_text) > 1000 else ""))

        res = llm_cli.run(prompt, timeout=CLI_TIMEOUT)
        if res.failed_to_run:
            return None  # 미설치/timeout 등 — 사유는 llm_cli가 이미 로깅했다.

        full_output = res.stdout
        if not res.ok:
            logger.error(f"[!] {llm_cli.describe()} exit={res.returncode}. stderr:\n{res.stderr[:500]}")
        logger.info(f"--- [LLM RAW OUTPUT] ---\n{full_output.strip()[:2000]}")

        result = self._extract_json(full_output)
        if result is None:
            logger.error(f"[!] JSON 파싱 실패. stderr:\n{res.stderr[:500]}")
        else:
            result = _normalize(result)  # enum 대문자 화이트리스트 가드 + time 정수화
            logger.info(f"--- [LLM PARSED RESULT] ---\n{json.dumps(result, ensure_ascii=False, indent=2)}")
        return result

    def stop(self):
        pass  # 상주 프로세스 없음

analyzer = LLMAnalyzer()

@app.on_event("startup")
async def startup_event():
    analyzer.start()

@app.on_event("shutdown")
async def shutdown_event():
    analyzer.stop()

@app.post("/")
async def analyze_one(payload: Optional[dict] = Body(None)):
    """
    POST / 요청을 받아 분석을 수행합니다. 
    Payload: {"region": "seoul"} (생략 시 DEFAULT_REGION 사용)
    """
    region = (payload or {}).get("region", DEFAULT_REGION)
    
    ready_ids = repo.findReadyToAnalyze(region)
    if not ready_ids:
        return {"status": "done", "message": f"No more places ready to analyze in region: {region}"}

    place_id = ready_ids[0]
    logger.info(f"[*] Starting Analysis for place_id: {place_id} in region: {region}")

    combined_text = repo.getCombinedRawData(region, place_id)
    analysis_result = analyzer.analyze(combined_text)
    
    if analysis_result is None:
        logger.error(f"[!] Analysis failed for place_id: {place_id}")
        raise HTTPException(status_code=500, detail="LLM analysis failed")

    success = repo.saveFinalEnrichment(region, place_id, analysis_result)
    
    if success:
        return {
            "status": "success",
            "place_id": place_id,
            "region": region,
            "result": analysis_result
        }
    else:
        logger.error(f"[!] Failed to save final enrichment for place_id: {place_id}")
        raise HTTPException(status_code=500, detail="Database save failed")

@app.post("/debug")
async def analyze_debug(payload: dict = Body(...)):
    """테스트용: 임의 텍스트를 그대로 LLM에 넣어 분석 결과만 반환합니다. (DB 미접근)

    Payload: {"text": "분석할 원문..."}
    반환: {"status", "input_len", "result": {...파싱된 JSON...}}
    """
    text = (payload or {}).get("text", "")
    if not text.strip():
        raise HTTPException(status_code=400, detail="'text' 필드가 비어있습니다.")

    result = analyzer.analyze(text)
    if result is None:
        raise HTTPException(status_code=500, detail="LLM analysis failed")
    return {"status": "success", "input_len": len(text), "result": result}


@app.get("/status")
def get_status():
    return {
        "service": "llm-analyzer",
        "port": PORT,
        "default_region": DEFAULT_REGION,
        "llm": llm_cli.describe(),   # 현재 어떤 CLI/모델로 도는지 (.env LLM_PROVIDER)
        "status": "running"
    }

if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=PORT)
