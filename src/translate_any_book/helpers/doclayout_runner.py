"""Standalone DocLayout-YOLO runner. Runs inside the separate OCR environment (.venv-ocr), never imports TAB.

usage: python doclayout_runner.py <request.json> <answer.json>
request: {"images": ["p0001.png", ...], "device": "cuda:0" | "cpu", "conf": 0.25, "imgsz": 1024}
answer:  {"model": "...", "device": "...", "pages": {"p0001.png": [[label, conf, [x0, y0, x1, y1]], ...]}}
Coordinates are pixels of the given image.
"""
import json
import sys

REPO, WEIGHTS = "juliozhao/DocLayout-YOLO-DocStructBench", "doclayout_yolo_docstructbench_imgsz1024.pt"


def main() -> int:
    req = json.load(open(sys.argv[1], encoding="utf-8"))
    from doclayout_yolo import YOLOv10
    from huggingface_hub import hf_hub_download
    device = req.get("device") or "cpu"
    if device.startswith("cuda"):
        try:
            import torch
            if not torch.cuda.is_available():
                device = "cpu"
        except Exception:  # noqa: BLE001
            device = "cpu"
    model = YOLOv10(hf_hub_download(REPO, WEIGHTS))
    images = list(req.get("images") or [])
    pages = {}
    for k in range(0, len(images), 8):
        batch = images[k:k + 8]
        results = model.predict(batch, imgsz=int(req.get("imgsz", 1024)), conf=float(req.get("conf", 0.25)),
                                device=device, verbose=False)
        for path, r in zip(batch, results):
            pages[path] = [[r.names[int(c)], round(float(s), 3), [round(float(v), 1) for v in b]]
                           for c, s, b in zip(r.boxes.cls, r.boxes.conf, r.boxes.xyxy.tolist())]
    json.dump({"model": f"{REPO}/{WEIGHTS}", "device": device, "pages": pages},
              open(sys.argv[2], "w", encoding="utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
