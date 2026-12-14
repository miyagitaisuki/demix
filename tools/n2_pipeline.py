#!/usr/bin/env python3
"""Pipeline N2 một lệnh: N1v2 (URL/file → 02_cleaned_json/) + N2v2 (QC → qbank.db).

Mặc định **dry-run toàn tuyến**: không ghi cleaned, không ghi DB.
- ``--apply-ingest``: ghi 02_cleaned_json/ + manifest.csv (vào corpus, ngoài Git).
- ``--apply-db``: backup DB + nạp các hàng đạt ở status="nhap" (cần thầy duyệt).
- Mọi lần chạy đều ghi 1 báo cáo Markdown vào ``<corpus>/04_reports/`` để thầy
  đọc độc lập, không cần em trình lại.

Không chạm qbank/** lúc import; import nặng chỉ lazy trong hàm (giữ pytest nhẹ xanh).
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from n2_ingest import export as _export  # noqa: E402
from n2_ingest import fetch as _fetch  # noqa: E402
from n2_ingest import qc_apply as _qc  # noqa: E402
import n2_ingest_cli as _ingest_cli  # noqa: E402


def _report_lines(title: str, stamp: str, corpus: Path, ingest_res: dict,
                  qc_res: dict, report_name: str) -> list[str]:
    L: list[str] = [f"# {title}", "", f"- Thời gian: {stamp}", f"- Corpus: `{corpus}`",
                    f"- Báo cáo này: `04_reports/{report_name}`", ""]
    L += ["## 1. Ingest N1v2 (URL/file → 02_cleaned_json/)", "",
          f"- Chế độ: `{ingest_res.get('mode')}` · tasks: `{ingest_res.get('tasks')}` · "
          f"dòng: `{ingest_res.get('rows')}` · review: `{ingest_res.get('review')}` · "
          f"ref: `{ingest_res.get('refs')}` · bỏ qua: `{ingest_res.get('skipped')}` · "
          f"disputed: `{ingest_res.get('disputed')}`"]
    if ingest_res.get("manifest"):
        L.append(f"- Manifest: `{ingest_res.get('manifest')}`")
    L += ["", "## 2. QC + nạp N2v2 (02_cleaned_json/ → qbank.db)", "",
          f"- Chế độ: `{qc_res.get('mode')}` · dòng: `{qc_res.get('rows')}` · "
          f"đạt: `{qc_res.get('accepted')}` · review: `{qc_res.get('review')}` · "
          f"inserted: `{len(qc_res.get('inserted', []))}`"]
    if qc_res.get("backup"):
        L.append(f"- Backup DB: `{qc_res.get('backup')}`")
    if qc_res.get("inserted"):
        ids = qc_res["inserted"]
        L.append(f"- IDs đã nạp ({len(ids)}): `{ids[0]}–{ids[-1]}`")
    L += ["", "## 3. Bảng review (cần thầy quyết)", "",
          "| Task | Câu hỏi | Lý do | Nguồn |",
          "|---|---|---|---|"]
    for rv in qc_res.get("review_detail", []):
        reasons = "; ".join(rv.get("reasons", []))[:160]
        srcs = ", ".join(str(s)[:40] for s in (rv.get("sources") or [])[:2])
        q = str(rv.get("question", ""))[:60].replace("|", "/").replace("\n", " ")
        L.append(f"| {rv.get('task')} | {q} | {reasons} | {srcs} |")
    if not qc_res.get("review_detail"):
        L.append("| — | Không có câu nào vào review | — | — |")
    return L


def run_pipeline(corpus: Path, urls: list[str], out_dir: Path, db: str,
                 textbook: str, chapter: str, *,
                 apply_ingest: bool = False, apply_db: bool = False) -> dict:
    """Chạy N1v2 → N2v2, ghi báo cáo vào 04_reports/. Trả dict kết quả."""
    allow = _fetch.load_allowlist(corpus)
    rows, review, refs, skipped = _ingest_cli.collect(corpus, allow, urls)
    ingest_res: dict = {"mode": "apply" if apply_ingest else "dry-run",
                        "tasks": len({r["task"] for r in rows}), "rows": len(rows),
                        "review": len(review), "refs": len(refs), "skipped": len(skipped),
                        "disputed": sum(1 for r in rows if r.get("disputed"))}
    if apply_ingest:
        ingest_res.update(_export.export_cleaned(rows, refs, out_dir))
    qc_res = _qc.run(out_dir, db, textbook, chapter, apply=apply_db)
    # Gộp review ingest (thiếu PA/đáp án/dạng lạ) vào báo cáo chung.
    ingest_review = [{"task": "", "question": f"[{x.get('source', '')}]",
                      "reasons": [str(x.get("reason", ""))[:160]], "sources": []}
                     for x in (review + skipped)]
    qc_res = dict(qc_res)
    qc_res["review_detail"] = (qc_res.get("review_detail", []) + ingest_review)[:80]
    qc_res["review"] = qc_res.get("review", 0) + len(ingest_review)
    qc_res["ingest"] = ingest_res

    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    name = f"n2v2-review-{stamp}.md"
    rep_dir = corpus / "04_reports"
    rep_dir.mkdir(parents=True, exist_ok=True)
    (rep_dir / name).write_text("\n".join(
        _report_lines("Báo cáo Pipeline N2 (N1v2 → N2v2)", stamp, corpus,
                      ingest_res, qc_res, name)), encoding="utf-8")
    qc_res["report"] = str(rep_dir / name)
    return qc_res


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Pipeline N2 một lệnh (mặc định dry-run toàn tuyến).")
    ap.add_argument("--corpus", help="thư mục corpus (mặc định $DEMIX_N2_CORPUS_DIR)")
    ap.add_argument("--url", action="append", default=[], help="URL công khai (lặp lại được)")
    ap.add_argument("--url-file", help="file danh sách URL (1 dòng/URL)")
    ap.add_argument("--out-dir", help="thư mục 02_cleaned_json (mặc định <corpus>/02_cleaned_json)")
    ap.add_argument("--db", default=None, help="qbank.db nội bộ (mặc định: DB dự án)")
    ap.add_argument("--textbook", default="Try N2")
    ap.add_argument("--chapter", default="N2V2-INGEST")
    ap.add_argument("--apply-ingest", action="store_true", help="ghi 02_cleaned_json/ + manifest.csv")
    ap.add_argument("--apply-db", action="store_true", help="backup + nạp DB status=nhap (cần duyệt)")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    try:
        from n2_ingest.fetch import corpus_dir as _corpus_dir  # noqa: E402

        corpus = _corpus_dir(args.corpus)
        urls = list(args.url)
        if args.url_file:
            urls += [ln.strip() for ln in Path(args.url_file).read_text(encoding="utf-8-sig").splitlines()
                     if ln.strip() and not ln.startswith("#")]
        out = Path(args.out_dir) if args.out_dir else corpus / "02_cleaned_json"
        from n2_qc_apply_cli import DEFAULT_DB as _DEFAULT_DB  # noqa: E402

        res = run_pipeline(corpus, urls, out, args.db or _DEFAULT_DB,
                           args.textbook, args.chapter,
                           apply_ingest=args.apply_ingest, apply_db=args.apply_db)
    except (FileNotFoundError, ValueError, RuntimeError) as e:
        print(f"LỖI: {e}", file=sys.stderr)
        return 1
    if args.json:
        slim = {k: v for k, v in res.items() if k != "review_detail"}
        slim["review_shown"] = len(res.get("review_detail", []))
        print(json.dumps(slim, ensure_ascii=False, indent=2))
    else:
        print(f"[ingest:{res['ingest']['mode']} + qc:{res['mode']}] dòng: {res['rows']} · "
              f"đạt: {res['accepted']} · review: {res['review']} · "
              f"inserted: {len(res['inserted'])}")
        print("báo cáo:", res["report"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
