"""Read-only extraction of deterministic page blocks from PDF text layers."""

import hashlib
import io
import json
import re
from pathlib import Path
from threading import Lock
from uuid import uuid4

from youth_research.domain.entities.base import utc_now_iso

PARSER_VERSION = "dws-pdf-struct-v3"


def source_hash(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _classify(line, section, repeated):
    if repeated:
        return "header_footer"
    if re.match(r"^(?:figure|fig\.|图)\s*\d", line, re.I):
        return "caption"
    if re.match(r"^(?:table|表)\s*\d", line, re.I) or line.count("|") >= 2:
        return "table"
    if re.search(r"[=∑∫√≈≤≥]", line):
        return "formula"
    if re.fullmatch(r"(?:\d+(?:\.\d+)*\.?\s+)?(?:abstract|introduction|methods|results|discussion|conclusions?|references|bibliography|摘要|参考文献)", line, re.I):
        return "heading"
    if re.search(r"references|bibliography|参考文献", section, re.I):
        return "reference"
    if re.match(r"^(?:[-•*]|\d+[.)])\s+", line):
        return "list_item"
    if len(line) < 90 and (line.isupper() or re.match(r"^\d+(?:\.\d+)+\s+\D", line)):
        return "heading"
    return "paragraph"


def _page_lines(page):
    """Associate exact visitor text runs with approximate normalized PDF bounds."""
    runs = []
    crop = page.cropbox
    width, height = float(crop.width), float(crop.height)
    left, bottom = float(crop.left), float(crop.bottom)

    def visit(text, matrix, position, font, size):
        line = text.strip()
        if not line or width <= 0 or height <= 0:
            if text:
                runs.append((text, None))
            return

        def transform(x, y):
            tx = position[0] * x + position[2] * y + position[4]
            ty = position[1] * x + position[3] * y + position[5]
            u = (matrix[0] * tx + matrix[2] * ty + matrix[4] - left) / width
            v = (matrix[1] * tx + matrix[3] * ty + matrix[5] - bottom) / height
            return {0: (u, 1 - v), 90: (v, u), 180: (1 - u, v),
                    270: (1 - v, 1 - u)}[page.rotation % 360]

        size = float(size) if isinstance(size, (int, float)) and size > 0 else 12.0
        for index, fragment in enumerate(text.splitlines(keepends=True)):
            line = fragment.strip()
            baseline = -index * size * 1.25
            xs, ys = zip(*(transform(x, y) for x in (0, size * len(line) * .55)
                           for y in (baseline - size * .25, baseline + size)))
            x0, y0 = max(0, min(xs)), max(0, min(ys))
            x1, y1 = min(1, max(xs)), min(1, max(ys))
            rect = None
            if line and x1 > x0 and y1 > y0:
                rect = {"left": round(x0, 6), "top": round(y0, 6),
                        "right": round(x1, 6), "bottom": round(y1, 6)}
            runs.append((fragment, rect))

    text = page.extract_text(visitor_text=visit) or ""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    boxes = {}
    fragments, rects = [], []
    for text_run, rect in runs:
        for fragment in text_run.splitlines(keepends=True):
            fragments.append(fragment)
            if rect and fragment.strip():
                rects.append(rect)
            if fragment.endswith(("\n", "\r")):
                line = "".join(fragments).strip()
                if line:
                    boxes.setdefault(line, []).append(rects)
                fragments, rects = [], []
    tail = "".join(fragments).strip()
    if tail:
        boxes.setdefault(tail, []).append(rects)
    return [(line, boxes[line].pop(0) if boxes.get(line) else []) for line in lines]


def _extract(data):
    from pypdf import PdfReader

    if b"%PDF-" not in data[:1024]:
        return "corrupted", "无法读取 PDF，请重新定位文件", []
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            return "encrypted", "请先导入已解密的 PDF", []
        pages = [_page_lines(page) for page in reader.pages]
    except Exception:
        return "corrupted", "PDF 文件损坏或格式异常，请检查原文件", []
    visible = "".join(line for page in pages for line, _ in page)
    if not visible.strip():
        return "no_text", "PDF 没有可提取文本，可先对扫描件进行 OCR", pages
    if sum(char == "\ufffd" or ord(char) < 32 for char in visible) / len(visible) > .05:
        return "font_issue", "PDF 字体映射异常，请核对提取文本", pages
    return "text", None, pages


class PdfStructureService:
    def __init__(self, reader):
        self.reader = reader
        self.manager = reader.manager

        self._stat_cache = {}
        self._stat_lock = Lock()

    def invalidate(self, literature_id):
        with self._stat_lock:
            for key in list(self._stat_cache):
                if key[0] == literature_id:
                    del self._stat_cache[key]

    def inspect(self, *, literature_id, include_blocks=True, force_hash=False):
        lookup = """SELECT * FROM pdf_document_structures WHERE literature_id=?
                    AND file_checksum_sha256=? AND parser_version=?"""
        expiry = """literature_id=? AND status<>'expired' AND structure_id IN (
                       SELECT id FROM pdf_document_structures WHERE literature_id=?
                       AND (file_checksum_sha256<>? OR (parser_version<>? AND
                           translation_tasks.status IN
                           ('pending_confirmation','queued','parsing','translating','paused'))))"""
        with self.manager.read_connection() as conn:
            item = self.reader._owned(conn, "literature_items", literature_id)
            file = conn.execute(
                """SELECT * FROM literature_files WHERE literature_id=? AND is_deleted=0
                   ORDER BY updated_at DESC, id DESC LIMIT 1""", (literature_id,),
            ).fetchone()
            if file is None:
                return {"id": None, "literature_id": literature_id, "file_missing_record": True,
                        "file_checksum_sha256": "", "parser_version": PARSER_VERSION,
                        "text_layer_status": "unknown", "page_count": 0, "blocks": [],
                        "status_detail": "当前文献尚未关联 PDF，请先导入 PDF"}

            path = Path(file["managed_path"] or file["original_path"])
            cache_key = (literature_id, str(path))
            data, checksum, structure = None, "", None
            with self._stat_lock:
                try:
                    stat = path.stat()
                    signature = (stat.st_size, stat.st_mtime_ns, file["id"], file["version"])
                    cached = self._stat_cache.get(cache_key)
                    if not force_hash and cached and cached[0] == signature:
                        structure = conn.execute(lookup, (literature_id, cached[1], PARSER_VERSION)).fetchone()
                        if structure is not None:
                            with path.open("rb"):
                                pass
                            checksum = cached[1]
                    if structure is None:
                        data = path.read_bytes()
                        checksum = hashlib.sha256(data).hexdigest()
                        self._stat_cache[cache_key] = (signature, checksum)
                except OSError:
                    self._stat_cache.pop(cache_key, None)
                    data, checksum, structure = None, "", None
            key = (literature_id, checksum, PARSER_VERSION)
            if structure is None:
                structure = conn.execute(lookup, key).fetchone()
            expiry_args = (literature_id, literature_id, checksum, PARSER_VERSION)
            if (structure is not None and item["text_layer_status"] == structure["text_layer_status"]
                    and (not checksum or not conn.execute(
                        f"SELECT 1 FROM translation_tasks WHERE {expiry} LIMIT 1", expiry_args,
                    ).fetchone())):
                return self._payload(conn, structure, include_blocks)

        parsed = None if structure is not None else (
            _extract(data) if data is not None else ("corrupted", "PDF 文件缺失或暂不可读，请检查文件路径", [])
        )
        with self.manager.transaction() as conn:
            structure = conn.execute(lookup, key).fetchone()
            if structure is None:
                status, detail, pages = parsed
                identity = uuid4().hex
                conn.execute("INSERT INTO pdf_document_structures VALUES (?,?,?,?,?,?,?,?)",
                             (identity, *key, len(pages), status, detail, utc_now_iso()))
                self._store_blocks(conn, identity, pages)
                structure = conn.execute(lookup, key).fetchone()
            conn.execute("UPDATE literature_items SET text_layer_status=? WHERE id=? AND text_layer_status IS NOT ?",
                         (structure["text_layer_status"], literature_id, structure["text_layer_status"]))
            if checksum:
                conn.execute(f"UPDATE translation_tasks SET status='expired', updated_at=? WHERE {expiry}",
                             (utc_now_iso(), *expiry_args))
            return self._payload(conn, structure, include_blocks)

    @staticmethod
    def _payload(conn, structure, include_blocks):
        result = dict(structure)
        if include_blocks:
            result["blocks"] = [dict(row) for row in conn.execute(
                """SELECT * FROM pdf_structure_blocks WHERE structure_id=?
                   ORDER BY page_index, block_order""", (structure["id"],),
            )]
        return result

    @staticmethod
    def _store_blocks(conn, identity, pages):
        section = ""
        edges = {}
        for page in pages:
            for line in {line for line, _ in page[:1] + page[-1:]}:
                edges[line] = edges.get(line, 0) + 1
        for index, page in enumerate(pages):
            blocks = []
            for order, (line, rects) in enumerate(page):
                repeated = order in (0, len(page) - 1) and edges.get(line, 0) >= 2
                kind = _classify(line, section, repeated)
                if kind == "heading":
                    section = line
                if blocks and kind == blocks[-1][0] == "paragraph":
                    blocks[-1] = (kind, section, blocks[-1][2] + "\n" + line, blocks[-1][3] + rects)
                else:
                    blocks.append((kind, section, line, rects))
            for order, (kind, path, line, rects) in enumerate(blocks):
                uncertain = kind == "formula" or sum(
                    not c.isalpha() and not c.isspace() for c in line
                ) > len(line) * .35
                conn.execute("INSERT INTO pdf_structure_blocks VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                             (uuid4().hex, identity, index, order, kind, path, line,
                              source_hash(line), json.dumps(rects), int(uncertain),
                              "math_or_symbol_heavy" if uncertain else None))
