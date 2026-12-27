"""Versioned bridge endpoints for the personal workbench and cancellable file jobs."""
from __future__ import annotations

import hashlib
import json
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import asdict, is_dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from .archive_data import ArchiveData
from .research_finance import ResearchFinanceService
from .full_translation_service import FullTranslationService
from .life_vault_service import guard_private_write
from youth_research.application.pre_submission_check_service import PreSubmissionCheckService
from youth_research.application.backup_migration_service import BackupService
from youth_research.application.personal_finance import PersonalFinance
from youth_research.application.personal_reader import PersonalReader
from youth_research.application.personal_research import PersonalResearch, reject_schema_bypass
from youth_research.application.task_calendar_service import ValidationError
from youth_research.domain.entities.base import utc_now_iso
from youth_research.infrastructure.database.connection import ConnectionManager
from youth_research.infrastructure.database.health import check_database_health


RESEARCH_FINANCE_MUTATIONS = frozenset({
    "finance/platform_allocations/save",
    "finance/research_transfer_requests/create",
    "finance/research_transfer_requests/decide",
    "finance/migration_ack",
    "finance/research_group/save",
    "finance/research_book/save",
    "finance/research_book/status",
    "finance/research_account/create",
    "finance/research_book/record",
    "finance/research_transfer",
    "finance/vouchers/create",
    "finance/vouchers/settle",
    "finance/vouchers/cancel",
})


class JobCancelled(Exception):
    pass


def serializable(value):
    if is_dataclass(value):
        return asdict(value)
    if isinstance(value,Path):
        return str(value)
    raise TypeError(type(value).__name__)


class PersonalWorkbench(ArchiveData):
    def __init__(self,service, *, translation=None, internal_translation=None, authenticated=False):
        self.authenticated = authenticated
        self.service=service
        self.manager=service.connection_manager
        self.user=service.user_id
        self.finance=PersonalFinance(service)
        self.research_finance = ResearchFinanceService(service)
        self.research=PersonalResearch(service)
        self.pre_submission = PreSubmissionCheckService(self.research)
        self.reader=PersonalReader(service)
        self.structures = self.reader.structures
        self.full_translation = FullTranslationService(self.structures, translation, internal=internal_translation)
        self.full_translation.recover_interrupted()
        self.executor=ThreadPoolExecutor(max_workers=2,thread_name_prefix='dws-files')
        self.stopping=threading.Event()
        self._backup_lock=threading.Lock()
        self._cancel_events={}
        self._live_progress={}
        with self.manager.transaction() as conn:
            conn.execute("UPDATE background_jobs SET status='interrupted',message='程序退出时任务未完成，可重新启动',updated_at=? WHERE user_id=? AND status IN ('queued','running')",(utc_now_iso(),self.user))
        self.timer=threading.Thread(target=self._backup_loop,daemon=True,name='dws-backup-schedule')
        if not authenticated:
            self.timer.start()

    def close(self):
        self.stopping.set()
        self.full_translation.close()
        with self.manager.transaction() as conn:
            conn.execute("UPDATE background_jobs SET cancel_requested=1 WHERE user_id=? AND status IN ('queued','running')",(self.user,))
        self.executor.shutdown(wait=False,cancel_futures=True)

    def dispatch(self,action,params):
        handlers={
            "finance/migration_status": self.research_finance.migration_status,
            "finance/migration_ack": self.research_finance.acknowledge_migration,
            "finance/platform_allocations/get": self.finance.get_platform_allocations,
            "finance/platform_allocations/save": self.finance.save_platform_allocations,
            "finance/research_transfer_requests/list": self.research_finance.list_transfer_requests,
            "finance/research_transfer_requests/create": self.research_finance.create_transfer_request,
            "finance/research_transfer_requests/decide": self.research_finance.decide_transfer_request,
            "finance/research_report": self.research_finance.research_report,
            "finance/quality_audit": self.research_finance.quality_audit,
            "finance/research_workspace": self.research_finance.list_workspace,
            "finance/research_group/save": self.research_finance.save_group,
            "finance/research_book/save": self.research_finance.save_book,
            "finance/research_book/status": self.research_finance.set_book_status,
            "finance/research_account/create": self.research_finance.create_book_account,
            "finance/research_book/transactions": self.research_finance.book_transactions,
            "finance/research_book/record": self.research_finance.record_book_entry,
            "finance/research_transfer": self.research_finance.record_internal_transfer,
            "finance/vouchers/list": self.research_finance.list_vouchers,
            "finance/vouchers/create": self.research_finance.create_voucher,
            "finance/vouchers/settle": self.research_finance.settle_voucher,
            "finance/vouchers/cancel": self.research_finance.cancel_voucher,
            'finance/platform_auxiliary':self.finance.platform_auxiliary,
            'finance/ledger':self.finance.ledger,'finance/record':self.finance.record,'finance/refund':self.finance.refund,
            'finance/budget':self.finance.budget,'finance/overview':self.finance.overview,'finance/schedule':self.finance.schedule,
            'finance/confirm_occurrence':self.finance.confirm_occurrence,'finance/reconcile':self.finance.reconcile,
            'finance/import_preview':self.finance.import_preview,'finance/import_confirm':self.finance.import_confirm,'finance/import_undo':self.finance.import_undo,
            'assets/schemas': self.research.asset_schemas,
            'assets/create': self.research.asset_create,
            'research/project_security': self.research.project_security,
            'research/pre_submission_check': self.pre_submission.run_check,
            'research/pre_submission_check_confirm': self.pre_submission.confirm_or_register_exception,
            'research/pre_submission_exception': self.pre_submission.confirm_or_register_exception,
            'assets/preview':self.research.asset_preview,'assets/list':self.research.assets,'assets/detail':self.research.asset_detail,'assets/update':self.research.asset_update,
            'assets/import':self.research.asset_import,'assets/verify':self.research.asset_verify,'assets/version':self.research.asset_version,
            'assets/restore':self.research.asset_restore,'assets/relocate':self.research.asset_relocate,
            'research/experiment_detail':self.research.experiment_detail,'research/stages':self.research.stages,'research/experiment_bind':self.research.experiment_bind,'research/paper_use':self.research.paper_use,
            'research/export_package':self.research.export_package,
            'reader/structure_inspect': self.reader.structure_inspect,
            'reader/translation_quota': self.full_translation.quota,
            'reader/translation_prepare': self.full_translation.prepare_task,
            'reader/translation_start': self.full_translation.start_task,
            'reader/translation_pause': self.full_translation.pause_task,
            'reader/translation_resume': self.full_translation.resume_task,
            'reader/translation_cancel': self.full_translation.cancel_task,
            'reader/translation_retry': self.full_translation.retry_task,
            'reader/translation_status': self.full_translation.status,
            'reader/translation_view': self.full_translation.translation_view,
            'reader/translation_report': self.full_translation.report_error,
            'reader/set_visibility': self.reader.set_visibility,
            'reader/get':self.reader.get_literature,'reader/draft':self.reader.draft,'reader/bookmarks':self.reader.bookmarks,'reader/templates':self.reader.templates,
            'reader/questions':self.reader.questions,'reader/library':self.reader.library,'reader/import_pdfs':self.reader.import_pdfs,
            'reader/repair_annotation':self.reader.repair_annotation,'reader/relocate':self.reader.relocate,
            'reader/metadata':self.reader.metadata,'reader/collections':self.reader.collections,'reader/all_notes':self.reader.all_notes,
            'reader/bibliography':self.reader.bibliography,'reader/index':self.reader.index_pdf,'reader/search':self.reader.search,
            'reader/export_notes':self.reader.export_notes,'reader/export_pdf':self.reader.export_pdf,
            'reader/lookup_identifier':self.reader.lookup_identifier,
            'reader/import_identifier':self.reader.import_identifier,
            'reader/extract_identifiers':self.reader.extract_identifiers,
            'data/health_check':self.health_check,'data/export_portable_bundle':self.export_portable_bundle,
            'jobs/start':self.start_job,'jobs/list':self.jobs,'jobs/cancel':self.cancel_job,
            'backup/settings':self.backup_settings,'backup/create':self.backup,'backup/drill':self.recovery_drill,
        }
        if action not in handlers:
            raise ValidationError('不支持的工作台操作')
        operation_id=params.pop('_operation_id',None)
        if operation_id and action in {'reader/translation_prepare', 'reader/translation_start', 'jobs/start'}:
            params.setdefault('operation_id', operation_id)
        # Atomic receipt and ledger updates share the same SQLite transaction.
        atomic={'finance/record','finance/refund','finance/budget','finance/schedule','finance/confirm_occurrence',
                'finance/reconcile','finance/import_confirm','finance/import_undo','assets/update','assets/create','research/project_security',
                'research/stages','research/experiment_bind','research/paper_use','reader/questions','reader/templates'}
        if operation_id and action in atomic | RESEARCH_FINANCE_MUTATIONS:
            return self.once(operation_id,action,params,lambda:handlers[action](**params))
        return handlers[action](**params)

    def once(self,operation_id,method,params,invoke):
        life_operation = method.startswith("finance/") or method == "workflow_execute"
        manager = self.service.life_connection_manager if life_operation else self.manager
        digest=hashlib.sha256(json.dumps([method,params],ensure_ascii=False,sort_keys=True).encode()).hexdigest()
        with manager.transaction() as conn:
            row=conn.execute('SELECT * FROM operation_receipts WHERE user_id=? AND operation_id=?',(self.user,operation_id)).fetchone()
            if row:
                if row['request_hash']!=digest:
                    raise ValidationError('操作标识已经用于不同请求')
                return json.loads(row['result_json'])
            result=invoke()
            encoded=json.dumps(result,ensure_ascii=False,default=serializable)
            conn.execute('INSERT INTO operation_receipts VALUES (?,?,?,?,?)',(self.user,operation_id,digest,encoded,utc_now_iso()))
            return result

    def start_job(self, *, kind, params, operation_id=None):
        if kind == 'reader/full_translate':
            params = dict(params)
            if operation_id:
                params.setdefault('operation_id', operation_id)
            task = self.full_translation.start_task(**params)
            return {'job_id': task['id'], 'status': task['status'], 'error_code': task['error_code']}
        supported={'data/export_portable_bundle','reader/index','reader/import_pdfs','reader/export_pdf','research/export_package','assets/verify','assets/import','assets/version','assets/restore','assets/relocate','backup/create','backup/drill','finance/import_preview'}
        if kind not in supported:
            raise ValidationError('不支持的后台任务类型')
        if kind == "assets/import":
            reject_schema_bypass(params)
        from .resource_ownership import IMPORT_PATH_FIELDS, validate_import_paths

        if field := IMPORT_PATH_FIELDS.get(kind):
            with self.manager.read_connection() as conn:
                validate_import_paths(
                    conn, self.manager, self.user, params, field, authenticated=self.authenticated,
                    vault=self.service.life_vault,
                    allow_owned_asset_snapshot=kind in {"assets/import", "assets/version", "assets/relocate"},
                )
        identity=operation_id or str(uuid4())
        if len(identity)>120:
            raise ValidationError('任务标识无效')
        if kind == "finance/import_preview" and self.service.life_vault.status()["enabled"]:
            return self._vault_import_preview(identity, params)
        with self.manager.transaction() as conn:
            existing=conn.execute('SELECT * FROM background_jobs WHERE id=? AND user_id=?',(identity,self.user)).fetchone()
            if existing:
                return {'job_id':identity,'status':existing['status']}
            if kind in {"assets/import", "reader/import_pdfs"}:
                parents = ()
                if kind == "assets/import":
                    parents = (("paper", params.get("paper_id")), ("task", params.get("task_id")),
                               ("advisor_item", params.get("advisor_item_id")))
                guard_private_write(conn, self.service.life_vault, self.user,
                                    "research_project", params.get("project_id"), *parents)
            if kind in {"assets/version", "assets/restore", "assets/relocate"}:
                guard_private_write(conn, self.service.life_vault, self.user,
                                    "research_asset", params.get("asset_id"))
            conn.execute('INSERT INTO background_jobs(id,user_id,kind,status,created_at,updated_at) VALUES (?,?,?,\'queued\',?,?)',(identity,self.user,kind,utc_now_iso(),utc_now_iso()))
        self._cancel_events[identity]=threading.Event()
        self.executor.submit(self._run_job,identity,kind,dict(params))
        return {'job_id':identity,'status':'queued'}

    def _vault_import_preview(self, identity, params):
        with self.service.life_connection_manager.transaction() as conn:
            existing = conn.execute(
                "SELECT status FROM background_jobs WHERE id=? AND user_id=?", (identity, self.user),
            ).fetchone()
            if existing:
                return {"job_id": identity, "status": existing["status"]}
            status = "completed"
            message = None
            result = None
            try:
                result = json.dumps(self.finance.import_preview(**params), ensure_ascii=False)
            except (OSError, ValueError, ValidationError):
                status = "failed"
                message = "Finance import preview failed"
            now = utc_now_iso()
            conn.execute(
                "INSERT INTO background_jobs(id,user_id,kind,status,result_json,message,created_at,updated_at) "
                "VALUES(?,?,'finance/import_preview',?,?,?,?,?)",
                (identity, self.user, status, result, message, now, now),
            )
        return {"job_id": identity, "status": status}

    def _run_job(self,identity,kind,params):
        last=[0.0]
        def progress(done=0,total=0,message=''):
            if self.stopping.is_set() or self._cancel_events[identity].is_set():
                raise JobCancelled()
            if time.monotonic()-last[0]<0.15 and done!=total:
                return
            last[0]=time.monotonic()
            self._live_progress[identity]=dict(status='running',progress=done,total=total,message=message)
            if getattr(self.manager._local,'transaction',None) is not None:
                return
            with self.manager.transaction() as conn:
                row=conn.execute('SELECT cancel_requested FROM background_jobs WHERE id=?',(identity,)).fetchone()
                if row and row[0]:
                    raise JobCancelled()
                conn.execute("UPDATE background_jobs SET status='running',progress=?,total=?,message=?,updated_at=? WHERE id=?",(done,total,message,utc_now_iso(),identity))
        try:
            progress()
            if kind in {'data/export_portable_bundle','reader/index','reader/import_pdfs','research/export_package','assets/import','assets/verify','backup/create','finance/import_preview'}:
                params['progress']=progress
            self.manager._local.file_progress=progress
            result=self.dispatch(kind,params)
            # Completed work is retained even if cancellation arrives after its commit.
            with self.manager.transaction() as conn:
                conn.execute("UPDATE background_jobs SET status='completed',progress=total,result_json=?,updated_at=? WHERE id=?",(json.dumps(result,ensure_ascii=False,default=serializable),utc_now_iso(),identity))
        except BaseException as error:
            with self.manager.transaction() as conn:
                conn.execute('UPDATE background_jobs SET status=?,message=?,updated_at=? WHERE id=?',('cancelled' if isinstance(error,JobCancelled) else 'failed','已取消；已完成的逐文件导入保留' if isinstance(error,JobCancelled) else str(error),utc_now_iso(),identity))

        finally:
            self.manager._local.file_progress=None
            self._live_progress.pop(identity,None)
            self._cancel_events.pop(identity,None)

    def jobs(self, *, job_id=None):
        with closing(self.manager.connect()) as conn:
            rows=[dict(r) for r in conn.execute('SELECT * FROM background_jobs WHERE user_id=? AND (? IS NULL OR id=?) ORDER BY created_at DESC LIMIT 100',(self.user,job_id,job_id))]
            translations = conn.execute(
                """SELECT id,'reader/full_translate' AS kind,status,completed_segments AS progress,
                          total_segments AS total,error_message AS message,created_at,updated_at
                   FROM translation_tasks WHERE user_id=? AND (? IS NULL OR id=?)
                   AND status<>'pending_confirmation' AND error_code IS NOT 'abandoned_pending'
                   ORDER BY created_at DESC LIMIT 100""",
                (self.user, job_id, job_id),
            )
            rows.extend(dict(row) for row in translations)
            vault_status = self.service.life_vault.status()
            if vault_status["unlocked"]:
                with self.service.life_connection_manager.read_connection() as life:
                    rows.extend(dict(row) for row in life.execute(
                        "SELECT * FROM background_jobs WHERE user_id=? AND (? IS NULL OR id=?) "
                        "ORDER BY created_at DESC LIMIT 100", (self.user, job_id, job_id),
                    ))
            rows.sort(key=lambda row: row['created_at'], reverse=True)
            rows = rows[:100]
            for row in rows:
                if row['kind'] == 'reader/full_translate' and row['status'] in ('translating', 'parsing'):
                    row['status'] = 'running'
                row.update(self._live_progress.get(row['id'],{}))
                if job_id is None and row['kind']=='finance/import_preview':
                    row['result_json']=None
            if vault_status["locked"]:
                from .life_vault_service import locked_private_reference_matcher

                matches = locked_private_reference_matcher(conn, self.user)
                rows = [row for row in rows if not matches(row)]
            return {'items':rows}

    def cancel_job(self, *, job_id):
        from .auth_security_service import AuthorizationError
        from .resource_ownership import require_owned

        if self.authenticated and (not isinstance(job_id, str) or not job_id):
            raise AuthorizationError()
        with self.manager.read_connection() as conn:
            translation = conn.execute("SELECT id FROM translation_tasks WHERE id=? AND user_id=?",
                                       (job_id, self.user)).fetchone()
        if translation:
            self.full_translation.cancel_task(task_id=job_id)
            return {'requested': True}
        vault = self.service.life_vault
        with self.manager.transaction() as conn:
            if self.authenticated:
                require_owned(conn, self.user, "background_job", job_id, vault=vault)
            owned = conn.execute(
                "SELECT 1 FROM background_jobs WHERE id=? AND user_id=?", (job_id, self.user),
            ).fetchone()
            if owned:
                conn.execute(
                    "UPDATE background_jobs SET cancel_requested=1 "
                    "WHERE id=? AND user_id=? AND status IN ('queued','running')",
                    (job_id, self.user),
                )
        if not owned and vault.status()["unlocked"]:
            with self.service.life_connection_manager.transaction() as conn:
                if self.authenticated:
                    require_owned(conn, self.user, "background_job", job_id)
                conn.execute(
                    "UPDATE background_jobs SET cancel_requested=1 "
                    "WHERE id=? AND user_id=? AND status IN ('queued','running')",
                    (job_id, self.user),
                )
        event = self._cancel_events.get(job_id)
        if event is not None:
            event.set()
        return {"requested": True}

    def backup_settings(self, *, enabled=None, interval_hours=24, retain=7):
        with self.manager.transaction() as conn:
            settings=self.finance._get_preference(conn,'backup',dict(enabled=False,interval_hours=24,retain=7,last_backup=None))
            if enabled is not None:
                if not 1<=int(interval_hours)<=720 or not 1<=int(retain)<=100:
                    raise ValidationError('备份间隔为 1–720 小时；保留 1–100 份')
                settings.update(enabled=bool(enabled),interval_hours=int(interval_hours),retain=int(retain))
                self.finance._preference(conn,'backup',settings)
            settings['coverage']=['数据库（包括草稿、笔记、账务）','托管科研文件及版本快照','托管 PDF','附件','设置及本地草稿日志']
            settings['exclusions']=['引用模式的原始文件','外部链接内容','机器绑定的翻译密钥']
            settings['schedule_note']='程序运行时定期检查；下次启动时补做已到期备份。'
            return settings

    def _backup_loop(self):
        while not self.stopping.wait(30):
            try:
                settings=self.backup_settings()
                last=datetime.fromisoformat(settings['last_backup'].replace('Z','+00:00')) if settings.get('last_backup') else None
                if settings['enabled'] and (last is None or datetime.now(timezone.utc)-last>=timedelta(hours=settings['interval_hours'])):
                    with self.manager.transaction() as conn:
                        running=conn.execute("SELECT 1 FROM background_jobs WHERE user_id=? AND kind='backup/create' AND status IN ('queued','running')",(self.user,)).fetchone()
                    if not running:
                        self.start_job(kind='backup/create',params={'automatic':True})
            except Exception:
                # The job itself records failures; a failed timer read is retried on the next tick.
                continue

    def backup(self, *, automatic=False, progress=None):
        with self._backup_lock:
            if progress:
                progress(0,1,'正在创建可校验备份')
            scope = "research" if self.service.life_vault.status()["enabled"] else "full_legacy"
            path = self.service.backups.create_backup(
                user_id=self.user, backup_type="automatic_future" if automatic else "manual",
                progress=progress, scope=scope,
            )
            verification=self.service.backups.validate_backup(path)
            if not verification.valid:
                raise ValidationError('新备份校验失败：'+'; '.join(verification.errors))
            settings=self.backup_settings()
            if automatic:
                with self.manager.transaction() as conn:
                    settings['last_backup']=utc_now_iso()
                    self.finance._preference(conn,'backup',settings)
                root=self.service.paths.backup_dir.resolve()
                files=sorted(root.glob('youth_research_automatic_future_*.zip'),key=lambda p:p.stat().st_mtime,reverse=True)
                for candidate in files[settings['retain']:]:
                    if candidate.resolve().parent==root:
                        candidate.unlink()
            return dict(path=str(path),validated=True)

    def recovery_drill(self, *, path):
        validation=self.service.backups.validate_backup(Path(path))
        if not validation.valid:
            raise ValidationError('备份校验失败：'+'; '.join(validation.errors))
        # Restore all payloads into a disposable archive, never into the current archive.
        with tempfile.TemporaryDirectory(prefix='dws-recovery-drill-') as directory:
            root=Path(directory)
            manager=ConnectionManager(root/'database'/'test.db')
            manager.connect().close()
            backup=BackupService(manager,backup_root=root/'backups',include_roots={label:root/label for label in self.service.backups.include_roots})
            backup.restore_backup(user_id=self.user,backup_path=Path(path),create_pre_restore_backup=False)
            conn=manager.connect()
            try:
                health=check_database_health(conn)
                counts={table:conn.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0] for table in ('transactions','research_assets','reading_notes')}
            finally:
                conn.close()
            if not health.ok:
                raise ValidationError('恢复演练数据库检查失败')
            return dict(valid=True,counts=counts,files_checked=len(validation.manifest['entries']),message='已在独立临时目录恢复并检查，当前存档未改变')
