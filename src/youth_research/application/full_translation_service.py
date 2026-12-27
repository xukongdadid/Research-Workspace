"""Owned, resumable translation tasks with durable per-segment checkpoints."""

import json
import re
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from threading import Lock
from uuid import uuid4

from .finance_analytics import archive_timezone, local_moment
from .pdf_structure_service import source_hash
from .task_calendar_service import ValidationError
from .translation_service import ERROR_MESSAGES, TARGET_LANGUAGES, TranslationError
from youth_research.domain.entities.base import utc_now_iso

OPTIONS = {"caption": "captions", "table": "tables", "reference": "references",
           "header_footer": "headers_footers"}
PROVENANCE = ("provider", "source_lang", "target_lang", "engine_version", "glossary_version")
CONFIDENTIAL = "机密文献禁止外发至外部翻译服务，仅允许内部翻译服务"


def _normalize_selection(text):
    text = re.sub(r"-[^\S\r\n]*\r?\n[^\S\r\n]*", "", text.replace("\u00ad", ""))
    return re.sub(r"\s+", " ", text).strip()


def _selection_block_ids(selection, blocks):
    for block in blocks:
        if selection in block["source_text"]:
            return [block["id"]]
    selection = _normalize_selection(selection)
    if not selection:
        return []
    for block in blocks:
        if selection in _normalize_selection(block["source_text"]):
            return [block["id"]]
    if selection not in _normalize_selection("\n".join(b["source_text"] for b in blocks)):
        return []
    # Find the narrowest contiguous span containing the page match.
    for start in range(len(blocks)):
        for end in range(start + 2, len(blocks) + 1):
            span = blocks[start:end]
            if selection in _normalize_selection("\n".join(b["source_text"] for b in span)):
                while selection in _normalize_selection("\n".join(b["source_text"] for b in span[1:])):
                    span = span[1:]
                return [block["id"] for block in span]
    return []


class FullTranslationService:
    def __init__(self, structures, translation=None, *, internal=None):
        self.structures = structures
        self.manager = structures.manager
        self.user = structures.reader.user
        self.translation = translation
        self.internal = internal
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="dws-translation")
        self.lock = Lock()
        self.active = set()

    def _task(self, conn, task_id):
        row = conn.execute("SELECT * FROM translation_tasks WHERE id=? AND user_id=?",
                           (task_id, self.user)).fetchone()
        if row is None:
            raise ValidationError("翻译任务不存在")
        return dict(row)

    def _quota(self, conn):
        month = local_moment(utc_now_iso(), archive_timezone(conn)).strftime("%Y-%m")
        usage = conn.execute("SELECT * FROM translation_quota_usage WHERE user_id=? AND month_key=?",
                             (self.user, month)).fetchone()
        return (month, usage["used_chars"], usage["monthly_limit_chars"]) if usage else (month, 0, 500000)

    def quota(self):
        with self.manager.read_connection() as conn:
            _, used, limit = self._quota(conn)
            return {"used_chars": used, "monthly_limit_chars": limit,
                    "internal_available": self.internal is not None}

    @staticmethod
    def _key(structure, segment):
        return source_hash("|".join((
            structure["file_checksum_sha256"], structure["parser_version"], segment["source_hash"],
            segment["source_lang"], segment["target_lang"], segment["provider"],
            segment["engine_version"], segment["glossary_version"],
        )))

    def _billable(self, conn, structure, segments):
        misses = {}
        for segment in segments:
            if segment["provider"] != "baidu":
                continue
            key = self._key(structure, segment)
            if key not in misses and not conn.execute(
                "SELECT 1 FROM translation_cache WHERE cache_key=?", (key,),
            ).fetchone():
                misses[key] = len(segment["source_text"])
        return sum(misses.values())

    def _provider_gate(self, conn, literature_id, provider):
        item = self.structures.reader._owned(conn, "literature_items", literature_id)
        if provider == "baidu" and item["confidentiality_level"] == "confidential":
            raise ValidationError(CONFIDENTIAL)
        if provider not in ("baidu", "internal") or (provider == "internal" and self.internal is None):
            raise ValidationError("翻译服务不可用")

    def prepare_task(self, *, literature_id, scope_type="full", page_from=None, page_to=None,
                     include_options=None, selection_text=None, source_lang="auto", target_lang="zh",
                     provider="baidu", engine_version="v1", glossary_version="", operation_id=None):
        structure = self.structures.inspect(literature_id=literature_id)
        if structure["text_layer_status"] not in ("text", "font_issue"):
            raise ValidationError(structure["status_detail"])
        count = structure["page_count"]
        if scope_type == "full":
            page_from, page_to = 1, count
        elif scope_type in ("page", "selection"):
            page_to = page_from
        elif scope_type != "page_range":
            raise ValidationError("无效的翻译范围")
        if type(page_from) is not int or type(page_to) is not int or not 1 <= page_from <= page_to <= count:
            raise ValidationError("页码范围超出 PDF 页数")
        options = include_options if include_options is not None else {}
        if not isinstance(options, dict) or any(key not in OPTIONS.values() or type(value) is not bool
                                                for key, value in options.items()):
            raise ValidationError("无效的翻译内容选项")
        if any(not isinstance(value, str) or "|" in value for value in
               (source_lang, target_lang, provider, engine_version, glossary_version)):
            raise ValidationError("无效的翻译服务参数")
        if provider == "baidu" and (source_lang != "auto" or target_lang not in TARGET_LANGUAGES):
            raise ValidationError("无效的百度翻译语言参数")
        options_json = json.dumps(options, sort_keys=True)
        blocks = [b for b in structure["blocks"] if page_from <= b["page_index"] + 1 <= page_to]
        if scope_type == "selection":
            selection = selection_text.strip() if isinstance(selection_text, str) else ""
            block_ids = _selection_block_ids(selection, blocks) if selection else []
            if not block_ids:
                raise ValidationError("请在当前页选择可提取文字")
            anchor = next(block for block in blocks if block["id"] == block_ids[0])
            blocks = [dict(anchor, block_ids=block_ids, source_text=selection,
                           source_hash=source_hash(selection))]
        else:
            blocks = [b for b in blocks if b["block_type"] not in OPTIONS
                      or options.get(OPTIONS[b["block_type"]]) is True]
        if not blocks:
            raise ValidationError("翻译范围内没有文本")
        identity, now = uuid4().hex, utc_now_iso()
        chars = sum(len(b["source_text"]) for b in blocks)
        provenance = (provider, source_lang, target_lang, engine_version, glossary_version)
        with self.manager.transaction() as conn:
            self._provider_gate(conn, literature_id, provider)
            _, used, limit = self._quota(conn)
            billable = self._billable(conn, structure, (
                {**block, **dict(zip(PROVENANCE, provenance))} for block in blocks
            ))
            summary = {"used_chars": used, "monthly_limit_chars": limit,
                       "requires_outbound_confirmation": provider == "baidu", "page_count": count,
                       "quota_exceeded": billable > limit - used, "billable_chars": billable}
            if operation_id:
                prior = conn.execute("SELECT id FROM translation_tasks WHERE user_id=? AND operation_id=?",
                                     (self.user, operation_id)).fetchone()
                if prior:
                    previous = self._task(conn, prior["id"])
                    prior_hashes = [row[0] for row in conn.execute(
                        "SELECT source_hash FROM translation_segments WHERE task_id=? ORDER BY segment_order",
                        (prior["id"],),
                    )]
                    if (previous["structure_id"] != structure["id"]
                        or (previous["scope_type"], previous["page_from"], previous["page_to"])
                        != (scope_type, page_from, page_to)
                        or previous["include_options_json"] != options_json
                        or tuple(previous[k] for k in PROVENANCE) != provenance
                        or prior_hashes != [block["source_hash"] for block in blocks]):
                        raise ValidationError("操作标识已经用于不同请求")
                    return {**previous, **summary}
            fee = "外发文本可能计费，未收到响应的段落需核对费用" if provider == "baidu" else "内部翻译"
            conn.execute(
                """INSERT INTO translation_tasks(id,user_id,literature_id,structure_id,scope_type,page_from,
                   page_to,include_options_json,provider,source_lang,target_lang,engine_version,glossary_version,
                   status,total_segments,total_chars,estimated_fee_note,operation_id,created_at,updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,'pending_confirmation',?,?,?,?,?,?)""",
                (identity, self.user, literature_id, structure["id"], scope_type, page_from, page_to,
                 options_json, *provenance, len(blocks), chars, fee, operation_id, now, now),
            )
            for order, block in enumerate(blocks):
                reason = block["uncertain_reason"]
                conn.execute(
                    """INSERT INTO translation_segments(id,task_id,structure_id,block_id,page_index,
                       segment_order,split_index,block_ids_json,source_hash,source_text,alignment_type,alignment_status,segment_status,
                       uncertain_reason,provider,source_lang,target_lang,engine_version,glossary_version,updated_at)
                       VALUES (?,?,?,?,?,?,0,?,?,?,?,?,'pending',?,?,?,?,?,?,?)""",
                    (uuid4().hex, identity, structure["id"], block["id"], block["page_index"], order,
                     json.dumps(block.get("block_ids", [])), block["source_hash"], block["source_text"],
                     "N:1" if len(block.get("block_ids", [])) > 1 else "1:1",
                     "uncertain" if reason else "aligned",
                     reason, *provenance, now),
                )
            return {**self._task(conn, identity), **summary}

    def status(self, *, task_id, refresh=True):
        with self.manager.read_connection() as conn:
            task = self._task(conn, task_id)
        if refresh:
            self.structures.inspect(literature_id=task["literature_id"], include_blocks=False)
            with self.manager.read_connection() as conn:
                task = self._task(conn, task_id)
        return task

    def start_task(self, *, task_id, confirmed=False, operation_id=None):
        return self._enqueue(task_id, confirmed, {"pending_confirmation"}, operation_id)

    def resume_task(self, *, task_id, confirmed=False):
        return self._enqueue(task_id, confirmed, {"paused"})

    def retry_task(self, *, task_id, confirmed=False, mode="failed_only"):
        if mode != "failed_only":
            raise ValidationError("无效的重试模式")
        return self._enqueue(task_id, confirmed, {"partial", "failed", "cancelled"})

    def _enqueue(self, task_id, confirmed, allowed, operation_id=None):
        self.status(task_id=task_id)
        with self.lock:
            with self.manager.transaction() as conn:
                task = self._task(conn, task_id)
                if operation_id:
                    digest = source_hash(json.dumps(["reader/translation_start", task_id, confirmed is True]))
                    receipt = conn.execute(
                        "SELECT request_hash FROM operation_receipts WHERE user_id=? AND operation_id=?",
                        (self.user, operation_id),
                    ).fetchone()
                    if receipt:
                        if receipt["request_hash"] != digest:
                            raise ValidationError("操作标识已经用于不同请求")
                        return task
                if task_id in self.active:
                    raise ValidationError("请等待当前段落完成")
                if task["status"] not in allowed or task["error_code"] == "abandoned_pending":
                    raise ValidationError("当前状态无法启动翻译")
                self._provider_gate(conn, task["literature_id"], task["provider"])
                external = task["provider"] == "baidu"
                if external and confirmed is not True and not task["confirmed_outbound"]:
                    raise ValidationError("请确认外发后再开始翻译")
                structure = conn.execute("SELECT * FROM pdf_document_structures WHERE id=?",
                                         (task["structure_id"],)).fetchone()
                _, used, limit = self._quota(conn)
                pending = conn.execute(
                    "SELECT * FROM translation_segments WHERE task_id=? AND segment_status<>'completed'",
                    (task_id,),
                )
                needed = self._billable(conn, structure, pending)
                if needed > limit - used:
                    conn.execute("""UPDATE translation_tasks SET error_code='quota_exceeded',
                                    error_message='本月翻译额度不足', updated_at=? WHERE id=?""",
                                 (utc_now_iso(), task_id))
                    return self._task(conn, task_id)
                now = utc_now_iso()
                conn.execute("""UPDATE translation_tasks SET status='queued', confirmed_outbound=?,
                                confirmed_at=coalesce(confirmed_at,?),error_code=NULL,error_message=NULL,
                                updated_at=? WHERE id=?""",
                             (int(external), now if external else None, now, task_id))
                task = self._task(conn, task_id)
                if operation_id:
                    conn.execute("INSERT INTO operation_receipts VALUES (?,?,?,?,?)",
                                 (self.user, operation_id, digest, json.dumps(task), now))
            self.active.add(task_id)
            self.executor.submit(self._run, task_id)
            return task

    def pause_task(self, *, task_id):
        return self._stop(task_id, "paused", {"queued", "parsing", "translating"})

    def cancel_task(self, *, task_id):
        return self._stop(task_id, "cancelled", {"pending_confirmation", "queued", "parsing", "translating", "paused"})

    def _stop(self, task_id, status, allowed):
        with self.manager.transaction() as conn:
            task = self._task(conn, task_id)
            if task["status"] in allowed:
                conn.execute("""UPDATE translation_tasks SET status=?,updated_at=?,
                                error_code=CASE WHEN status='pending_confirmation'
                                    THEN 'abandoned_pending' ELSE error_code END
                                WHERE id=? AND user_id=?""", (status, utc_now_iso(), task_id, self.user))
            return self._task(conn, task_id)

    def recover_interrupted(self):
        with self.manager.transaction() as conn:
            recovered = conn.execute(
                """UPDATE translation_segments SET segment_status='failed',error_code='needs_check'
                   WHERE segment_status='in_flight' AND task_id IN
                       (SELECT id FROM translation_tasks WHERE user_id=?)
                   RETURNING task_id""", (self.user,),
            ).fetchall()
            affected = {row[0] for row in recovered}
            tasks = conn.execute("""
                SELECT t.id, t.status, t.total_segments,
                       count(CASE WHEN s.segment_status='completed' THEN 1 END) AS completed,
                       count(CASE WHEN s.segment_status='failed' THEN 1 END) AS failed,
                       count(s.id) AS actual
                FROM translation_tasks t LEFT JOIN translation_segments s ON s.task_id=t.id
                WHERE t.user_id=? GROUP BY t.id
            """, (self.user,)).fetchall()
            for task in tasks:
                interrupted = task["id"] in affected
                if task["status"] not in ("queued", "parsing", "translating") and not interrupted:
                    continue
                complete = 0 < task["total_segments"] == task["actual"] == task["completed"]
                status = "completed" if complete else (
                    "paused" if task["status"] in ("queued", "parsing", "translating") else task["status"]
                )
                conn.execute("""UPDATE translation_tasks SET status=?, completed_segments=?,
                                failed_segments=?, error_code=coalesce(?,error_code), updated_at=?
                                WHERE id=?""",
                             (status, task["completed"], task["failed"],
                              "needs_check" if interrupted else None, utc_now_iso(), task["id"]))

    def _run(self, task_id):
        try:
            self.status(task_id=task_id)
            with self.manager.read_connection() as conn:
                segments = list(conn.execute(
                    """SELECT * FROM translation_segments WHERE task_id=?
                       AND segment_status<>'completed' ORDER BY segment_order""", (task_id,)))
            for segment in segments:
                if not self._process(task_id, segment):
                    break
        except Exception:
            with self.manager.transaction() as conn:
                conn.execute("""UPDATE translation_tasks SET status=CASE WHEN completed_segments>0
                                THEN 'partial' ELSE 'failed' END,error_code='translation_failed',updated_at=?
                                WHERE id=? AND status IN ('queued','parsing','translating')""",
                             (utc_now_iso(), task_id))
        finally:
            with self.lock:
                with self.manager.transaction() as conn:
                    conn.execute("""UPDATE translation_tasks SET status=CASE WHEN failed_segments=0
                                    THEN 'completed' WHEN completed_segments>0 THEN 'partial' ELSE 'failed' END,
                                    updated_at=? WHERE id=? AND status IN ('queued','parsing','translating')""",
                                 (utc_now_iso(), task_id))
                self.active.discard(task_id)

    def _process(self, task_id, segment):
        with self.manager.transaction() as conn:
            task = self._task(conn, task_id)
            if task["status"] not in ("queued", "parsing", "translating"):
                return False
            self._provider_gate(conn, task["literature_id"], task["provider"])
            structure = conn.execute("SELECT * FROM pdf_document_structures WHERE id=?",
                                     (task["structure_id"],)).fetchone()
            key = self._key(structure, segment)
            cached = conn.execute("SELECT translated_text FROM translation_cache WHERE cache_key=?",
                                  (key,)).fetchone()
            now = utc_now_iso()
            if cached:
                self._checkpoint(conn, task_id, segment, cached[0], None)
                return True
            if task["provider"] == "baidu":
                if not task["confirmed_outbound"]:
                    raise ValidationError("请确认外发后再开始翻译")
                month, used, limit = self._quota(conn)
                chars = len(segment["source_text"])
                if used + chars > limit:
                    conn.execute("""UPDATE translation_tasks SET status=CASE WHEN completed_segments>0
                                    THEN 'partial' ELSE 'failed' END,error_code='quota_exceeded',
                                    error_message='本月翻译额度不足',updated_at=? WHERE id=?""", (now, task_id))
                    return False
            conn.execute("UPDATE translation_tasks SET status='translating',updated_at=? WHERE id=?",
                         (now, task_id))
            conn.execute("""UPDATE translation_segments SET segment_status='in_flight',updated_at=?
                            WHERE id=?""", (now, segment["id"]))
        result, error = None, None
        try:
            if task["provider"] == "baidu":
                if self.translation is None:
                    raise TranslationError("not_configured")
                result = self.translation.translate(segment["source_text"], confirmed=True,
                                                    source=task["source_lang"],
                                                    target=task["target_lang"])["response_text"]
            else:
                result = self.internal(segment["source_text"], task["source_lang"], task["target_lang"])
            if not isinstance(result, str) or not result.strip():
                raise ValueError()
        except TranslationError as exc:
            result = None
            error = exc.code if exc.code not in {
                "timeout", "network_error", "http_error", "invalid_response", "52001", "52002",
            } else "needs_check"
        except Exception:
            result, error = None, "needs_check" if task["provider"] == "baidu" else "translation_failed"
        with self.manager.transaction() as conn:
            if task["provider"] == "baidu" and (result is not None or error == "needs_check"):
                conn.execute("""INSERT INTO translation_quota_usage(user_id,month_key,used_chars)
                                VALUES (?,?,?) ON CONFLICT(user_id,month_key)
                                DO UPDATE SET used_chars=used_chars+excluded.used_chars""",
                             (self.user, month, chars))
            if result is not None:
                conn.execute("INSERT OR IGNORE INTO translation_cache VALUES (?,?,?,?,?,?,?,?)",
                             (key, result, *(segment[k] for k in PROVENANCE), utc_now_iso()))
            self._checkpoint(conn, task_id, segment, result, error)
            if error not in (None, "needs_check", "translation_failed"):
                message = ERROR_MESSAGES.get(error, "外部翻译服务返回错误，请检查配置或额度")
                conn.execute("""UPDATE translation_tasks SET error_message=?,
                                status=CASE WHEN status IN ('queued','parsing','translating')
                                    THEN CASE WHEN completed_segments>0 THEN 'partial' ELSE 'failed' END
                                    ELSE status END WHERE id=?""", (message, task_id))
                return False
        return True

    @staticmethod
    def _checkpoint(conn, task_id, segment, result, error):
        now = utc_now_iso()
        ids = FullTranslationService._block_ids(segment)
        count = 0
        if len(ids) == 1:
            count = conn.execute("""
                SELECT count(*) FROM translation_segments s WHERE s.task_id=? AND (
                    (s.block_ids_json='[]' AND s.block_id=?) OR
                    EXISTS (SELECT 1 FROM json_each(s.block_ids_json) WHERE value=?)
                )
            """, (task_id, ids[0], ids[0])).fetchone()[0]
        alignment_type = FullTranslationService._alignment(ids, count)
        alignment_status = ("unmatched" if alignment_type == "unmatched" else
                            "uncertain" if segment["uncertain_reason"] else "aligned")
        conn.execute("""UPDATE translation_segments SET translated_text=?,segment_status=?,error_code=?,
                        alignment_type=?,alignment_status=?,updated_at=? WHERE id=?""",
                     (result, "failed" if error else "completed", error,
                      alignment_type, alignment_status, now, segment["id"]))
        conn.execute("""UPDATE translation_tasks SET
                        completed_segments=(SELECT count(*) FROM translation_segments
                            WHERE task_id=? AND segment_status='completed'),
                        failed_segments=(SELECT count(*) FROM translation_segments
                            WHERE task_id=? AND segment_status='failed'),
                        error_code=coalesce(?,error_code),updated_at=? WHERE id=?""",
                     (task_id, task_id, error, now, task_id))

    @staticmethod
    def _block_ids(segment):
        ids = json.loads(segment["block_ids_json"])
        return list(dict.fromkeys(ids or ([segment["block_id"]] if segment["block_id"] else [])))

    @staticmethod
    def _alignment(ids, count):
        if len(ids) > 1:
            return "N:1"
        if not ids:
            return "unmatched"
        return "1:N" if count > 1 else "1:1"

    def translation_view(self, *, literature_id, task_id=None):
        structure = self.structures.inspect(literature_id=literature_id)
        with self.manager.read_connection() as conn:
            if task_id:
                task = self._task(conn, task_id)
                if task["literature_id"] != literature_id:
                    raise ValidationError("任务与文献不匹配")
                if task["structure_id"] != structure["id"]:
                    structure = dict(conn.execute(
                        "SELECT * FROM pdf_document_structures WHERE id=?", (task["structure_id"],),
                    ).fetchone())
                    structure["blocks"] = [dict(block) for block in conn.execute(
                        """SELECT * FROM pdf_structure_blocks WHERE structure_id=?
                           ORDER BY page_index, block_order""", (structure["id"],),
                    )]
            else:
                task = conn.execute("""SELECT * FROM translation_tasks WHERE structure_id=? AND user_id=?
                                       AND status <> 'pending_confirmation'
                                       AND error_code IS NOT 'abandoned_pending'
                                       ORDER BY created_at DESC,rowid DESC LIMIT 1""",
                                    (structure["id"], self.user)).fetchone()
            segments = [] if task is None or task["structure_id"] != structure["id"] else [
                dict(row) for row in conn.execute(
                    "SELECT * FROM translation_segments WHERE task_id=? ORDER BY segment_order", (task["id"],))]
        blocks = {block["id"]: block for block in structure["blocks"]}
        references = [self._block_ids(segment) for segment in segments]
        rank = {identity: order for order, identity in enumerate(blocks)}
        counts = Counter(identity for ids in references for identity in ids)
        by_block = defaultdict(list)
        merged_blocks = set()
        unmatched = []
        for segment, ids in zip(segments, references):
            segment["alignment_type"] = self._alignment(ids, counts[ids[0]] if ids else 0)
            segment["block_ids"] = ids
            # Anchor merged output once, and expose every covered block on its pair.
            anchor = min((identity for identity in ids if identity in rank), key=rank.get, default=None)
            if anchor is None:
                unmatched.append(segment)
            else:
                by_block[anchor].append(segment)
                merged_blocks.update(identity for identity in ids if identity != anchor)

        def pair(block, matches):
            covered = {identity for segment in matches for identity in segment["block_ids"]}
            if block is not None:
                covered.add(block["id"])
            ordered = sorted(covered.intersection(blocks), key=rank.get)
            return {"block": block, "blocks": [blocks[identity] for identity in ordered],
                    "segments": matches, "segment": matches[0] if matches else None,
                    "covered_by_merged_segment": block is not None and block["id"] in merged_blocks}
        pages = [{"page_index": i, "total_segments": 0, "completed_segments": 0}
                 for i in range(structure["page_count"])]
        for segment in segments:
            page = pages[segment["page_index"]]
            page["total_segments"] += 1
            page["completed_segments"] += int(segment["segment_status"] == "completed")
        return {"structure": structure, "task": dict(task) if task else None, "pages": pages,
                "in_flight_segments": sum(s["segment_status"] == "in_flight" for s in segments),
                "pairs": [pair(b, by_block[b["id"]]) for b in structure["blocks"]]
                + [pair(None, [s]) for s in unmatched]}

    def report_error(self, *, segment_id, reason_type, comment_text=""):
        if not isinstance(reason_type, str) or not reason_type.strip() or len(reason_type) > 100:
            raise ValidationError("请选择错译原因")
        if comment_text is None:
            comment_text = ""
        if not isinstance(comment_text, str):
            raise ValidationError("错译备注必须为文本")
        comment_text = comment_text.strip()
        if len(comment_text) > 2000:
            raise ValidationError("错译备注不能超过 2000 字符")
        with self.manager.transaction() as conn:
            row = conn.execute("""SELECT t.literature_id FROM translation_segments s
                                  JOIN translation_tasks t ON t.id=s.task_id
                                  WHERE s.id=? AND t.user_id=?""", (segment_id, self.user)).fetchone()
            if row is None:
                raise ValidationError("翻译段落不存在")
            identity = uuid4().hex
            conn.execute("INSERT INTO translation_error_reports VALUES (?,?,?,?,?,?,?)",
                         (identity, self.user, row[0], segment_id, reason_type, comment_text, utc_now_iso()))
        return {"id": identity}

    def close(self):
        with self.manager.transaction() as conn:
            conn.execute("""UPDATE translation_tasks SET status='paused',updated_at=?
                            WHERE user_id=? AND status IN ('queued','parsing','translating')""",
                         (utc_now_iso(), self.user))
        self.executor.shutdown(wait=False)
