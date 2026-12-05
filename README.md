# aistudio-draw

一个 Claude Code Skill：用 [OpenCLI](https://github.com/jackwener/opencli) 驱动你本机 Chrome 里**已登录**的 [Google AI Studio](https://aistudio.google.com)，用 Nano Banana Pro（`gemini-3-pro-image`）文生图或参考图改图，把生成的原图保存到本地。

页面上不选 API key，走的是 Google AI Pro / Ultra 订阅里 AI Studio 的额度，不按张计费。

## 前置条件

- 已安装 `opencli`，Chrome 已安装 OpenCLI 扩展（Browser Bridge），`opencli doctor` 正常。
- 在 `chrome://extensions` → OpenCLI → 详细信息里打开「**允许访问文件网址**」（上传参考图需要）。
- Chrome 里已登录 aistudio.google.com，账号有 Google AI 订阅；AI Studio 页面显示「No API key selected」。
- macOS（脚本用 `sips` 转换图片格式）。

## 安装

```bash
git clone https://github.com/kowloonzh/aistudio-draw.git ~/.claude/skills/aistudio-draw

# opencli/ 子目录是一个 opencli 插件，以本地目录方式安装（软链接，改代码立即生效）
opencli plugin install "file://$HOME/.claude/skills/aistudio-draw/opencli"

# 确认 opencli 能加载
opencli plugin list
opencli aistudio-draw draw --help
```

`opencli plugin install` 会在 `opencli/` 里生成 `node_modules/`（链接到 opencli 本体）和 `package-lock.json`，已被 `.gitignore` 忽略。卸载：`opencli plugin uninstall aistudio-draw`。

## 使用

在 Claude Code 中：

```
/aistudio-draw <画面描述> [输出路径] [参考图...]
```

或直接调用脚本：

```bash
./draw.sh -p "<提示词>" -o out.png [-a 16:9] [-r 1K] [-i 参考图1 -i 参考图2 ...]
```

| 参数 | 说明 |
| --- | --- |
| `-p` | 提示词（必填） |
| `-o` | 输出路径，默认 `./aistudio-draw-<时间戳>.png`；按后缀转 PNG/JPG |
| `-a` | 画幅：Auto、1:1、9:16、16:9、3:4、4:3、3:2、2:3、5:4、4:5、21:9 |
| `-r` | 分辨率：1K（默认）、2K、4K。2K/4K 多数情况拿不到原图，会退回保存 1K 预览 |
| `-i` | 参考图，可多次传入；传入后为改图 |

成功时最后一行输出 `SAVED: <绝对路径>`。单张约 20–45 秒。

## 说明

- 画幅/分辨率下拉框和 Run 按钮只认真实点击，所以画图时 Chrome 会切到前台。
- AI Studio 偶尔会无故返回 `permission denied. Please try again.`，脚本会等 10 秒自动重试一次；仍失败就过几分钟再试。
- 每次会在 AI Studio 的 History 里留下一条记录。
- 这是驱动网页的自动化方案，AI Studio 改版后可能需要更新适配器里的选择器。
