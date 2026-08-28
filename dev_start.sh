#!/bin/sh
# ---------------------------------------------------------------------------
# Ghostty 창 1개 + 탭 2개로 개발 서비스들을 한 번에 띄운다.
#   탭1: front가 직접 호출하는 백엔드 (google.py, crawl.py)
#   탭2: crawl.py가 호출하는 서비스들 (크롤러 + validate + llm)
# 각 탭은 서비스들을 백그라운드로 실행하고 로그를 [파일명] 으로 라벨링한다.
# Ctrl+C 로 그 탭의 서비스들을 함께 종료.
#
# 사용: sh dev_start.sh   (또는 chmod +x 후 ./dev_start.sh)
# 요구: macOS + Ghostty. 탭2 자동 생성은 '손쉬운 사용(Accessibility)' 권한 필요.
# ---------------------------------------------------------------------------
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"
VENV="$DIR/.venv/bin/activate"

# ── 그룹 정의 (원하면 여기만 재배치) ─────────────────────────────────────────
TAB1="google.py crawl.py"
TAB2="naverService.py siteService.py noteService.py amebloService.py hatenaService.py tistoryService.py validate.py llm.py"

# ── 그룹 실행용 임시 스크립트 생성 ──────────────────────────────────────────
make_runner() {   # $1 = 출력파일, $2 = 서비스 목록
  out="$DIR/$1"
  {
    echo '#!/bin/zsh'
    echo "cd '$DIR' || exit 1"
    echo "[ -f '$VENV' ] && source '$VENV'"
    echo 'trap "echo; echo [stop] terminating group...; kill 0" INT TERM'
    echo "print -P \"%F{cyan}=== 실행: $2 ===%f\""
    for s in $2; do
      echo "( python '$s' 2>&1 | sed 's/^/[$s] /' ) &"
    done
    echo 'wait'
  } > "$out"
  chmod +x "$out"
}

make_runner ".tab1.sh" "$TAB1"
make_runner ".tab2.sh" "$TAB2"

# ── Ghostty 열고 탭 2개에 각 그룹 실행 (키 입력 자동화) ──────────────────────
open -a Ghostty
osascript <<OSA
tell application "Ghostty" to activate
delay 1.0
tell application "System Events"
    keystroke "n" using command down      -- 새 창(깨끗한 시작 보장)
    delay 0.7
    keystroke "zsh '$DIR/.tab1.sh'"
    key code 36                           -- Return
    delay 0.5
    keystroke "t" using command down      -- 새 탭
    delay 0.7
    keystroke "zsh '$DIR/.tab2.sh'"
    key code 36                           -- Return
end tell
OSA

echo "[dev_start] Ghostty 창 1개 · 탭 2개로 실행 요청 완료."
echo "  탭1: $TAB1"
echo "  탭2: $TAB2"
echo "  각 탭에서 Ctrl+C 로 해당 그룹 종료."
