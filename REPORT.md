# #47 Skydive demo: report (draft, 12-18 19:00 PST)

## 结论

demo 的骨架已经做完并验证过，只有模型那一段还没跑：读 Gemini 和 Deepgram key 需要你在 1Password 里批准，你一直没批。

整条链路是：你说话，LiveKit 把声音和屏幕送给 agent，agent 调 `act` 把指令通过 RPC 发回电脑执行。除了模型本身，每一段都测过。浏览器模式下 agent 发一条指令到执行完大约 30–50 ms，你按两下 Esc 2 ms 内生效。你一动鼠标，在那之前就做好决定的指令全部拒绝执行。

桌面模式（直接操作你的 Mac）代码写好了，等你给终端开三项权限。

## 证据

| 项 | 结果 | 出处 |
| --- | --- | --- |
| 不用模型的整条链路检查 | 16/16 通过 | `python -m tests.check_client` → out/check/checks.json |
| 单元测试（指令解析、固定命令、桌面纯逻辑） | 90/90 通过 | `pytest tests` |
| 发一条滚动指令的往返 | 28–51 ms | out/check/checks.json `scroll_rtts_ms` |
| 两下 Esc 到客户端停住 | 2 ms | out/check/checks.json `esc_registered_ms` |
| 独立 agent 挑错 | 19 个问题，修了 17 个，2 个记为已知限制 | STATE.md Decisions 7–11 |
| 有模型的任务 T1–T6 与延迟表 | 没跑，等 1Password | — |

## 替你做的决定

1. 先做浏览器模式，桌面模式等你授权：本机没有屏幕录制和辅助功能权限。
2. 电脑端用 Python 写，不用 Swift：同一套 LiveKit 协议，快几小时。
3. 本地 LiveKit dev server，不用云项目。
4. 模型用 Gemini 4 Live；自托管路线这次不做。
5. 模型给的点击坐标用 0–1000（Gemini 的习惯），客户端换算成像素。
6. 一条模型指令算作「基于它调用工具前至少 0.5 秒拿到的那一帧」做的决定，比按收到时间算更严。
7. 「往下滚」这类固定命令只在整句转写结束后执行，避免「往下滚到评论区」被截成半句。
8. Gemini 的工具改成一次只执行一个。
9. T4 的改口目标用 Raspberry Pi（Wikipedia 可能没有 LiveKit 词条）。

## 等你处理

1. 在 1Password 批准 `op read`：后台每分钟重试一次，批准后 agent 自动启动，我接着跑 T1–T6 和延迟表。
2. （可选）桌面模式：在「终端」里给它开 屏幕录制、辅助功能、输入监控 三项权限，重开终端，运行 `python -m sky.desktop --check` 确认，再 `./run.sh desktop`。
