---
name: aistudio-draw
description: 用 Playwright 驱动独立持久化 Chrome Profile 访问已登录的 Google AI Studio，默认用 Nano Banana 3（gemini-nano-banana-3）文生图或参考图改图，也可切换到 Nano Banana Pro（不选 API key，走 Google AI Pro 订阅额度，无需 opencli 或浏览器扩展）。仅在用户显式调用 /aistudio-draw 时使用。
disable-model-invocation: true
argument-hint: <画面描述> [输出路径] [参考图...]
---

# AI Studio 画图（默认 Nano Banana 3）

通过本 skill 自带的 Playwright 驱动（[scripts/browser.py](scripts/browser.py) + [scripts/draw.py](scripts/draw.py)），使用独立持久化 Chrome Profile（不依赖 opencli，也不依赖 Chrome 扩展，不与日常 Chrome 抢锁）：打开 `aistudio.google.com/prompts/new_chat?model=<模型>`（默认 `gemini-nano-banana-3`），设画幅、分辨率（和思考等级），关掉 Google 搜索，上传参考图，填提示词，点 Run，从页面导出生成的原图，并跨平台按扩展名转换图片格式（Pillow / sips / ImageMagick / ffmpeg）。

## 用法

```bash
# 首次使用：打开 Chrome 登录 Google AI Studio（仅需一次，登录态保存在独立持久化 profile 中）
~/.agents/skills/aistudio-draw/draw.sh login

# 环境检查（可加 --check-session 在线校验登录态）
~/.agents/skills/aistudio-draw/draw.sh doctor

# 文生图 / 参考图改图
~/.agents/skills/aistudio-draw/draw.sh -p "<提示词>" -o <输出.png> [-a 16:9] [-r 2K] [-m 模型] [-t 思考等级] [-i 参考图1 -i 参考图2 ...] [-P profile目录] [-W background|minimized|foreground]
```

- `-p` 提示词（必填）。写清主体、构图、风格、色调；不要文字时加「无文字、无水印」。
- `-o` 输出路径（可选），默认 `./aistudio-draw-<时间戳>.png`。跨平台按后缀转 PNG/JPG/WebP（优先 Pillow）。
- `-a` 画幅（可选，真正的参数）：`Auto`、`1:1`、`9:16`、`16:9`、`3:4`、`4:3`、`3:2`、`2:3`、`5:4`、`4:5`、`21:9`；Nano Banana 3 另有 `4:1`、`1:4`、`8:1`、`1:8`。默认 Auto。
- `-r` 分辨率（可选）：**默认 `2K`**（Nano Banana 3 的 2K 实测能拿到原图）。Nano Banana 3 可选 `Auto`、`1K`、`2K`、`4K`、`8K`；Nano Banana Pro 可选 `1K`、`2K`、`4K`，2K 多数拿不到原图，**用 `-m gemini-3-pro-image` 时记得加 `-r 1K`**。拿不到原图时脚本保存 1K 预览并在 stderr 提示。选完会核对下拉框，没切过去就报错。
- `-m` 模型（可选）：默认 `gemini-nano-banana-3`（Nano Banana 3）；`gemini-3-pro-image` 为旧的 Nano Banana Pro。
- `-t` 思考等级（可选，仅 Nano Banana 3）：`Minimal`、`Medium`、`High`，不传则用页面默认（Medium）。
- `-i` 参考图（可选，可多次）。传入后为改图，脚本自动在提示词前加「以附带的参考图为基础编辑生成新图片」。
- `-P` 指定持久化 profile 目录（可选，也可通过 `AISTUDIO_DRAW_PROFILE` 环境变量设置）。
- `-W` 窗口模式（可选，始终为有头浏览器、不用 headless）：默认 `background`（启动后自动退到后台/最底层并归还焦点，不打断当前工作，想看操作时随时可从 Dock / Alt+Tab / Cmd+Tab 聚焦到第一层）；也可选 `minimized` 或 `foreground`（环境变量 `AISTUDIO_DRAW_WINDOW_MODE`）。
- 单张约 25–45 秒，调用时把命令超时设到 10 分钟以上。
- 多张图按顺序一张一张跑，不要并发（脚本对同一 profile 加了跨进程文件锁，或设 `AISTUDIO_DRAW_LEASE_WAIT_SECONDS=60` 自动排队）。

## 流程

1. 首次运行前执行 `~/.agents/skills/aistudio-draw/draw.sh doctor`，如未登录先提示用户运行 `draw.sh login` 完成一次登录。
2. 从用户参数中解析画面描述、输出路径、画幅、分辨率、模型和参考图；描述模糊时按合理默认补全。
3. 运行脚本。成功时最后一行打印 `SAVED: <绝对路径>`。
4. 检查生成的图片内容是否符合要求，再交付给用户。
5. 用户要修改时，用上一张图作为 `-i` 再跑，提示词只写要改的部分加「其余全部保持不变」。

## 前置条件与故障

- Python 3.10+ 与 `playwright` 已安装，本机已安装 Google Chrome（推荐，Playwright 通过 `channel="chrome"` 直接驱动）或 Playwright 内置 Chromium。
- 已运行 `draw.sh login` 登录 aistudio.google.com（账号带 PRO）；页面上不要选 API key（显示「No API key selected」才是走订阅额度，选了 key 会按张计费）。
- 若 Google 拒绝受控浏览器登录（`/v3/signin/rejected`），`draw.sh login` 会自动回退为裸系统 Chrome（零自动化参数），登录完手动关闭 Chrome 即可保存登录态；也可以直接传 `draw.sh login --bare`。
- `AI Studio refused: …permission denied. Please try again.`（也可能是 `Failed to create interaction stream: permission denied`）：AI Studio **偶发**拒绝，脚本会自动等 10 秒重试一次；仍失败就过几分钟再试，不要连续狂试。
- `Profile ... is in use by another process`：另一个画图/登录任务正在使用同一 profile。等其结束重试，或设置 `AISTUDIO_DRAW_LEASE_WAIT_SECONDS=120` 自动排队。
