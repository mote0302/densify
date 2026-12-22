import { useEffect, useMemo, useState } from "react";

type Project = { id: string; name: string; root_path: string; created_at?: string };
type ModelInfo = {
  status: string;
  model_loaded?: boolean;
  model_id?: string;
  model_version?: string;
  model?: string;
  error?: string | null;
};
type Frame = { index: number; pts_ms: number; path: string; width: number; height: number };
type Vision = { index: number; pts_ms: number; description: string; subjects?: string[] };
type OcrItem = { index: number; pts_ms: number; blocks: { text: string }[] };
type Section = { heading: string; paragraphs: string[]; image_frame_indices: number[] };
type Article = { title?: string; dek?: string; sections?: Section[]; markdown?: string; html?: string };
type Run = {
  id: string;
  project_id: string;
  source_path: string;
  status: string;
  stage: string;
  progress: number;
  message: string;
  info: { duration_ms?: number; width?: number; height?: number; fps?: number; has_audio?: boolean };
  frames: Frame[];
  transcript: { start_ms: number; end_ms: number; text: string }[];
  ocr: OcrItem[];
  faces?: { index: number; pts_ms: number; detections: { bbox: number[]; score: number }[] }[];
  vision: Vision[];
  article: Article;
  images: { path: string; caption?: string; frame_index?: number }[];
  warnings: string[];
  error?: string | null;
};
type Entry = { name: string; path: string; kind: "dir" | "video" | "doc"; size?: number };

const DEFAULT_ROOT = "";

async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...init,
  });
  const text = await response.text();
  let body: unknown = null;
  try {
    body = text ? JSON.parse(text) : null;
  } catch {
    body = text;
  }
  if (!response.ok) {
    const message =
      body && typeof body === "object" && "detail" in body
        ? JSON.stringify((body as { detail: unknown }).detail)
        : String(body);
    throw new Error(message || `HTTP ${response.status}`);
  }
  return body as T;
}

function fmtTime(ms?: number): string {
  if (!ms || ms < 0) return "0:00";
  const total = Math.round(ms / 1000);
  const m = Math.floor(total / 60);
  const s = total % 60;
  return `${m}:${String(s).padStart(2, "0")}`;
}

function StatusDot({ status }: { status: string }) {
  const color =
    status === "ok" || status === "configured"
      ? "bg-emerald-400"
      : status === "down"
        ? "bg-red-400"
        : "bg-amber-400";
  return <span className={`inline-block h-2 w-2 rounded-full ${color}`} />;
}

function ModelBar({ models }: { models: Record<string, ModelInfo> }) {
  const labels: Record<string, string> = {
    asr: "ASR",
    ocr: "OCR",
    face: "Face",
    vlm: "VLM",
    llm: "LLM",
  };
  return (
    <div className="grid grid-cols-2 gap-2 md:grid-cols-5">
      {Object.entries(labels).map(([key, label]) => {
        const info = models[key];
        return (
          <div key={key} className="rounded-lg border border-neutral-800 bg-neutral-900/60 px-3 py-2">
            <div className="flex items-center gap-2 text-xs text-neutral-400">
              <StatusDot status={info?.status ?? "unknown"} />
              {label}
            </div>
            <div className="mt-1 truncate text-[11px] text-neutral-500">
              {info?.model_version || info?.model || info?.error || info?.status || "未检测"}
            </div>
          </div>
        );
      })}
    </div>
  );
}

function Browser({
  target,
  onClose,
  onPick,
}: {
  target: "source" | "style";
  onClose: () => void;
  onPick: (path: string) => void;
}) {
  const [path, setPath] = useState("");
  const [entries, setEntries] = useState<Entry[]>([]);
  const [error, setError] = useState<string | null>(null);

  async function load(next: string) {
    setError(null);
    try {
      const query = next ? `?path=${encodeURIComponent(next)}` : "";
      const data = await api<{ path: string; entries: Entry[] }>(`/api/v1/fs/list${query}`);
      setPath(data.path);
      setEntries(data.entries);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }

  useEffect(() => {
    void load(path);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const parent = useMemo(() => path.split("/").slice(0, -1).join("/") || "/", [path]);
  const visible = entries.filter((entry) =>
    target === "source" ? entry.kind !== "doc" : entry.kind !== "video",
  );

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4">
      <div className="flex max-h-[80vh] w-full max-w-2xl flex-col rounded-xl border border-neutral-700 bg-neutral-950 shadow-2xl">
        <div className="flex items-center justify-between border-b border-neutral-800 px-4 py-3">
          <div className="text-sm text-neutral-300">
            选择{target === "source" ? "视频" : "参考文章"}
          </div>
          <button className="text-neutral-500 hover:text-neutral-200" onClick={onClose}>
            关闭
          </button>
        </div>
        <div className="flex items-center gap-2 border-b border-neutral-800 px-4 py-2 text-xs text-neutral-400">
          <button className="rounded border border-neutral-700 px-2 py-1" onClick={() => void load(parent)}>
            上一级
          </button>
          <span className="truncate">{path}</span>
        </div>
        {error ? <div className="px-4 py-3 text-xs text-red-400">{error}</div> : null}
        <div className="min-h-0 flex-1 overflow-auto p-2">
          {visible.map((entry) => (
            <button
              key={entry.path}
              className="flex w-full items-center justify-between rounded px-3 py-2 text-left text-sm text-neutral-300 hover:bg-neutral-800"
              onClick={() => {
                if (entry.kind === "dir") {
                  void load(entry.path);
                } else {
                  onPick(entry.path);
                  onClose();
                }
              }}
            >
              <span className="truncate">
                {entry.kind === "dir" ? "📁 " : entry.kind === "video" ? "🎬 " : "📄 "}
                {entry.name}
              </span>
              {entry.size ? (
                <span className="ml-3 shrink-0 text-xs text-neutral-600">
                  {(entry.size / 1024 / 1024).toFixed(1)} MB
                </span>
              ) : null}
            </button>
          ))}
          {!visible.length && !error ? (
            <div className="p-3 text-xs text-neutral-600">此目录没有可选项</div>
          ) : null}
        </div>
      </div>
    </div>
  );
}

export default function App() {
  const [models, setModels] = useState<Record<string, ModelInfo>>({});
  const [projects, setProjects] = useState<Project[]>([]);
  const [projectId, setProjectId] = useState<string>("");
  const [newName, setNewName] = useState("我的第一个项目");
  const [newRoot, setNewRoot] = useState(DEFAULT_ROOT);
  const [showNew, setShowNew] = useState(false);
  const [sourcePath, setSourcePath] = useState("");
  const [stylePath, setStylePath] = useState("");
  const [targetChars, setTargetChars] = useState(1500);
  const [sampling, setSampling] = useState("fast");
  const [run, setRun] = useState<Run | null>(null);
  const [tab, setTab] = useState<"overview" | "timeline" | "article">("overview");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [browse, setBrowse] = useState<"source" | "style" | null>(null);
  const [exported, setExported] = useState("");

  const project = projects.find((item) => item.id === projectId) ?? null;

  async function refreshModels() {
    try {
      setModels(await api<Record<string, ModelInfo>>("/api/v1/models"));
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }

  async function refreshProjects() {
    try {
      const data = await api<{ items: Project[] }>("/api/v1/projects");
      setProjects(data.items);
      if (!projectId && data.items.length) setProjectId(data.items[0].id);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }

  useEffect(() => {
    void refreshModels();
    void refreshProjects();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    if (!projectId) return;
    let cancelled = false;
    void api<{ items: Run[] }>(`/api/v1/runs?project_id=${encodeURIComponent(projectId)}`)
      .then((data) => {
        if (!cancelled) {
          const latest = data.items[0] ?? null;
          setRun((current) => current ?? latest);
          if (latest?.status === "succeeded") setTab("article");
        }
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [projectId]);

  useEffect(() => {
    if (!run || (run.status !== "running" && run.status !== "queued")) return;
    const timer = window.setTimeout(async () => {
      try {
        const next = await api<Run>(`/api/v1/runs/${run.id}`);
        setRun(next);
        if (next.status === "succeeded") setTab("article");
      } catch (err) {
        setError(err instanceof Error ? err.message : String(err));
      }
    }, 2000);
    return () => window.clearTimeout(timer);
  }, [run]);

  async function createProject() {
    setBusy(true);
    setError(null);
    try {
      const created = await api<Project>("/api/v1/projects", {
        method: "POST",
        body: JSON.stringify({ name: newName, root_path: newRoot }),
      });
      await refreshProjects();
      setProjectId(created.id);
      setShowNew(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }

  async function startRun() {
    if (!project) {
      setError("先选择或创建项目");
      return;
    }
    setBusy(true);
    setError(null);
    setExported("");
    try {
      const created = await api<Run>("/api/v1/runs", {
        method: "POST",
        body: JSON.stringify({
          project_id: project.id,
          source_path: sourcePath,
          style_path: stylePath || null,
          target_chars: targetChars,
          sampling,
        }),
      });
      setRun(created);
      setTab("overview");
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }

  async function exportRun() {
    if (!run) return;
    setBusy(true);
    setError(null);
    try {
      const data = await api<{ output_dir: string }>(`/api/v1/runs/${run.id}/export`, { method: "POST" });
      setExported(data.output_dir);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }

  const visionByIndex = useMemo(() => {
    const map = new Map<number, Vision>();
    run?.vision.forEach((item) => map.set(item.index, item));
    return map;
  }, [run]);

  return (
    <div className="min-h-screen bg-neutral-950 text-neutral-200">
      <header className="border-b border-neutral-800 px-6 py-4">
        <div className="mx-auto flex max-w-7xl items-end justify-between">
          <div>
            <div className="text-xs uppercase tracking-[0.35em] text-neutral-500">Densify</div>
            <h1 className="text-2xl font-semibold">知识密度浓缩器</h1>
          </div>
          <div className="text-right text-xs text-neutral-500">
            本地视频 → 公众号图文 · 视频不复制、不上传
          </div>
        </div>
      </header>

      <main className="mx-auto grid max-w-7xl gap-4 px-4 py-4 lg:grid-cols-[260px_1fr]">
        <aside className="space-y-4">
          <section className="rounded-xl border border-neutral-800 bg-neutral-900/40 p-3">
            <div className="flex items-center justify-between text-xs text-neutral-400">
              <span>项目</span>
              <button className="text-emerald-400 hover:text-emerald-300" onClick={() => setShowNew((v) => !v)}>
                + 新建
              </button>
            </div>
            <div className="mt-2 space-y-1">
              {projects.map((item) => (
                <button
                  key={item.id}
                  className={`w-full rounded px-2 py-2 text-left text-sm ${
                    item.id === projectId ? "bg-neutral-800 text-neutral-100" : "text-neutral-400 hover:bg-neutral-900"
                  }`}
                  onClick={() => { setProjectId(item.id); setRun(null); }}
                >
                  <div className="truncate">{item.name}</div>
                  <div className="truncate text-[10px] text-neutral-600">{item.root_path}</div>
                </button>
              ))}
              {!projects.length ? <div className="px-2 py-2 text-xs text-neutral-600">还没有项目</div> : null}
            </div>
            {showNew ? (
              <div className="mt-3 space-y-2 border-t border-neutral-800 pt-3">
                <input
                  className="w-full rounded border border-neutral-700 bg-neutral-950 px-2 py-1 text-xs"
                  value={newName}
                  onChange={(event) => setNewName(event.target.value)}
                  placeholder="项目名"
                />
                <input
                  className="w-full rounded border border-neutral-700 bg-neutral-950 px-2 py-1 text-[11px]"
                  value={newRoot}
                  onChange={(event) => setNewRoot(event.target.value)}
                  placeholder="workspace 绝对路径"
                />
                <button
                  className="w-full rounded bg-emerald-600 px-2 py-1 text-xs text-white disabled:opacity-50"
                  disabled={busy}
                  onClick={() => void createProject()}
                >
                  创建项目
                </button>
              </div>
            ) : null}
          </section>
        </aside>

        <section className="min-w-0 space-y-4">
          <section className="rounded-xl border border-neutral-800 bg-neutral-900/40 p-3">
            <div className="mb-2 flex items-center justify-between text-xs text-neutral-400">
              <span>模型服务</span>
              <button className="text-neutral-500 hover:text-neutral-200" onClick={() => void refreshModels()}>
                刷新
              </button>
            </div>
            <ModelBar models={models} />
            <p className="mt-2 text-[10px] leading-relaxed text-neutral-600">
              当前状态来自配置 selection（本地 infer_json 或云端/进程内 provider）。
            </p>
          </section>

          {error ? (
            <div className="rounded-lg border border-red-900 bg-red-950/40 px-4 py-3 text-sm text-red-300">
              {error}
            </div>
          ) : null}

          <section className="rounded-xl border border-neutral-800 bg-neutral-900/40 p-4">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div>
                <h2 className="text-sm font-medium text-neutral-200">新建运行</h2>
                <p className="text-xs text-neutral-500">
                  {project ? `项目：${project.name}` : "先在左侧选择/创建项目"}
                </p>
              </div>
              <button
                className="rounded bg-emerald-600 px-4 py-2 text-sm font-medium text-white disabled:opacity-50"
                disabled={busy || !project || !sourcePath}
                onClick={() => void startRun()}
              >
                {busy ? "处理中…" : "开始处理"}
              </button>
            </div>

            <div className="mt-4 grid gap-3 md:grid-cols-2">
              <label className="space-y-1 text-xs text-neutral-400">
                <span>视频路径</span>
                <div className="flex gap-2">
                  <input
                    className="min-w-0 flex-1 rounded border border-neutral-700 bg-neutral-950 px-2 py-2 text-xs"
                    value={sourcePath}
                    onChange={(event) => setSourcePath(event.target.value)}
                    placeholder="选择或输入本地视频路径"
                  />
                  <button
                    className="rounded border border-neutral-700 px-3 text-xs text-neutral-300"
                    onClick={() => setBrowse("source")}
                  >
                    浏览
                  </button>
                </div>
              </label>
              <label className="space-y-1 text-xs text-neutral-400">
                <span>参考文章（可选，Markdown）</span>
                <div className="flex gap-2">
                  <input
                    className="min-w-0 flex-1 rounded border border-neutral-700 bg-neutral-950 px-2 py-2 text-xs"
                    value={stylePath}
                    onChange={(event) => setStylePath(event.target.value)}
                    placeholder="/path/to/style.md"
                  />
                  <button
                    className="rounded border border-neutral-700 px-3 text-xs text-neutral-300"
                    onClick={() => setBrowse("style")}
                  >
                    浏览
                  </button>
                </div>
              </label>
              <label className="space-y-1 text-xs text-neutral-400">
                <span>目标字数</span>
                <input
                  type="number"
                  className="w-full rounded border border-neutral-700 bg-neutral-950 px-2 py-2 text-xs"
                  value={targetChars}
                  min={500}
                  max={10000}
                  step={100}
                  onChange={(event) => setTargetChars(Number(event.target.value))}
                />
              </label>
              <label className="space-y-1 text-xs text-neutral-400">
                <span>采样档位</span>
                <select
                  className="w-full rounded border border-neutral-700 bg-neutral-950 px-2 py-2 text-xs"
                  value={sampling}
                  onChange={(event) => setSampling(event.target.value)}
                >
                  <option value="fast">fast（快，约 1 帧/5s）</option>
                  <option value="standard">standard（约 1 帧/3s）</option>
                  <option value="thorough">thorough（约 1 帧/2s）</option>
                </select>
              </label>
            </div>
          </section>

          {run ? (
            <section className="rounded-xl border border-neutral-800 bg-neutral-900/40">
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-neutral-800 px-4 py-3">
                <div className="flex items-center gap-3">
                  <span
                    className={`rounded-full px-2 py-0.5 text-[11px] ${
                      run.status === "succeeded"
                        ? "bg-emerald-900/60 text-emerald-300"
                        : run.status === "failed"
                          ? "bg-red-900/60 text-red-300"
                          : "bg-sky-900/60 text-sky-300"
                    }`}
                  >
                    {run.status}
                  </span>
                  <span className="text-xs text-neutral-500">
                    {run.stage} · {Math.round(run.progress * 100)}%
                  </span>
                  <span className="text-xs text-neutral-600">{run.message}</span>
                </div>
                <div className="flex gap-2">
                  {run.status === "succeeded" ? (
                    <>
                      <button
                        className="rounded border border-neutral-700 px-3 py-1 text-xs text-neutral-300"
                        onClick={() => void exportRun()}
                      >
                        重新导出
                      </button>
                      <button
                        className="rounded border border-neutral-700 px-3 py-1 text-xs text-neutral-300"
                        onClick={() =>
                          window.open(`/api/v1/runs/${run.id}/output/article.html`, "_blank")
                        }
                      >
                        打开 HTML
                      </button>
                    </>
                  ) : null}
                </div>
              </div>
              <div className="h-1 bg-neutral-800">
                <div className="h-1 bg-emerald-500 transition-all" style={{ width: `${run.progress * 100}%` }} />
              </div>

              <div className="flex gap-1 border-b border-neutral-800 px-4 pt-3 text-xs">
                {[
                  ["overview", "概览"],
                  ["timeline", `时间轴 (${run.frames.length})`],
                  ["article", "文章"],
                ].map(([key, label]) => (
                  <button
                    key={key}
                    className={`rounded-t px-3 py-2 ${
                      tab === key ? "bg-neutral-800 text-neutral-100" : "text-neutral-500 hover:text-neutral-300"
                    }`}
                    onClick={() => setTab(key as typeof tab)}
                  >
                    {label}
                  </button>
                ))}
              </div>

              <div className="p-4">
                {tab === "overview" ? (
                  <div className="space-y-4">
                    <div className="grid grid-cols-2 gap-3 text-xs md:grid-cols-4">
                      {[
                        ["时长", fmtTime(run.info.duration_ms)],
                        ["分辨率", run.info.width ? `${run.info.width}×${run.info.height}` : "—"],
                        ["抽帧", String(run.frames.length)],
                        ["转写段", String(run.transcript.length)],
                        ["OCR 帧", String(run.ocr.length)],
                        ["画面观察", String(run.vision.length)],
                        ["配图", String(run.images.length)],
                        ["音轨", run.info.has_audio === false ? "无" : "有"],
                      ].map(([label, value]) => (
                        <div key={label} className="rounded border border-neutral-800 bg-neutral-950/40 px-3 py-2">
                          <div className="text-[10px] text-neutral-600">{label}</div>
                          <div className="mt-1 text-sm text-neutral-200">{value}</div>
                        </div>
                      ))}
                    </div>
                    {run.warnings.length ? (
                      <div className="rounded border border-amber-900 bg-amber-950/20 p-3 text-xs text-amber-300">
                        {run.warnings.map((warning) => (
                          <div key={warning}>· {warning}</div>
                        ))}
                      </div>
                    ) : null}
                    {run.error ? (
                      <div className="whitespace-pre-wrap rounded border border-red-900 bg-red-950/20 p-3 text-xs text-red-300">
                        {run.error}
                      </div>
                    ) : null}
                    {exported ? (
                      <div className="text-xs text-neutral-500">
                        导出目录：<span className="font-mono text-neutral-300">{exported}</span>
                      </div>
                    ) : null}
                    <div className="text-xs text-neutral-600">
                      源文件：<span className="font-mono">{run.source_path}</span>
                    </div>
                  </div>
                ) : null}

                {tab === "timeline" ? (
                  <div className="max-h-[65vh] space-y-3 overflow-auto pr-1">
                    {run.frames.map((frame) => {
                      const vision = visionByIndex.get(frame.index);
                      const ocr = run.ocr.find((item) => item.index === frame.index);
                      const faces = (run.faces ?? []).find((item) => item.index === frame.index);
                      return (
                        <div key={frame.index} className="grid gap-3 rounded border border-neutral-800 p-2 md:grid-cols-[220px_1fr]">
                          <img
                            src={`/api/v1/runs/${run.id}/frames/${frame.index}`}
                            alt={`frame ${frame.index}`}
                            className="h-32 w-full rounded object-cover"
                            loading="lazy"
                          />
                          <div className="min-w-0 text-xs">
                            <div className="font-mono text-neutral-500">
                              F{frame.index} · {fmtTime(frame.pts_ms)}
                            </div>
                            <div className="mt-1 text-neutral-300">{vision?.description || "（无画面描述）"}</div>
                            {faces?.detections.length ? (
                              <div className="mt-1 text-[11px] text-violet-400/80">
                                人脸：{faces.detections.length} 个
                              </div>
                            ) : null}
                            {ocr?.blocks.length ? (
                              <div className="mt-1 text-[11px] text-sky-400/80">
                                文字：{ocr.blocks.map((block) => block.text).join(" / ")}
                              </div>
                            ) : null}
                          </div>
                        </div>
                      );
                    })}
                  </div>
                ) : null}

                {tab === "article" ? (
                  run.article.title ? (
                    <article className="space-y-5">
                      <header>
                        <h2 className="text-xl font-semibold text-neutral-100">{run.article.title}</h2>
                        {run.article.dek ? (
                          <p className="mt-2 border-l-2 border-emerald-600 pl-3 text-sm text-neutral-400">
                            {run.article.dek}
                          </p>
                        ) : null}
                      </header>
                      {run.article.sections?.map((section, index) => (
                        <section key={`${section.heading}-${index}`} className="space-y-2">
                          <h3 className="text-base font-medium text-neutral-200">{section.heading}</h3>
                          {section.paragraphs.map((paragraph, pIndex) => (
                            <p key={pIndex} className="text-sm leading-7 text-neutral-300">
                              {paragraph}
                            </p>
                          ))}
                        </section>
                      ))}
                      {run.images.length ? (
                        <div className="grid grid-cols-2 gap-3 border-t border-neutral-800 pt-4">
                          {run.images.map((image) => (
                            <figure key={image.path}>
                              <img
                                src={`/api/v1/runs/${run.id}/output/${image.path}`}
                                alt={image.caption || ""}
                                className="w-full rounded"
                              />
                              <figcaption className="mt-1 text-center text-[11px] text-neutral-500">
                                {image.caption}
                              </figcaption>
                            </figure>
                          ))}
                        </div>
                      ) : null}
                    </article>
                  ) : (
                    <div className="text-sm text-neutral-500">文章尚未生成。</div>
                  )
                ) : null}
              </div>
            </section>
          ) : null}
        </section>
      </main>

      {browse ? (
        <Browser
          target={browse}
          onClose={() => setBrowse(null)}
          onPick={(picked) => (browse === "source" ? setSourcePath(picked) : setStylePath(picked))}
        />
      ) : null}
    </div>
  );
}
