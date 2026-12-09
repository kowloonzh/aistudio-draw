#!/usr/bin/env bash
# 用 opencli 驱动已登录的 Google AI Studio 画图（默认 Nano Banana 3；不选 API key，走 Google AI 订阅额度），输出到指定文件。
# 依赖：opencli + Chrome 里已登录 aistudio.google.com + OpenCLI 扩展（需开「允许访问文件网址」）+ 本 skill 的 opencli 插件（opencli/ 目录，opencli plugin install 安装）
set -euo pipefail

usage() { echo "用法: draw.sh -p <提示词> [-o 输出.png] [-a 16:9] [-r 1K|2K|4K|8K|Auto] [-m 模型] [-t Minimal|Medium|High] [-i 参考图 ...]" >&2; exit 2; }

prompt="" out="" aspect="" res="2K" model="" thinking="" images=()
while getopts "p:o:a:r:m:t:i:h" opt; do
  case $opt in
    p) prompt=$OPTARG ;;
    o) out=$OPTARG ;;
    a) aspect=$OPTARG ;;
    r) res=$OPTARG ;;
    m) model=$OPTARG ;;
    t) thinking=$OPTARG ;;
    i) images+=("$OPTARG") ;;
    *) usage ;;
  esac
done
[[ -z $prompt ]] && usage
command -v opencli >/dev/null || { echo "未找到 opencli 命令" >&2; exit 1; }

out=${out:-"$PWD/aistudio-draw-$(date +%Y%m%d-%H%M%S).png"}
mkdir -p "$(dirname "$out")"
out="$(cd "$(dirname "$out")" && pwd)/$(basename "$out")"

refs=""
for f in ${images[@]+"${images[@]}"}; do
  [[ -f $f ]] || { echo "参考图不存在: $f" >&2; exit 1; }
  abs="$(cd "$(dirname "$f")" && pwd)/$(basename "$f")"
  refs+="${refs:+,}$abs"
done

args=(aistudio-draw draw "$prompt" --out "$out.tmp" --res "$res" --timeout 300
      -f json)
[[ -n $aspect ]] && args+=(--rt "$aspect")
[[ -n $refs ]] && args+=(--ref "$refs")
[[ -n $model ]] && args+=(--model "$model")
[[ -n $thinking ]] && args+=(--thinking "$thinking")

# 真实点击要求窗口可见，画图时 Chrome 会切到前台
args+=(--window foreground --site-session ephemeral)
# 画完关掉自己开的标签页，不在自动化窗口里留 about:blank 占位页
export OPENCLI_CLOSE_OWNED_TAB=1

log=$(mktemp)
trap 'rm -f "$log" "$out.tmp"' EXIT
status=0
opencli "${args[@]}" >"$log" 2>&1 </dev/null || status=$?
# AI Studio 偶尔无故报 permission denied，等 10 秒自动重试一次
if [[ ! -s $out.tmp ]] && grep -qi "permission denied" "$log"; then
  echo "AI Studio 拒绝了这次请求，10 秒后重试一次…" >&2
  sleep 10
  status=0
  opencli "${args[@]}" >"$log" 2>&1 </dev/null || status=$?
fi

if [[ ! -s $out.tmp ]]; then
  echo "未生成图片（opencli 退出码 ${status}）" >&2
  tail -c 800 "$log" >&2
  exit 1
fi

# 按输出后缀转格式（AI Studio 导出一般是 JPG）
case "$(echo "${out##*.}" | tr 'A-Z' 'a-z')" in
  png)      sips -s format png  "$out.tmp" --out "$out" >/dev/null ;;
  jpg|jpeg) sips -s format jpeg "$out.tmp" --out "$out" >/dev/null ;;
  *)        cp "$out.tmp" "$out" ;;
esac

grep -q "saved-preview" "$log" && echo "注意：${res} 原图没出来，保存的是 1K 预览：$(grep -o 'saved-preview[^"]*' "$log" | head -1)" >&2
echo "SAVED: $out"
