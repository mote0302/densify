# Densify · Knowledge Density Condenser

[简体中文](README.md) | **English**

> Turn local videos or a folder of raw vlogs/review clips into high-density, publish-ready WeChat Official Account articles.
>
> Runs locally on a single machine—raw video files are **never copied or uploaded**. Includes a PySide6 desktop workbench and full CLI to export WeChat-ready inline HTML, Markdown, curated stills, a 900x383 cover image, and an auditable QA report.

![Densify Desktop Workbench](docs/images/desktop-workbench.png)

---

## Key Features

- **Local-First Video Privacy**: Records only absolute file paths and content fingerprints; extracted frames, 16kHz audio, and stage caches live inside the workspace `.densify/` folder. Raw videos are never duplicated or uploaded.
- **Multimodal Fusion Instead of Flat Transcription**: Extracts speech (ASR), embedded subtitle tracks, on-screen/bottom hard subtitles (OCR), and frame-level visual understanding (VLM), aligns them on a unified timeline, and distills traceable atomic facts (`fact_id` + millisecond ranges).
- **Single Video or Batch Clip Folder**: Process a single video or drop in a folder of raw clips—Densify deduplicates identical files, orders clips by capture time with manual reordering support, and weaves the whole sequence into one cohesive article.
- **Two-Tier Interactive Clarification (Global Settings + Frame Questions)**: Optional pre-writing dialog (can be skipped completely) lets you specify the overall topic/location, recurring character names, and narrative POV at the top, plus answer 0–3 targeted frame questions to ground the entire story.
- **Style Imitation & Genre Auto-Matching**: Paste a WeChat/web article URL or drop a `.md`/`.txt` reference article to match its structure, pacing, and tone. When no reference is given, Densify automatically picks a matching preset by genre (`travel_story`, `wechat_essay`, `tech_deep`), or lets you choose one manually (including `vlog_lively`).
- **Full-Article Polishing (`polish`)**: Reads through the section drafts to unify character names and narrative POV, refine the title, opening lead, transitions, and closing paragraph, and scrub robotic frame-by-frame wording ("in this frame", "according to the clip", clothing-color callouts, etc.).
- **WeChat-Ready Export & Auditable QA**: Automatically scores and selects stills, crops to 16:9 / 4:3 with EXIF stripped, generates a `900×383` cover (`cover.jpg`), exports inline-styled WeChat HTML, and produces a deterministic QA report (`coverage`, numeric consistency, anti-plagiarism, and density metrics).

---

## Processing Pipeline

```mermaid
flowchart LR
    A["probe: Video Metadata"] --> B["extract: Frames, Audio & Subtitles"]
    B --> C1["transcribe: ASR"]
    B --> C2["ocr: Screen & Hard Subtitles"]
    B --> C3["vision: Frame VLM"]
    C1 --> D["fuse: Unified Timeline"]
    C2 --> D
    C3 --> D
    D --> E["distill: Atomic Facts"]
    E --> F["style: Style Profile / Preset"]
    F --> G["clarify Optional: Global & Frame Notes"]
    G --> H["outline: Editorial Plan"]
    H --> I["draft: Section Writing"]
    I --> J["polish: Full-Article Rewrite"]
    J --> K["assets: Still Selection & Captions"]
    K --> L["export + qa: WeChat HTML & Audit"]
```

> Except for the interactive desktop `clarify` dialog, all 14 stages support content-hash `StageCache` and checkpoint resume via `--until` / `--from` (tweak outlines, style presets, or briefs without re-running expensive extraction or VLM analysis).

---

## Requirements & Quick Start

### 1. Prerequisites

- **Python**: `3.11` – `3.13`
- **Package manager**: [uv](https://docs.astral.sh/uv/) (recommended)
- **Media tools**: `ffmpeg` and `ffprobe` available in `PATH` (`ffmpeg -version`)
  - **macOS**: `brew install ffmpeg`
  - **Windows**: `winget install Gyan.FFmpeg` (or place binaries in `vendor/ffmpeg/`)
  - **Linux (Ubuntu/Debian)**: `sudo apt install ffmpeg`

### 2. Clone & Launch Desktop App

```bash
git clone https://github.com/mote0302/densify.git
cd densify

# Install core + desktop dependencies (includes PySide6 & in-process RapidOCR)
uv sync --extra desktop

# Launch the desktop workbench
uv run densify-desktop
```

> To run unit tests, linting, or type checks, include the `dev` extra:
> ```bash
> uv sync --extra desktop --extra dev
> ```

---

## Model & API Configuration

Open **Settings** in the top-right corner of the desktop app, or configure `~/.densify/config.toml` directly using [densify.example.toml](densify.example.toml) as a template:

![Densify Settings Dialog](docs/images/desktop-settings.png)

| Capability | Supported Providers | Notes |
|---|---|---|
| **LLM & VLM (Required)** | `openai_chat` (OpenAI Chat Completions compatible) | Recommended default: `qwen3.8-flash` (includes `enable_thinking=false` option for faster, reliable JSON output); built-in connectivity test buttons |
| **Speech Recognition / ASR (Recommended)** | `openai_chat_asr` (Qwen non-streaming ASR), `xiaomi_audio` (`openai_audio`), `aliyun_nls` (WebSocket stream) | Handles both DashScope `/chat/completions` (`qwen3-asr-flash`) and native multimodal generation (`qwen-audio-*`); can reuse the LLM API Key |
| **OCR (Screen & Hard Subtitles)** | `rapidocr` (default, in-process local), `aliyun_ocr` (Alibaba Cloud OCR) | Out-of-the-box local recognition with zero external keys; scans both full frames and bottom subtitle regions |

### Credential Security

- Configuration lives locally at `~/.densify/config.toml` and **never stores plaintext secrets**.
- API keys entered in the desktop UI are written to individual `0600` files under `~/.densify/secrets/` (also supports `env:VAR_NAME` and `keyring:` references).
- `.gitignore` excludes `densify.toml`, `.env`, `.env.*`, `.densify/`, and `output/` so local configs, keys, caches, and generated articles are never committed.

---

## UI Overview & 5-Step Workflow

For a detailed Chinese walkthrough and troubleshooting FAQ, see [docs/使用指南.md](docs/使用指南.md).

1. **Select Media**: Choose a folder of raw clips or a single video file (drag-and-drop supported). Multi-clip folders let you inspect thumbnails, deduplicate copies, and adjust sequence order.
2. **Add Context & Style (Optional)**:
   - Paste an article URL or choose a local `.md`/`.txt` style reference;
   - Or pick a built-in style preset under generation options (`auto`, `travel_story`, `vlog_lively`, `wechat_essay`, `tech_deep`);
   - Fill in **Additional Brief** with background notes, proper nouns, or desired sections.
3. **Run & Optional Pre-Writing Clarification**: When enabled, Densify pauses before outlining to let you confirm global theme/location, character names, narrative POV, and 0–3 visual questions (or click skip-all).

![Pre-Writing Clarification Dialog](docs/images/desktop-clarify-dialog.png)

4. **Preview & Inspect QA**: Switch between **WeChat Preview**, **Markdown**, and **QA Report** tabs to verify event coverage, image selection reasons, and omitted facts.

![QA Report View](docs/images/desktop-qa-report.png)

5. **Copy & Publish to WeChat**: Click **Copy WeChat HTML** and paste directly into the WeChat Official Account editor; upload the curated stills (`output/images/*.jpg`) and `output/cover.jpg` into the post manually.

---

## CLI Usage

```bash
# List available & configured providers
uv run densify providers list

# Test a configured provider
uv run densify providers test llm.default
uv run densify providers test asr.qwen --audio ./sample.wav

# Run end-to-end on a video with auto style matching and brief notes
uv run densify run ./video.mp4 \
  --out ./demo_ws \
  --preset auto \
  --brief "Weekend museum trip with kids; keep natural storytelling tone" \
  --length 2000

# Imitate a reference article URL or local Markdown file
uv run densify run ./video.mp4 \
  --out ./demo_ws \
  --style "https://mp.weixin.qq.com/s/example"

# Checkpoint control: stop at timeline fusion, or resume from polish
uv run densify run ./video.mp4 --out ./demo_ws --until fuse
uv run densify run ./video.mp4 --out ./demo_ws --run-id <id> --from polish

# Inspect run artifacts
uv run densify inspect facts --run-dir ./demo_ws/.densify/runs/<id>
uv run densify inspect review --run-dir ./demo_ws/.densify/runs/<id>

# Optional dev API + Web UI (binds 127.0.0.1:8787 only)
uv run densify serve
```

---

## Output Directory Structure

Each run exports atomically into `<output_dir>` (default `~/Documents/Densify/<name-timestamp>/`):

```text
<workspace>/
├── output/                    # Publish-ready exported artifacts
│   ├── article.md             # Clean Markdown with relative image links
│   ├── article.html           # WeChat-safe inline-CSS HTML
│   ├── cover.jpg              # Auto-cropped 900x383 cover image
│   ├── images/                # Curated stills (001.jpg, 002.jpg ..., EXIF stripped)
│   ├── manifest.json          # Block-to-fact_id and image provenance map
│   └── review.json            # Deterministic QA metrics & warnings
└── .densify/                  # Intermediate artifacts & checkpoint state
    ├── cache/                 # Content-addressed StageCache (ASR/OCR/VLM/LLM)
    └── runs/<run_id>/         # frames_index.jsonl, timeline.json, facts.json, outline.json, draft.json, polished.json ...
```

---

## Development & Packaging

```bash
# Run unit tests (uses ffmpeg lavfi synthetic fixtures; no real videos or keys needed)
.venv/bin/pytest -q

# Linting & strict type checking
.venv/bin/ruff check src tests
.venv/bin/mypy src

# Build standalone desktop bundle (place platform ffmpeg/ffprobe in vendor/ffmpeg/ first)
./scripts/build-desktop.sh
```

---

## Documentation Index

| Document | Description |
|---|---|
| [README.md](README.md) | 简体中文主页说明 |
| [docs/使用指南.md](docs/使用指南.md) | End-user guide & FAQ (Chinese) |
| [densify.example.toml](densify.example.toml) | Sample provider & app configuration |
| [AGENTS.md](AGENTS.md) | Engineering constraints & architecture boundaries (Chinese) |
| [CONTEXT.md](CONTEXT.md) | Quick project context overview (Chinese) |
| [docs/02-架构设计.md](docs/02-架构设计.md) | Component boundaries, stages & security (Chinese) |
| [docs/04-数据模型.md](docs/04-数据模型.md) | Artifact JSON schemas & cache keys (Chinese) |
| [docs/05-处理管线.md](docs/05-处理管线.md) | Multimodal extraction, fusion, writing & QA specs (Chinese) |
| [docs/06-模型与Provider配置.md](docs/06-模型与Provider配置.md) | Provider protocols & secret references (Chinese) |
| [docs/08-微信公众号导出规范.md](docs/08-微信公众号导出规范.md) | WeChat HTML/CSS & image export spec (Chinese) |
| [docs/10-上下文交接.md](docs/10-上下文交接.md) | Current status, decisions & next milestones (Chinese) |
