# Densify · 上下文入口

> 新会话 / 新模型进入本目录，先读本文件，再读 `docs/10-上下文交接.md`。
> 这里是**摘要**；细节以 `docs/` 为准。

## 是什么

Densify（知识密度浓缩器）：本地运行、把本地长视频浓缩成微信公众号图文的桌面应用。输入本地视频（可选 Markdown 文件或网页链接参考文章），输出有结构、有风格、有配图与封面、且每个事实都能回溯到视频时间点的文章。

## 当前状态

- **交付形态**：PySide6 单进程桌面应用（Mac/Windows 可打包）；入口 `uv run --extra desktop densify-desktop`。
- **模型策略**：不再依赖本地模型服务；ASR 走小米（OpenAI 兼容 `xiaomi_audio`）/阿里 NLS（`aliyun_nls`），OCR 默认进程内 RapidOCR（`rapidocr`，可切阿里 OCR），VLM/LLM 默认 `qwen3.8-flash`（`openai_chat`），人脸不再作为管线阶段。
- **管线与 CLI**：已补齐 13-stage 多阶段管线（`probe → extract → transcribe → ocr → vision → fuse → distill → style → outline → draft → assets → export → qa`）、阶段缓存、`densify run / inspect / providers test` 与 FastAPI/Web 调试端。
- 详细状态与待测项：`docs/10-上下文交接.md`。

## 已定（不要重新讨论）

1. **PySide6 单进程桌面应用为交付形态**：Mac/Windows 可用 PyInstaller 打包；FastAPI + React UI 仅保留作开发调试。
2. **视频不复制、不上传**：按绝对路径读取；派生物写 workspace 的 `.densify/`，成稿在 `output/`。
3. **单机单用户**：无多租户、无权限系统、无云端。
4. **ASR/OCR/VLM/LLM 全部配置化主动调用**：不做注册制、心跳、能力发现。
5. **默认模型与识别通道**：VLM/LLM 统一 `qwen3.8-flash`（`openai_chat`）；ASR 走小米（`xiaomi_audio`）/ 阿里 NLS（`aliyun_nls`）；OCR 默认进程内 `rapidocr`（可切 `aliyun_ocr`）；不做人脸检测/识别，旧 `face` 配置仅作兼容解析保留。
6. **阿里 NLS 与 DashScope 都是 ASR**：默认 NLS 实时流（本地推流，不走 OSS），DashScope 文件转写不默认启用。
7. **参考文章支持本地 Markdown（`.md`，兼容 `.txt`）与网页 URL**：支持自动提取公众号/网页正文并落盘为 `style_source.md`；不做 docx/pdf。
8. **不做公众号自动发布**：只导出 Markdown/HTML/图片/封面，桌面端支持复制微信富文本 HTML，手动粘贴上传配图。
9. **写作必须证据驱动**：`timeline` → `facts`（含 `fact_id` 与时间区间）→ `outline` → 逐章 `draft` → `qa`；QA 不通过标 `needs_review` / `failed`。

## 必读顺序

1. `AGENTS.md`（硬约束）
2. `docs/10-上下文交接.md`（状态/决策/下一步）
3. `docs/02-架构设计.md`（组件与目录）
4. `docs/05-处理管线.md`（实现流程）
5. 按任务读 `06` / `04` / `07` / `08` / `11`

## 仍待确认

默认文章长度/图片数、是否要说话人分离、源视频最长时长等默认值见 `docs/10-上下文交接.md` §3.2。
