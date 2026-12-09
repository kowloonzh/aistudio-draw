---
name: aistudio-draw
description: 用 opencli 驱动本机 Chrome 里已登录的 Google AI Studio，默认用 Nano Banana 3（gemini-nano-banana-3）文生图或参考图改图，也可切换到 Nano Banana Pro（不选 API key，走 Google AI Pro 订阅额度）。仅在用户显式调用 /aistudio-draw 时使用。
disable-model-invocation: true
argument-hint: <画面描述> [输出路径] [参考图...]
---

# AI Studio 画图（默认 Nano Banana 3）

用 `opencli aistudio-draw draw`（opencli 插件，源码在本 skill 的 `opencli/` 目录，用 `opencli plugin install "file://$HOME/.claude/skills/aistudio-draw/opencli"` 安装）：打开 `aistudio.google.com/prompts/new_chat?model=<模型>`（默认 `gemini-nano-banana-3`），设画幅、分辨率（和思考等级），关掉 Google 搜索，上传参考图，填提示词，点 Run，从页面导出生成的原图。

## 用法

```bash
~/.claude/skills/aistudio-draw/draw.sh -p "<提示词>" -o <输出.png> [-a 16:9] [-r 2K] [-m 模型] [-t 思考等级] [-i 参考图1 -i 参考图2 ...]
```

- `-p` 提示词（必填）。写清主体、构图、风格、色调；不要文字时加「无文字、无水印」。
- `-o` 输出路径（可选），默认 `./aistudio-draw-<时间戳>.png`。按后缀转 PNG/JPG。
- `-a` 画幅（可选，真正的参数）：`Auto`、`1:1`、`9:16`、`16:9`、`3:4`、`4:3`、`3:2`、`2:3`、`5:4`、`4:5`、`21:9`；Nano Banana 3 另有 `4:1`、`1:4`、`8:1`、`1:8`。默认 Auto。
- `-r` 分辨率（可选）：**默认 `2K`**（2026-12-09 起；Nano Banana 3 的 2K 实测能拿到原图）。Nano Banana 3 可选 `Auto`、`1K`、`2K`、`4K`、`8K`（2026-12-09 实测 16:9：1K 出 1344×756，2K 出 2720×1530，2K 一次成功、约 25 秒）；Nano Banana Pro 可选 `1K`、`2K`、`4K`，2K 多数拿不到原图，**用 `-m gemini-3-pro-image` 时记得加 `-r 1K`**。拿不到原图时脚本保存 1K 预览并在 stderr 提示。选完会核对下拉框，没切过去就报错。
- `-m` 模型（可选）：默认 `gemini-nano-banana-3`（Nano Banana 3）；`gemini-3-pro-image` 为旧的 Nano Banana Pro。
- `-t` 思考等级（可选，仅 Nano Banana 3）：`Minimal`、`Medium`、`High`，不传则用页面默认（Medium）。
- `-i` 参考图（可选，可多次）。传入后为改图，脚本自动在提示词前加「以附带的参考图为基础编辑生成新图片」。
- 单张约 25–45 秒，Bash 调用时把 timeout 设为 600000。
- 多张图按顺序一张一张跑，不要并发（共用同一个 Chrome）。

## 流程

1. 从用户参数中解析画面描述、输出路径、画幅、分辨率、模型和参考图；描述模糊时按合理默认补全。
2. 运行脚本。成功时最后一行打印 `SAVED: <绝对路径>`。
3. 用 Read 打开生成的图片检查，再用 Chrome 打开给用户看。
4. 用户要修改时，用上一张图作为 `-i` 再跑，提示词只写要改的部分加「其余全部保持不变」。

## 前置条件与故障

- opencli 插件已安装：`opencli plugin list` 里能看到 `aistudio-draw`。
- 多个 Chrome 用户（profile）同时连着 opencli 时会报 `Multiple Browser Bridge profiles are connected`：用 `opencli profile list` 查看，`opencli profile use <contextId>` 设默认，或调用前设 `OPENCLI_PROFILE=<contextId>`。
- Chrome 已打开并登录 aistudio.google.com（账号带 PRO）；页面上不要选 API key（显示「No API key selected」才是走订阅额度，选了 key 会按张计费）。
- OpenCLI 扩展已启用，且在 `chrome://extensions` 里打开「允许访问文件网址」（上传参考图需要）。
- 脚本用 `--window foreground --site-session ephemeral`：画幅/分辨率下拉框只认真实点击，所以画图时 Chrome 会弹到前台，窗口不能最小化。
- `AI Studio refused: …permission denied. Please try again.`（也可能是 `Failed to create interaction stream: permission denied`）：AI Studio **偶发**拒绝（2026-11-28 实测同一提示词先被拒、几分钟后原样成功，不是额度、也和 Google 搜索开关无关）。脚本会自动等 10 秒重试一次；仍失败就过几分钟再试或改用 gemini-draw，不要连续狂试。
- 额度：Google 未公布具体数字；2026-11-28 一晚画了十几张未见额度上限。
- 被拒且重试仍失败时，可以过几分钟再试，或换用其他画图工具。
