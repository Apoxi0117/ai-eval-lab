# 版本变更

## v1.2.0 · 2026-11-30

- 命名测试集、CSV/JSONL 批量导入导出、测试场景筛选和三类示例题库。
- OpenAI、DeepSeek、OpenRouter、Ollama 与兼容 API，最多四个模型或 Prompt 配置同题评测。记录服务端模型、Token、耗时与 OpenRouter 返回的美元费用。
- 原生工具调用与 JSON 文本协议的结构化评分。Badcase 区分工具选择、参数提取和设备执行线索，支持人工原因与优化建议。
- 已保存运行可调用 AI 裁判。其结论与人工结果独立留档、筛选和导出。
- 场景覆盖与错误分布图、同题表现趋势、持续失败与新增退化、带来源与费用覆盖的发布报告。
- 用本机 Ollama 的真实输出验证多 Prompt 对比和裁判。实测证据见 [验证记录](docs/validation/README.md)。
- Android 新增命名测试集、共享示例、JSONL 导出、Prompt 版本、OpenRouter、工具调用评分、逐题 AI 裁判、Badcase 与历史分析。移动端每轮最多两个配置，数据在手机本地保存。

## v1.1.0 · 2026-11-29

- 发布 Windows 便携包和独立 Android APK。
- 优化桌面侧栏，将单文件和双文件上传移至主内容区。
