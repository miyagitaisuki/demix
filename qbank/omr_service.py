"""Chấm phiếu trắc nghiệm OMR (tách từ app.py — R3b bước 3).

Dùng thư viện `omr.*` (layout phiếu) + `import db` + `stats.*` khi lưu kết quả
— không from-import hàm bị patch. State qua `runtime.*` tại call time.
"""
from __future__ import annotations

import json
import re
import sys

import db
import omr
import runtime
import stats

OMR_KEY_LINE = re.compile(r"\s*([\w-]+)\s*[:：\t ]\s*([A-Ha-h.\- ]+)\s*")

def _app():
    """Truy cập app tại call time (tránh circular import top-level)."""
    import sys
    mod = sys.modules.get("app") or sys.modules.get("qbank.app")
    if mod is None:
        import app as mod  # noqa: E402
    return mod

from config import *  # noqa: F401,F403  hằng nghiệp vụ

def omr_export(export_id):
    """Đáp án chấm máy của một lần xuất đề: {id, name, codes, keys: {mã đề: [câu]}, spec}."""
    rows = db.q("SELECT id, created_at, name, codes, config FROM exam_exports WHERE id=?", (int(export_id or 0),), fetch=True)
    if not rows:
        raise ValueError("Không tìm thấy lần xuất đề này")
    cfg = json.loads(rows[0]["config"] or "{}")
    keys = cfg.get("omr_keys")
    if not keys:
        raise ValueError("Lần xuất này chưa có đáp án chấm máy (xuất trước khi có chức năng chấm phiếu); hãy xuất lại đề "
                         "hoặc nhập đáp án tay")
    if not any(keys.values()):
        raise ValueError("Đề này không có câu trắc nghiệm hay đúng/sai nào để chấm máy")
    return {"id": rows[0]["id"], "name": rows[0]["name"], "created_at": rows[0]["created_at"],
            "codes": list(keys), "keys": keys, "spec": omr.spec_from_keys(keys), "meta": cfg.get("meta") or {}}

def omr_manual_keys(text):
    """Đáp án nhập tay, mỗi dòng một mã đề: "001: ABCDA..." (dấu - hoặc . = câu không chấm). Chỉ câu trắc nghiệm."""
    keys = {}
    for ln in str(text or "").splitlines():
        if not ln.strip():
            continue
        m = OMR_KEY_LINE.fullmatch(ln)
        if not m:
            raise ValueError(f"Dòng đáp án không đúng dạng 'mã đề: ABCD…': {ln.strip()[:40]}")
        ans = re.sub(r"\s+", "", m.group(2)).upper()
        keys[m.group(1)] = [{"n": i + 1, "qtype": "TN", "answer": a, "nopt": 4, "qcode": "", "points": None}
                            for i, a in enumerate(ans) if a in omr.LETTERS]
    if not keys:
        raise ValueError("Chưa nhập đáp án")
    opts = max([omr.LETTERS.index(i["answer"]) + 1 for k in keys.values() for i in k] + [4])
    for k in keys.values():
        for i in k:
            i["nopt"] = opts
    return keys

def omr_keys_of(body):
    if body.get("export_id"):
        return omr_export(body["export_id"])["keys"]
    return omr_manual_keys(body.get("manual_keys"))

def omr_match_code(keys, made):
    """Mã đề đọc trên phiếu (chỉ chữ số) -> mã đề trong đáp án; None nếu không khớp hoặc khớp nhiều mã."""
    made = "".join(ch for ch in str(made or "") if ch.isdigit())
    if not made:
        return None
    if made in keys:
        return made
    hits = [c for c in keys if omr.code_digits(c, len(made)) == made]
    return hits[0] if len(hits) == 1 else None

def omr_grade_sheet(key, answers):
    """Chấm một phiếu. answers: {số câu: 'A' | '' (bỏ trống) | '*' (tô nhiều ô) | 'DSDS' (đúng/sai, ? = không đọc được)}.
    TN đúng cả câu mới được điểm; DS tính theo tỷ lệ ý đúng. Điểm câu = điểm trong ngân hàng, không có thì 1."""
    answers = {str(k): str(v or "") for k, v in (answers or {}).items()}
    raw = top = 0.0
    detail = []
    for it in key:
        got = answers.get(str(it["n"]), "")
        if it["qtype"] == "TN" and got not in ("", "*") and got not in omr.LETTERS:
            raise ValueError(f"Câu {it['n']}: đáp án '{got}' ngoài A–D — phiếu v1 (A–H) không chấm trên luồng v2")
        pts = float(it["points"]) if it.get("points") is not None else 1.0
        if it["qtype"] == "TN":
            frac = 1.0 if got == it["answer"] else 0.0
        else:
            want = it["answer"][:it["nopt"]]
            frac = sum(1 for a, b in zip(want, got) if a == b) / max(len(want), 1)
        raw += pts * frac
        top += pts
        detail.append({"n": it["n"], "qtype": it["qtype"], "key": it["answer"], "got": got, "frac": round(frac, 4),
                       "qcode": it.get("qcode", "")})
    return {"raw": round(raw, 2), "max": round(top, 2), "score10": round(raw / top * 10, 2) if top else 0,
            "correct": sum(1 for d in detail if d["frac"] == 1), "total": len(detail), "detail": detail}

def omr_grade(body):
    keys = omr_keys_of(body)
    out = []
    for sh in body.get("sheets") or []:
        code = sh.get("code") if sh.get("code") in keys else omr_match_code(keys, sh.get("made"))
        if code not in keys:
            out.append({"code": None, "error": "Mã đề trên phiếu không khớp mã đề nào; hãy chọn mã đề cho phiếu này"})
            continue
        out.append(dict(omr_grade_sheet(keys[code], sh.get("answers")), code=code))
    return {"codes": list(keys), "results": out}

def omr_save_results(body):
    """Tỷ lệ làm đúng từng câu (theo mã câu trong ngân hàng) của các phiếu đã chấm -> lưu vào kết quả thi (độ khó thực tế)."""
    exp = omr_export(body.get("export_id"))
    stats = {}  # mã câu -> [số phiếu, tổng tỷ lệ đúng]
    for sh in body.get("sheets") or []:
        code = sh.get("code") if sh.get("code") in exp["keys"] else omr_match_code(exp["keys"], sh.get("made"))
        if code not in exp["keys"]:
            continue
        for d in omr_grade_sheet(exp["keys"][code], sh.get("answers"))["detail"]:
            if d["qcode"]:
                st = stats.setdefault(d["qcode"], [0, 0.0])
                st[0] += 1
                st[1] += d["frac"]
    if not stats:
        raise ValueError("Chưa có phiếu nào chấm được để lưu")
    exam_code = str(body.get("exam_code") or exp["name"] or f"Lần xuất {exp['id']}")[:80]
    res = _app().record_results(exam_code, [(c, round(v[1] / v[0] * 100, 1)) for c, v in stats.items()])
    return dict(res, questions=len(stats), exam_code=exam_code)

def omr_spec_args(arg):
    return {"tn": arg("tn") or 0, "ds": int(arg("ds") or 0), "opts": arg("opts") or 4,
            "sbd": arg("sbd") or 6, "made": arg("made") or 3}

def omr_sheet_html(arg):
    """Trang in phiếu trả lời (trắng) hoặc tờ đáp án đục lỗ (key=mã đề hoặc key=all) của một lần xuất."""
    title, sub = arg("title"), arg("subtitle")
    if arg("export_id"):
        exp = omr_export(int(arg("export_id")))
        spec = dict(exp["spec"], sbd=int(arg("sbd") or 6))
        meta = exp["meta"]
        title = title or " · ".join(x for x in (meta.get("ten_hp"), exp["name"]) if x)
        sub = sub or " · ".join(x for x in (f"Mã HP {meta['ma_hp']}" if meta.get("ma_hp") else "",
                                           f"Thời gian {meta['thoi_gian']} phút" if meta.get("thoi_gian") else "") if x)
        want = arg("key")
        if want:
            codes = exp["codes"] if want == "all" else [want]
            pages = []
            for c in codes:
                if c not in exp["keys"]:
                    raise ValueError(f"Không có mã đề {c} trong lần xuất này")
                pages.append(omr.sheet_svg(spec, title, sub, key={i["n"]: i["answer"] for i in exp["keys"][c]}, code=c))
            return omr.sheet_page(pages, "Tờ đáp án đục lỗ")
    else:
        spec = omr_spec_args(arg)
    copies = min(max(int(arg("copies") or 1), 1), 50)
    return omr.sheet_page([omr.sheet_svg(spec, title, sub)] * copies)


__all__ = ['OMR_KEY_LINE', '_app', 'omr_export', 'omr_grade', 'omr_grade_sheet', 'omr_keys_of', 'omr_manual_keys', 'omr_match_code', 'omr_save_results', 'omr_sheet_html', 'omr_spec_args']  # R3a: chỉ tên do module định nghĩa (không re-export import)
