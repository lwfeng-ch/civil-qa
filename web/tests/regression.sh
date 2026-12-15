#!/usr/bin/env bash
# 回归基准：一条命令跑完全部守卫。退出码非 0 即视为回归。
set -u
cd "$(dirname "$0")/../.." || exit 1
fail=0
run() { echo "── $*"; "$@" || { echo "   ✗ 失败"; fail=1; }; }

run node web/tests/markdown.smoke.mjs
run node web/tests/one_cmd.mjs
run node web/tests/security.smoke.mjs
PYTHONIOENCODING=utf-8 PYTHONUTF8=1 /d/ProgramData/anaconda3/envs/civil-qa/python.exe -m pytest tests/test_web_markdown.py -o addopts="" -q || fail=1
/d/ProgramData/anaconda3/envs/civil-qa/python.exe -m ruff check . || fail=1
echo
[ $fail -eq 0 ] && echo "✅ 回归基准全过" || echo "❌ 有失败项"
exit $fail
