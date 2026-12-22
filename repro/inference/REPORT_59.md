# #59 Sky 整条流水线搬到 LiveKit Inference：结论

## 第 5 轮（GPT 设计并跑，Claude 核对，12-22 17:30 UTC）

搬到网关不会让 Sky 变快。同一个 Gemini 3.5 Flash Lite，用户说完到第一个动作的中位数，直连 1565 毫秒，网关 1655 毫秒，差别在误差范围里，事先定的"至少快 100 毫秒"没达到。

原因是语音转写在网关上快了约 80 毫秒，但大脑做决定慢了约 190 毫秒，抵掉了。网关上每张截图多算 847 个 token，走 Vertex 时文字也多 655 个，这是最可疑的地方，但没证实就是它拖慢的。

开源模型在今天这条路上没帮上忙。网关上的 Gemma 中位数快约 300 毫秒，但慢的那一成要等 4.6 秒，有回应的要求从 112 个掉到 88 个（共 165 个），通过 2/30 对直连 4/30。

同一个 Gemma 在网关上快慢差了 4 倍，这一点没查清。上午用 2.5 Flash 的名字请求，网关交给 Gemma，270 个输入的中位数约 600 毫秒。今天直接用 Gemma 的名字请求，同样的输入要 2300 毫秒，落到了另外的部署上（mango、mango_india）。如果能稳定拿到快的那个部署，开源模型可能有帮助，要问 Inference 团队。

这轮只测了大脑，没开 Holo GPU（启动 GPU 的权限被拒）。重复的执行动作仍然要在我们自己的 GPU 上跑，搬不到网关。

| | 直连 Gemini | 网关 Gemini | 网关 Gemma |
|---|---|---|---|
| 说完到第一个动作，中位数 | 1565 ms | 1655 ms | 1260 ms |
| 说完到第一个动作，p90 | 2277 ms | 2407 ms | 4583 ms |
| 有回应的要求（共 165） | 112 | 102 | 88 |
| 场景通过（共 30） | 4 | 3 | 2 |
| 大脑一次决定，中位数 | 1056 ms | 1245 ms | 2467 ms |

来源：round5/scores.json、round5/model.json，GPT 的报告 round5/REPORT.md。我核对过：用 sky-opt/score.py 重算，通过数和决定耗时一致。日志里直连 879 次、网关 856 次回答都标着 gemini-3.5-flash-lite，30 个直连场景没有一个走了网关。Gemma 组的回答全部来自 LiveKit 自己的部署。#61 的真实场景在 16:02 到 16:25 和 Gemma 补跑重叠过，那段的速度可能偏慢，但交错跑的三组不受影响。

## 之前几轮（留作记录）

## 结论

之前说"大脑走 Inference 快约 350 毫秒"是错的，快的不是 Gemini，是 LiveKit 自己托管的 Gemma 4 31B。我们向网关要 google/gemini-2.5-flash，网关实际交给了 Gemma，返回里写着部署名 livekit_gemma_durian。同样的 270 个决定输入，网关的回答和 #54 自己托管的 Gemma 有 88% 选的是同一类决定，和 Gemma 换个设置再答一遍的一致率（86%）差不多。直连的 Flash 和 Gemma 只有 60% 同类。

直连那边很可能也不是 2.5 Flash，而是 Gemini 3.5 Flash Lite。我在 114 个不带截图的输入上直连调 gemini-2.5-flash，Google 返回的模型版本 228 次都是 gemini-3.5-flash-lite。Sky 平时的调用没有记模型名，所以"Sky 和 #54 的 Flash 一直是 3.5 Flash Lite"是推断，不是逐次看到的。

同一个 Gemini 3.5 Flash Lite，走网关不比直连快。带截图的决定中位数网关 1440 毫秒，直连 940 毫秒，270 个里有 206 个网关更慢。不带截图时慢约 160 毫秒。原因还没证实：网关给每张图多算约 850 个 token，近一半请求还无故多出 655 个 token，但慢多少和多多少 token 对不上。直连那组也早跑了两个多小时。

所以"用 Inference 换速度"这条路对 Gemini 不成立，速度来自换成开源的 Gemma。这和 #54 的结论对得上：Gemma 4 31B 快 2 到 3 倍，差距在单个决定上。区别是 LiveKit Inference 已经在托管 Gemma 4 31B，不用我们自己开 GPU。

真实场景里，混合版（大脑实际是 Gemma）答得少，整体快多少没测准。第 4 轮的直连组有 13 个场景其实走了网关，是我的对比脚本没关掉上一轮留下的 worker。只看没混的 17 对，用户的要求混合版回应了 58%，直连 75%，通过数差不多。第 3 轮直连组没混，混合版回应 59%，直连 73%，方向一样。

默认仍是直连。

## 谁在回答

| 请求的模型 | 直连 Google 实际回答 | LiveKit 网关实际回答 |
|---|---|---|
| gemini-2.5-flash | gemini-3.5-flash-lite | livekit/gemma-4-31b-it |
| gemini-2.5-flash-lite | 未测 | livekit/gemma-4-31b-it |
| gemini-3.5-flash-lite | 未测 | gemini-3.5-flash-lite（Google AI Studio） |

来源：who_serves.txt（网关返回的 model 字段和 x-livekit-inference-llm-deployment 头），diag.jsonl（直连的 model_version）。网关返回头标着这次没有走降级，但这个映射是不是有意的，我们看不出来。我试着指定 provider 为 google 或 vertex，网关都返回 400。

执行器的一次性步骤用的 google/gemini-2.5-flash-lite 也是 Gemma，所以之前"Flash Lite 约 0.4 秒"其实测的是 Gemma。

从第 3 轮起，网关的速度和多出的十几个 token（分词器不同）都和 Gemma 对得上。第 1 轮的探测里网关和直连速度持平，那时可能还是真的 Gemini，映射是什么时候变的不知道。

## 离线重放（同样 270 个输入）

输入是 #54 在真实场景里存下的完整决定请求（提示词、截图、元素列表），见 sky-oss/cases-live。

| 臂 | 实际模型 | 和当时记录的决定同类 | 和直连同类 | 中位延迟 |
|---|---|---|---|---|
| 直连 | 3.5 Flash Lite | 89% | | 848 ms |
| 网关 2.5 Flash，先文字后截图 | Gemma 4 31B | 62% | 62% | 622 ms |
| 网关 2.5 Flash，先截图后文字 | Gemma 4 31B | 62% | 62% | 594 ms |
| 网关 3.5 Flash Lite | 3.5 Flash Lite | 80% | 82% | 1203 ms |

来源：exact.jsonl、exact_score.txt、gw35.jsonl。

温度和系统提示词放在哪，解释不了网关上的差距。我在 114 个不带截图的输入上一次只改一样：网关这边温度降到 0，或者把系统提示词放进用户消息，和记录的一致率还是 62–66%。直连温度升到 1 仍是 90%。直连把系统提示词放进用户消息会掉到 77%，说明这个设置对 Gemini 有影响，但网关这边改了也没往回拉。来源：diag.jsonl。

截图顺序在总数上没差别，但不是完全无关。两种顺序总的一致率都是 62%，可在 156 个带截图的输入里，两种顺序有 31 个选了不同的决定，不带截图的只有 2 个。我只比了决定类型，看不出 2048 那种"一直做到叫停"的差别。

网关上的 3.5 Flash Lite 和直连同类的比例是 82%，直连和当时记录的是 89%。带不带截图差距都差不多（80% 对 87%，85% 对 91%），所以这个差距不能归到截图上。

## 真实浏览器场景，第 4 轮（inf-r4，各 3 轮，直连组混了）

混合版是语音、大脑和一次性执行步骤走网关，重复动作留在 Holo。大脑和一次性步骤实际都是 Gemma。

| | 直连 | 混合 |
|---|---|---|
| 场景通过 | 8/30 | 8/30 |
| 说完话到第一个动作，中位数 | 1.58 s | 1.14 s |
| 大脑一次决定，中位数 | 814 ms | 582 ms |
| 用户的要求有回应 | 71% | 56% |
| 写邮件（S2）的要求有回应 | 27/39 | 12/39 |
| 2048 通过 | 1/3 | 0/3 |

来源：skydive-demo/out/opt/inf-ab4，`python3 sky-opt/score.py`。这张表不能当直连对混合看。直连组 30 个场景里有 13 个的大脑其实走了网关：第 3 轮留下的一个走网关的 worker（08:06 UTC 从 wt/skydive-inf2 起的）一直没关，和本轮的 worker 一起抢场景。原因是我为了不误杀 #54 的 worker，把脚本改成只关本轮文件夹里的 worker。GPT 独立核查时发现的，见 round4/GPT_AUDIT.md。

只看直连组没混的 17 个场景，和同一轮同一场景的混合版配对：用户的要求有回应 84/112 对 65/112，通过数 3 对 4（用 tests.scenes --eval 判是 5 对 4），样本太小分不出。第 3 轮直连组的大脑都没走网关，直连 11/30、混合 8/30，但那轮直连是拼起来的，没和混合交替跑。

脚本已改：换组时关掉这台服务器上所有旧 worker（只留 #54 的），跑完也全关。score.py 现在会打印每组有几个场景的大脑走了网关。

## 用量

项目已经改成 LiveKit Beta 计划。shishir 在 #team-billing 帖子上打了 ✅，网关返回头里的每分钟 token 上限现在是 600 万，之前约 20 万。

## 替你做的决定

1. 默认仍是直连。走网关的真 Gemini 不更快，走网关的 Gemma 答得少。
2. inf-r4（先文字后截图）不合进 main。真实场景里 2048 用了它还是 0/3。
3. 没开 GPU 再跑"网关真 Gemini"的真实场景，离线已经看到带截图时慢约 0.5 秒。
4. 针对 2048 和写邮件的单场景重放没补跑。脚本依赖第 3 轮分支里的文件，270 个输入的整体重放已经覆盖了决定类型。
5. 第 4 轮的混组是我的脚本 bug，没重跑。要知道整条流程到底快多少，得用改好的脚本重跑一轮，约 1.5 小时 GPU，等你说跑再跑。

## 下一步

第 5 轮没测 Holo 执行器（启动 GPU 的权限被拒）。网关上同一个 Gemma 快慢差 4 倍，要问 Inference 团队怎样稳定用上快的部署。要不要做 #54 建议的微调 Gemma 4 31B，LiveKit Inference 已经在托管这个模型。

## 给 Inference 团队的意见

1. google/gemini-2.5-flash 和 -flash-lite 实际由 Gemma 4 31B 回答，只有返回的 model 字段能看出来。要么报错，要么写进文档，否则用户以为自己在比 Gemini。
2. Gemini 上每张截图多算约 850 个 token，看起来 detail: "low" 没生效。另外近一半请求无故多 655 个 prompt token。
3. Deepgram 在 Inference STT 上需要支持提前收尾（session.finalize 或 flush），不然每句话多等 0.4–0.9 秒。
4. Build 项目撞到额度时，报错要能让人一眼看懂。

## 复现

在 wt/skydive-inf4 里，`export SKY_BRAIN=text SKY_INFERENCE=stt && source ./env.sh`，然后：

- 谁在回答：`.venv/bin/python repro/inference/round4/who_serves.py`
- 270 个输入：`replay_exact.py`（直连和网关 2.5 Flash 两种顺序）、`replay_gw35.py`（网关 3.5 Flash Lite）
- 单项排除：`diag.py`
- 分数：`cd wt/skydive-oss && .venv/bin/python -m tests.replay_brain score sky-infer/exact.jsonl --ref live`
- 独立核查：repro/inference/round4/VERIFY4.md，GPT 的核查 round4/GPT_AUDIT.md
