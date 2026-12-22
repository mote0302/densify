# Densify · 知识密度浓缩器

**简体中文** | [English](README_EN.md)

> 把本地视频或一组生活 / 测评原片，浓缩成可直接发布到微信公众号的高密度图文。
>
> 单机本地运行，视频原片**不复制、不上传**；支持 PySide6 桌面工作台与 CLI，一键导出排版后的微信富文本 HTML、Markdown、精选配图与可审计 QA 报告。

![Densify 桌面端主工作台](docs/images/desktop-workbench.png)

---

## 核心特性

- **原片本地安全处理**：只读取本地文件绝对路径与内容指纹；抽帧、16kHz 音频、阶段缓存仅保存在工作区 `.densify/`，原始视频不复制、不上传。
- **多模态融合而非单纯转写**：同时抽取语音（ASR）、内挂字幕轨、屏幕/底部硬字幕（OCR）与逐帧视觉理解（VLM），对齐融合后再抽取可溯源的原子事实（`fact_id` + 毫秒时间区间）。
- **单视频与多原片目录整组出稿**：支持单条视频，也支持拖入原片目录自动去重、按拍摄时间排序并手动调整顺序，整组原片统一写出一篇连贯文章。
- **双层看图补充（全篇设定 + 单幕提问）**：写作前可一键弹窗（可全部跳过），在顶部设定主题/时间地点、同行人物称呼与叙述视角并贯穿全文，或针对关键画面补充背景。
- **参考文风模仿 + 按体裁自动匹配**：支持粘贴公众号/网页链接或 `.md`/`.txt` 参考文章提取风格；未提供参考文章时，按内容自动匹配默认文风，也可在界面手动选择预设（生活游记 / 轻松分享 / 深度随笔 / 技术科普）。
- **全文统稿润色（`polish`）**：在分章写作后通读全文，统一人物称呼与人称视角、打磨标题开篇与段间过渡、补齐轻量结尾，并清理「按原片」「画面中」「穿某衣」等看图白描腔。
- **微信就绪导出 & 可审计 QA**：自动评分选帧、16:9 / 4:3 去 EXIF 裁图、`900×383` 封面图，导出内联样式微信 HTML（一键复制粘贴到公众号编辑器），并输出事实覆盖率、数字一致性、防抄袭与密度报告。

---

## 处理管线一览

```mermaid
flowchart LR
    A[probe<br/>视频探测] --> B[extract<br/>抽帧/音频/字幕]
    B --> C1[transcribe<br/>语音转写]
    B --> C2[ocr<br/>画面/硬字幕]
    B --> C3[vision<br/>VLM 画面理解]
    C1 --> D[fuse<br/>时间轴融合]
    C2 --> D
    C3 --> D
    D --> E[distill<br/>原子事实抽取]
    E --> F[style<br/>风格分析/预设匹配]
    F --> G[clarify 可选<br/>全篇设定与看图补充]
    G --> H[outline<br/>选题策划与提纲]
    H --> I[draft<br/>逐章证据写作]
    I --> J[polish<br/>全文统稿润色]
    J --> K[assets<br/>精选配图与图注]
    K --> L[export + qa<br/>微信导出与质检]
```

> 除 `clarify` 为桌面端交互式可跳过弹窗外，全部 14 个 Stage 均支持 `StageCache` 内容哈希缓存与 `--until` / `--from` 断点续跑（改完提纲、文风或补充说明后无需重跑耗时的抽帧与视觉识别）。

---

## 环境要求与快速开始

### 1. 环境准备

- **Python**：`3.11` – `3.13`
- **包管理器**：推荐 [uv](https://docs.astral.sh/uv/)
- **音视频工具**：系统已安装 `ffmpeg` 与 `ffprobe`（可在终端验证 `ffmpeg -version`）
  - **macOS**：`brew install ffmpeg`
  - **Windows**：`winget install Gyan.FFmpeg`（或将其加入 `PATH` / 放入 `vendor/ffmpeg/`）
  - **Linux (Ubuntu/Debian)**：`sudo apt install ffmpeg`

### 2. 克隆并启动桌面端

```bash
git clone https://github.com/mote0302/densify.git
cd densify

# 安装基础依赖与桌面端（含 PySide6 与进程内 RapidOCR）
uv sync --extra desktop

# 启动桌面工作台
uv run densify-desktop
```

> 若同时需要运行单元测试、代码检查或类型校验，可安装开发依赖：
> ```bash
> uv sync --extra desktop --extra dev
> ```

---

## 模型与 API 配置

点击桌面端右上角 **「设置」** 即可配置所需接口，或直接参考 [densify.example.toml](densify.example.toml) 编辑全局配置 `~/.densify/config.toml`：

![Densify 设置弹窗](docs/images/desktop-settings.png)

| 能力 | 支持的接入方式 | 说明 |
|---|---|---|
| **文本 / 视觉大模型（必填）** | `openai_chat`（OpenAI Chat Completions 兼容接口） | 默认模型推荐 `qwen3.8-flash`（内置 `enable_thinking=false` 开关避免多余推理耗时）；支持界面内一键测试文本/视觉连通性 |
| **语音识别 ASR（推荐配置）** | `openai_chat_asr`（千问非实时 ASR）/ `xiaomi_audio`（`openai_audio` 兼容）/ `aliyun_nls`（阿里 NLS 实时流） | 同时兼容 DashScope `/chat/completions`（如 `qwen3-asr-flash`）与原生生成协议（如 `qwen-audio-*`）；支持界面勾选复用文本模型 Key |
| **画面文字识别 OCR** | `rapidocr`（默认，进程内本地执行）/ `aliyun_ocr`（阿里云 OCR） | 默认开箱即用，无需外部密钥，自动分别识别全画面文字与底部硬字幕带 |

### 密钥安全说明

- 配置文件保存于本机 `~/.densify/config.toml`，**不包含明文密钥**。
- 桌面端填写的 API Key 会保存为 `~/.densify/secrets/` 下权限为 `0600` 的独立文件（也支持在配置文件中使用 `env:环境变量名` 或 `keyring:` 系统钥匙串）。
- `.gitignore` 已默认排除 `densify.toml`、`.env`、`.env.*`、`.densify/` 与 `output/`，不会将本地个人配置、密钥、运行时缓存或生成文章上传到仓库。

---

## 界面预览与使用流程

详细操作技巧与常见问题排查请阅读完整 [**中文使用指南**](docs/使用指南.md)。

### 典型 5 步出稿

1. **选择素材**：点击「原片目录」或「单个视频」（也支持直接拖入），多条原片支持预览缩略图、排查副本并微调顺序。
2. **补充背景与文风（可选）**：
   - 粘贴公众号文章/网页链接或拖入本地 `.md`/`.txt` 参考文风；
   - 未提供参考文章时，可在「生成参数 → 默认文风」保持 **自动匹配（推荐）** 或手动指定文风；
   - 在「内容补充说明（可选）」填好拍摄背景、专有名词或希望突出的观点。
3. **运行与双层看图补充**：开启「写作前看图补充」后，会在成文前弹出轻量问答窗口，可设置全篇主题、人物称呼与叙述视角，并对最多 3 张关键画面做补充（也可一键全部跳过）。

![写作前看图补充弹窗](docs/images/desktop-clarify-dialog.png)

4. **审阅预览与 QA 质检**：生成完成后右侧提供「公众号预览」「Markdown」「QA 质检」三视图切换，可核对事件覆盖率、配图理由与未采用事实清单。

![QA 质检报告视图](docs/images/desktop-qa-report.png)

5. **一键粘贴发布**：点击右上角 **「复制微信 HTML」**，粘贴到微信公众号后台图文编辑器；正文内配图与封面图打开输出目录后从 `images/` 与 `cover.jpg` 手动上传即可。

---

## CLI 常用命令

除了桌面端，Densify 也提供完整命令行入口：

```bash
# 查看已配置的 Provider
uv run densify providers list

# 测试单个 Provider 连通性
uv run densify providers test llm.default
uv run densify providers test asr.qwen --audio ./sample.wav

# 对单个视频执行完整分析与导出（自动匹配文风，注入补充说明）
uv run densify run ./video.mp4 \
  --out ./demo_ws \
  --preset auto \
  --brief "国庆亲子出游，重点记录老厂房与动物园互动" \
  --length 2000

# 使用参考文章链接模仿风格
uv run densify run ./video.mp4 \
  --out ./demo_ws \
  --style "https://mp.weixin.qq.com/s/example"

# 断点控制：仅跑到时间轴融合 / 从润色阶段续跑
uv run densify run ./video.mp4 --out ./demo_ws --until fuse
uv run densify run ./video.mp4 --out ./demo_ws --run-id <id> --from polish

# 查看中间产物
uv run densify inspect facts --run-dir ./demo_ws/.densify/runs/<id>
uv run densify inspect review --run-dir ./demo_ws/.densify/runs/<id>

# 可选：启动 FastAPI + Web 调试服务（仅绑 127.0.0.1:8787）
uv run densify serve
```

---

## 输出目录结构

每次转换完成后，在指定的 `<output_dir>`（默认为 `~/Documents/Densify/<项目名-时间戳>/`）会生成以下文件：

```text
<workspace>/
├── output/                    # 原子导出，可直接用于发布
│   ├── article.md             # 干净 Markdown 原文（含图片相对路径）
│   ├── article.html           # 带微信公众号安全内联样式的富文本 HTML
│   ├── cover.jpg              # 自动生成的 900×383 微信封面图
│   ├── images/                # 精选裁切后的配图（001.jpg, 002.jpg ...，已去 EXIF）
│   ├── manifest.json          # 段落块与 fact_id / 配图来源映射清单
│   └── review.json            # 确定性 QA 质检报告
└── .densify/                  # 中间识别产物与断点状态（支持 --from 续跑）
    ├── cache/                 # 按内容哈希缓存的 ASR/OCR/VLM/LLM 结果
    └── runs/<run_id>/         # frames_index.jsonl, timeline.json, facts.json, outline.json, draft.json, polished.json ...
```

---

## 开发测试与打包

```bash
# 运行单元测试（使用 ffmpeg lavfi 合成测试素材，无需真实视频与云端 Key）
.venv/bin/pytest -q

# 代码风格检查与严格类型校验
.venv/bin/ruff check src tests
.venv/bin/mypy src

# 构建独立桌面安装包（需将对应平台静态 ffmpeg/ffprobe 放入 vendor/ffmpeg/）
./scripts/build-desktop.sh
```

---

## 文档导航

| 文档 | 内容说明 |
|---|---|
| [**docs/使用指南.md**](docs/使用指南.md) | 面向用户的完整安装、模型设置、写作调优、断点续跑与公众号发布指南 |
| [densify.example.toml](densify.example.toml) | 多模型 Provider 与策略配置模板 |
| [AGENTS.md](AGENTS.md) | 开发硬约束、分层架构原则与验证命令 |
| [CONTEXT.md](CONTEXT.md) | 30 秒项目概览与入口说明 |
| [docs/02-架构设计.md](docs/02-架构设计.md) | 系统组件边界、Stage 状态机与安全边界 |
| [docs/04-数据模型.md](docs/04-数据模型.md) | 核心产物 JSON Schema 与缓存设计 |
| [docs/05-处理管线.md](docs/05-处理管线.md) | 抽帧、融合、事实抽取、写作润色与 QA 算法 |
| [docs/06-模型与Provider配置.md](docs/06-模型与Provider配置.md) | ASR / OCR / VLM / LLM 协议适配与密钥机制 |
| [docs/08-微信公众号导出规范.md](docs/08-微信公众号导出规范.md) | 微信 HTML 内联 CSS 规范、图片裁切与封面标准 |
| [docs/10-上下文交接.md](docs/10-上下文交接.md) | 当前开发进度、已定决策与后续路线 |
