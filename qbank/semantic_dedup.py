"""Semantic Deduplication cho QBank Assessment Platform (Đã vá Lỗ hổng 1).

Cải tiến chuyên sâu cho đề thi JLPT:
1. Cắt bỏ câu dẫn mẫu (boilerplate stem) trước khi nhúng để tránh False Positive.
2. So trùng 2 tầng (Two-tier isomorphic check): trích xuất đơn vị kiến thức mục tiêu
   (``target_unit`` trong ``<u>...</u>``/``【...】``/đáp án đúng) và chuẩn hóa tên riêng/vật thể
   phổ biến (``田中`` -> ``<PER>``); nếu trùng ``target_unit`` hoặc cùng đáp án đúng thì
   hạ ngưỡng cosine xuống ``isomorphic_threshold=0.83`` để bắt câu đồng hình.
3. Lưu rõ cả ``model_name`` và ``embedding_dim`` trong ``question_embeddings`` để an toàn
   tuyệt đối khi chuyển đổi/fallback giữa ``SentenceTransformer`` và ``CharNgramEmbedder``.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from pathlib import Path
from typing import Any

import numpy as np

DEFAULT_DB_PATH = Path(__file__).resolve().parent / "data" / "assessment_platform.db"
DEFAULT_MODEL_NAME = "paraphrase-multilingual-mpnet-base-v2"

_RE_RUBY = re.compile(r"\{([^{}|]+)\|([^{}|]+)\}")
_RE_HTML = re.compile(r"<[^>]+>")
_RE_TARGET_TAG = re.compile(r"<u>(.*?)</u>|【(.*?)】|「(.*?)」")

# Các câu dẫn mẫu (boilerplate stems) thường lặp lại ở đầu câu hỏi JLPT
_BOILERPLATE_PATTERNS = [
    re.compile(r"^次の文の（\s*）に入れるのに最もよいものを一つ選びなさい。?\s*"),
    re.compile(r"^（\s*_*）に入れるのに最もよいものを[1一]つ選びなさい。?\s*"),
    re.compile(r"^次の(?:文の)?(?:下線|線)の(?:言葉|漢字)の読み方として最もよいものを[1一]つ選びなさい。?\s*"),
    re.compile(r"^次の言葉の読み方として最もよいものを[1一]つ選びなさい。?\s*"),
    re.compile(r"^次の(?:下線|線)の言葉の読み方を選びなさい。?\s*"),
    re.compile(r"^次の漢字はどう読みますか。?\s*"),
    re.compile(r"^つぎの【\s*】の言葉と意味がもっとも近いものを選びなさい。?\s*"),
    re.compile(r"^次の文書は正しいですか？\s*O/Xを付けてください。?\s*"),
    re.compile(r"^次の（\s*）に入る最も適当なものを選びなさい。?\s*"),
]

# Tên riêng thường bị AI tráo đổi để tạo câu đồng hình
_COMMON_NAMES_RE = re.compile(
    r"(?:田中|佐藤|山田|高橋|鈴木|木村|渡辺|伊藤|中村|小林|加藤|吉田|山本|松本|井上|林|森)(?:さん|先生|部長|社長|君)?"
)


def strip_boilerplate_stem(text: str) -> str:
    """Loại bỏ câu dẫn mẫu chuẩn JLPT ở đầu đề bài."""
    s = str(text or "").strip()
    for pat in _BOILERPLATE_PATTERNS:
        s = pat.sub("", s).strip()
    return s


def normalize_for_embedding(text: str, *, replace_names: bool = False) -> str:
    """Chuẩn hóa câu hỏi: bỏ ruby kana, bỏ câu dẫn mẫu, bỏ HTML; tùy chọn thay tên riêng bằng token chung."""
    s = _RE_RUBY.sub(r"\1", str(text or ""))
    s = strip_boilerplate_stem(s)
    s = _RE_HTML.sub("", s)
    if replace_names:
        s = _COMMON_NAMES_RE.sub("［人名］", s)
    return re.sub(r"\s+", " ", s).strip()


def extract_target_unit(question_or_text: dict[str, Any] | str) -> str:
    """Trích xuất từ/ngữ pháp mục tiêu của câu hỏi (từ gạch chân hoặc đáp án đúng)."""
    if isinstance(question_or_text, str):
        raw = _RE_RUBY.sub(r"\1", question_or_text)
        m = _RE_TARGET_TAG.search(raw)
        return (m.group(1) or m.group(2) or m.group(3) or "").strip() if m else ""

    content = _RE_RUBY.sub(r"\1", str(question_or_text.get("content") or ""))
    m = _RE_TARGET_TAG.search(content)
    if m:
        span = (m.group(1) or m.group(2) or m.group(3) or "").strip()
        if span:
            return span

    # Nếu không có thẻ gạch chân, lấy text của đáp án đúng
    qtype = str(question_or_text.get("qtype") or "TN").upper()
    ans = str(question_or_text.get("answer") or "").strip()
    opts = question_or_text.get("options") or []
    if qtype == "TN" and len(ans) == 1 and "A" <= ans.upper() <= "E":
        idx = ord(ans.upper()) - ord("A")
        if isinstance(opts, list) and 0 <= idx < len(opts):
            return _RE_RUBY.sub(r"\1", str(opts[idx])).strip()
    elif qtype == "DT" and ans:
        return _RE_RUBY.sub(r"\1", ans).strip()
    return ""


class CharNgramEmbedder:
    """Embedder nhẹ bằng ``numpy`` dùng hashed character n-grams (1-3 gram)."""

    def __init__(self, dim: int = 512):
        self.dim = int(dim)
        self.name = f"char-ngram-{self.dim}"

    def encode(self, texts: list[str], *, replace_names: bool = False) -> np.ndarray:
        mat = np.zeros((len(texts), self.dim), dtype=np.float32)
        for row_idx, raw in enumerate(texts):
            s = normalize_for_embedding(raw, replace_names=replace_names)
            if not s:
                continue
            for n in (1, 2, 3):
                if len(s) < n:
                    continue
                for i in range(len(s) - n + 1):
                    gram = s[i : i + n]
                    h = int(hashlib.blake2b(gram.encode("utf-8"), digest_size=4).hexdigest(), 16)
                    col = h % self.dim
                    sign = 1.0 if (h & 1) == 0 else -1.0
                    mat[row_idx, col] += sign * (1.0 + 0.5 * (n - 1))
            norm = float(np.linalg.norm(mat[row_idx]))
            if norm > 0:
                mat[row_idx] /= norm
        return mat


class SentenceTransformerEmbedder:
    """Wrapper cho ``sentence_transformers.SentenceTransformer``."""

    def __init__(self, model_name: str = DEFAULT_MODEL_NAME):
        from sentence_transformers import SentenceTransformer  # type: ignore

        self.name = model_name
        self._model = SentenceTransformer(model_name)
        self.dim = int(self._model.get_sentence_embedding_dimension() or 768)

    def encode(self, texts: list[str], *, replace_names: bool = False) -> np.ndarray:
        cleaned = [normalize_for_embedding(t, replace_names=replace_names) for t in texts]
        emb = self._model.encode(cleaned, normalize_embeddings=True)
        arr = np.asarray(emb, dtype=np.float32)
        if arr.ndim == 2 and arr.shape[1] > 0:
            self.dim = int(arr.shape[1])
        return arr


def get_embedder(prefer_transformer: bool = True, model_name: str = DEFAULT_MODEL_NAME):
    """Tự động chọn ``SentenceTransformer`` nếu có sẵn, ngược lại dùng ``CharNgramEmbedder``."""
    if prefer_transformer:
        try:
            return SentenceTransformerEmbedder(model_name=model_name)
        except Exception:
            pass
    return CharNgramEmbedder()


def cosine_similarity(vec_a: np.ndarray, vec_b: np.ndarray) -> float:
    if vec_a.shape != vec_b.shape:
        return 0.0
    na = float(np.linalg.norm(vec_a))
    nb = float(np.linalg.norm(vec_b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return float(np.dot(vec_a, vec_b) / (na * nb))


class SemanticDedupStore:
    """Kho lưu trữ và truy vấn ``question_embeddings`` trên SQLite."""

    def __init__(self, db_path: str | Path = DEFAULT_DB_PATH, embedder: Any = None):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.embedder = embedder or get_embedder()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(str(self.db_path))

    def _init_db(self) -> None:
        with self._connect() as con:
            con.execute(
                """
                CREATE TABLE IF NOT EXISTS question_embeddings (
                    question_id INTEGER PRIMARY KEY,
                    code TEXT,
                    chapter_id INTEGER,
                    model_name TEXT NOT NULL,
                    embedding_dim INTEGER NOT NULL DEFAULT 512,
                    target_unit TEXT NOT NULL DEFAULT '',
                    text_hash TEXT NOT NULL,
                    normalized_text TEXT NOT NULL,
                    embedding_json TEXT NOT NULL,
                    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            # Migration an toàn cho bảng cũ chưa có embedding_dim hoặc target_unit
            cols = {r[1] for r in con.execute("PRAGMA table_info(question_embeddings)").fetchall()}
            if "embedding_dim" not in cols:
                con.execute("ALTER TABLE question_embeddings ADD COLUMN embedding_dim INTEGER NOT NULL DEFAULT 512")
            if "target_unit" not in cols:
                con.execute("ALTER TABLE question_embeddings ADD COLUMN target_unit TEXT NOT NULL DEFAULT ''")
            con.execute("CREATE INDEX IF NOT EXISTS idx_qemb_chapter ON question_embeddings(chapter_id)")
            con.execute("CREATE INDEX IF NOT EXISTS idx_qemb_model ON question_embeddings(model_name, embedding_dim)")

    def index_questions(self, items: list[dict[str, Any]], *, force: bool = False) -> dict[str, int]:
        """Sinh và lưu embedding (đã chuẩn hóa tên riêng & bỏ câu dẫn mẫu) cho danh sách câu hỏi."""
        to_encode: list[tuple[dict[str, Any], str, str, str]] = []
        dim = int(getattr(self.embedder, "dim", 512))
        with self._connect() as con:
            existing = {
                row[0]: (row[1], row[2], row[3])
                for row in con.execute(
                    "SELECT question_id, text_hash, model_name, embedding_dim FROM question_embeddings"
                )
            }
            for q in items:
                qid = int(q["id"])
                norm_txt = normalize_for_embedding(str(q.get("content") or ""), replace_names=True)
                t_unit = extract_target_unit(q)
                th = hashlib.sha256(f"{norm_txt}||{t_unit}".encode("utf-8")).hexdigest()[:16]
                prev = existing.get(qid)
                if not force and prev and prev[0] == th and prev[1] == self.embedder.name and int(prev[2]) == dim:
                    continue
                to_encode.append((q, norm_txt, t_unit, th))

            if not to_encode:
                return {"indexed": 0, "skipped": len(items)}

            vecs = self.embedder.encode([x[1] for x in to_encode], replace_names=True)
            actual_dim = int(vecs.shape[1]) if vecs.ndim == 2 else dim
            for (q, norm_txt, t_unit, th), vec in zip(to_encode, vecs):
                con.execute(
                    """
                    INSERT INTO question_embeddings (
                        question_id, code, chapter_id, model_name, embedding_dim,
                        target_unit, text_hash, normalized_text, embedding_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(question_id) DO UPDATE SET
                        code=excluded.code,
                        chapter_id=excluded.chapter_id,
                        model_name=excluded.model_name,
                        embedding_dim=excluded.embedding_dim,
                        target_unit=excluded.target_unit,
                        text_hash=excluded.text_hash,
                        normalized_text=excluded.normalized_text,
                        embedding_json=excluded.embedding_json,
                        updated_at=CURRENT_TIMESTAMP
                    """,
                    (
                        int(q["id"]),
                        q.get("code"),
                        q.get("chapter_id"),
                        self.embedder.name,
                        actual_dim,
                        t_unit,
                        th,
                        norm_txt,
                        json.dumps([round(float(v), 6) for v in vec]),
                    ),
                )
        return {"indexed": len(to_encode), "skipped": len(items) - len(to_encode)}

    def find_duplicates(
        self,
        question_or_text: dict[str, Any] | str,
        *,
        chapter_id: int | None = None,
        threshold: float = 0.92,
        isomorphic_threshold: float = 0.83,
        top_k: int = 5,
    ) -> dict[str, Any]:
        """So trùng ngữ nghĩa 2 tầng:
        - Tầng 1: ``similarity >= threshold`` (0.92).
        - Tầng 2 (bắt câu đồng hình): cùng ``target_unit`` khác rỗng VÀ ``similarity >= isomorphic_threshold`` (0.83).
        """
        raw_text = question_or_text if isinstance(question_or_text, str) else str(question_or_text.get("content") or "")
        q_target = extract_target_unit(question_or_text)
        q_vec = self.embedder.encode([raw_text], replace_names=True)[0]
        dim = int(q_vec.shape[0])

        sql = (
            "SELECT question_id, code, chapter_id, target_unit, normalized_text, embedding_json "
            "FROM question_embeddings WHERE model_name = ? AND embedding_dim = ?"
        )
        params: list[Any] = [self.embedder.name, dim]
        if chapter_id is not None:
            sql += " AND chapter_id = ?"
            params.append(int(chapter_id))

        matches: list[dict[str, Any]] = []
        with self._connect() as con:
            for qid, code, cid, t_unit, norm_txt, emb_json in con.execute(sql, params):
                vec = np.asarray(json.loads(emb_json), dtype=np.float32)
                if vec.shape != q_vec.shape:
                    continue
                sim = cosine_similarity(q_vec, vec)
                same_target = bool(q_target and t_unit and q_target == t_unit)
                eff_thresh = isomorphic_threshold if same_target else threshold
                if sim >= eff_thresh:
                    matches.append({
                        "question_id": qid,
                        "code": code,
                        "chapter_id": cid,
                        "similarity": round(sim, 4),
                        "match_type": "isomorphic_target" if (same_target and sim < threshold) else "semantic_high",
                        "target_unit": t_unit,
                        "text": norm_txt[:160],
                    })
        matches.sort(key=lambda x: x["similarity"], reverse=True)
        return {
            "is_duplicate": bool(matches),
            "threshold": threshold,
            "isomorphic_threshold": isomorphic_threshold,
            "model": self.embedder.name,
            "embedding_dim": dim,
            "target_unit": q_target,
            "matches": matches[:top_k],
        }
