"""Subprocess entry point for optional DocLayout-YOLO inference.

The script prints only a JSON array to stdout; diagnostics go to stderr.  It
expects model weights already installed locally and disables hub downloads.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import socket
import sys

_WEIGHT_NAME = "doclayout_yolo_docstructbench_imgsz1024.pt"


def _offline_connection(*args, **kwargs):
    raise OSError("DocLayout-YOLO is offline")


class _OfflineSocket(socket.socket):
    connect = _offline_connection
    connect_ex = _offline_connection


def detect(image: str, *, device: str = "cpu", conf: float = 0.25) -> list[dict]:
    weights = Path(_WEIGHT_NAME)
    if not weights.is_file():
        weights = Path(sys.prefix) / "models" / _WEIGHT_NAME
    if not weights.is_file():
        raise FileNotFoundError(f"Install {_WEIGHT_NAME} locally before running the layout detector")
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    os.environ["YOLO_AUTOINSTALL"] = "false"
    create_connection, socket_type = socket.create_connection, socket.socket
    socket.create_connection, socket.socket = _offline_connection, _OfflineSocket
    try:
        import doclayout_yolo

        detector = getattr(doclayout_yolo, "YOLOv10", None)
        if detector is None:
            raise RuntimeError("doclayout_yolo does not expose YOLOv10")
        model = detector(str(weights.resolve()))
        predictions = model.predict(image, imgsz=1024, conf=conf, device=device, verbose=False)
    finally:
        socket.create_connection, socket.socket = create_connection, socket_type
    out = []
    for prediction in predictions or []:
        boxes = getattr(prediction, "boxes", None)
        names = getattr(prediction, "names", None) or getattr(model, "names", {}) or {}
        if boxes is None:
            continue
        xyxy = getattr(boxes, "xyxy", [])
        cls = getattr(boxes, "cls", [])
        scores = getattr(boxes, "conf", [])
        for i, box in enumerate(xyxy):
            values = box.tolist() if hasattr(box, "tolist") else list(box)
            class_id = int(cls[i].item() if hasattr(cls[i], "item") else cls[i]) if i < len(cls) else -1
            score = float(scores[i].item() if hasattr(scores[i], "item") else scores[i]) if i < len(scores) else 1.0
            label = str(names.get(class_id, class_id)) if isinstance(names, dict) else str(class_id)
            out.append({"bbox": [float(v) for v in values[:4]], "label": label, "conf": score})
    return out


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--image", required=True)
    parser.add_argument("--device", choices=("cuda", "cpu"), default="cpu")
    parser.add_argument("--conf", type=float, default=0.25)
    args = parser.parse_args(argv)
    try:
        print(json.dumps(detect(args.image, device=args.device, conf=args.conf)))
        return 0
    except Exception as exc:
        print(f"doclayout_yolo unavailable: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
