"""Subprocess entry point for optional DocLayout-YOLO inference.

The script prints only a JSON array to stdout; diagnostics go to stderr.  It
expects model weights already installed locally and disables hub downloads.
"""
from __future__ import annotations

import argparse
import json
import os
import sys


def detect(image: str, *, device: str = "cpu", conf: float = 0.25) -> list[dict]:
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    import doclayout_yolo

    detector = getattr(doclayout_yolo, "YOLOv10", None)
    if detector is None:
        raise RuntimeError("doclayout_yolo does not expose YOLOv10")
    # Do not let the package fetch weights. It must find the default weights
    # in its local cache/current installation.
    model = detector("doclayout_yolo_docstructbench_imgsz1024.pt")
    predictions = model.predict(image, imgsz=1024, conf=conf, device=device, verbose=False)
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
