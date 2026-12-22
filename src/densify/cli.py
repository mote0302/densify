"""Densify 命令行入口。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import typer

from densify import __version__
from densify.core.config import TASKS, Config, load_config
from densify.core.errors import DensifyError
from densify.pipeline.runner import SAMPLING, RunManager, RunState
from densify.providers.factory import known_types
from densify.providers.testing import test_provider
from densify.writer.style_fetch import is_url

app = typer.Typer(
    help="Densify · 把本地长视频浓缩成可发布的微信公众号图文。",
    no_args_is_help=True,
    add_completion=False,
)
providers_app = typer.Typer(help="Provider 清单与连接测试。", no_args_is_help=True)
app.add_typer(providers_app, name="providers")


def _load(config: Path | None, *, project_root: Path | None = None) -> Config:
    try:
        # CLI 默认以当前目录（或 workspace）为项目根，读取其 densify.toml；--config 覆盖全局配置。
        return load_config(project_root or Path.cwd(), global_path=config)
    except DensifyError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc


@app.command()
def version() -> None:
    """打印版本号。"""
    typer.echo(__version__)


@app.command()
def serve(
    host: str = typer.Option("127.0.0.1", help="监听地址，只允许本地。"),
    port: int = typer.Option(8787, help="监听端口，占用时递增。"),
    reload: bool = typer.Option(False, "--reload", help="开发模式热重载。"),
) -> None:
    """启动本地 API 与 Web 调试页。"""
    if host not in {"127.0.0.1", "localhost", "::1"}:
        typer.echo("拒绝绑定非本地地址：Densify 只允许本机访问。", err=True)
        raise typer.Exit(2)

    import uvicorn

    uvicorn.run("densify.api.app:app", host=host, port=port, reload=reload)


@app.command()
def run(
    video: Path = typer.Argument(..., exists=True, file_okay=True, dir_okay=False, help="本地视频文件路径。"),
    out: Path = typer.Option(..., "--out", help="workspace 输出根目录。"),
    style: str | None = typer.Option(None, "--style", help="可选参考文章（本地 .md/.txt 或 http/https 链接）。"),
    brief: str | None = typer.Option(
        None,
        "--brief",
        help="可选补充说明（视频背景、要点或章节；支持直接填文本或 .md/.txt 文件路径）。",
    ),
    preset: str = typer.Option(
        "auto",
        "--preset",
        help="默认文风预设：auto / travel_story / vlog_lively / wechat_essay / tech_deep。",
    ),
    sampling: str = typer.Option("standard", "--sampling", help="采样档位：fast / standard / thorough。"),
    length: int = typer.Option(2000, "--length", min=500, max=10000, help="目标字数。"),
    until: str | None = typer.Option(None, "--until", help="执行到指定 stage 停止（如 frames/transcribe/export）。"),
    from_stage: str | None = typer.Option(None, "--from", help="从指定 stage 续跑。"),
    run_id: str | None = typer.Option(None, "--run-id", help="续跑已有 run ID。"),
    config: Path | None = typer.Option(None, "--config", help="全局配置文件路径。"),
) -> None:
    """直接对本地视频运行分析与导出管线。"""
    if sampling not in SAMPLING:
        typer.echo(f"不支持的采样档位：{sampling}（可选：{', '.join(SAMPLING)}）", err=True)
        raise typer.Exit(2)

    style_url: str | None = None
    style_path: Path | None = None
    if style and style.strip():
        if is_url(style):
            style_url = style.strip()
        else:
            candidate = Path(style).expanduser().resolve()
            if not candidate.is_file():
                typer.echo(f"参考文章文件不存在：{candidate}", err=True)
                raise typer.Exit(2)
            style_path = candidate

    brief_text = ""
    if brief and brief.strip():
        raw_brief = brief.strip()
        if "\n" not in raw_brief:
            brief_file = Path(raw_brief).expanduser()
            try:
                if brief_file.suffix.lower() in {".md", ".txt"} and brief_file.is_file():
                    brief_text = brief_file.read_text(encoding="utf-8", errors="replace").strip()
                else:
                    brief_text = raw_brief
            except OSError:
                brief_text = raw_brief
        else:
            brief_text = raw_brief

    workspace = out.expanduser().resolve()
    workspace.mkdir(parents=True, exist_ok=True)
    cfg = _load(config, project_root=workspace)

    mgr = RunManager()
    state: RunState | None = None
    if run_id:
        state = mgr.load_from_dir(workspace / ".densify" / "runs" / run_id)
        if state is None:
            typer.echo(f"未找到 run：{run_id}", err=True)
            raise typer.Exit(1)

    if state is None:
        state = mgr.create(
            project_id=workspace.name,
            project_root=workspace,
            source_path=video.expanduser().resolve(),
            style_path=style_path,
            style_url=style_url,
            style_preset=preset,
            brief=brief_text,
            target_chars=length,
            sampling=sampling,
            run_id=run_id,
        )

    def _echo_progress(cur: RunState) -> None:
        typer.echo(f"[{cur.stage:10s}] {round(cur.progress * 100):3d}%  {cur.message}")

    state.on_update = _echo_progress
    asyncio.run(mgr.execute(state, cfg, until_stage=until, from_stage=from_stage))
    if state.status != "succeeded":
        typer.echo(state.error or f"运行失败：{state.status}", err=True)
        raise typer.Exit(1)
    typer.echo(f"run_id={state.id}  run_dir={state.run_dir}")


@app.command()
def inspect(
    target: str = typer.Argument(..., help="查看对象：frames / timeline / facts / review。"),
    run_dir: Path = typer.Option(..., "--run-dir", exists=True, file_okay=False, help="运行目录路径。"),
) -> None:
    """检查指定 run 目录中的中间或审阅产物。"""
    mapping = {
        "frames": run_dir / "frames_index.jsonl",
        "timeline": run_dir / "timeline.json",
        "facts": run_dir / "facts.json",
        "review": run_dir / "review.json",
    }
    path = mapping.get(target.lower())
    if path is None:
        typer.echo(f"未知 inspect 目标：{target}（可选：frames/timeline/facts/review）", err=True)
        raise typer.Exit(2)
    if target.lower() == "review" and not path.exists():
        alt = run_dir.parents[2] / "output" / "review.json" if len(run_dir.parents) >= 3 else path
        if alt.exists():
            path = alt
    if not path.is_file():
        typer.echo(f"产物不存在：{path}", err=True)
        raise typer.Exit(1)
    typer.echo(path.read_text(encoding="utf-8"))


@providers_app.command("list")
def providers_list(
    config: Path | None = typer.Option(None, "--config", help="全局配置文件路径。"),
) -> None:
    """列出已实现的 type、配置中的 provider 与当前选择。"""
    cfg = _load(config)
    types = known_types()

    typer.echo("已实现的 provider type")
    for task in TASKS:
        names = types.get(task, ())
        typer.echo(f"  {task}: {', '.join(names) if names else '（无）'}")

    typer.echo("配置中的 provider")
    configured = False
    for task in TASKS:
        for name, provider in cfg.providers.get(task, {}).items():
            configured = True
            chosen = " *" if getattr(cfg.selection, task) == f"{task}.{name}" else ""
            state = "implemented" if provider.type in types.get(task, ()) else "not implemented"
            typer.echo(f"  {task}.{name}  type={provider.type}  {state}{chosen}")
    if not configured:
        typer.echo("  （空）")

    typer.echo("选择")
    for task in TASKS:
        typer.echo(f"  {task}: {getattr(cfg.selection, task) or '（未选择）'}")


@providers_app.command("test")
def providers_test(
    name: str = typer.Argument(help="provider 名，形如 asr.xiaomi 或 llm.default。"),
    audio: Path | None = typer.Option(None, "--audio", exists=True, help="ASR 测试音频。"),
    image: Path | None = typer.Option(None, "--image", exists=True, help="OCR/VLM 测试图片。"),
    prompt: str | None = typer.Option(None, "--prompt", help="LLM 测试提示词。"),
    config: Path | None = typer.Option(None, "--config", help="全局配置文件路径。"),
) -> None:
    """对单个 provider 做一次真实调用测试。"""
    cfg = _load(config)
    try:
        result = asyncio.run(test_provider(cfg, name, audio=audio, image=image, prompt=prompt))
    except DensifyError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc
    typer.echo(json.dumps(result, ensure_ascii=False, indent=2))


def main() -> None:
    """``densify`` 脚本入口。"""
    app()


if __name__ == "__main__":
    main()
