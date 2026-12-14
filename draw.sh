#!/usr/bin/env bash
# 用 Playwright 驱动独立持久化 Chrome Profile 访问已登录的 Google AI Studio 画图
# 默认 Nano Banana 3（不选 API key，走 Google AI 订阅额度），跨平台（Linux / macOS / Windows），不依赖 opencli。
#
# 子命令：
#   draw.sh login [--profile DIR] [--bare]       首次打开 Chrome 登录 Google AI Studio 并保存持久化 profile
#   draw.sh doctor [--check-session]             检查本机 Playwright、Chrome、profile 与图片转换环境
#   draw.sh -p <提示词> [-o 输出.png] [-a 16:9] [-r 1K|2K|4K|8K|Auto] [-m 模型] [-t Minimal|Medium|High] [-i 参考图 ...] [-P profile目录] [-W background|minimized|foreground]
set -euo pipefail

# 穿透软链定位脚本所在目录（兼容 Linux / macOS）
resolve_script_dir() {
  local src="${BASH_SOURCE[0]}"
  while [[ -L "$src" ]]; do
    local dir
    dir="$(cd -P "$(dirname "$src")" && pwd)"
    src="$(readlink "$src")"
    [[ "$src" != /* ]] && src="$dir/$src"
  done
  cd -P "$(dirname "$src")" && pwd
}

SCRIPT_DIR="$(resolve_script_dir)"
PYTHON_BIN="${AISTUDIO_DRAW_PYTHON:-python3}"

command -v "$PYTHON_BIN" >/dev/null 2>&1 || {
  echo "未找到 ${PYTHON_BIN}，请先安装 Python 3.10+ 与 playwright" >&2
  exit 1
}

# 支持子命令：login / doctor
if [[ $# -gt 0 ]]; then
  case "$1" in
    login|doctor)
      exec "$PYTHON_BIN" "$SCRIPT_DIR/scripts/draw.py" "$@"
      ;;
  esac
fi

usage() {
  cat >&2 <<'EOF'
用法:
  draw.sh login [--profile DIR] [--bare]
  draw.sh doctor [--profile DIR] [--check-session]
  draw.sh -p <提示词> [-o 输出.png] [-a 16:9] [-r 1K|2K|4K|8K|Auto] [-m 模型] [-t Minimal|Medium|High] [-i 参考图 ...] [-P profile目录] [-W background|minimized|foreground]
EOF
  exit 2
}

prompt="" out="" aspect="" res="2K" model="" thinking="" profile="" window_mode="" images=()
while getopts "p:o:a:r:m:t:i:P:W:h" opt; do
  case $opt in
    p) prompt=$OPTARG ;;
    o) out=$OPTARG ;;
    a) aspect=$OPTARG ;;
    r) res=$OPTARG ;;
    m) model=$OPTARG ;;
    t) thinking=$OPTARG ;;
    i) images+=("$OPTARG") ;;
    P) profile=$OPTARG ;;
    W) window_mode=$OPTARG ;;
    *) usage ;;
  esac
done
[[ -z $prompt ]] && usage

out=${out:-"$PWD/aistudio-draw-$(date +%Y%m%d-%H%M%S).png"}
mkdir -p "$(dirname "$out")"
out="$(cd "$(dirname "$out")" && pwd)/$(basename "$out")"

refs=""
for f in ${images[@]+"${images[@]}"}; do
  [[ -f $f ]] || { echo "参考图不存在: $f" >&2; exit 1; }
  abs="$(cd "$(dirname "$f")" && pwd)/$(basename "$f")"
  refs+="${refs:+,}$abs"
done

args=(draw "$prompt" --out "$out" --res "$res" --timeout 300)
[[ -n $aspect ]] && args+=(--rt "$aspect")
[[ -n $refs ]] && args+=(--ref "$refs")
[[ -n $model ]] && args+=(--model "$model")
[[ -n $thinking ]] && args+=(--thinking "$thinking")
[[ -n $profile ]] && args+=(--profile "$profile")
[[ -n $window_mode ]] && args+=(--window-mode "$window_mode")

json_out=$(mktemp)
trap 'rm -f "$json_out"' EXIT

status=0
"$PYTHON_BIN" "$SCRIPT_DIR/scripts/draw.py" "${args[@]}" >"$json_out" || status=$?

if [[ $status -ne 0 ]] || [[ ! -s $out ]]; then
  if [[ -s $json_out ]]; then
    tail -c 800 "$json_out" >&2
  fi
  exit "${status:-1}"
fi

if grep -q "saved-preview" "$json_out"; then
  preview_note="$(grep -o 'saved-preview[^"]*' "$json_out" | head -1 || true)"
  echo "注意：${res} 原图没出来，保存的是 1K 预览：${preview_note}" >&2
fi

echo "SAVED: $out"
