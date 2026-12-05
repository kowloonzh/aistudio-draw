---
name: aistudio-draw
description: 用 opencli 驱动本机 Chrome 里已登录的 Google AI Studio，用 Nano Banana Pro（gemini-3-pro-image）文生图或参考图改图（不选 API key，走 Google AI Pro 订阅额度）。仅在用户显式调用 /aistudio-draw 时使用。
disable-model-invocation: true
argument-hint: <画面描述> [输出路径] [参考图...]
---

# AI Studio 画图（Nano Banana Pro）

用 `opencli aistudio-draw draw`（opencli 插件，源码在本 skill 的 `opencli/` 目录，用 `opencli plugin install "file://$HOME/.claude/skills/aistudio-draw/opencli"` 安装）：打开 `aistudio.google.com/prompts/new_chat?model=gemini-3-pro-image`，设画幅和分辨率，上传参考图，填提示词，点 Run，从页面导出生成的原图。

## 用法

```bash
~/.claude/skills/aistudio-draw/draw.sh -p "<提示词>" -o <输出.png> [-a 16:9] [-r 1K] [-i 参考图1 -i 参考图2 ...]
```

- `-p` 提示词（必填）。写清主体、构图、风格、色调；不要文字时加「无文字、无水印」。
- `-o` 输出路径（可选），默认 `./aistudio-draw-<时间戳>.png`。按后缀转 PNG/JPG。
- `-a` 画幅（可选，真正的参数）：`Auto`、`1:1`、`9:16`、`16:9`、`3:4`、`4:3`、`3:2`、`2:3`、`5:4`、`4:5`、`21:9`。默认 Auto。
- `-r` 分辨率（可选）：**默认 1K，一般就用 1K**（16:9 出 1376×768）。`2K` 只偶尔成功（2752×1536），多数情况拿不到原图；拿不到时脚本会保存 1K 预览并在 stderr 提示。
- `-i` 参考图（可选，可多次）。传入后为改图，脚本自动在提示词前加「以附带的参考图为基础编辑生成新图片」。
- 单张约 25–45 秒，Bash 调用时把 timeout 设为 600000。
- 多张图按顺序一张一张跑，不要并发（共用同一个 Chrome）。

## 流程

1. 从用户参数中解析画面描述、输出路径、画幅、分辨率和参考图；描述模糊时按合理默认补全。
2. 运行脚本。成功时最后一行打印 `SAVED: <绝对路径>`。
3. 用 Read 打开生成的图片检查，再用 Chrome 打开给用户看。
4. 用户要修改时，用上一张图作为 `-i` 再跑，提示词只写要改的部分加「其余全部保持不变」。

## 前置条件与故障

- opencli 插件已安装：`opencli plugin list` 里能看到 `aistudio-draw`。
- Chrome 已打开并登录 aistudio.google.com（账号带 PRO）；页面上不要选 API key（显示「No API key selected」才是走订阅额度，选了 key 会按张计费）。
- OpenCLI 扩展已启用，且在 `chrome://extensions` 里打开「允许访问文件网址」（上传参考图需要）。
- 脚本用 `--window foreground --site-session ephemeral`：画幅/分辨率下拉框只认真实点击，所以画图时 Chrome 会弹到前台，窗口不能最小化。
- `AI Studio refused: …permission denied. Please try again.`：AI Studio **偶发**拒绝（2026-11-28 实测同一提示词先被拒、几分钟后原样成功，不是额度、也和 Google 搜索开关无关）。脚本会自动等 10 秒重试一次；仍失败就过几分钟再试或改用 gemini-draw，不要连续狂试。
- 额度：Google 未公布具体数字；2026-11-28 一晚画了十几张未见额度上限。
- 被拒且重试仍失败时，可以过几分钟再试，或换用其他画图工具。
