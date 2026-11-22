"""LLM CLI 어댑터 — 프로바이더별 호출 방식을 이 파일 한 곳에만 둔다.

llm.py / siteService.py / validate.py 는 여기 있는 run() / run_async() 만 호출한다.
프로바이더 교체는 .env의 LLM_PROVIDER 한 줄로 끝난다.

    LLM_PROVIDER=claude   # 기본. Claude Code CLI  (`claude -p "<프롬프트>"`)
    LLM_PROVIDER=agy      # 기존(gemini 계열) CLI  (`agy -p "<프롬프트>"`)

호출 규약(전 프로바이더 공통): `<cmd> [플래그...] -p "<프롬프트>"` → stdout에 결과 텍스트.
새 CLI를 붙이려면 아래 _PROVIDERS에 Provider 하나만 추가하면 된다.

호출 모드는 두 가지다.
  - 분석(agentic=False): 텍스트 in → 텍스트 out. 도구를 쓰지 않는다. (llm.py, validate.py)
  - 크롤(agentic=True) : MCP(Playwright) 도구를 쓰는 에이전트 작업이라 권한 프롬프트를
                         자동 승인해야 한다. (siteService.py)
"""

import asyncio
import logging
import os
import shlex
import shutil
import subprocess
import time
from dataclasses import dataclass
from typing import Optional

logger = logging.getLogger("llm_cli")

# 1회 호출 최대 대기(초). 분석은 단발, 크롤은 브라우저를 띄우므로 더 길게.
DEFAULT_TIMEOUT = int(os.getenv("LLM_CLI_TIMEOUT", "300"))
AGENTIC_TIMEOUT = int(os.getenv("LLM_CLI_AGENTIC_TIMEOUT", "600"))


# --- 1. 프로바이더 정의 ---
@dataclass(frozen=True)
class Provider:
    name: str
    command: str                    # PATH에서 찾을 실행 파일명
    base_args: tuple = ()           # 두 모드 모두에 붙는 플래그
    analyze_args: tuple = ()        # 분석(agentic=False) 전용
    agentic_args: tuple = ()        # 크롤(agentic=True) 전용
    note: str = ""                  # 로그용 부가정보(모델명 등)


def _env_args(key: str) -> tuple:
    """.env에서 추가 플래그를 셸 문법으로 받는다. (예: CLAUDE_ARGS=--verbose)"""
    return tuple(shlex.split(os.getenv(key, "")))


def _claude() -> Provider:
    # 모델은 별칭(opus/sonnet/haiku)과 정식 ID(claude-opus-5 등) 둘 다 된다.
    # 빈 값으로 두면 claude CLI의 기본 모델을 쓴다.
    model = os.getenv("CLAUDE_MODEL", "claude-opus-5").strip()
    return Provider(
        name="claude",
        command=os.getenv("CLAUDE_CLI", "claude"),
        base_args=(("--model", model) if model else ()) + _env_args("CLAUDE_ARGS"),
        # 수백 건을 단발로 도는 배치라 세션 파일을 남기지 않는다(--print 전용 옵션).
        analyze_args=("--no-session-persistence",),
        agentic_args=("--dangerously-skip-permissions",),
        note=f"model={model or 'CLI default'}",
    )


def _agy() -> Provider:
    # 구 설정 호환: 예전 키 LLM_CLI도 명령어 이름으로 받아준다.
    return Provider(
        name="agy",
        command=os.getenv("AGY_CLI") or os.getenv("LLM_CLI") or "agy",
        base_args=_env_args("AGY_ARGS"),
        agentic_args=("--dangerously-skip-permissions",),
    )


_PROVIDERS = {
    "claude": _claude,
    "agy": _agy,
}

_cached: Optional[Provider] = None


def provider() -> Provider:
    """현재 프로바이더. .env를 바꾸면 프로세스 재시작이 필요하다."""
    global _cached
    if _cached is None:
        name = os.getenv("LLM_PROVIDER", "claude").strip().lower()
        factory = _PROVIDERS.get(name)
        if factory is None:
            logger.error(f"[!] 알 수 없는 LLM_PROVIDER='{name}' — 지원: {', '.join(_PROVIDERS)}. claude로 대체합니다.")
            factory = _claude
        _cached = factory()
    return _cached


def describe() -> str:
    p = provider()
    return f"{p.name}({p.command}{', ' + p.note if p.note else ''})"


def check() -> Optional[str]:
    """CLI가 PATH에 있는지 확인하고 경로를 반환한다. (서비스 startup에서 1회 호출)"""
    p = provider()
    path = shutil.which(p.command)
    if path:
        logger.info(f"[+] LLM CLI {describe()} found at {path} (one-shot -p mode).")
    else:
        logger.error(f"[!] LLM CLI '{p.command}' NOT found in PATH — 호출이 전부 실패합니다.")
    return path


# --- 2. 실행 ---
@dataclass
class CliResult:
    ok: bool                    # exit code 0
    stdout: str = ""
    stderr: str = ""
    returncode: int = -1
    duration: float = 0.0
    error: str = ""             # 실행 자체가 안 된 사유(미설치/timeout 등). 정상 실행이면 빈 문자열.

    @property
    def failed_to_run(self) -> bool:
        return bool(self.error)


def build_argv(prompt: str, agentic: bool = False, model: Optional[str] = None) -> list:
    """`<cmd> [플래그...] -p "<프롬프트>"` — 프롬프트는 항상 맨 뒤.

    model: 이 호출만 모델을 바꾼다(siteService의 SITE_AI_MODEL). claude만 지원하고,
    다른 프로바이더는 모델 플래그 규약을 모르므로 무시한다.
    """
    p = provider()
    extra = p.agentic_args if agentic else p.analyze_args
    base = list(p.base_args)
    if model:
        if p.name == "claude":
            if "--model" in base:
                i = base.index("--model")
                del base[i:i + 2]
            base = ["--model", model, *base]
        else:
            logger.warning(f"[!] {p.name}는 호출별 모델 지정을 지원하지 않습니다 — model={model} 무시.")
    return [p.command, *base, *extra, "-p", prompt]


def _timeout(agentic: bool, timeout: Optional[int]) -> int:
    if timeout:
        return timeout
    return AGENTIC_TIMEOUT if agentic else DEFAULT_TIMEOUT


def run(prompt: str, agentic: bool = False, timeout: Optional[int] = None,
        env: Optional[dict] = None, cwd: Optional[str] = None,
        model: Optional[str] = None) -> CliResult:
    """동기 1회성 호출. (llm.py, validate.py)"""
    argv = build_argv(prompt, agentic, model)
    limit = _timeout(agentic, timeout)
    start = time.time()
    try:
        proc = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=limit,
            env=env,
            cwd=cwd,
        )
    except FileNotFoundError:
        logger.error(f"[!] '{argv[0]}' 실행 파일을 찾을 수 없습니다 (PATH 확인).")
        return CliResult(ok=False, error=f"{argv[0]} not found")
    except subprocess.TimeoutExpired:
        logger.error(f"[!] {describe()} timeout ({limit}s)")
        return CliResult(ok=False, error=f"timeout({limit}s)", duration=time.time() - start)
    except Exception as e:
        logger.error(f"[!] {describe()} 실행 실패: {e}")
        return CliResult(ok=False, error=str(e), duration=time.time() - start)

    return CliResult(
        ok=proc.returncode == 0,
        stdout=proc.stdout or "",
        stderr=proc.stderr or "",
        returncode=proc.returncode,
        duration=time.time() - start,
    )


async def run_async(prompt: str, agentic: bool = False, timeout: Optional[int] = None,
                    env: Optional[dict] = None, cwd: Optional[str] = None,
                    model: Optional[str] = None) -> CliResult:
    """비동기 1회성 호출. (siteService.py — 클릭 후보 선택용 단발 호출)"""
    argv = build_argv(prompt, agentic, model)
    limit = _timeout(agentic, timeout)
    start = time.time()
    try:
        process = await asyncio.create_subprocess_exec(
            *argv,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
            cwd=cwd,
        )
    except FileNotFoundError:
        logger.error(f"[!] '{argv[0]}' 실행 파일을 찾을 수 없습니다 (PATH 확인).")
        return CliResult(ok=False, error=f"{argv[0]} not found")
    except Exception as e:
        logger.error(f"[!] {describe()} 실행 실패: {e}")
        return CliResult(ok=False, error=str(e), duration=time.time() - start)

    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=limit)
    except asyncio.TimeoutError:
        process.kill()
        await process.wait()
        logger.error(f"[!] {describe()} timeout ({limit}s)")
        return CliResult(ok=False, error=f"timeout({limit}s)", duration=time.time() - start)

    return CliResult(
        ok=process.returncode == 0,
        stdout=(stdout or b"").decode("utf-8", "replace"),
        stderr=(stderr or b"").decode("utf-8", "replace"),
        returncode=process.returncode if process.returncode is not None else -1,
        duration=time.time() - start,
    )
