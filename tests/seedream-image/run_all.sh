#!/usr/bin/env bash
# 一键跑 seedream-image 的全部离线验收测试（零成本：本地 mock，不调用真实 API）
set -eu

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
SKILL_DIR="$(cd "$SCRIPT_DIR/../../skills/seedream-image" && pwd)"
cd "$SCRIPT_DIR"

run_py() {
    if command -v uv >/dev/null 2>&1; then
        uv run --project "$SKILL_DIR" python "$1"
    elif command -v python3 >/dev/null 2>&1 && python3 -c "import sys" >/dev/null 2>&1; then
        python3 "$1"
    else
        python "$1"
    fi
}

fail=0
for f in verify_tags.py verify_cli.py verify_mark.py; do
    echo "════════ $f ════════"
    run_py "$f" || fail=1
done
echo
[ "$fail" = 0 ] && echo "✅ 全部通过" || echo "❌ 有失败项"
exit "$fail"
