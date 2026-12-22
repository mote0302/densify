# 07 · API 契约

> 状态：V1 草案（2026-10-19）。实现后由 FastAPI 自动生成 OpenAPI；本文件定义语义与示例，字段以代码 schema 为准。

## 1. 基础约定

- Base URL：`http://127.0.0.1:8787/api/v1`
- 仅监听回环地址；不提供公网访问。
- 请求/响应：JSON（`application/json; charset=utf-8`），文件流除外。
- 鉴权：所有 `/api/*` 请求带 `X-Densify-Token: <token>`；token 在首次启动生成于 `~/.densify/token`（0600），UI 由服务端注入。
- 时间：毫秒整数；ID：UUID 字符串。
- 版本：URL 前缀 `/v1`；破坏性变更升 `/v2`。
- 错误响应统一：

```json
{
  "error": {
    "code": "SOURCE_UNAVAILABLE",
    "message": "源文件不存在或不可读",
    "details": {"path": "/Volumes/SSD/a.mp4"},
    "hint": "请重新挂载磁盘或重新定位文件",
    "request_id": "req_01J..."
  }
}
```

## 2. 端点总表

### 2.1 系统

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/health` | 存活与版本、ffmpeg 状态 |
| GET | `/version` | 版本、schema 版本、构建时间 |
| GET | `/fs/list?path=` | 目录浏览（白名单内） |
| GET | `/fs/stat?path=` | 文件存在/大小/是否视频 |

### 2.2 项目

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/projects` | 创建 workspace |
| GET | `/projects` | 列表 |
| GET | `/projects/{id}` | 详情 |
| PATCH | `/projects/{id}` | 改名/默认设置 |
| DELETE | `/projects/{id}` | 仅删数据库记录，不动文件 |

### 2.3 源

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/projects/{id}/sources` | 挂载视频路径（不复制） |
| GET | `/projects/{id}/sources` | 列表 |
| GET | `/sources/{id}` | 详情（含 probe） |
| POST | `/sources/{id}/probe` | 重新探测 |
| GET | `/sources/{id}/stream` | 视频预览，支持 Range |
| GET | `/sources/{id}/thumbnail?t_ms=` | 指定时间缩略图 |

### 2.4 运行

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/projects/{id}/runs` | 创建并启动 run（202） |
| GET | `/runs/{id}` | 状态/阶段/费用 |
| GET | `/runs/{id}/events` | SSE 事件流 |
| POST | `/runs/{id}/cancel` | 取消 |
| POST | `/runs/{id}/pause` | 暂停（预算/人工） |
| POST | `/runs/{id}/resume` | 继续 |
| POST | `/runs/{id}/retry` | 从指定 stage 重跑 |

### 2.5 产物读取

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/runs/{id}/timeline` | 场景 + 事件 |
| GET | `/runs/{id}/frames?offset=&limit=` | 帧索引（分页） |
| GET | `/runs/{id}/transcript` | ASR 段落 |
| GET | `/runs/{id}/ocr` | OCR 块 |
| GET | `/runs/{id}/vision` | VLM 观察 |
| GET | `/runs/{id}/facts` | 事实列表 |
| GET | `/runs/{id}/review` | QA 报告 |

### 2.6 风格

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/projects/{id}/styles` | 从参考文章生成 profile |
| GET | `/projects/{id}/styles` | 列表 |
| GET | `/styles/{id}` | 详情 |
| PATCH | `/styles/{id}` | 改名/微调字段 |
| DELETE | `/styles/{id}` | 删除 |

### 2.7 提纲与文章

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/runs/{id}/outline` | 生成/重新生成提纲 |
| GET | `/runs/{id}/outline` | 当前提纲 |
| PATCH | `/runs/{id}/outline` | 用户编辑（章节/顺序/字数） |
| POST | `/runs/{id}/article/generate` | 生成全文或指定章节 |
| GET | `/runs/{id}/article` | 当前文章（markdown/html/blocks） |
| PATCH | `/runs/{id}/article` | 保存用户编辑 |
| POST | `/runs/{id}/article/assets/{slot_id}/choose` | 手动换图 |
| POST | `/runs/{id}/article/assets/{slot_id}/candidates` | 重新列候选 |

### 2.8 导出与 Provider

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/runs/{id}/export` | 导出微信格式 |
| GET | `/runs/{id}/export` | 导出状态/路径 |
| GET | `/providers` | provider 清单（脱敏） |
| POST | `/providers/test` | 连通性测试 |
| GET | `/providers/usage?run_id=` | 调用与费用汇总 |
| GET | `/settings` / PUT | 全局设置（不含密钥） |

## 3. 关键请求/响应

### 3.1 创建项目

```http
POST /api/v1/projects
Content-Type: application/json
X-Densify-Token: ...

{"name": "万物博物馆", "root_path": "~/Documents/Densify/wanwu"}
```

```json
{
  "id": "6f1c...",
  "name": "万物博物馆",
  "root_path": "~/Documents/Densify/wanwu",
  "created_at": "2026-10-19T09:00:00Z",
  "settings": {}
}
```

规则：

- `root_path` 必须在 `allowed_roots` 内；
- 目录不存在则创建（父目录必须存在）；
- 已存在 `project.json` 则返回 409 `PROJECT_EXISTS`，除非 `?open=true`。

### 3.2 挂载源

```http
POST /api/v1/projects/{id}/sources
{"path": "~/Movies/wanwu.mp4"}
```

```json
{
  "id": "b2a1...",
  "path": "~/Movies/wanwu.mp4",
  "fingerprint": "sha256:...",
  "size_bytes": 1876543210,
  "duration_ms": 181100,
  "width": 3840, "height": 2160, "fps": 29.97,
  "has_audio": true,
  "subtitle_streams": [{"index": 2, "codec": "subrip", "language": "zh"}]
}
```

错误：`SOURCE_UNAVAILABLE`、`UNSUPPORTED_MEDIA`、`PATH_FORBIDDEN`。

### 3.3 启动 run

```http
POST /api/v1/projects/{id}/runs
{
  "source_id": "b2a1...",
  "options": {
    "sampling": "standard",
    "target_chars": 2000,
    "style_id": "preset:知识科普",
    "language": "zh",
    "budget_cny": 8.0,
    "image_budget": 6,
    "until": "export"
  }
}
```

`until` 可选，用于分阶段调试：`transcribe | vision | facts | outline | draft | export`。

响应 `202`：

```json
{
  "run_id": "9c8d...",
  "status": "queued",
  "estimated": {"vlm_calls": 280, "asr_seconds": 181.1, "llm_calls": 22, "cost_cny": 4.6}
}
```

预算不足：

```json
{"error":{"code":"BUDGET_EXCEEDED","message":"预计 ¥4.60，超过预算 ¥3.00","details":{"estimated":4.6,"budget":3.0}}}
```

### 3.4 SSE 事件流

```http
GET /api/v1/runs/{id}/events
Accept: text/event-stream
```

事件类型：

```
event: run
data: {"run_id":"...","status":"running","current_stage":"extract"}

event: stage
data: {"stage":"extract","status":"running","progress":0.35,"message":"120/300 frames","started_at":"..."}

event: provider
data: {"task":"vlm","provider":"vlm.default","calls":42,"failed":1,"cost_cny":0.084}

event: warning
data: {"code":"VLM_FRAME_SKIPPED","message":"frame fr-0031 skipped after 2 retries","stage":"vision"}

event: done
data: {"status":"succeeded","article_id":"...","export_path":"output/"}

event: error
data: {"code":"PROVIDER_AUTH","message":"401 from llm.default","stage":"outline"}
```

- 每 15s 发送一次 `: keep-alive` 注释；
- 客户端断线后可通过 `GET /runs/{id}` 恢复状态；
- 事件不重放；需要历史看 `runs/{id}/stages` 与日志。

### 3.5 时间轴

```json
{
  "run_id": "9c8d...",
  "duration_ms": 181100,
  "scenes": [
    {"id": "sc0001", "start_ms": 0, "end_ms": 29000, "key_frame_ids": ["fr-0001"]}
  ],
  "events": [
    {"id": "e0001", "start_ms": 5000, "end_ms": 12000, "kind": "speech",
     "text": "……", "sources": ["asr"], "scene_id": "sc0001", "importance": 0.7}
  ],
  "coverage": {"gaps": []}
}
```

### 3.6 生成提纲

```http
POST /api/v1/runs/{id}/outline
{"regenerate": false, "section_count": 5}
```

响应即 `outline.json`（见 `04-数据模型.md` §5.6）。

### 3.7 生成文章

```http
POST /api/v1/runs/{id}/article/generate
{"section_ids": ["s2", "s3"], "preserve_user_edits": true}
```

```json
{
  "article_id": "...",
  "status": "needs_review",
  "title": "……",
  "word_count": 1980,
  "images": 5,
  "review": {"coverage_rate": 0.89, "unsupported_rate": 0.02}
}
```

规则：

- `preserve_user_edits=true` 时只重生成指定章节，其他章节保留；
- 生成是异步的（可能 1–3 分钟），实际返回 `202 + run_event`，客户端监听 SSE；小章节可同步。

### 3.8 导出

```http
POST /api/v1/runs/{id}/export
{"format": "wechat", "include_markdown": true}
```

```json
{
  "status": "succeeded",
  "output_dir": "~/Documents/Densify/wanwu/output",
  "files": ["article.md", "article.html", "manifest.json", "review.json", "cover.jpg"],
  "images": 5
}
```

### 3.9 文件浏览

```http
GET /api/v1/fs/list?path=~/Movies
```

```json
{
  "path": "~/Movies",
  "entries": [
    {"name": "wanwu.mp4", "path": "~/Movies/wanwu.mp4", "kind": "file", "size": 1876543210, "is_video": true}
  ]
}
```

安全：

- `path` 解析后必须在 `allowed_roots`；
- 不返回隐藏文件（`.` 开头）除非 `show_hidden=true`；
- 拒绝 `..` 穿越与符号链接逃逸；
- 不提供 `/fs/read` 任意读；视频只通过 `/sources/{id}/stream`。

### 3.10 视频预览流

```http
GET /api/v1/sources/{id}/stream
Range: bytes=0-1048575
```

- `206 Partial Content` + `Content-Range`；
- `Content-Type` 由 probe 的容器决定；
- 不转码；浏览器不支持的编码（如 HEVC）由前端提示「用系统播放器打开」。

## 4. 状态与阶段

Run 状态：

```
queued → running → (paused) → succeeded | failed | canceled
```

阶段状态：

```
pending | running | succeeded | failed | skipped | degraded
```

`GET /runs/{id}` 示例：

```json
{
  "id": "9c8d...",
  "status": "running",
  "current_stage": "vision",
  "progress": 0.52,
  "stages": {
    "probe": {"status": "succeeded", "progress": 1.0},
    "plan": {"status": "succeeded", "progress": 1.0},
    "extract": {"status": "succeeded", "progress": 1.0},
    "transcribe": {"status": "succeeded", "progress": 1.0},
    "ocr": {"status": "degraded", "progress": 1.0, "error_code": "OCR_PARTIAL"},
    "vision": {"status": "running", "progress": 0.38},
    "fuse": {"status": "pending"},
    "distill": {"status": "pending"},
    "style": {"status": "succeeded"},
    "outline": {"status": "pending"},
    "draft": {"status": "pending"},
    "assets": {"status": "pending"},
    "export": {"status": "pending"},
    "qa": {"status": "pending"}
  },
  "cost": {"estimated_cny": 4.6, "actual_cny": 2.1, "budget_cny": 8.0}
}
```

## 5. 错误码

### 5.1 HTTP 层

| HTTP | code | 含义 |
|---|---|---|
| 400 | `VALIDATION_ERROR` | 参数/schema 错误 |
| 401 | `UNAUTHORIZED` | token 缺失/错误 |
| 403 | `PATH_FORBIDDEN` | 路径越界 |
| 404 | `NOT_FOUND` | 资源不存在 |
| 409 | `CONFLICT` | 项目已存在/run 状态冲突 |
| 422 | `UNPROCESSABLE` | 语义错误（如源无视频流） |
| 500 | `INTERNAL` | 未捕获异常 |
| 503 | `SERVICE_UNAVAILABLE` | 服务未就绪（ffmpeg 缺失） |

### 5.2 领域错误

| code | 阶段 | 可恢复 | 说明 |
|---|---|---|---|
| `SOURCE_UNAVAILABLE` | probe | 是 | 文件不存在/不可读 |
| `UNSUPPORTED_MEDIA` | probe | 否 | 无视频流/编码不支持 |
| `DISK_FULL` | 任意 | 是 | 清理后重试 |
| `BUDGET_EXCEEDED` | 任意 | 是 | 提高预算后 resume |
| `PROVIDER_AUTH` | 识别/写作 | 是 | key/权限问题 |
| `PROVIDER_QUOTA` | 识别/写作 | 是 | 余额/配额 |
| `PROVIDER_RATE_LIMITED` | 识别/写作 | 是 | 429，自动退避 |
| `PROVIDER_TIMEOUT` | 识别/写作 | 是 | 超时，可 fallback |
| `SCHEMA_INVALID` | 识别/写作 | 是 | 模型输出不符合 schema |
| `STAGE_FAILED` | 任意 | 是 | 阶段失败，可 `--from` 重跑 |
| `CANCELED` | 任意 | 是 | 用户取消 |

## 6. 并发与幂等

- `POST /runs` 带 `Idempotency-Key` 头：同 key 在 10 分钟内返回同一 run，避免双击重复计费。
- 同一 project 同时只允许 1 个 running run（409 `RUN_IN_PROGRESS`）；可通过 `?allow_parallel=true` 强制。
- `PATCH` 使用乐观锁：请求带 `If-Match: <version>`，冲突返回 409。

## 7. 前端调用约定

- 所有请求带 token；token 从 `window.__DENSIFY_TOKEN__` 读取（服务端注入 HTML）。
- SSE 用 `EventSource`，断线指数退避重连（1s/2s/5s，最多 5 次）。
- 长列表分页：`offset/limit`，默认 100，最大 500。
- 文件预览用 `<video src="/api/v1/sources/{id}/stream">`；不支持时降级为「打开本地文件」按钮（后端 `open` 命令需用户确认，V1 可不做）。

## 8. 兼容性

- 响应新增字段视为兼容；删除/改语义需升版本。
- `review.json` / `manifest.json` 的 `version` 字段用于前端兼容。
- OpenAPI 文档：`GET /api/v1/openapi.json`（FastAPI 默认），UI 内提供「API 文档」链接。
