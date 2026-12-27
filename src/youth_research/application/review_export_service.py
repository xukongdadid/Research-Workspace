from __future__ import annotations

"""PDF export for immutable daily-review evidence.

The exporter deliberately reads only locked or abandoned daily reviews.  Drafts
remain live workspace state and must never leak into an archival PDF.
"""

import hashlib
import html
import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any
from uuid import uuid4

from PySide6.QtCore import QMarginsF
from PySide6.QtGui import QPageLayout, QPageSize, QPdfWriter, QTextDocument

from youth_research.application.task_calendar_service import ValidationError
from youth_research.domain.entities.base import utc_now_iso
from youth_research.infrastructure.database.connection import ConnectionManager


STATUS_LABELS = {
    "locked": "已锁定",
    "abandoned": "已放弃",
}
TASK_RESULT_LABELS = {
    "completed": "已完成",
    "incomplete": "未完成",
    None: "未填写",
}
TRANSACTION_LABELS = {
    "income": "收入",
    "cash_expense": "现金支出",
    "credit_expense": "信用支出",
    "transfer": "转账",
    "credit_repayment": "信用还款",
    "adjustment": "调整",
}


@dataclass(frozen=True)
class ReviewExportResult:
    export_id: str
    output_path: Path
    source_review_count: int
    checksum_sha256: str
    file_size_bytes: int


class ReviewExportService:
    """Create monthly/yearly archival PDFs from immutable daily reviews."""

    def __init__(self, connection_manager: ConnectionManager) -> None:
        self.connection_manager = connection_manager

    def export_pdf(
        self,
        *,
        user_id: str,
        export_scope: str,
        period_start: str,
        period_end: str,
        output_path: str | Path,
        image_mode: str = "attachment_index",
        conflict_strategy: str | None = None,
        custom_subtitle: str | None = None,
        periodic_review_id: str | None = None,
    ) -> ReviewExportResult:
        if export_scope not in {"monthly", "yearly"}:
            raise ValidationError("导出范围必须是月度或年度")
        if image_mode not in {"embedded", "attachment_index"}:
            raise ValidationError("图片导出方式无效")
        if conflict_strategy not in {None, "overwrite", "save_as_new"}:
            raise ValidationError("文件冲突处理方式无效")
        try:
            start = date.fromisoformat(period_start)
            end = date.fromisoformat(period_end)
        except ValueError as exc:
            raise ValidationError("导出日期格式无效") from exc
        if end < start:
            raise ValidationError("导出结束日期不能早于开始日期")

        target = Path(output_path).expanduser().resolve()
        if target.suffix.lower() != ".pdf":
            target = target.with_suffix(".pdf")
        target = self._resolve_conflict(target, conflict_strategy)
        target.parent.mkdir(parents=True, exist_ok=True)

        payload = self._collect_payload(
            user_id=user_id,
            period_start=start.isoformat(),
            period_end=end.isoformat(),
        )
        if not payload["days"]:
            raise ValidationError("所选时间范围内没有已锁定或已放弃的日复盘")

        export_id = str(uuid4())
        now = utc_now_iso()
        source_ids = [day["review_id"] for day in payload["days"]]
        source_fingerprint = _fingerprint(payload["days"])
        with self.connection_manager.transaction() as conn:
            conn.execute(
                """
                INSERT INTO review_export_records(
                    id, user_id, periodic_review_id, export_scope, period_start,
                    period_end, source_review_ids_json, source_fingerprint,
                    export_status, image_mode, conflict_strategy, output_path,
                    file_name, custom_subtitle, export_options_json, started_at,
                    created_at, updated_at, version
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'processing', ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
                """,
                (
                    export_id,
                    user_id,
                    periodic_review_id,
                    export_scope,
                    start.isoformat(),
                    end.isoformat(),
                    json.dumps(source_ids, ensure_ascii=False),
                    source_fingerprint,
                    image_mode,
                    conflict_strategy,
                    str(target),
                    target.name,
                    custom_subtitle,
                    json.dumps({"format": "pdf", "image_mode": image_mode}, ensure_ascii=False),
                    now,
                    now,
                    now,
                ),
            )

        try:
            self._write_pdf(
                target,
                export_scope=export_scope,
                period_start=start.isoformat(),
                period_end=end.isoformat(),
                subtitle=custom_subtitle,
                payload=payload,
                image_mode=image_mode,
            )
            checksum = _sha256_file(target)
            size = target.stat().st_size
            completed_at = utc_now_iso()
            with self.connection_manager.transaction() as conn:
                conn.execute(
                    """
                    UPDATE review_export_records
                    SET export_status = 'completed', file_checksum_sha256 = ?,
                        file_size_bytes = ?, completed_at = ?, updated_at = ?,
                        version = version + 1
                    WHERE id = ?
                    """,
                    (checksum, size, completed_at, completed_at, export_id),
                )
            return ReviewExportResult(export_id, target, len(source_ids), checksum, size)
        except Exception as exc:
            failed_at = utc_now_iso()
            with self.connection_manager.transaction() as conn:
                conn.execute(
                    """
                    UPDATE review_export_records
                    SET export_status = 'failed', error_message = ?, updated_at = ?,
                        version = version + 1
                    WHERE id = ?
                    """,
                    (str(exc), failed_at, export_id),
                )
            raise

    def list_exports(self, *, user_id: str, limit: int = 100) -> list[dict[str, Any]]:
        conn = self.connection_manager.connect()
        try:
            rows = conn.execute(
                """
                SELECT * FROM review_export_records
                WHERE user_id = ?
                ORDER BY created_at DESC LIMIT ?
                """,
                (user_id, max(1, int(limit))),
            ).fetchall()
            return [dict(row) for row in rows]
        finally:
            conn.close()

    def _resolve_conflict(self, target: Path, strategy: str | None) -> Path:
        if not target.exists():
            return target
        if strategy == "overwrite":
            return target
        if strategy == "save_as_new":
            counter = 2
            while True:
                candidate = target.with_name(f"{target.stem} ({counter}){target.suffix}")
                if not candidate.exists():
                    return candidate
                counter += 1
        raise ValidationError("目标文件已存在，请选择覆盖或另存为")

    def _collect_payload(self, *, user_id: str, period_start: str, period_end: str) -> dict[str, Any]:
        conn = self.connection_manager.connect()
        try:
            rows = conn.execute(
                """
                SELECT drs.*, rr.title, rr.updated_at AS record_updated_at
                FROM daily_review_sessions drs
                JOIN review_records rr ON rr.id = drs.review_id AND rr.is_deleted = 0
                WHERE drs.user_id = ? AND drs.review_date BETWEEN ? AND ?
                  AND drs.main_status IN ('locked','abandoned')
                ORDER BY drs.review_date
                """,
                (user_id, period_start, period_end),
            ).fetchall()
            days: list[dict[str, Any]] = []
            all_attachments: list[dict[str, Any]] = []
            for row in rows:
                day = dict(row)
                review_id = str(day["review_id"])
                day["tasks"] = [dict(item) for item in conn.execute(
                    """
                    SELECT * FROM daily_review_task_items
                    WHERE review_id = ?
                    ORDER BY CASE group_type
                        WHEN 'due_today' THEN 0
                        WHEN 'completed_today' THEN 1 ELSE 2 END,
                        COALESCE(source_due_at, '9999-12-31'), source_title
                    """,
                    (review_id,),
                ).fetchall()]
                day["finance"] = [dict(item) for item in conn.execute(
                    """
                    SELECT * FROM daily_review_finance_items
                    WHERE review_id = ? ORDER BY occurred_at, id
                    """,
                    (review_id,),
                ).fetchall()]
                day["attachments"] = self._attachments_for_day(conn, review_id, day["tasks"], day["finance"])
                all_attachments.extend(day["attachments"])
                days.append(day)
            return {"days": days, "attachments": _dedupe_attachments(all_attachments)}
        finally:
            conn.close()

    def _attachments_for_day(
        self,
        conn,
        review_id: str,
        tasks: list[dict[str, Any]],
        finance: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        entities: list[tuple[str, str]] = [("review_record", review_id)]
        entities.extend(("task", str(item["source_task_id"])) for item in tasks if item.get("source_task_id"))
        entities.extend(
            ("transaction", str(item["source_transaction_id"]))
            for item in finance
            if item.get("source_transaction_id")
        )
        results: list[dict[str, Any]] = []
        for entity_type, entity_id in entities:
            results.extend(dict(row) for row in conn.execute(
                """
                SELECT a.*, al.entity_type, al.entity_id, al.link_role
                FROM attachment_links al
                JOIN attachments a ON a.id = al.attachment_id AND a.is_deleted = 0
                WHERE al.entity_type = ? AND al.entity_id = ?
                ORDER BY a.display_name
                """,
                (entity_type, entity_id),
            ).fetchall())
        return _dedupe_attachments(results)

    def _write_pdf(
        self,
        target: Path,
        *,
        export_scope: str,
        period_start: str,
        period_end: str,
        subtitle: str | None,
        payload: dict[str, Any],
        image_mode: str,
    ) -> None:
        writer = QPdfWriter(str(target))
        writer.setTitle(f"科研工作站{('月度' if export_scope == 'monthly' else '年度')}复盘")
        writer.setCreator("科研工作站")
        writer.setResolution(144)
        writer.setPageLayout(QPageLayout(
            QPageSize(QPageSize.PageSizeId.A4),
            QPageLayout.Orientation.Portrait,
            QMarginsF(14, 14, 14, 14),
            QPageLayout.Unit.Millimeter,
        ))
        document = QTextDocument()
        document.setDocumentMargin(24)
        document.setHtml(self._build_html(
            export_scope=export_scope,
            period_start=period_start,
            period_end=period_end,
            subtitle=subtitle,
            payload=payload,
            image_mode=image_mode,
        ))
        document.print_(writer)

    def _build_html(
        self,
        *,
        export_scope: str,
        period_start: str,
        period_end: str,
        subtitle: str | None,
        payload: dict[str, Any],
        image_mode: str,
    ) -> str:
        scope_label = "月度" if export_scope == "monthly" else "年度"
        days = payload["days"]
        parts = [
            "<html><head><meta charset='utf-8'><style>",
            _PDF_CSS,
            "</style></head><body>",
            "<section class='cover'>",
            f"<div class='eyebrow'>科研工作站 · {scope_label}归档</div>",
            f"<h1>{scope_label}复盘报告</h1>",
            f"<p class='period'>{html.escape(period_start)} — {html.escape(period_end)}</p>",
            f"<p class='subtitle'>{html.escape(subtitle or '把行动、账目与思考留在同一条时间线上')}</p>",
            f"<p class='meta'>纳入 {len(days)} 份已锁定或已放弃的日复盘</p>",
            "</section>",
            "<section class='page-break'><h2>目录</h2><table class='toc'>",
        ]
        for index, day in enumerate(days, start=1):
            parts.append(
                f"<tr><td>{index:02d}</td><td>{html.escape(str(day['review_date']))}</td>"
                f"<td>{STATUS_LABELS.get(str(day['main_status']), str(day['main_status']))}</td></tr>"
            )
        parts.append("</table></section>")

        for day in days:
            parts.extend(self._day_html(day, image_mode=image_mode))

        parts.append("<section class='page-break'><h2>积分与状态附录</h2>")
        for day in days:
            points = _safe_json(day.get("point_snapshot_json"), {})
            state = _safe_json(day.get("state_snapshot_json"), {})
            parts.append(f"<h3>{html.escape(str(day['review_date']))}</h3>")
            parts.append("<table><tr><th>积分快照</th><th>状态快照</th></tr><tr>")
            parts.append(f"<td><pre>{html.escape(_pretty_snapshot(points))}</pre></td>")
            parts.append(f"<td><pre>{html.escape(_pretty_snapshot(state))}</pre></td></tr></table>")
        parts.append("</section>")

        parts.append("<section class='page-break'><h2>附件索引</h2>")
        if payload["attachments"]:
            parts.append("<table><tr><th>名称</th><th>关联内容</th><th>类型</th><th>位置</th></tr>")
            for attachment in payload["attachments"]:
                location = attachment.get("managed_path") or attachment.get("original_path") or "—"
                parts.append(
                    "<tr>"
                    f"<td>{html.escape(str(attachment.get('display_name') or '未命名附件'))}</td>"
                    f"<td>{html.escape(str(attachment.get('entity_type') or ''))}</td>"
                    f"<td>{html.escape(str(attachment.get('mime_type') or attachment.get('file_extension') or '文件'))}</td>"
                    f"<td class='path'>{html.escape(str(location))}</td>"
                    "</tr>"
                )
            parts.append("</table>")
        else:
            parts.append("<p class='muted'>本期没有关联附件。</p>")
        parts.append("</section></body></html>")
        return "".join(parts)

    def _day_html(self, day: dict[str, Any], *, image_mode: str) -> list[str]:
        status = STATUS_LABELS.get(str(day["main_status"]), str(day["main_status"]))
        parts = [
            "<section class='page-break day'>",
            f"<div class='eyebrow'>{html.escape(str(day['review_date']))} · {status}</div>",
            f"<h2>{html.escape(str(day.get('title') or '日复盘'))}</h2>",
            "<h3>任务复盘</h3>",
        ]
        tasks = day["tasks"]
        if tasks:
            parts.append("<table><tr><th>任务</th><th>结果</th><th>后续</th><th>备注</th></tr>")
            for task in tasks:
                followup = str(task.get("followup_action") or "—")
                if task.get("followup_due_at"):
                    followup += f" · {task['followup_due_at']}"
                parts.append(
                    "<tr>"
                    f"<td>{html.escape(str(task.get('source_title') or ''))}</td>"
                    f"<td>{TASK_RESULT_LABELS.get(task.get('review_result'), '未填写')}</td>"
                    f"<td>{html.escape(followup)}</td>"
                    f"<td>{html.escape(str(task.get('note') or '—'))}</td>"
                    "</tr>"
                )
            parts.append("</table>")
        else:
            parts.append("<p class='muted'>当天没有纳入任务。</p>")

        finance = day["finance"]
        income = sum(int(item["amount_cents"]) for item in finance if item["transaction_type"] == "income")
        expense = sum(
            int(item["amount_cents"])
            for item in finance
            if item["transaction_type"] in {"cash_expense", "credit_expense"}
        )
        parts.extend([
            "<h3>财务复盘</h3>",
            f"<p class='metrics'><b>收入</b> ¥{income / 100:.2f} &nbsp;&nbsp; "
            f"<b>支出</b> ¥{expense / 100:.2f} &nbsp;&nbsp; <b>结余</b> ¥{(income - expense) / 100:.2f}</p>",
        ])
        if finance:
            parts.append("<table><tr><th>时间</th><th>类型</th><th>分类</th><th>金额</th></tr>")
            for item in finance:
                sign = "+" if item["transaction_type"] == "income" else "−"
                parts.append(
                    "<tr>"
                    f"<td>{html.escape(str(item.get('occurred_at') or ''))}</td>"
                    f"<td>{TRANSACTION_LABELS.get(str(item['transaction_type']), str(item['transaction_type']))}</td>"
                    f"<td>{html.escape(str(item.get('category_name') or '未分类'))}</td>"
                    f"<td>{sign}¥{int(item['amount_cents']) / 100:.2f}</td>"
                    "</tr>"
                )
            parts.append("</table>")
        else:
            parts.append("<p class='muted'>当天没有正式账目记录。</p>")

        parts.extend(["<h3>总结</h3>", _markdown_to_html(str(day.get("summary_markdown") or ""))])
        if image_mode == "embedded":
            images = [item for item in day["attachments"] if str(item.get("mime_type") or "").startswith("image/")]
            if images:
                parts.append("<h3>图片附件</h3><div class='images'>")
                for item in images:
                    path = item.get("managed_path") or item.get("original_path")
                    if path and Path(str(path)).exists():
                        uri = Path(str(path)).resolve().as_uri()
                        parts.append(
                            f"<figure><img src='{html.escape(uri)}'/>"
                            f"<figcaption>{html.escape(str(item.get('display_name') or '图片'))}</figcaption></figure>"
                        )
                parts.append("</div>")
        parts.append("</section>")
        return parts


def _markdown_to_html(markdown: str) -> str:
    if not markdown.strip():
        return "<p class='muted'>未填写总结。</p>"
    document = QTextDocument()
    document.setMarkdown(markdown)
    body = document.toHtml()
    start = body.find("<body")
    start = body.find(">", start) + 1 if start >= 0 else 0
    end = body.rfind("</body>")
    return body[start:end if end >= 0 else None]


def _safe_json(raw: Any, default: Any) -> Any:
    if raw in {None, ""}:
        return default
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(str(raw))
    except (TypeError, ValueError, json.JSONDecodeError):
        return default


def _pretty_snapshot(value: Any) -> str:
    if not value:
        return "无快照"
    if isinstance(value, dict):
        return "\n".join(f"{key}: {item}" for key, item in value.items())
    return str(value)


def _fingerprint(days: list[dict[str, Any]]) -> str:
    source = [
        {
            "id": day["review_id"],
            "version": day.get("version"),
            "updated_at": day.get("updated_at"),
            "status": day.get("main_status"),
        }
        for day in days
    ]
    return hashlib.sha256(json.dumps(source, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def _dedupe_attachments(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    deduped: dict[str, dict[str, Any]] = {}
    for item in items:
        deduped.setdefault(str(item["id"]), item)
    return list(deduped.values())


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


_PDF_CSS = """
@page { size: A4; margin: 16mm; }
body { color: #14213d; font-family: 'Microsoft YaHei UI', 'Microsoft YaHei', sans-serif; font-size: 10pt; line-height: 1.55; }
h1 { color: #0a6f68; font-size: 31pt; margin: 16px 0 8px; }
h2 { color: #0a6f68; font-size: 21pt; border-bottom: 2px solid #bce5e1; padding-bottom: 8px; }
h3 { color: #20445c; font-size: 13pt; margin-top: 18px; }
.cover { text-align: center; padding-top: 190px; }
.cover .period { font-size: 17pt; color: #33556d; }
.cover .subtitle { color: #557086; margin-top: 28px; }
.cover .meta { color: #6c8292; margin-top: 100px; }
.eyebrow { color: #008f83; font-weight: 700; letter-spacing: 1px; }
.page-break { page-break-before: always; }
table { border-collapse: collapse; width: 100%; margin: 8px 0 16px; }
th { background: #e8f6f4; color: #195953; font-weight: 700; }
th, td { border: 1px solid #d7e4eb; padding: 7px 8px; vertical-align: top; }
.toc td:first-child { color: #008f83; font-weight: 700; width: 48px; }
.toc td:last-child { text-align: right; color: #60788a; }
.muted { color: #78909f; }
.metrics { background: #f1f8f7; border-left: 4px solid #21a69a; padding: 10px 12px; }
.path { font-size: 8pt; color: #60788a; word-break: break-all; }
pre { white-space: pre-wrap; font-family: 'Microsoft YaHei UI', sans-serif; font-size: 9pt; }
.images { text-align: center; }
figure { margin: 12px 0; page-break-inside: avoid; }
img { max-width: 520px; max-height: 480px; }
figcaption { color: #60788a; font-size: 9pt; }
"""
