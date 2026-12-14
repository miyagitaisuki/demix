#!/usr/bin/env python3
"""PR-N2v2: QC 02_cleaned_json/ rồi nạp thẳng vào qbank.db (status="nhap").

Mặc định **dry-run**: không ghi DB. ``--apply`` mới backup + insert.
Không chạm qbank/** lúc parse args; import nặng chỉ trong qc_apply.run().
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from n2_ingest import qc_apply as _qc  # noqa: E402
from n2_ingest.fetch import corpus_dir  # noqa: E402

DEFAULT_DB = os.environ.get("QBANK_DB") or "D:/AI/qbank/qbank/data/qbank.db"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="N2v2 QC + nạp kho nội bộ (mặc định dry-run).")
    ap.add_argument("--corpus", help="thư mục corpus (mặc định $DEMIX_N2_CORPUS_DIR)")
    ap.add_argument("--out-dir", help="thư mục 02_cleaned_json (mặc định <corpus>/02_cleaned_json)")
    ap.add_argument("--db", default=DEFAULT_DB, help="qbank.db nội bộ (dry-run vẫn đọc để chống trùng)")
    ap.add_argument("--textbook", default="Try N2")
    ap.add_argument("--chapter", default="N2V2-INGEST")
    ap.add_argument("--apply", action="store_true", help="backup + insert status=nhap")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    try:
        corpus = corpus_dir(args.corpus)
        out = Path(args.out_dir) if args.out_dir else corpus / "02_cleaned_json"
        res = _qc.run(out, args.db, args.textbook, args.chapter, apply=args.apply)
    except (FileNotFoundError, ValueError, RuntimeError) as e:
        print(f"LỖI: {e}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(f"[{res['mode']}] dòng: {res['rows']} · đạt: {res['accepted']} · "
              f"review: {res['review']} · inserted: {len(res['inserted'])}")
        if res.get("backup"):
            print("backup:", res["backup"])
        for rv in res.get("review_detail", [])[:10]:
            print(f"  - review [{rv.get('task')}]: {str(rv.get('question'))[:60]} "
                  f"← {'; '.join(rv.get('reasons', []))[:120]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
