"""FastAPI service compatible with Basir NsfwService: POST /infer multipart f1, f2, ..."""

from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.infer import detect_bytes

log = logging.getLogger("basir_nsfw")

_detector: Any = None
_ready: bool = False


def _default_models_dir() -> Path:
  """Bundled ONNX directory: basir-nsfw-api/app/model → /app/app/model in Docker."""
  return Path(__file__).resolve().parent / "model"


def _build_detector() -> Any:
  """
  Load ONNX from BASIR_NSFW_MODELS_DIR (default: app/model next to this package).
  Pick variant with BASIR_NSFW_MODEL: 320n | 640m (filenames 320n.onnx, 640m.onnx).
  """
  from app import nudenet as nd

  raw_dir = os.environ.get("BASIR_NSFW_MODELS_DIR")
  models_dir = Path(raw_dir).expanduser().resolve() if raw_dir else _default_models_dir()
  profile = os.environ.get("BASIR_NSFW_MODEL", "320n").lower().strip()
  presets = {"320n": ("320n.onnx", 320), "640m": ("640m.onnx", 640)}
  if profile not in presets:
    log.warning("Unknown BASIR_NSFW_MODEL=%r; using 320n", profile)
    profile = "320n"
  name, res = presets[profile]
  wpath = models_dir / name
  if not wpath.is_file():
    raise FileNotFoundError(
        f"NSFW ONNX missing: {wpath} "
        f"(set BASIR_NSFW_MODEL to 320n or 640m and place both files under {models_dir}, "
        "or set BASIR_NSFW_MODELS_DIR to the folder that contains them)"
    )
  log.info("NudeDetector weights=%s inference_resolution=%s models_dir=%s", wpath.name, res, models_dir)
  return nd.NudeDetector(model_path=str(wpath), inference_resolution=res)


def _warmup_jpeg_bytes() -> bytes:
  """Tiny valid JPEG so ONNX session and OpenCV path run once at startup."""
  rgb = np.zeros((64, 64, 3), dtype=np.uint8)
  ok, buf = cv2.imencode(".jpg", rgb)
  if not ok:
    raise RuntimeError("cv2.imencode failed for warmup")
  return bytes(buf)


@asynccontextmanager
async def lifespan(app: FastAPI):
  global _detector, _ready
  _ready = False
  log.info(
      "Loading NudeDetector (ONNX) model=%s models_dir=%s …",
      os.environ.get("BASIR_NSFW_MODEL", "320n"),
      os.environ.get("BASIR_NSFW_MODELS_DIR") or str(_default_models_dir()),
  )

  try:
    _detector = _build_detector()
    _detector.detect(_warmup_jpeg_bytes())
    log.info("Warmup finished.")
    _ready = True
  except Exception:
    log.exception("Warmup failed; /ready will stay false until fixed")
    _detector = None
    _ready = False
  try:
    yield
  finally:
    _ready = False
    _detector = None


app = FastAPI(title="Basir NSFW API", version="1.0.0", lifespan=lifespan)


@app.get("/health")
def health() -> dict[str, str]:
  return {"status": "ok"}


@app.get("/ready")
def ready() -> JSONResponse:
  if not _ready or _detector is None:
    return JSONResponse(status_code=503, content={"ready": False}, media_type="application/json")
  return JSONResponse(status_code=200, content={"ready": True}, media_type="application/json")


def _sorted_f_keys(form_keys: set[str]) -> list[str]:
  keys: list[tuple[int, str]] = []
  for k in form_keys:
    if len(k) >= 2 and k[0] == "f" and k[1:].isdigit():
      keys.append((int(k[1:]), k))
  keys.sort(key=lambda t: t[0])
  return [k for _, k in keys]


@app.post("/infer")
async def infer(request: Request) -> JSONResponse:
  """
  Multipart fields f1, f2, … (image bytes). Response:
  {"success": true, "prediction": [[{class, score, box}, …], …]} — one inner list per image.
  """
  if not _ready or _detector is None:
    return JSONResponse(
        status_code=503,
        content={"success": False, "prediction": []},
        media_type="application/json",
    )

  try:
    form = await request.form()
  except Exception as ex:
    log.warning("infer: bad multipart: %s", ex)
    return JSONResponse(
        status_code=400,
        content={"success": False, "prediction": []},
        media_type="application/json",
    )

  keys = _sorted_f_keys(set(form.keys()))
  if not keys:
    return JSONResponse(
        status_code=400,
        content={"success": False, "prediction": []},
        media_type="application/json",
    )

  prediction: list[list[dict[str, Any]]] = []
  try:
    for key in keys:
      val = form.get(key)
      data: bytes
      if hasattr(val, "read"):
        # starlette.datastructures.UploadFile
        data = await val.read()
      elif isinstance(val, bytes):
        data = val
      elif isinstance(val, str):
        data = val.encode("utf-8")
      else:
        data = bytes(val) if val is not None else b""
      prediction.append(detect_bytes(_detector, data))
  except Exception:
    log.exception("infer failed")
    return JSONResponse(
        status_code=200,
        content={"success": False, "prediction": []},
        media_type="application/json",
    )

  return JSONResponse(
      status_code=200,
      content={"success": True, "prediction": prediction},
      media_type="application/json",
  )
