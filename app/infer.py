"""Run NudeNet detection on raw image bytes; output matches Basir Java NsfwService JSON contract."""

from __future__ import annotations

from typing import Any


def detect_bytes(detector: Any, image_bytes: bytes) -> list[dict[str, Any]]:
  """
  Returns a list of detections: each has keys "class", "score", "box" ([x, y, w, h] ints).
  NudeDetector.detect accepts bytes (decoded in app.nudenet._read_image).
  """
  if not image_bytes:
    return []
  dets = detector.detect(image_bytes)
  if not dets:
    return []
  out: list[dict[str, Any]] = []
  for d in dets:
    if not isinstance(d, dict):
      continue
    box = d.get("box")
    if box is not None:
      box = [int(x) for x in box]
    out.append(
        {
            "class": d.get("class", ""),
            "score": float(d.get("score", 0.0)),
            "box": box,
        }
    )
  return out
