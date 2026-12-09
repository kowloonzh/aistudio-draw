# aistudio-draw

一个 Claude Code Skill：用 [OpenCLI](https://github.com/jackwener/opencli) 驱动本机 Chrome 里**已登录**的 [Google AI Studio](https://aistudio.google.com)，默认用 **Nano Banana 3**（`gemini-nano-banana-3`）文生图或带参考图改图（也可切换到 Nano Banana Pro `gemini-3-pro-image`），把生成的图片保存到本地。

不使用 API key，走 Google AI Pro / Ultra 订阅里 AI Studio 的额度，不按张计费。

> **给 agent 的一句话**：确认「环境检查」全部通过后，用
> `~/.claude/skills/aistudio-draw/draw.sh -p "<提示词>" -o <绝对路径.png> [-a 16:9] [-i <参考图>]`
> 画图；成功时 stdout 最后一行是 `SAVED: <绝对路径>`，退出码 0。多张图按顺序一张一张跑，不要并发。

---

## 1. 环境检查（agent 每次使用前先跑）

```bash
command -v opencli                                   # 有输出 = opencli 已安装
opencli doctor                                       # JSON 里 "extensionConnected": true
opencli plugin list                                  # 列表里有 "name": "aistudio-draw"
opencli aistudio-draw draw --help                    # 能打印用法
test -x ~/.claude/skills/aistudio-draw/draw.sh && echo ok
```

任一项不通过，按下面第 2 节安装或修复。以下几项只能由**用户本人**完成，agent 不能代劳，应直接告诉用户：

- 在 Chrome 里安装并启用 OpenCLI 扩展。
- 在 `chrome://extensions` → OpenCLI → 详细信息里打开「**允许访问文件网址**」（上传参考图需要）。
- 在 Chrome 里登录 https://aistudio.google.com （账号需有 Google AI Pro/Ultra 订阅），页面左下方显示 `PRO`，输入框旁显示「No API key selected」。
- 画图期间保持 Chrome 打开、窗口不要最小化。

## 2. 安装

系统要求：macOS（脚本用 `sips` 转图片格式）、Node.js、Chrome。

```bash
# 1) opencli
npm install -g @jackwener/opencli

# 2) Chrome 扩展（用户手动）：
#    https://chromewebstore.google.com/detail/opencli/ildkmabpimmkaediidaifkhjpohdnifk
#    装好后打开「允许访问文件网址」，然后：
opencli doctor

# 3) 本 skill
git clone https://github.com/kowloonzh/aistudio-draw.git ~/.claude/skills/aistudio-draw

# 4) 本 skill 自带的 opencli 插件（以本地目录方式安装，软链接，改代码立即生效）
opencli plugin install "file://$HOME/.claude/skills/aistudio-draw/opencli"
opencli aistudio-draw draw --help
```

`opencli plugin install` 会在 `opencli/` 里生成 `node_modules/` 和 `package-lock.json`，已被 `.gitignore` 忽略。
更新：`git -C ~/.claude/skills/aistudio-draw pull`（插件是软链接，无需重装）。卸载插件：`opencli plugin uninstall aistudio-draw`。

## 3. 在 Claude Code 里怎么触发

`SKILL.md` 设置了 `disable-model-invocation: true`，所以：

- 用户输入 `/aistudio-draw <画面描述> [输出路径] [参考图...]` 时加载本 skill。
- 用户用自然语言让 agent 画图时（「帮我画一张…」），agent 不会自动加载 skill，但可以**直接用 Bash 调用 `draw.sh`**，用法见下一节。
- 想让 agent 自动选用本 skill，可删掉 `SKILL.md` 里的 `disable-model-invocation: true`。

## 4. 调用约定

```bash
~/.claude/skills/aistudio-draw/draw.sh -p <提示词> [-o <输出文件>] [-a <画幅>] [-r <分辨率>] [-m <模型>] [-t <思考等级>] [-i <参考图>]...
```

| 参数 | 必填 | 说明 |
| --- | --- | --- |
| `-p` | 是 | 提示词。写清主体、构图、风格、色调；不需要文字时加「无文字、无水印」。 |
| `-o` | 否 | 输出文件。默认 `./aistudio-draw-<时间戳>.png`。按后缀转格式：`.png`→PNG，`.jpg/.jpeg`→JPEG，其他原样保存。父目录不存在会自动创建；同名文件会被覆盖。建议传绝对路径。 |
| `-a` | 否 | 画幅（页面上的真实参数）：`Auto` `1:1` `9:16` `16:9` `3:4` `4:3` `3:2` `2:3` `5:4` `4:5` `21:9`；Nano Banana 3 另有 `4:1` `1:4` `8:1` `1:8`。默认 `Auto`。 |
| `-r` | 否 | 分辨率，默认 `2K`。Nano Banana 3：`Auto` `1K` `2K` `4K` `8K`（16:9 时 1K≈1344×756，2K≈2720×1530，2K 实测可用）。Nano Banana Pro：`1K` `2K` `4K`，2K/4K 多数拿不到原图，用 Pro 时请加 `-r 1K`。拿不到原图时退回保存 1K 预览并在 stderr 提示；下拉框没切过去会直接报错。 |
| `-m` | 否 | 模型：`gemini-nano-banana-3`（默认，Nano Banana 3）或 `gemini-3-pro-image`（Nano Banana Pro）。 |
| `-t` | 否 | 思考等级（仅 Nano Banana 3）：`Minimal` `Medium` `High`，不传则用页面默认 `Medium`。 |
| `-i` | 否 | 参考图路径，可重复传多次。传了就是「改图」，脚本会自动在提示词前加「以附带的参考图为基础编辑生成新图片」。 |

调用时把 Bash 超时设到 10 分钟以上（单张一般 20–45 秒，被拒时会自动重试一次）。

## 5. 示例

```bash
D=~/Pictures/aistudio-draw

# 横屏文生图
~/.claude/skills/aistudio-draw/draw.sh -p "精致的室内篮球场，斜 3/4 俯视，浮在浅暖灰纯色背景上，美式漫画插画风格，黑色描边，无文字、无水印" -a 16:9 -o $D/court.png

# 竖屏
~/.claude/skills/aistudio-draw/draw.sh -p "一只戴围巾的企鹅，扁平插画，纯色背景，无文字" -a 9:16 -o $D/penguin.png

# 带一张参考图改图：只写要改的部分，再加「其余全部保持不变」
~/.claude/skills/aistudio-draw/draw.sh -p "把两个篮架改成亮橙色，其余全部保持不变。" -a 16:9 -i $D/court.png -o $D/court-orange.png

# 多张参考图（例如：风格参考 + 角色设定）
~/.claude/skills/aistudio-draw/draw.sh -p "按第一张图的画风，画第二张图里的角色在踢足球，无文字" -a 16:9 -i $D/style.png -i $D/character.png -o $D/kick.png
```

## 6. 输出与退出码

| 结果 | 退出码 | stdout | stderr |
| --- | --- | --- | --- |
| 成功 | 0 | 最后一行 `SAVED: <绝对路径>` | 可能有「注意：2K 原图没出来，保存的是 1K 预览…」 |
| 参数错误（缺 `-p` 等） | 2 | — | 用法说明 |
| 生成失败 | 1 | — | `未生成图片（opencli 退出码 N）` + opencli 的 JSON 错误 |

agent 应以 `SAVED:` 行作为成功依据，然后打开图片检查内容是否符合要求，再交给用户（例如用浏览器打开）。图片尺寸参考（16:9）：Nano Banana 3 的 1K 约 1344×756、2K 约 2720×1530；Nano Banana Pro 的 1K 约 1376×768。

## 7. 出错怎么处理

| stderr 里的关键信息 | 原因 | agent 应该怎么做 |
| --- | --- | --- |
| `permission denied. Please try again.` / `Failed to create interaction stream: permission denied` | AI Studio 偶发拒绝（不是提示词问题，也不一定是额度） | 脚本已自动等 10 秒重试一次。仍失败就告诉用户，过几分钟再试，不要连续反复重试。 |
| `Native input requires a visible browser page` | Chrome 窗口被最小化或不可见 | 请用户恢复 Chrome 窗口后重试一次。 |
| `Multiple Browser Bridge profiles are connected` | 有多个 Chrome 用户同时连着 opencli | 用 `opencli profile list` 找到登录了 AI Studio 的那个，设 `OPENCLI_PROFILE=<contextId>` 后重试，或请用户执行 `opencli profile use <contextId>` 设为默认。 |
| `extensionConnected": false` / `Browser Bridge extension not connected` | Chrome 没开或扩展没启用 | 请用户打开 Chrome、启用 OpenCLI 扩展，再跑 `opencli doctor`。 |
| `setFileInput` / `Not allowed`，或改图结果和参考图无关 | 参考图没传上：没开「允许访问文件网址」 | 请用户在 `chrome://extensions` → OpenCLI 里打开该选项后重试。 |
| `unknown command 'aistudio-draw'` / `Failed to load module` | 插件没装或装坏了 | `opencli plugin install "file://$HOME/.claude/skills/aistudio-draw/opencli"` |
| `prompt box did not appear` / 页面是登录页 | 没登录 AI Studio | 请用户在 Chrome 里登录 aistudio.google.com。 |
| `AI Studio did not select <模型>` | 模型名写错、该模型已下线，或页面改版 | 告诉用户，附上报错里的链接；可能需要更新 `opencli/draw.js` 的选择器。 |
| `timed out` | 生成太慢或页面卡住 | 打开报错里的链接查看页面状态，告诉用户。 |

## 8. 使用规则

- **一次只跑一个**：多张图按顺序逐张调用，不要并发（共用同一个 Chrome）。
- 画图时 Chrome 会切到前台（下拉框和 Run 按钮只认真实点击），这是正常现象。
- 不要让模型在图里画需要精确的文字、数字、场地线等，这些容易出错，建议后期用代码叠加。
- 改图时用上一张输出作为 `-i`，提示词只写要改的地方，加「其余全部保持不变」。
- 每次调用都会在用户的 AI Studio History 里留下一条记录。
- 这是驱动网页的自动化方案，AI Studio 改版后可能需要更新 `opencli/draw.js` 里的选择器。

## 文件结构

```
SKILL.md          Claude Code skill 定义
draw.sh           对外入口脚本（参数解析、自动重试、格式转换）
opencli/          opencli 插件（opencli aistudio-draw draw）
  draw.js           打开 AI Studio、设置画幅和分辨率、上传参考图、点 Run、导出原图
  opencli-plugin.json
  package.json
```
