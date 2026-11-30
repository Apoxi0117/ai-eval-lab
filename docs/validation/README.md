# 真实模型验证

2026-11-30 在 Windows 本机使用 Ollama 0.32.15 和已安装的 `llama3-8b:latest`。测试题来自仓库里的三个示例测试集，模型实际输出由本地 API 实时生成。运行使用同一模型、同一组题和相同的 96 Token 输出上限。

| 题目 | baseline | format-v1 |
| --- | --- | --- |
| `HOME-03` 多台摄像头时应澄清 | 失败，返回了 `TURN_OFF` | 持续失败，仍返回 `TURN_OFF` |
| `HW-CMD-01` 关闭移动提醒 | 通过，动作码正确，虚拟提醒状态关掉 | 通过 |
| `AGENT-03` JSON 工具文本协议 | 失败，工具名和参数不符 | 通过，返回约定的工具和设备 ID |
| 规则通过 | 1/3 | 2/3 |
| API 返回的总 Token | 176 | 225 |

format-v1 增加了系统 Prompt，要求模型只输出用户指定的动作码或 JSON。这个结果说明报告能区分修复与持续失败，样本规模只适合验证流程。

- [六次生成的原始回答、评分和实测耗时](ollama-real-outputs.jsonl)
- [生成调用记录](ollama-call-errors.json) 这轮六次均取得回答。
- [真实裁判响应](ollama-judge.json) 同一个本地模型对基线 `AGENT-03` 给出失败及修改建议。它的分类与规则线索可能不同。这条记录用于验证裁判接入和留档，裁判准确性仍需独立样本校验。
- [Llama 原生工具请求尝试](ollama-native-tool-attempt.json) 该模型在这次调用中返回 HTTP 400。文章中的 JSON 工具文本成功记录和原生工具请求是两条路径。

本地 Ollama 返回 Token 数和生成回答，耗时由程序测量。这些本地响应未提供账单金额。原生工具调用成功、OpenRouter 金额解析和鉴权失败处理均通过本地模拟接口验证。

## 复跑

本机先运行 Ollama 并准备相应的现有模型。从仓库根目录执行命令，选择一个独立输出目录。

```powershell
python -m scripts.validate_local --model llama3-8b:latest --output .eval-lab/validation-run
python -m unittest discover -s tests -v
```
