#!/bin/zsh
cd '/Users/tmforl/Desktop/nodam/crawl' || exit 1
[ -f '/Users/tmforl/Desktop/nodam/crawl/.venv/bin/activate' ] && source '/Users/tmforl/Desktop/nodam/crawl/.venv/bin/activate'
trap "echo; echo [stop] terminating group...; kill 0" INT TERM
print -P "%F{cyan}=== 실행: naverService.py siteService.py noteService.py amebloService.py hatenaService.py tistoryService.py validate.py llm.py ===%f"
( python 'naverService.py' 2>&1 | sed 's/^/[naverService.py] /' ) &
( python 'siteService.py' 2>&1 | sed 's/^/[siteService.py] /' ) &
( python 'noteService.py' 2>&1 | sed 's/^/[noteService.py] /' ) &
( python 'amebloService.py' 2>&1 | sed 's/^/[amebloService.py] /' ) &
( python 'hatenaService.py' 2>&1 | sed 's/^/[hatenaService.py] /' ) &
( python 'tistoryService.py' 2>&1 | sed 's/^/[tistoryService.py] /' ) &
( python 'validate.py' 2>&1 | sed 's/^/[validate.py] /' ) &
( python 'llm.py' 2>&1 | sed 's/^/[llm.py] /' ) &
wait
