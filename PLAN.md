# Densify 实施记录（P0–P5 完成，P6 进行中）

> **2026-10-20 方向调整**：交付形态改为 PySide6 单进程桌面应用；运行时不启动本地模型服务（9101–9103），ASR 走小米/阿里云、OCR 用进程内 RapidOCR、人脸不做。本文件保留作历史记录，最新状态见 `docs/10-上下文交接.md` 与 `CONTEXT.md`。

> 更新：2026-10-19。详细方案：`docs/12-本地模型服务与实施计划.md`；状态与限制：`docs/10-上下文交接.md` §1。

## 已完成

| 阶段 | 内容 | 状态 |
|---|---|---|
| P0 | 模型服务目录、`services/.venv`、模型下载 | ✅ |
| P1 | ASR 服务（mlx-whisper turbo） | ✅ |
| P2 | OCR（RapidOCR）、人脸（YuNet）服务 | ✅ |
| P3 | `modelctl` + Densify `infer_json` provider | ✅ |
| P4 | 后端：项目/源/run/抽帧/识别/成稿/导出 | ✅ MVP |
| P5 | Web UI：模型状态/项目/进度/时间轴/文章/导出 | ✅ |
| P6 | 端到端回归与质量调优 | 🟡 24s 样例通过；5–10min 待跑 |

## 实际选型

| 能力 | 落地实现 | 说明 |
|---|---|---|
| ASR | **mlx-whisper + whisper-large-v3-turbo**（~1.5GB） | M1 GPU，5.75s 音频约 3.7s；FunASR Paraformer 保留为后续可选 |
| OCR | **RapidOCR（PP-OCR ONNX）** | 中英文正常，~0.2s/图 |
| 人脸 | **YuNet（检测 + 5 关键点）** | 只做检测，不做身份库；4K 帧约 200ms |
| VLM/LLM | **qwen3.8-flash**（OpenAI 兼容） | 不本地化；VLM 逐帧 JSON，LLM 成稿 |

## 服务

| 服务 | 端口 | 实现 |
|---|---|---|
| ASR | 9101 | FastAPI + mlx-whisper |
| OCR | 9102 | FastAPI + RapidOCR |
| Face | 9103 | FastAPI + OpenCV YuNet |
| Densify API/UI | 8787 | FastAPI + `web/dist` |

- 统一 `infer-json`：`POST /infer` + `GET /health`；Densify 主动调用，无注册/心跳。
- 当前三个模型服务共用一个 `services/.venv`（避免重复安装 torch/mlx）；后续可按服务拆分。
- 管理：`tools/modelctl.py`（doctor/init/start/stop/status/logs/test）。

## 验证

- `pytest`：10 passed（`--basetemp=.pytest-tmp`）。
- `ruff`：All checks passed；`mypy`：28 files 无错误。
- `npm -C web run build`：通过。
- 24s 样例：5 帧 → ASR 1 段 / OCR 5 帧 / Face 5 帧（最多 7 张脸）/ VLM 5 帧 → 约 1200 字 + 4 图；`article.md/html` + `manifest.json` + `review.json`。

## 已知限制

- run 状态在内存，API 重启丢失；`run.json` 已落盘但未做恢复。
- 未实现 token 鉴权（仅 127.0.0.1）；文件接口有 allowed_roots 校验。
- 未接 SQLite；未实现 fact/evidence 表、QA 覆盖率、结构化 style_profile。
- 人脸只展示，未参与选图评分/裁剪保护。
- OCR 只跑 screen 模式，硬字幕带未接。
- 文章一次性生成，未做逐章编辑/重生成。
- 未跑 5–10min/30min 长视频与成本预算回归。

## 启动

```bash
cd densify
export DENSIFY_LLM_KEY='sk-...'
./scripts/start.sh
open http://127.0.0.1:8787
```

停止：`./scripts/stop.sh`；状态：`./scripts/status.sh`。
