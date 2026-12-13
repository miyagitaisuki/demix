#!/usr/bin/env python3
"""PR-N1v2: ingest N2 từ URL công khai (allowlist) + 01_raw_cn/ → 02_cleaned_json/.

Mặc định **dry-run**: không ghi file, chỉ in + báo cáo. ``--apply`` mới ghi
02_cleaned_json/ + manifest.csv (vào corpus, ngoài Git). Không chạm qbank/**,
không ghi DB.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
if str(_HERE.parent) not in sys.path:
    sys.path.insert(0, str(_HERE.parent))

from n2_ingest import export as _export  # noqa: E402
from n2_ingest import fetch as _fetch  # noqa: E402
from n2_ingest import normalize as _norm  # noqa: E402


def collect(corpus: Path, allow: list, urls: list[str]) -> tuple[list, list, list, list]:
    rows, review, refs, skipped = [], [], [], []
    for u in urls:
        try:
            page = _fetch.fetch(u, allow)
            data = json.loads(page["text"]) if page["text"].lstrip().startswith(("{", "[")) else None
            items = data if isinstance(data, list) else (data.get("items", []) if data else [])
            if not items:
                skipped.append({"source": u, "reason": "trang HTML (chưa tách MCQ)"})
                continue
            r, rev = _norm.normalize_mcq(items, u)
            rows += r
            review += [{"source": x.get("source", u), "index": x.get("index", ""),
                        "reason": x.get("reason", "")} for x in rev]
        except (ValueError, RuntimeError) as e:
            skipped.append({"source": u, "reason": str(e)[:120]})
    raw = corpus / "01_raw_cn"
    if raw.is_dir():
        for f in sorted(raw.rglob("*")):
            if not f.is_file() or f.name.startswith("."):
                continue
            src = f"local:{f.relative_to(corpus)}"
            try:
                if f.suffix.lower() == ".json":
                    r, rev = _norm.load_local_json(f, src)
                    rows += r
                    review += [{"source": src, "index": x.get("index", ""),
                                "reason": x.get("reason", "")} for x in rev]
                elif f.suffix.lower() == ".csv":
                    pairs, _ = _norm.load_local_csv(f, src)
                    refs += pairs
                else:
                    skipped.append({"source": src, "reason": "định dạng chưa hỗ trợ"})
            except (OSError, ValueError) as e:
                review.append({"source": src, "index": "", "reason": str(e)[:120]})
    rows = _norm.crosscheck(rows)
    return rows, review, refs, skipped


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="N1v2 ingest (mặc định dry-run, không ghi file).")
    ap.add_argument("--corpus", help="thư mục corpus (mặc định $DEMIX_N2_CORPUS_DIR)")
    ap.add_argument("--url", action="append", default=[], help="URL công khai (lặp lại được)")
    ap.add_argument("--url-file", help="file danh sách URL (1 dòng/URL)")
    ap.add_argument("--out-dir", help="thư mục xuất (mặc định <corpus>/02_cleaned_json)")
    ap.add_argument("--apply", action="store_true", help="ghi 02_cleaned_json/ + manifest.csv")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    try:
        corpus = _fetch.corpus_dir(args.corpus)
        allow = _fetch.load_allowlist(corpus)
        urls = list(args.url)
        if args.url_file:
            urls += [ln.strip() for ln in Path(args.url_file).read_text(encoding="utf-8-sig").splitlines()
                     if ln.strip() and not ln.startswith("#")]
        rows, review, refs, skipped = collect(corpus, allow, urls)
        out = Path(args.out_dir) if args.out_dir else _export.out_default(corpus)
        res = {"mode": "apply" if args.apply else "dry-run",
               "tasks": len({r["task"] for r in rows}), "rows": len(rows),
               "review": len(review), "refs": len(refs), "skipped": len(skipped),
               "disputed": sum(1 for r in rows if r.get("disputed"))}
        if args.apply:
            res.update(_export.export_cleaned(rows, refs, out))
    except (FileNotFoundError, ValueError) as e:
        print(f"LỖI: {e}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(f"[{res['mode']}] tasks: {res['tasks']} · dòng: {res['rows']} · "
              f"review: {res['review']} · ref: {res['refs']} · bỏ qua: {res['skipped']} · "
              f"disputed: {res['disputed']}")
        if args.apply:
            print("manifest:", res["manifest"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
