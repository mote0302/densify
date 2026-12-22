# AGENTS.md · Densify

本文件是后续任何 agent / 开发者进入本项目的**硬约束**。与 `docs/` 冲突时，以本文件为准；本文件未覆盖的，以 `docs/10-上下文交接.md` 的「已定决策」为准。

## 项目是什么

Densify（知识密度浓缩器）：本地运行、CS 架构的视频→微信公众号图文工具。输入本地视频与可选参考文章，输出有结构、有风格、有配图、事实可回溯的文章。

## 开始工作前必须读

1. `docs/10-上下文交接.md`（当前状态、已定/未定、下一步）
2. `docs/02-架构设计.md`（组件边界）
3. 与任务相关的专题文档（管线 / Provider / API / 导出 / 数据模型）

不要凭记忆猜设计；文档里没有的，先在 `docs/10-上下文交接.md` 的「待决问题」里补一条，再决定是否实现。

## 铁律

- **视频不复制、不上传**：只记录绝对路径 + 指纹；派生物写项目内 `.densify/`。
- **不做多租户**：单机单用户；不要引入 tenant_id / RLS / 权限模型。
- **不做服务注册制**：ASR/OCR/VLM/LLM 一律配置化主动调用；不要实现 capability 注册、心跳、TTL。
- **默认模型固定**：VLM/LLM 用 `qwen3.8-flash`（OpenAI 兼容）；ASR 用小米 OpenAI 兼容（`xiaomi_audio` / `openai_audio`）或阿里 NLS 实时流（`aliyun_nls`）；OCR 用进程内 RapidOCR（`rapidocr`）或阿里 OCR（`aliyun_ocr`）。改默认需先改 `docs/10-上下文交接.md`。
- **参考文章支持 Markdown/文本与网页 URL**：支持本地 `.md`/`.txt` 以及 `http(s)://` 网页/公众号文章链接自动提取正文；不做 docx/pdf 上传解析。
- **不做公众号自动发布**；只导出 Markdown/HTML/图片，由用户手动粘贴。
- **主交付形态为 PySide6 单进程桌面应用**：不再强制要求独立 `services/` 进程；`rapidocr`/`onnxruntime`/`pyside6`/`tomli-w` 置于 `desktop` extra 中；旧 `services/` 与 `modelctl` 保留作调试参考，不作为运行前置。
- **不做人脸身份识别/运行期人脸检测**：旧 `face` 配置字段与 `infer_json` 仅保留配置解析兼容，管线不调用人脸检测。
- **不伪造识别结果**：任何 provider 失败必须显式失败或降级标记；禁止用占位文本冒充真实转写。
- **事实必须有证据**：文章中的关键事实要能映射到 `fact_id` 与视频时间区间；QA 不通过要标 `needs_review`，不许静默放过。
- **密钥不入库、不入日志、不入 git**：配置只存 `api_key_ref`（env / keyring / 0600 file）。
- **子进程用参数数组**：ffmpeg/ffprobe 一律 `subprocess.run([...])`，禁止 `shell=True` 拼接用户路径。
- **本地服务只绑 127.0.0.1**：API 需要 token；文件浏览接口必须有根目录白名单与路径穿越校验。

## 代码约定（M0 起生效）

- Python 3.11+；`src/` 布局；类型注解必填；公共函数写 docstring（中文即可）。
- 分层：`api/` 只做 HTTP/SSE 编排；`pipeline/` 不直接依赖具体厂商 SDK；厂商差异全部关在 `providers/`。
- 所有 LLM 输出走 **JSON + schema 校验 + 一次修复重试**；解析失败不允许静默回退为自然语言。
- 时间统一用**毫秒整数**（`start_ms` / `end_ms`），落盘 JSON 也用毫秒；展示层再格式化。
- 新增 stage 必须：有稳定名称、有输入/输出产物路径、可单独重跑、失败不污染上游产物。
- 测试优先用 ffmpeg `lavfi` 合成素材，不依赖大文件；需要真实素材的测试放 `tests/integration/` 并默认跳过。

## 验证命令

```bash
# Python
.venv/bin/pytest -q
.venv/bin/ruff check src tests
.venv/bin/mypy src

# Web 调试端
npm --prefix web run build

# 冒烟（合成视频，不调外部模型）
.venv/bin/densify run <video.mp4> --until frames --out <workspace>
```

## 交付纪律

- 改完只做编译/静态检查与本地单测；真实模型/真实视频的回归由用户执行（沿用用户既有约定）。
- 每次完成一个 milestone，更新 `docs/10-上下文交接.md` 的「当前状态」与「下一步」，否则视为未交付。
- 不主动新增依赖；确需新增，先在 `docs/03-技术选型.md` 记录理由与替代方案。
