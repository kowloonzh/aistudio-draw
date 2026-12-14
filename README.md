# aistudio-draw

一个跨平台 Agent Skill：直接用 Python **Playwright** 驱动独立持久化 **Chrome Profile** 访问已登录的 [Google AI Studio](https://aistudio.google.com)，默认用 **Nano Banana 3**（`gemini-nano-banana-3`）文生图或带参考图改图（也可切换到 Nano Banana Pro `gemini-3-pro-image`），把生成的图片保存到本地。

- **零 opencli / 零浏览器扩展依赖**：不依赖 `@jackwener/opencli`，不需要安装 Chrome 扩展或开启「允许访问文件网址」。
- **独立持久化 Profile + 跨进程文件锁**：参考 `gflow-cli` 浏览器管理架构，使用独立 Chrome 用户数据目录，不与日常 Chrome 冲突，且通过内核锁（`flock` / `msvcrt.locking`）防止并发写坏 profile。
- **不暴露外部 CDP 端口 + 反检测登录回退**：优先通过 Playwright `channel="chrome"` 启动真实系统 Chrome；登录时若遇 Google 拒绝（`/v3/signin/rejected`），自动回退为裸系统 Chrome 子进程（无自动化参数）供手动登录。
- **跨平台（Linux / macOS / Windows）**：图片格式转换优先使用 Python `Pillow`，自动回退到 `sips` (macOS) / `ImageMagick` / `ffmpeg`。
- **不使用 API key**：走 Google AI Pro / Ultra 订阅里 AI Studio 的额度，不按张计费。

> **给 agent 的一句话**：确认「环境检查」通过且已登录 profile 后，用
> `~/.agents/skills/aistudio-draw/draw.sh -p "<提示词>" -o <绝对路径.png> [-a 16:9] [-i <参考图>]`
> 画图；成功时 stdout 最后一行是 `SAVED: <绝对路径>`，退出码 0。多张图按顺序一张一张跑，不要并发。

---

## 1. 环境检查

```bash
# 检查 Python / Playwright / 系统 Chrome / Profile / 图片转换工具
~/.agents/skills/aistudio-draw/draw.sh doctor

# 可选：启动浏览器在线检查 AI Studio 登录态是否有效
~/.agents/skills/aistudio-draw/draw.sh doctor --check-session
```

以下事项需由**用户本人**完成一次：

- 运行 `draw.sh login`，在弹出的 Chrome 窗口中登录 https://aistudio.google.com （账号需有 Google AI Pro/Ultra 订阅）。
- 确认页面左下方显示 `PRO`，输入框旁显示「No API key selected」。

## 2. 安装

系统要求：Linux / macOS / Windows、Python 3.10+、Google Chrome（推荐）或 Playwright Chromium。

```bash
# 1) Python 依赖（Pillow 可选，用于跨平台无损转 PNG/JPG/WebP）
pip install playwright pillow

# 2) 如果本机没有安装系统 Google Chrome，可安装 Playwright 内置 Chromium：
# playwright install chromium

# 3) 克隆并软链到全局 skills 目录
git clone git@github.com:kowloonzh/aistudio-draw.git ~/workspace/openskills/aistudio-draw
ln -s ~/workspace/openskills/aistudio-draw ~/.agents/skills/aistudio-draw

# 4) 首次登录并保存持久化 profile（默认保存在 ~/.local/share/aistudio-draw/profile_default）
~/.agents/skills/aistudio-draw/draw.sh login
```

如果 Google 在受控浏览器中拒绝登录，脚本会自动回退为裸 Chrome 模式；也可以直接强制使用裸 Chrome 登录（登录完手动关闭窗口即可）：

```bash
~/.agents/skills/aistudio-draw/draw.sh login --bare
```

## 3. 调用约定

```bash
~/.agents/skills/aistudio-draw/draw.sh -p <提示词> [-o <输出文件>] [-a <画幅>] [-r <分辨率>] [-m <模型>] [-t <思考等级>] [-i <参考图>]... [-P <profile目录>] [-W <background|minimized|foreground>]
```

| 参数 | 必填 | 说明 |
| --- | --- | --- |
| `-p` | 是 | 提示词。写清主体、构图、风格、色调；不需要文字时加「无文字、无水印」。 |
| `-o` | 否 | 输出文件。默认 `./aistudio-draw-<时间戳>.png`。按后缀转格式：`.png`→PNG，`.jpg/.jpeg`→JPEG，`.webp`→WebP，其他原样保存。建议传绝对路径。 |
| `-a` | 否 | 画幅（页面上的真实参数）：`Auto` `1:1` `9:16` `16:9` `3:4` `4:3` `3:2` `2:3` `5:4` `4:5` `21:9`；Nano Banana 3 另有 `4:1` `1:4` `8:1` `1:8`。默认 `Auto`。 |
| `-r` | 否 | 分辨率，默认 `2K`。Nano Banana 3：`Auto` `1K` `2K` `4K` `8K`。Nano Banana Pro：`1K` `2K` `4K`（Pro 建议加 `-r 1K`）。拿不到原图时退回保存 1K 预览并在 stderr 提示。 |
| `-m` | 否 | 模型：`gemini-nano-banana-3`（默认，Nano Banana 3）或 `gemini-3-pro-image`（Nano Banana Pro）。 |
| `-t` | 否 | 思考等级（仅 Nano Banana 3）：`Minimal` `Medium` `High`，不传则用页面默认 `Medium`。 |
| `-i` | 否 | 参考图路径，可重复传多次。传了就是「改图」，脚本会自动在提示词前加「以附带的参考图为基础编辑生成新图片」。 |
| `-P` | 否 | 指定持久化 Chrome profile 目录（覆盖默认路径）。 |
| `-W` | 否 | 有头窗口模式（不使用 headless）：`background`（默认：macOS 切回原前台应用让 Chrome 留在第二层，Linux XWayland 置底/最小化归还焦点，想看时随时从 Dock / Alt+Tab / Cmd+Tab 聚焦到第一层）、`minimized`（最小化到任务栏/Dock）、`foreground`（前台）。 |

### 环境变量

| 环境变量 | 说明 |
| --- | --- |
| `AISTUDIO_DRAW_HOME` | 默认数据目录（Linux 默认 `~/.local/share/aistudio-draw`，macOS 默认 `~/Library/Application Support/aistudio-draw`） |
| `AISTUDIO_DRAW_PROFILE` | 覆盖默认持久化 profile 路径 |
| `AISTUDIO_DRAW_WINDOW_MODE` | 有头窗口模式：`background`（默认）、`minimized`、`foreground`（始终有头，不用 headless） |
| `AISTUDIO_DRAW_WINDOW_POSITION` | 有头模式下的窗口坐标 `X,Y`（例如 `-30000,-30000` 可将窗口放到屏幕外不打扰工作） |
| `AISTUDIO_DRAW_PROXY` | 浏览器代理地址（如 `http://127.0.0.1:7890` 或 `socks5://127.0.0.1:1080`） |
| `AISTUDIO_DRAW_LEASE_WAIT_SECONDS` | profile 被其他任务占用时的最长排队等待秒数（默认 `0` 快速失败） |
| `AISTUDIO_DRAW_PYTHON` | 指定 Python 解释器路径（默认 `python3`） |
| `CHROME_BINARY` | 裸 Chrome 登录回退时手动指定 Chrome 可执行文件路径 |

## 4. 示例

```bash
D=~/Pictures/aistudio-draw

# 横屏文生图
~/.agents/skills/aistudio-draw/draw.sh -p "精致的室内篮球场，斜 3/4 俯视，浮在浅暖灰纯色背景上，美式漫画插画风格，黑色描边，无文字、无水印" -a 16:9 -o $D/court.png

# 竖屏
~/.agents/skills/aistudio-draw/draw.sh -p "一只戴围巾的企鹅，扁平插画，纯色背景，无文字" -a 9:16 -o $D/penguin.png

# 带一张参考图改图：只写要改的部分，再加「其余全部保持不变」
~/.agents/skills/aistudio-draw/draw.sh -p "把两个篮架改成亮橙色，其余全部保持不变。" -a 16:9 -i $D/court.png -o $D/court-orange.png

# 多张参考图（例如：风格参考 + 角色设定）
~/.agents/skills/aistudio-draw/draw.sh -p "按第一张图的画风，画第二张图里的角色在踢足球，无文字" -a 16:9 -i $D/style.png -i $D/character.png -o $D/kick.png
```

## 5. 输出与退出码

| 结果 | 退出码 | stdout | stderr |
| --- | --- | --- | --- |
| 成功 | 0 | 最后一行 `SAVED: <绝对路径>` | 可能有「注意：2K 原图没出来，保存的是 1K 预览…」 |
| 参数错误（缺 `-p` 等） | 2 | — | 用法说明 / 参数错误信息 |
| 生成失败 | 1 | — | 错误详情 |

## 6. 出错怎么处理

| 错误信息 | 原因 | 处理方式 |
| --- | --- | --- |
| `Google AI Studio redirected to sign-in` | 持久化 profile 尚未登录或登录态已过期 | 运行 `draw.sh login` 完成一次登录。 |
| `AI Studio refused: …permission denied` | AI Studio 偶发拒绝（通常不是额度问题） | 脚本已自动等 10 秒重试一次；仍失败则过几分钟再试。 |
| `Profile ... is in use by another process` | 另一个 `draw.sh` / `login` 正在使用同一 profile | 等其完成再试，或设置 `AISTUDIO_DRAW_LEASE_WAIT_SECONDS=120`。 |
| `Profile ... was last written by Chromium X, but Playwright's bundled Chromium is older` | 避免老版本 Chromium 打开新 Chrome profile 导致 cookie 损坏 | 确保系统 Google Chrome 已安装，或换新 profile 重新 `draw.sh login`。 |
| `AI Studio did not select <模型>` | 模型名写错、已下线或页面改版 | 检查 `-m` 参数，或打开报错链接检查 AI Studio 页面。 |
| `Timed out after ... waiting for generated image` | 生成较慢或页面卡住 | 打开报错链接查看状态，或适当提高 `--timeout`。 |

## 7. 文件结构

```
SKILL.md               Agent skill 定义
README.md              使用与维护文档
draw.sh                对外入口脚本（支持 login / doctor / 画图参数，穿透软链）
scripts/
  browser.py           Playwright 持久化 Chrome Profile 管理、跨进程锁、反检测与裸 Chrome 登录回退
  draw.py              AI Studio 页面驱动、参考图上传、原图导出与跨平台格式转换
tests/
  test_aistudio_draw.py 单元测试
```
