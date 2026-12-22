# 06 · 模型与 Provider 配置

> 状态：V1 设计基线（2026-10-19）。本文件定义「主动调用制」：应用读配置、直接调用、自己重试与计费；不存在服务注册、心跳、能力发现。

## 1. 与 dimi_base 的根本差异

| 维度 | dimi_base（旧） | Densify（新） |
|---|---|---|
| 接入方式 | 识别器**注册制**（POST /v1/model-capabilities + 心跳 TTL）+ 大模型配置制 | **全部配置制**：TOML 声明 provider，启动时校验 |
| 发现机制 | 运行时注册表、健康快照 | 静态清单；`providers test` 主动探测 |
| 路由 | `ModelServiceDirectory.infer_task(task)` 按 task/tenant/health 选 | `ProviderRegistry.get(task, name)` 直接取配置实例 |
| 多租户 | 有 | 无 |
| 失败处理 | 目录降级/让位 | provider 级重试、fallback 链、run 暂停 |
| 扩展 | 外部服务自注册 | 加一个 `type` 实现 + 配置项 |

主动调用制的含义：

1. 配置文件是唯一事实来源；没有运行期注册。
2. 每个 provider 的能力是**静态声明**（支持哪些语言、最大音频时长、是否支持 JSON mode）。
3. 应用负责超时、重试、限流、计费、日志；不依赖被调服务上报健康。
4. 连接测试是显式动作，不在每次启动时偷偷探测（避免产生费用）。

## 2. Provider 分类

| task | 用途 | 内置 type | 典型厂商 |
|---|---|---|---|
| `asr` | 语音转写（带时间戳） | `openai_chat_asr`（别名 `qwen_asr`）/ `xiaomi_audio`（别名 `openai_audio`）/ `aliyun_nls` / `infer_json` | 阿里千问非实时 ASR、小米推理服务、阿里云 NLS |
| `face` | 人脸检测（仅配置兼容保留，管线不调用） | `infer_json` | 历史保留 |
| `ocr` | 画面文字/字幕带识别 | `rapidocr` / `aliyun_ocr` / `infer_json` | 进程内 RapidOCR、阿里云 OCR |
| `vlm` | 逐帧画面理解 | `openai_chat` | qwen3.8-flash、GPT-4o、本地 vLLM |
| `llm` | 事实抽取/提纲/写作/QA | `openai_chat` | qwen3.8-flash、DeepSeek、本地 |

`vlm_ocr` 复用 `vlm` provider，不单独配置端点；它把「转录画面文字」作为 prompt。

## 3. 配置文件

### 3.1 位置与优先级

1. 内置默认值（代码）；
2. 全局：`~/.densify/config.toml`；
3. 项目：`<workspace>/densify.toml`；
4. 环境变量：`DENSIFY_<SECTION>_<KEY>`（仅覆盖标量，便于 CI）。

高优先级覆盖低优先级；provider 配置按 name 深度合并，不整体替换。

### 3.2 示例

> 默认模型：VLM 与 LLM 都用 `qwen3.8-flash`（沿用旧项目验证过的模型）。如果供应商提供独立的多模态/文本端点，分别配 `vlm.default` 与 `llm.default` 即可；pipeline 不感知模型名。

```toml
[app]
language = "zh"
sampling = "standard"          # fast | standard | thorough
target_chars = 2000
budget_cny = 8.0
allowed_roots = ["~/Movies", "~/Documents", "/Volumes"]
default_style = "preset:知识科普"

# ---------- ASR ----------
[providers.asr.qwen]
type = "openai_chat_asr"         # 也兼容 qwen_asr（千问非实时 ASR OpenAI 兼容模式）
base_url = "https://cn-beijing.maas.qianwenaiapi.com/compatible-mode/v1"
model = "qwen-audio-3.1-asr-flash"
api_key_ref = "file:~/.densify/secrets/asr"
timeout_s = 900
max_concurrency = 1

[providers.asr.xiaomi]
type = "xiaomi_audio"            # 也兼容 openai_audio
base_url = "https://<xiaomi-endpoint>/v1"
model = "whisper-large-v3"
api_key_ref = "file:~/.densify/secrets/asr"
language = "zh"
timeout_s = 900
max_concurrency = 1
supports_word_timestamps = false

[providers.asr.aliyun]
type = "aliyun_nls"
region = "cn-shanghai"
app_key = "<appkey>"
access_key_id = "<access-key-id>"
access_key_secret_ref = "file:~/.densify/secrets/asr_secret"
timeout_s = 900
max_concurrency = 1

# ---------- OCR ----------
[providers.ocr.local]
type = "rapidocr"                # 进程内 PP-OCR ONNX，无需外部服务
timeout_s = 60
max_concurrency = 2

[providers.ocr.aliyun]
type = "aliyun_ocr"
endpoint = "https://ocr-api.cn-hangzhou.aliyuncs.com"
access_key_id = "<access-key-id>"
access_key_secret_ref = "file:~/.densify/secrets/ocr_secret"
timeout_s = 60
max_concurrency = 4

# ---------- VLM / LLM ----------
[providers.vlm.default]
type = "openai_chat"
base_url = "https://dashscope.aliyuncs.com/compatible-mode/v1"
model = "qwen3.8-flash"
api_key_ref = "env:DASHSCOPE_API_KEY"
timeout_s = 120
max_concurrency = 4
supports_json_mode = true

[providers.llm.default]
type = "openai_chat"
base_url = "https://dashscope.aliyuncs.com/compatible-mode/v1"
model = "qwen3.8-flash"
api_key_ref = "env:DASHSCOPE_API_KEY"
timeout_s = 180
max_concurrency = 2
temperature = 0.2
supports_json_mode = true

# ---------- 选择与降级 ----------
[selection]
asr = "asr.xiaomi"
ocr = "ocr.aliyun"
vlm = "vlm.default"
llm = "llm.default"

[fallback]
asr = ["asr.local"]
ocr = ["ocr.local", "vlm.default"]
llm = []

# ---------- 计费 ----------
[pricing."asr.xiaomi"]
unit = "audio_second"
price = 0.00018

[pricing."asr.aliyun"]
unit = "audio_second"
price = 0.00022

[pricing."ocr.aliyun"]
unit = "image"
price = 0.0015

[pricing."vlm.default"]
unit = "image"
price = 0.002

[pricing."llm.default"]
unit = "1k_token"
input_price = 0.002
output_price = 0.006
```

### 3.3 密钥引用

`api_key_ref` 支持三种：

| 形式 | 示例 | 说明 |
|---|---|---|
| `env:NAME` | `env:DASHSCOPE_API_KEY` | 从环境变量读；适合 CI |
| `keyring:service/user` | `keyring:densify/xiaomi-asr` | macOS Keychain / Linux Secret Service；推荐 |
| `file:/abs/path` | `file:~/.densify/secrets/xiaomi` | 文件必须 0600；仅兼容用 |

禁止：

- 在 TOML 中写明文 `api_key`；
- 把密钥写进 `project.json` / SQLite / 日志；
- 在错误信息中回显完整 key（只显示后 4 位）。

### 3.4 本地模型服务（推荐）

本地 ASR / OCR / 人脸服务由 `docs/12` 的 `modelctl` 管理，统一暴露 `infer_json`：

```toml
[providers.asr.local_service]
type = "infer_json"
base_url = "http://127.0.0.1:9101"
model_id = "local-asr"
timeout_s = 900
max_concurrency = 1

[providers.ocr.local_service]
type = "infer_json"
base_url = "http://127.0.0.1:9102"
model_id = "local-ocr"
timeout_s = 60
max_concurrency = 4

[providers.face.local_service]
type = "infer_json"
base_url = "http://127.0.0.1:9103"
model_id = "local-face"
timeout_s = 60
max_concurrency = 4

[selection]
asr = "asr.local_service"
ocr = "ocr.local_service"
face = "face.local_service"
vlm = "vlm.default"
llm = "llm.default"
```

说明：

- `infer_json` 是主动调用，不做注册/心跳；服务未启动时由 `providers test` 或 run 启动检查显式报错。
- `face` 只用于选图/裁剪保护，不做身份库；`TASKS` 已加入 `face`。
- 本地服务不可用时，ASR/OCR 可切 `fallback`；VLM/LLM 仍走 `qwen3.8-flash`。

## 4. Provider 接口

所有接口异步（`async`）；ffmpeg 等阻塞操作在线程池执行。

### 4.1 通用

```python
class Provider(Protocol):
    name: str
    task: Literal["asr", "ocr", "vlm", "llm"]
    capability: ProviderCapability

@dataclass(frozen=True)
class ProviderCapability:
    languages: tuple[str, ...] = ("zh", "en")
    max_input_seconds: int | None = None
    supports_json_mode: bool = False
    supports_word_timestamps: bool = False
```

### 4.2 ASR

```python
@dataclass
class AsrSegment:
    start_ms: int
    end_ms: int
    text: str
    confidence: float | None = None
    words: list[WordTiming] | None = None

class AsrProvider(Protocol):
    async def transcribe(
        self,
        audio_path: Path,
        *,
        language: str,
        progress: Callable[[float], None] | None = None,
    ) -> list[AsrSegment]: ...
```

约束：

- 返回按 `start_ms` 升序；不得有重叠超过 100ms 的段；
- 不支持词级时间时 `words=None`；
- 长音频切块由**调用方**（pipeline）做，provider 只处理单块；这样各厂商限制不影响上层。

### 4.3 OCR

```python
@dataclass
class OcrBlock:
    text: str
    bbox: tuple[float, float, float, float]  # 归一化 x,y,w,h
    confidence: float | None
    kind: Literal["subtitle", "screen_text", "title"]

class OcrProvider(Protocol):
    async def recognize(
        self,
        image: bytes,
        *,
        mode: Literal["subtitle", "screen"],
        hints: dict | None = None,
    ) -> list[OcrBlock]: ...
```

### 4.4 VLM

```python
@dataclass
class VisionContext:
    pts_ms: int
    scene_index: int
    prev_description: str | None
    prompt_version: str

class VlmProvider(Protocol):
    async def observe(self, image: bytes, *, context: VisionContext) -> VisionObservation: ...
```

`VisionObservation` 对应 `05-处理管线.md` §5.3 的 JSON；provider 负责拿到模型原始输出，**schema 校验与修复重试由上层统一做**（避免每家实现重复）。

### 4.5 LLM

```python
class LlmProvider(Protocol):
    async def complete_json(
        self,
        *,
        system: str,
        user: str,
        schema: type[BaseModel],
        temperature: float = 0.2,
    ) -> BaseModel: ...
```

实现要求：

- 优先使用 `response_format={"type":"json_object"}`（若 `supports_json_mode`）；
- 解析失败：把校验错误与原始输出回传模型，要求修复一次；仍失败则抛 `SCHEMA_INVALID`；
- 记录 `usage.prompt_tokens/completion_tokens`（若返回）；没有则按字符数估算并标记 `estimated=true`。

### 4.6 人脸

```python
@dataclass(frozen=True)
class FaceDetection:
    bbox: tuple[float, float, float, float]  # 归一化 x,y,w,h
    score: float
    landmarks: list[tuple[float, float]] | None = None  # 归一化 5 点
    feature: list[float] | None = None                  # 可选，L2 归一化

class FaceProvider(Protocol):
    async def detect(
        self,
        image: bytes,
        *,
        hints: dict[str, object] | None = None,
    ) -> list[FaceDetection]: ...
```

用途仅限：选图时优先清晰人脸、裁剪时保护人脸、可选隐私打码。**不建身份注册库**，`feature` 默认不落库。

## 5. 各厂商落地要点

### 5.1 阿里 ASR（两条路，按场景选）

先明确：**NLS 与 DashScope 都是 ASR**，区别是接入方式，不是两种识别能力。

**A. `aliyun_nls`（推荐用于本地文件）**

- 智能语音交互的**实时语音识别** WebSocket：本地读 WAV，按 100–200ms 帧推流；不需要把视频/音频上传到 OSS。
- 需要：`app_key`、访问凭证（AK/SK 或临时 token）、region。
- 返回句级时间；适合长音频分块推流。
- 约束：并发连接数按账号配额；断线需重连并从最后时间点续传。

**B. `aliyun_dashscope`（文件转写）**

- Paraformer 录音文件识别：通常要求**公网可访问的 URL**（或先上传 OSS）。
- 与「视频不离开本机」原则冲突；仅当用户显式接受上传音频时启用。
- 配置项：`base_url`、`model`、`api_key_ref`、`poll_interval_s`。
- 文档中标注「需要公网 URL / OSS，默认不启用」。

实现建议：V1 只实现 `aliyun_nls`；`aliyun_dashscope` 保留 type 与配置位，M2 后按实际账号权限决定。

### 5.2 小米推理服务（`openai_audio`）

- 按 **OpenAI Audio Transcriptions 兼容**处理：`POST {base_url}/audio/transcriptions`，multipart 上传 `file` + `model` + `language` + `response_format=verbose_json`。
- 若实际协议不同，只改 `providers/asr/openai_audio.py` 的请求构造，不影响 pipeline。
- 先用 10s 合成音频做连通性测试，确认：
  1. 返回是否含 `segments`/`words` 时间；
  2. 最大文件时长；
  3. 是否支持 `language=zh`；
  4. 计费单位（秒/分钟）。
- 配置里 `supports_word_timestamps` 按实测填，不假设。

**默认选择**：小米（OpenAI 兼容）与阿里 NLS 二选一；配置示例默认小米，阿里 NLS 作为可选/备选。本地 faster-whisper 作为离线 fallback。

### 5.3 本地 faster-whisper

- 可选依赖 `local-asr`；模型首次下载到 `~/.densify/models/`。
- `device=auto`：Apple Silicon 用 `mps`（若可用），否则 CPU；`compute_type=int8`。
- 优点：完全离线；缺点：长视频慢。用于敏感素材或网络不可用时的 fallback。
- 输出词级时间（`word_timestamps=True`）。

### 5.4 阿里 OCR（`aliyun_ocr`）

- 通用识别接口：`POST` 图片（base64 或二进制）→ 文本块 + 坐标 + 置信度。
- 需要 AccessKey/临时凭证；建议用 RAM 子账号，仅授予 OCR 权限。
- 限制：单图大小/分辨率；调用 QPS。上层按 `max_concurrency` 限流。
- 字幕带模式先裁剪再调用，减少像素与费用。

### 5.5 PaddleOCR（本地）

- 可选依赖 `local-ocr`；首次运行下载模型。
- 适合离线/大批量；CPU 可跑，GPU 更快。
- 返回 bbox 需归一化到 0–1，统一 DTO。

### 5.6 VLM / LLM（`openai_chat`）

- 兼容 OpenAI Chat Completions；图片用 `image_url` + base64 data URL。
- 默认模型：`qwen3.8-flash`（VLM/LLM 同模型；旧项目已验证其多模态与 JSON 能力）。
- 不同厂商对 `response_format` 支持不一：配置 `supports_json_mode=false` 时，用「只输出 JSON」+ 解析修复。
- 超时建议：VLM 120s、LLM 180s；末级合并/长文写作实测可能 50s+，不要用 60s 默认值。
- 温度：事实抽取/写作 0.2；标题候选 0.7；风格画像 0.3。

### 5.7 本地模型服务（`infer_json`）

- 由 `docs/12` 的 `modelctl` 拉起，默认端口：ASR 9101、OCR 9102、人脸 9103。
- 统一接口：`POST /infer`（`task` + `input_base64` + `params` → `outputs`）、`GET /health`。
- 不做注册/心跳；Densify 通过配置的 `base_url` 直接调用。
- 服务端返回**像素 bbox / 秒时间**（对齐旧契约）；Densify provider 转成归一化 bbox / 毫秒。
- 模型与依赖隔离：每个服务独立 venv，避免 torch/onnxruntime 冲突。

## 6. 重试、限流、熔断

### 6.1 错误分类

| 类别 | HTTP/异常 | 处理 |
|---|---|---|
| 鉴权 | 401/403 | 不重试；暂停 run；提示检查 key/权限 |
| 配额/欠费 | 402/403（余额） | 不重试；暂停；提示充值/换 provider |
| 限流 | 429 | 重试；优先读 `Retry-After`；指数退避 1s/4s/10s |
| 服务端 | 500/502/503/504 | 重试 2 次；仍失败则 fallback |
| 超时 | `httpx.TimeoutException` | 重试 1 次（长任务可 2 次）；仍失败 fallback |
| 网络 | DNS/连接失败 | 重试 2 次；仍失败暂停（可能是断网） |
| 内容 | 400（格式/长度） | 不重试；记录请求摘要；修参数或切块 |
| 解析 | JSON/schema 失败 | 修复重试 1 次；仍失败标记该条 |

### 6.2 限流

- 每 provider 一个 `asyncio.Semaphore(max_concurrency)`；
- 可选令牌桶（`rate_per_minute`）；
- 429 时全局暂停该 provider 5–30s，避免雪崩。

### 6.3 熔断

- 连续 5 次 5xx/超时 → 该 provider 打开熔断 60s；
- 熔断期间直接走 fallback；无 fallback 则暂停 run；
- 半开：60s 后放 1 个请求试探。

## 7. 计费

### 7.1 单位

| task | 单位 | 来源 |
|---|---|---|
| ASR | `audio_second` | 音频时长（切块后累计） |
| OCR | `image` | 调用图片数 |
| VLM | `image` | 调用帧数 |
| LLM | `1k_token` | usage 或字符估算 |

### 7.2 记录

每次调用写 `provider_calls`：

- `input_units/output_units/unit/cost_cny`；
- `cache_hit=0/1`（缓存命中不计费）；
- `latency_ms/status/error_code`；
- `request_hash` 便于去重审计。

### 7.3 预算

- 运行前：`plan.estimated.cost_cny`；
- 运行中：每完成一次调用累加 `actual_cost_cny`；
- 超过 `budget_cny`：`paused`，不取消；用户可提高预算后 `resume`；
- 超过 120% 硬上限：强制暂停，需显式 `--allow-over-budget` 才能继续。

## 8. 连接测试

CLI：

```bash
densify providers list
densify providers test asr.xiaomi --audio tests/fixtures/hello_10s.wav
densify providers test ocr.aliyun --image tests/fixtures/text_card.png
densify providers test vlm.default --image tests/fixtures/frame.jpg
densify providers test llm.default --prompt "输出 {\"ok\":true}"
```

输出：

```
provider: asr.xiaomi (openai_audio)
endpoint: https://.../v1
model: whisper-large-v3
latency: 1.8s
result: ok, 2 segments, language=zh, word_timestamps=true
cost_estimate: ¥0.003
```

失败时输出归一化错误码与建议（检查 key / 余额 / 网络 / 模型名）。

## 9. 隐私矩阵

| Provider | 发送的数据 | 不发送 |
|---|---|---|
| ASR | 抽取后的 WAV（16k mono） | 视频画面、原始文件 |
| OCR | 裁剪后的帧图（字幕带/关键帧） | 音频、完整视频 |
| VLM | 缩放后的帧图（长边 1280） | 音频、完整视频 |
| LLM | 事实/提纲/正文文本 | 视频、音频、原始帧 |

UI 在 run 开始前展示该矩阵的实际配置（例如「ASR: 阿里（上海）」「VLM: 本地 vLLM」），用户确认后才开始。

## 10. 配置校验

启动时用 Pydantic 校验：

- `selection` 指向的 provider 必须存在；
- `type` 必须是已实现类型；
- `api_key_ref` 可解析（值可以延迟到首次调用，但 ref 格式必须合法）；
- `fallback` 链不得包含自己；
- `pricing` 单位必须匹配 task；
- `allowed_roots` 必须是绝对路径或 `~` 开头。

错误信息带字段路径：

```
config error: providers.asr.xiaomi.api_key_ref
  keyring entry "densify/xiaomi-asr" not found
  hint: densify secrets set densify/xiaomi-asr
```

## 11. 新增一个 Provider 的步骤

1. 在 `src/densify/providers/<task>/<type>.py` 实现 Protocol；
2. 在 `providers/factory.py` 注册 `type`；
3. 在本文档 §2 表格与 §5 增加说明；
4. 加单元测试（mock HTTP，不打真实网络）；
5. 加一个 `providers test` 的 fixture；
6. 不改 pipeline、不改数据库。
