"""FastAPI 本地 API + 静态 Web。"""

from __future__ import annotations

import mimetypes
import sys
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from densify import __version__
from densify.core.config import TASKS, Config, load_config
from densify.core.errors import DensifyError
from densify.export.wechat import export_article
from densify.pipeline.runner import RunManager
from densify.pipeline.runner import manager as default_manager
from densify.store.projects import ProjectStore
from densify.writer.style_fetch import is_url

PROJECT_ROOT = Path.cwd()
DIST = Path(__file__).resolve().parents[3] / "web" / "dist"


class ProjectCreate(BaseModel):
    name: str = ""
    root_path: str


class RunCreate(BaseModel):
    project_id: str
    source_path: str
    style_path: str | None = None
    style_preset: str = "auto"
    brief: str = ""
    target_chars: int = Field(default=2000, ge=500, le=10000)
    sampling: str = "standard"


def _allowed(path: Path, cfg: Config | None) -> bool:
    if cfg is None:
        return False
    resolved = path.expanduser().resolve()
    for root in cfg.app.allowed_roots:
        root_path = Path(root).expanduser().resolve()
        try:
            resolved.relative_to(root_path)
            return True
        except ValueError:
            continue
    return False


def _guess_media_type(target: Path) -> str:
    suffix = target.suffix.lower()
    explicit = {
        ".html": "text/html",
        ".htm": "text/html",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".png": "image/png",
        ".json": "application/json",
        ".md": "text/markdown",
    }
    if suffix in explicit:
        return explicit[suffix]
    guessed, _ = mimetypes.guess_type(target.name)
    return guessed or "application/octet-stream"


def create_app(
    *,
    config: Config | None = None,
    project_store: ProjectStore | None = None,
    run_manager: RunManager | None = None,
) -> FastAPI:
    """构建 FastAPI 应用；延迟读取配置与注册表，避免导入期写入文件系统。"""
    projects = project_store or ProjectStore()
    mgr = run_manager or default_manager
    cfg_error: str | None = None
    cfg: Config | None = config
    if cfg is None:
        try:
            cfg = load_config(PROJECT_ROOT)
        except Exception as exc:
            cfg = None
            cfg_error = str(exc)

    def _require_config() -> Config:
        if cfg is None:
            raise HTTPException(
                status_code=500,
                detail={"error": {"code": "CONFIG_INVALID", "message": cfg_error}},
            )
        return cfg

    application = FastAPI(
        title="Densify",
        version=__version__,
        docs_url="/api/v1/docs",
        openapi_url="/api/v1/openapi.json",
    )

    @application.get("/health", tags=["meta"])
    @application.get("/api/v1/health", tags=["meta"])
    def health() -> dict[str, Any]:
        return {
            "status": "ok" if cfg is not None else "degraded",
            "version": __version__,
            "config_error": cfg_error,
            "project_root": str(PROJECT_ROOT),
        }

    @application.get("/api/v1/version", tags=["meta"])
    def version() -> dict[str, str]:
        return {"name": "densify", "version": __version__, "python": sys.version.split()[0]}

    @application.get("/api/v1/config", tags=["meta"])
    def config_summary() -> dict[str, Any]:
        active = _require_config()
        return {
            "selection": active.selection.model_dump(),
            "providers": {task: list(items) for task, items in active.providers.items()},
            "target_chars": active.app.target_chars,
            "sampling": active.app.sampling,
        }

    @application.get("/api/v1/models", tags=["models"])
    async def models() -> dict[str, Any]:
        active = _require_config()
        result: dict[str, Any] = {}
        for task in TASKS:
            selected = active.selected(task)
            if selected is None:
                result[task] = {"status": "unconfigured"}
                continue
            name, provider = selected
            if provider.type == "infer_json" and provider.base_url:
                try:
                    async with httpx.AsyncClient(timeout=2.0) as client:
                        response = await client.get(provider.base_url.rstrip("/") + "/health")
                        payload = response.json()
                        payload.setdefault("type", provider.type)
                        payload.setdefault("name", name)
                        result[task] = payload
                except Exception as exc:
                    result[task] = {
                        "status": "down",
                        "type": provider.type,
                        "name": name,
                        "error": str(exc)[:200],
                    }
            else:
                result[task] = {
                    "status": "configured",
                    "type": provider.type,
                    "name": name,
                    "model": provider.model or provider.type,
                }
        return result

    @application.get("/api/v1/projects", tags=["projects"])
    def list_projects() -> dict[str, Any]:
        return {"items": projects.list()}

    @application.post("/api/v1/projects", tags=["projects"])
    def create_project(body: ProjectCreate) -> dict[str, Any]:
        active = _require_config()
        root = Path(body.root_path).expanduser()
        if not _allowed(root, active):
            raise HTTPException(
                status_code=403,
                detail={"error": {"code": "PATH_FORBIDDEN", "message": "root_path 不在 allowed_roots 内"}},
            )
        return projects.create(body.name, root)

    @application.get("/api/v1/fs/list", tags=["fs"])
    def list_dir(path: str | None = None) -> dict[str, Any]:
        active = _require_config()
        if path:
            target = Path(path).expanduser()
        else:
            target = next(
                (Path(root).expanduser() for root in active.app.allowed_roots if Path(root).expanduser().is_dir()),
                Path.home(),
            )
        if not _allowed(target, active):
            raise HTTPException(
                status_code=403, detail={"error": {"code": "PATH_FORBIDDEN", "message": "路径不在 allowed_roots 内"}}
            )
        if not target.exists() or not target.is_dir():
            raise HTTPException(status_code=404, detail={"error": {"code": "NOT_FOUND", "message": str(target)}})
        entries: list[dict[str, Any]] = []
        for child in sorted(target.iterdir(), key=lambda item: item.name.lower()):
            if child.name.startswith("."):
                continue
            try:
                if child.is_dir():
                    entries.append({"name": child.name, "path": str(child), "kind": "dir"})
                elif child.suffix.lower() in {".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi"}:
                    entries.append(
                        {"name": child.name, "path": str(child), "kind": "video", "size": child.stat().st_size}
                    )
                elif child.suffix.lower() in {".md", ".txt"}:
                    entries.append(
                        {"name": child.name, "path": str(child), "kind": "doc", "size": child.stat().st_size}
                    )
            except OSError:
                continue
            if len(entries) >= 500:
                break
        return {"path": str(target), "entries": entries}

    @application.post("/api/v1/runs", tags=["runs"])
    async def create_run(body: RunCreate) -> dict[str, Any]:
        active = _require_config()
        project = projects.get(body.project_id)
        if project is None:
            raise HTTPException(status_code=404, detail={"error": {"code": "NOT_FOUND", "message": "project 不存在"}})
        source = Path(body.source_path).expanduser()
        if not source.exists() or not source.is_file():
            raise HTTPException(
                status_code=400, detail={"error": {"code": "SOURCE_UNAVAILABLE", "message": str(source)}}
            )
        if not _allowed(source, active):
            raise HTTPException(
                status_code=403, detail={"error": {"code": "PATH_FORBIDDEN", "message": "source 不在 allowed_roots 内"}}
            )
        style_url: str | None = None
        style: Path | None = None
        if body.style_path and body.style_path.strip():
            if is_url(body.style_path):
                style_url = body.style_path.strip()
            else:
                style = Path(body.style_path).expanduser()
                if not style.exists() or not _allowed(style, active):
                    raise HTTPException(
                        status_code=400, detail={"error": {"code": "STYLE_INVALID", "message": str(style)}}
                    )
        run = mgr.create(
            project_id=body.project_id,
            project_root=Path(project["root_path"]),
            source_path=source.resolve(),
            style_path=style.resolve() if style else None,
            style_url=style_url,
            style_preset=body.style_preset,
            brief=body.brief,
            target_chars=body.target_chars,
            sampling=body.sampling,
        )
        try:
            mgr.start(run, active)
        except Exception as exc:
            run.status = "failed"
            run.error = str(exc)
            mgr._save(run)
            raise HTTPException(
                status_code=500, detail={"error": {"code": "RUN_START_FAILED", "message": str(exc)}}
            ) from exc
        return run.to_dict()

    @application.get("/api/v1/runs", tags=["runs"])
    def list_runs(project_id: str | None = None) -> dict[str, Any]:
        return {"items": [run.to_dict() for run in mgr.list(project_id)]}

    @application.get("/api/v1/runs/{run_id}", tags=["runs"])
    def get_run(run_id: str) -> dict[str, Any]:
        run = mgr.get(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail={"error": {"code": "NOT_FOUND", "message": "run 不存在"}})
        return run.to_dict()

    @application.get("/api/v1/runs/{run_id}/article", tags=["runs"])
    def get_article(run_id: str) -> dict[str, Any]:
        run = mgr.get(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail={"error": {"code": "NOT_FOUND", "message": "run 不存在"}})
        return {"article": run.article, "images": run.images}

    @application.get("/api/v1/runs/{run_id}/frames/{index}", tags=["runs"])
    def get_frame(run_id: str, index: int) -> FileResponse:
        run = mgr.get(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail={"error": {"code": "NOT_FOUND", "message": "run 不存在"}})
        frame = next((item for item in run.frames if int(item["index"]) == index), None)
        if frame is None:
            raise HTTPException(status_code=404, detail={"error": {"code": "NOT_FOUND", "message": "frame 不存在"}})
        return FileResponse(frame["path"], media_type="image/jpeg")

    @application.get("/api/v1/runs/{run_id}/output/{file_path:path}", tags=["runs"])
    def get_output(run_id: str, file_path: str) -> FileResponse:
        run = mgr.get(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail={"error": {"code": "NOT_FOUND", "message": "run 不存在"}})
        output = (run.project_root / "output").resolve()
        target = (output / file_path).resolve()
        try:
            target.relative_to(output)
        except ValueError as exc:
            raise HTTPException(
                status_code=403, detail={"error": {"code": "PATH_FORBIDDEN", "message": file_path}}
            ) from exc
        if not target.exists():
            raise HTTPException(status_code=404, detail={"error": {"code": "NOT_FOUND", "message": file_path}})
        return FileResponse(target, media_type=_guess_media_type(target))

    @application.post("/api/v1/runs/{run_id}/export", tags=["runs"])
    def export_run(run_id: str) -> dict[str, Any]:
        run = mgr.get(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail={"error": {"code": "NOT_FOUND", "message": "run 不存在"}})
        if not run.article:
            raise HTTPException(status_code=409, detail={"error": {"code": "NOT_READY", "message": "文章尚未生成"}})
        try:
            manifest = export_article(run.to_dict(), run.project_root / "output")
        except DensifyError as exc:
            raise HTTPException(status_code=500, detail={"error": {"code": exc.code, "message": str(exc)}}) from exc
        return {"output_dir": str(run.project_root / "output"), "manifest": manifest}

    if DIST.exists():
        application.mount("/", StaticFiles(directory=str(DIST), html=True), name="web")
    else:

        @application.get("/", response_class=HTMLResponse)
        def index() -> str:
            return "<h1>Densify</h1><p>Web 尚未构建：<code>pnpm -C web build</code></p>"

    return application


app = create_app()
