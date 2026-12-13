"""OCR tùy chọn cho PR-N1 (lazy import, venv riêng — chốt a).

- ``yomitoku``: ``ignore_ruby=True`` để bỏ furigana khi OCR đề thi.
- OpenCV: dò gạch chân ``<u>`` (đường kẻ ngang mảnh dưới dòng chữ).
"""
from __future__ import annotations

INSTALL_HINT = ("chưa có yomitoku — dựng venv riêng rồi cài: "
                "D:/AI/venvs/n2ingest/Scripts/python -m pip install "
                "-r qbank/tools/requirements-n2ingest.txt")


def require_yomitoku():
    try:
        import yomitoku  # noqa: F401
    except ImportError as e:
        raise RuntimeError(INSTALL_HINT) from e
    import yomitoku
    return yomitoku


def ocr_image(image_path: str, *, ignore_ruby: bool = True) -> list[dict]:
    """OCR 1 ảnh, trả [{text, box:[x0,y0,x1,y1]}]. Cần venv n2ingest."""
    yomitoku = require_yomitoku()
    from PIL import Image
    import numpy as np
    from yomitoku import DocumentAnalyzer
    analyzer = DocumentAnalyzer(ignore_ruby=ignore_ruby)
    img = np.array(Image.open(image_path).convert("RGB"))
    results, _ocr, _layout = analyzer(img)
    pars = getattr(results, "paragraphs", None) or []
    out = []
    for par in pars:
        text = str(getattr(par, "contents", "") or "").strip()
        box = list(getattr(par, "box", None) or [])
        if text:
            out.append({"text": text, "box": box})
    return out


def detect_underlines(image_path: str, boxes: list, *, thickness_max: int = 4) -> set[int]:
    """Dò gạch chân dưới các box chữ. Trả index các box có gạch chân.

    Thuật toán: morphology mở ngang → đường kẻ dài mảnh; box nào có đường
    kẻ nằm ngay dưới (trong 1.5x chiều cao chữ) thì đánh dấu <u>.
    """
    try:
        import cv2
    except ImportError as e:
        raise RuntimeError("chưa có opencv — cài requirements-n2ingest.txt") from e
    import numpy as np
    img = cv2.imread(image_path, cv2.IMREAD_GRAYSCALE)
    if img is None:
        raise FileNotFoundError(f"không đọc được ảnh: {image_path}")
    _, bw = cv2.threshold(img, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    h, w = bw.shape
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (max(20, w // 20), 1))
    lines = cv2.morphologyEx(bw, cv2.MORPH_OPEN, kernel)
    contours, _ = cv2.findContours(lines, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    segs = []
    for c in contours:
        x, y, cw, ch = cv2.boundingRect(c)
        if cw >= 15 and ch <= thickness_max:
            segs.append((x, y, x + cw, y + ch))
    hit = set()
    for i, b in enumerate(boxes):
        x0, y0, x1, y1 = (list(b) + [0, 0, 0, 0])[:4]
        below_top, below_bot = y1, y1 + max(6.0, (y1 - y0) * 1.5)
        for sx0, sy0, sx1, _sy1 in segs:
            if sy0 >= below_top and sy0 <= below_bot and sx0 < x1 and sx1 > x0:
                hit.add(i)
                break
    return hit
