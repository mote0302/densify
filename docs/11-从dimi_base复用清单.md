# 11 · 从 dimi_base 复用清单

> 源项目：`<legacy-project-dir>`（历史多模态参考项目，下称 dimi_base）。
> 目的：把已验证的能力搬过来，把不需要的复杂度留在原地。
> 结论：**抽帧/音频/时间轴/分层汇总/检查工具**值得移植；**多租户/人脸/关联/向量/注册制**全部不复用。

## 1. 能力矩阵

| 能力 | dimi_base 位置 | 结论 | Densify 落点 | 说明 |
|---|---|---|---|---|
| 视频探测 | `src/dimi_base/adapters/frames.py:59-93` | **改造复用** | `media/probe.py` | 增加字幕轨、旋转、HDR、音轨详情 |
| 抽帧 + 真实 PTS | `frames.py:96-242` | **直接移植** | `media/frames.py` | 改为路径输入；保留 select/vfr/frame_pts |
| 全帧 PTS 探测 | `frames.py:115-150` | **直接移植** | `media/probe.py` | `-show_packets` + 排序；异常回退 |
| 音频抽取 | `frames.py:299-312` | **直接移植** | `media/audio.py` | 路径输入；16k mono |
| JPEG 尺寸解析 | `frames.py:248-267` | 可选 | `media/images.py` | 也可用 Pillow |
| 统一时间轴 | `adapters/knowledge_pipeline.py:17-22` | **改造复用** | `fusion/timeline.py` | 增加事件类型、字幕/ASR 去重 |
| 时间窗分块 | `knowledge_pipeline.py:37-52` | **直接移植** | `fusion/chunking.py` | 场景/字数双约束 |
| 分层 refine | `knowledge_pipeline.py:55-119` | **改造复用** | `writer/context.py` | 保留「分块→摘要→树形合并」；用途改为全局上下文，不直接成文 |
| 逐帧 VLM 循环 | `adapters/pipeline.py:116-131` | **改造复用** | `pipeline/stages/vision.py` | JSON 输出、并发、缓存、质量门 |
| VLM prompt 形态 | `adapters/real_models.py:324-343` | **改造复用** | `prompts/vision/v1.md` | 从「自然语言描述」改为「JSON 观察」 |
| ASR 段落落库 | `pipeline.py:100-114` | **改造复用** | `pipeline/stages/transcribe.py` | 接 provider；增加词级时间/置信度 |
| Job 阶段推进 | `adapters/job_runner.py:19-86` | **改造复用** | `pipeline/orchestrator.py` | 增加断点、取消、预算、重试 |
| 检查工具 | `tools/inspect_video_artifacts.py` | **改造复用** | `tools/inspect.py` + UI | frames/dump/report → 内置 `densify inspect` |
| OpenAI 兼容客户端 | `adapters/real_models.py:201-232` | **替换** | `providers/llm/openai_chat.py` | urllib → httpx async；加 JSON schema |
| 内置模型配置 | `adapters/model_service.py:251-286` | **改造** | `providers/factory.py` | 保留「配置注册」思路，删除目录/心跳 |
| Mock/Dev providers | `adapters/mock_models.py`、`dev_providers.py` | **保留思路** | `tests/fakes/` | 仅测试用，不进生产 |
| 合成视频测试 | `tests/test_video_system.py:302-330` | **直接移植** | `tests/test_frames.py` | VFR/CFR/去重/scale |
| 多租户 | `tenancy.py`、Postgres RLS | **不复用** | — | 单机单用户 |
| 人脸/未知簇 | `face_identity.py` | **不复用** | — | 不搬身份库；Densify 只用 YuNet 做检测/关键点，用于选图与裁剪 |
| 关联/事件 | `association*.py` | **不复用** | — | 单篇成稿不需要 |
| 向量检索 | `vectors.py`、`real_models.py` 嵌入 | **不复用（V1）** | — | 配图相关性用字符相似度；后续可加 embedding |
| 服务注册/心跳 | `model_service.py` 注册部分 | **明确废弃** | — | 与主动调用制冲突 |
| PostgreSQL | `postgres.py`、`storage/` | **不复用** | SQLite | 本地工具 |
| 开发 HTTP 壳 | `http.py` | **不复用** | FastAPI | 新项目直接 FastAPI |
| 前端控制台 | `frontend/` | **不复用** | `web/` | 交互目标不同 |

## 2. 抽帧：必须保留的四个行为

源实现 `frames.py:191-242` 是踩过坑的，移植时不要「优化」掉：

### 2.1 用 `select`，不用 `fps=`

```bash
-vf "select='isnan(prev_selected_t)+gte(t-prev_selected_t,1)'"
```

原因：`fps=` 会把输出时间戳**重写为均匀网格**，VFR 素材的真实 PTS 丢失（实测）。

### 2.2 必须加 `-fps_mode vfr`

```bash
-fps_mode vfr
```

原因：`select` 后的帧流帧率是 `0/0`，image2 默认 `fps_mode auto`（CFR）会把稀疏帧流复制约 **25 倍**。表现为：

- 抽出的「N 张」其实是前几帧的字节级复制品；
- 耗时异常短（全片 4K 只花 7 秒）；
- 相邻文件 md5 相同。

### 2.3 加 `-frame_pts 1`

```bash
-frame_pts 1
```

文件名数字是**实际选中帧的 PTS**（输出时基单位）。用「模拟采样点 ÷ 数字」的中位比值定倍率（源实现 `_pts_scale`，`frames.py:176-188`）。

注意：**没有 vfr 时，`-frame_pts` 只是复制序列编号，不能当时间用**。

### 2.4 PTS 探测用 `-show_packets`

```bash
ffprobe -v error -select_streams v -show_entries packet=pts_time -of csv=p=0 <file>
```

- `-show_frames` 对 4K HEVC 全片要解码，实测 > 150s，曾把 600s 超时的 job 打挂；
- packet 级全片 **0.3s**，排序后与 frame 级逐值等价（VFR 150 帧、4K HEVC 20s 602 帧均验证）；
- 探测异常必须返回空并回退采样网格，**不得让 job 失败**。

## 3. 时间轴与分层汇总：保留结构，换用途

### 3.1 可直接用的部分

- `build_timeline`：按 `pts_seconds` 排序（新项目改 `start_ms`）。
- `chunk_timeline`：按时间窗 + 行数预算分块。
- `HierarchicalRefiner.media_brief`：两两折叠的树形合并，避免 context 溢出。

### 3.2 需要改的部分

| 原点 | 新用途 |
|---|---|
| scene brief（30s 摘要） | 作为 `context_summary`，辅助提纲，不直接发布 |
| media brief（整片摘要） | 作为提纲的全局上下文；不是最终文章 |
| LLM prompt「总结时间线」 | 改为「抽取原子事实 + 证据」 |
| 树形 merge | 保留给「全局事实压缩/主题归纳」，不作为成稿 |

原因：dimi_base 的 refine 输出是**摘要**；Densify 需要**可引用的事实**与**有风格的成文**。两者不能直接复用 prompt，但可以复用分块与合并的骨架。

## 4. 任务阶段：从「一次跑完」到「可恢复」

源 `job_runner.py` 的问题：

- `drain()` 同步消费，无断点；
- stage 状态在内存；
- 失败只记录字符串，无错误码；
- 无预算/取消。

Densify 改造：

- `stage_states` 落 SQLite；每 stage 产物路径 + sha256；
- `start/from_stage` 支持选择性重跑；
- `cancel_requested` 与 `budget` 检查点在每次 provider 调用前；
- 错误归一化为 `error_code`（见 `07-API契约.md` §5）。

## 5. VLM：保留「逐帧 + 上下文」，改输出

源 `pipeline.py:116-131` 的循环形态可保留：

```python
prev_luma = None
for frame in frames:
    output = models.infer_task("vlm", payload=frame.jpeg_bytes,
                               params={"pts_seconds": ..., "frame_index": ..., "prev_luma": prev_luma})
    prev_luma = output.get("mean_luma")
    annotations.append(...)
```

Densify 改为：

- 输入是帧路径（或 bytes），并发 4；
- `prev_description` 而不是 `prev_luma`；
- 输出 JSON schema（description/subjects/actions/objects/visible_text/quality/importance）；
- 质量门在调用前（黑场/模糊/近重复）；
- 缓存键含 `context_hash`。

## 6. 不要移植的东西（及原因）

| 模块 | 原因 |
|---|---|
| `face_identity.py` / 未知簇 | 写文章不需要人物身份库；增加模型与隐私负担 |
| `association*.py` / 事件图 | 单篇成稿不需要跨媒体关联 |
| `vectors.py` / 四类 collection | V1 不做检索；配图相关性用轻量文本相似度 |
| `tenancy.py` / RLS / `X-Tenant-ID` | 单机单用户 |
| `postgres.py` / `storage/` | SQLite 足够；避免用户装数据库 |
| `model_service.py` 注册/心跳/TTL | 与主动调用制冲突 |
| `http.py` 开发壳 | 直接用 FastAPI |
| `frontend/` 控制台 | 交互目标不同（时间轴/编辑/导出） |
| `mock_models.py` 全量 mock | 只保留测试所需 fake；不要在生产注册 |

## 7. 移植测试清单

从 `tests/test_video_system.py` 搬以下用例（改名/改路径）：

| 源测试 | 新测试 | 验证 |
|---|---|---|
| `test_cfr_sampling_matches_presentation_grid` | `test_cfr_sampling_grid` | CFR 素材采样点 = 0,1,2,… |
| `test_vfr_sampling_uses_real_frame_pts` | `test_vfr_sampling_real_pts` | VFR 采样点非均匀、与 ffmpeg 一致 |
| `test_sampled_frames_are_not_duplicated` | `test_frames_not_duplicated` | 相邻帧字节不同；复制品检测 |
| `test_pts_scale_from_frame_pts_numbers` | `test_pts_scale` | 文件名数字→秒的倍率 |
| `test_probe_reads_real_metadata` | `test_probe_metadata` | 时长/分辨率/帧率/音轨 |

新增测试：

- `test_no_source_copy`：workspace 内无视频副本；
- `test_subtitle_extraction`：srt 时间/文本；
- `test_asr_provider_fake`：fake provider 返回段落 → timeline；
- `test_budget_pause`：估算超预算 → paused；
- `test_resume_from_stage`：kill 后重跑不重复调用；
- `test_wechat_html_inline_only`：无 script/iframe/class；
- `test_fact_evidence_validator`：未知 evidence id 被拒。

## 8. 复用时的环境坑（原项目实测）

| 坑 | 现象 | 处理 |
|---|---|---|
| `fps=` 重写时间戳 | VFR 采样点变均匀 | 用 `select` |
| select + 默认 CFR | 帧被复制 ~25×；耗时异常短 | `-fps_mode vfr` |
| `-frame_pts` 无 vfr | 文件名是序号 | 必须与 vfr 同用 |
| `-show_frames` 全片 | 4K HEVC >600s，job 超时 | `-show_packets` |
| `showinfo` + JPEG 输出 | 日志只打前几帧 | 用 `-f null -` 分析 |
| macOS 无 `timeout` | 命令不存在 | Python `subprocess(timeout=)` |
| LLM 末级合并慢 | 实测 52.7s | 超时 ≥120s |
| 4K 帧 VLM 慢 | 单次 5–28s | 超时 ≥120s；并发 4 |
| 能量 VAD 连续音频 | 0 段 | 阈值压到峰值 −6dB 以下 |
| cv2 5.0 移除 CascadeClassifier | 旧人脸代码不可用 | 新项目只用 pHash/清晰度，不需要 Cascade |

## 9. 代码搬迁的具体做法

1. **不复制整个文件**，只搬函数与测试；避免带入 `tenant_id`、`Annotation` 等旧领域对象。
2. 新项目定义自己的 DTO（`Frame`, `TranscriptSegment`, `OcrBlock`, `VisionObservation`, `TimelineEvent`, `Fact`），旧对象只作参考。
3. 抽帧函数签名改为：

```python
def extract_frames(path: Path, plan: SamplingPlan, out_dir: Path) -> list[Frame]: ...
```

不再接受 `bytes`，不再写临时 `.bin`（旧实现为避免上传路径问题才拷贝；本地文件不需要）。

4. 错误处理：旧代码 `subprocess.run(..., check=True)` 会抛异常；新项目捕获并归一化为 `MEDIA_DECODE_FAILED`，保留 stderr 摘要。
5. 日志：旧代码用 `capture_output=True` 丢弃 stderr；新项目把 stderr 写 `logs/ffmpeg-<stage>.log`，便于排查。

## 10. 复用收益与代价（结论）

**收益**：

- 抽帧正确性（VFR/CFR/PTS）已经过真实 4K 素材验证，省去 1–2 天踩坑；
- 时间轴/分块/树形合并的骨架可直接用；
- 检查工具与合成测试能快速建立回归；
- OpenAI 兼容客户端与配置思路可复用。

**代价**：

- 旧代码耦合 `Annotation`/`tenant_id`/`ModelServiceDirectory`，需要改签名与 DTO；
- 旧 prompt 面向「摘要」，新项目要重写为「事实/写作」；
- 旧 job 无断点，需要重写 orchestrator。

**结论**：移植「媒体层 + 时间轴骨架 + 检查工具」，重写「Provider 层 + 事实/写作层 + 任务层」。不要试图整体搬迁 dimi_base。
