#!/usr/bin/env python3
"""模型服务管理：init / start / stop / status / logs / test。

设计原则：
- 不用 shell=True；
- 每个服务独立进程，PID/日志落在 ~/.densify/services；
- 启动后轮询 /health，模型加载慢也不误判。
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVICES_DIR = ROOT / "services"
VENV = SERVICES_DIR / ".venv"
PYTHON = VENV / "bin" / "python"
RUN_DIR = Path(os.environ.get("DENSIFY_RUN_DIR", str(Path.home() / ".densify/services"))).expanduser()
MODEL_DIR = Path(os.environ.get("DENSIFY_MODEL_DIR", str(Path.home() / ".densify/models"))).expanduser()

SERVICES = {
    "asr": {"dir": SERVICES_DIR / "asr", "port": 9101, "title": "ASR (mlx-whisper)"},
    "ocr": {"dir": SERVICES_DIR / "ocr", "port": 9102, "title": "OCR (RapidOCR)"},
    "face": {"dir": SERVICES_DIR / "face", "port": 9103, "title": "Face (YuNet)"},
}
ORDER = ("asr", "ocr", "face")


def _pid_path(name: str) -> Path:
    return RUN_DIR / f"{name}.pid"


def _log_path(name: str) -> Path:
    return RUN_DIR / f"{name}.log"


def _http_json(url: str, timeout: float = 3.0) -> dict:
    with urllib.request.urlopen(url, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def _port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        return sock.connect_ex(("127.0.0.1", port)) != 0


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _read_pid(name: str) -> int | None:
    path = _pid_path(name)
    if not path.exists():
        return None
    try:
        pid = int(path.read_text().strip())
    except ValueError:
        return None
    return pid if _pid_alive(pid) else None


def _wait_health(name: str, timeout: float = 180.0) -> dict:
    port = SERVICES[name]["port"]
    deadline = time.time() + timeout
    last_error = None
    while time.time() < deadline:
        try:
            return _http_json(f"http://127.0.0.1:{port}/health")
        except Exception as exc:
            last_error = str(exc)
            time.sleep(1.0)
    raise RuntimeError(f"{name} health timeout after {timeout}s: {last_error}")


def cmd_doctor(_args: argparse.Namespace) -> int:
    print(f"root: {ROOT}")
    print(f"venv: {VENV}  exists={VENV.exists()}")
    print(f"python: {PYTHON}  exists={PYTHON.exists()}")
    for name in ORDER:
        info = SERVICES[name]
        print(f"{name:5s} port={info['port']} free={_port_free(info['port'])} dir={info['dir'].exists()}")
    models = {
        "asr": MODEL_DIR / "whisper-large-v3-turbo" / "weights.safetensors",
        "face": MODEL_DIR / "face" / "face_detection_yunet_2023mar.onnx",
        "ocr": Path("bundled with rapidocr"),
    }
    for name, path in models.items():
        if isinstance(path, Path):
            print(f"model {name}: {path} exists={path.exists()}")
        else:
            print(f"model {name}: {path}")
    return 0


def _download_asr() -> None:
    from huggingface_hub import snapshot_download

    target = MODEL_DIR / "whisper-large-v3-turbo"
    target.mkdir(parents=True, exist_ok=True)
    endpoint = os.environ.get("DENSIFY_HF_ENDPOINT", "https://hf-mirror.com")
    os.environ.setdefault("HF_ENDPOINT", endpoint)
    print(f"downloading ASR model to {target} via {endpoint}")
    snapshot_download(
        "mlx-community/whisper-large-v3-turbo",
        local_dir=str(target),
        max_workers=4,
    )


def _download_face() -> None:
    target = MODEL_DIR / "face" / "face_detection_yunet_2023mar.onnx"
    target.parent.mkdir(parents=True, exist_ok=True)
    url = (
        "https://media.githubusercontent.com/media/opencv/opencv_zoo/main/"
        "models/face_detection_yunet/face_detection_yunet_2023mar.onnx"
    )
    print(f"downloading face model to {target}")
    with urllib.request.urlopen(url, timeout=180) as response:
        target.write_bytes(response.read())


def cmd_init(args: argparse.Namespace) -> int:
    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    if args.only in {"all", "asr"}:
        weights = MODEL_DIR / "whisper-large-v3-turbo" / "weights.safetensors"
        if weights.exists() and not args.force:
            print(f"ASR model exists: {weights}")
        else:
            _download_asr()
    if args.only in {"all", "face"}:
        model = MODEL_DIR / "face" / "face_detection_yunet_2023mar.onnx"
        if model.exists() and not args.force:
            print(f"face model exists: {model}")
        else:
            _download_face()
    if args.only in {"all", "ocr"}:
        print("OCR models are bundled with rapidocr_onnxruntime; nothing to download.")
    return 0


def cmd_start(args: argparse.Namespace) -> int:
    if not PYTHON.exists():
        print(f"missing venv python: {PYTHON}", file=sys.stderr)
        return 2
    RUN_DIR.mkdir(parents=True, exist_ok=True)
    names = ORDER if args.name == "all" else (args.name,)
    for name in names:
        info = SERVICES[name]
        if _read_pid(name) is not None:
            print(f"{name}: already running pid={_read_pid(name)}")
            continue
        if not _port_free(info["port"]):
            print(f"{name}: port {info['port']} is already in use", file=sys.stderr)
            return 3
        log = _log_path(name).open("ab")
        env = dict(os.environ)
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONPATH"] = str(SERVICES_DIR)
        env.setdefault("DENSIFY_ASR_MODEL", str(MODEL_DIR / "whisper-large-v3-turbo"))
        env.setdefault("DENSIFY_FACE_MODEL", str(MODEL_DIR / "face" / "face_detection_yunet_2023mar.onnx"))
        command = [
            str(PYTHON),
            "-m",
            "uvicorn",
            "app:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(info["port"]),
            "--log-level",
            "info",
        ]
        process = subprocess.Popen(
            command,
            cwd=str(info["dir"]),
            env=env,
            stdout=log,
            stderr=log,
            start_new_session=True,
        )
        _pid_path(name).write_text(str(process.pid))
        print(f"{name}: starting pid={process.pid} port={info['port']} log={_log_path(name)}")
        try:
            health = _wait_health(name, timeout=args.timeout)
            print(f"{name}: healthy {json.dumps(health, ensure_ascii=False)}")
        except Exception as exc:
            print(f"{name}: FAILED {exc}", file=sys.stderr)
            tail = _log_path(name).read_text(errors="replace")[-1200:]
            print(tail, file=sys.stderr)
            return 4
    return 0


def cmd_stop(args: argparse.Namespace) -> int:
    names = ORDER if args.name == "all" else (args.name,)
    for name in names:
        pid = _read_pid(name)
        if pid is None:
            print(f"{name}: not running")
            _pid_path(name).unlink(missing_ok=True)
            continue
        with contextlib.suppress(OSError):
            os.kill(pid, signal.SIGTERM)
        deadline = time.time() + 10
        while time.time() < deadline and _pid_alive(pid):
            time.sleep(0.2)
        if _pid_alive(pid):
            os.kill(pid, signal.SIGKILL)
        _pid_path(name).unlink(missing_ok=True)
        print(f"{name}: stopped")
    return 0


def cmd_status(_args: argparse.Namespace) -> int:
    for name in ORDER:
        pid = _read_pid(name)
        if pid is None:
            print(f"{name:5s} stopped")
            continue
        try:
            health = _http_json(f"http://127.0.0.1:{SERVICES[name]['port']}/health")
            print(f"{name:5s} pid={pid} {json.dumps(health, ensure_ascii=False)}")
        except Exception as exc:
            print(f"{name:5s} pid={pid} health_error={exc}")
    return 0


def cmd_logs(args: argparse.Namespace) -> int:
    path = _log_path(args.name)
    if not path.exists():
        print(f"no log: {path}")
        return 1
    if args.follow:
        subprocess.run(["tail", "-f", str(path)])
        return 0
    print(path.read_text(errors="replace"))
    return 0


def _post(name: str, payload: dict) -> dict:
    data = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        f"http://127.0.0.1:{SERVICES[name]['port']}/infer",
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=900) as response:
        return json.loads(response.read().decode("utf-8"))


def cmd_test(args: argparse.Namespace) -> int:
    import base64

    if args.name in {"all", "asr"}:
        audio = Path(args.audio).expanduser()
        if not audio.exists():
            print(f"ASR fixture missing: {audio}", file=sys.stderr)
            return 1
        result = _post(
            "asr",
            {
                "task": "asr",
                "input_base64": base64.b64encode(audio.read_bytes()).decode(),
                "params": {"language": "zh", "backend": "mlx_whisper"},
                "model_id": "local-asr",
            },
        )
        segments = result["outputs"]["segments"]
        print(f"asr: {len(segments)} segments, first={segments[:1]}")
    if args.name in {"all", "ocr"}:
        image = Path(args.image).expanduser()
        if not image.exists():
            print(f"OCR fixture missing: {image}", file=sys.stderr)
            return 1
        result = _post(
            "ocr",
            {
                "task": "ocr",
                "input_base64": base64.b64encode(image.read_bytes()).decode(),
                "params": {"mode": "screen"},
                "model_id": "local-ocr",
            },
        )
        print(f"ocr: {len(result['outputs']['blocks'])} blocks, first={result['outputs']['blocks'][:1]}")
    if args.name in {"all", "face"}:
        image = Path(args.face).expanduser()
        if not image.exists():
            print(f"face fixture missing: {image}", file=sys.stderr)
            return 1
        result = _post(
            "face",
            {
                "task": "face",
                "input_base64": base64.b64encode(image.read_bytes()).decode(),
                "params": {"score_threshold": 0.6},
                "model_id": "local-face",
            },
        )
        print(f"face: {len(result['outputs']['detections'])} detections, first={result['outputs']['detections'][:1]}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Densify 本地模型服务管理")
    sub = parser.add_subparsers(dest="command", required=True)

    doctor = sub.add_parser("doctor", help="检查环境")
    doctor.set_defaults(func=cmd_doctor)

    init = sub.add_parser("init", help="下载模型")
    init.add_argument("--only", choices=["all", "asr", "ocr", "face"], default="all")
    init.add_argument("--force", action="store_true")
    init.set_defaults(func=cmd_init)

    start = sub.add_parser("start", help="启动服务")
    start.add_argument("name", nargs="?", default="all", choices=["all", *ORDER])
    start.add_argument("--timeout", type=float, default=180.0)
    start.set_defaults(func=cmd_start)

    stop = sub.add_parser("stop", help="停止服务")
    stop.add_argument("name", nargs="?", default="all", choices=["all", *ORDER])
    stop.set_defaults(func=cmd_stop)

    status = sub.add_parser("status", help="查看状态")
    status.set_defaults(func=cmd_status)

    logs = sub.add_parser("logs", help="查看日志")
    logs.add_argument("name", choices=list(ORDER))
    logs.add_argument("--follow", action="store_true")
    logs.set_defaults(func=cmd_logs)

    test = sub.add_parser("test", help="最小推理测试")
    test.add_argument("name", nargs="?", default="all", choices=["all", *ORDER])
    test.add_argument("--audio", default="/tmp/densify_asr.wav")
    test.add_argument("--image", default="/tmp/densify_ocr_test2.png")
    test.add_argument("--face", default="/tmp/densify_face_test.jpg")
    test.set_defaults(func=cmd_test)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
