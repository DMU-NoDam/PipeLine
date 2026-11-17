#!/bin/zsh
cd '/Users/tmforl/Desktop/nodam/crawl' || exit 1
[ -f '/Users/tmforl/Desktop/nodam/crawl/.venv/bin/activate' ] && source '/Users/tmforl/Desktop/nodam/crawl/.venv/bin/activate'
trap "echo; echo [stop] terminating group...; kill 0" INT TERM
print -P "%F{cyan}=== 실행: google.py crawl.py ===%f"
( python 'google.py' 2>&1 | sed 's/^/[google.py] /' ) &
( python 'crawl.py' 2>&1 | sed 's/^/[crawl.py] /' ) &
wait
