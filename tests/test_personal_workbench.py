import tempfile
import unittest
import json
import zipfile
import shutil
import time
from types import SimpleNamespace
from pathlib import Path

from youth_research.infrastructure.database.connection import ConnectionManager
from youth_research.infrastructure.database.initializer import initialize_database
from youth_research.application.research_paper_service import ResearchPaperService
from youth_research.application.finance_service import FinanceService
from youth_research.application.task_calendar_service import ValidationError
from youth_research.application.workbench_ui_service import WorkbenchUiService
from youth_research.application.personal_finance import PersonalFinance
from youth_research.application.personal_reader import PersonalReader
from youth_research.application.personal_research import PersonalResearch
from youth_research.application.personal_workbench import PersonalWorkbench


class WorkbenchTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='dws_upgrade_')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        db = self.root / 'test.db'
        self.user = initialize_database(db).default_user_id
        self.manager = ConnectionManager(db)
        self.research = ResearchPaperService(self.manager,self.root/'assets')
        self.finance = FinanceService(self.manager)
        self.project = self.research.create_project(user_id=self.user,name='测试项目')
        paths = SimpleNamespace(base_dir=self.root,projects_dir=self.root/'assets',attachments_dir=self.root/'attachments',
                                backup_dir=self.root/'backups',settings_dir=self.root/'settings')
        self.service = WorkbenchUiService(self.manager,self.user,paths)
        self.personal = PersonalFinance(self.service)
        self.reader = PersonalReader(self.service)
        self.assets = PersonalResearch(self.service)

    def test_asset_collisions_snapshots_and_restore(self):
        ids = []
        for directory,text in [('first','one'),('second','two')]:
            path = self.root/directory/'same.txt'
            path.parent.mkdir()
            path.write_text(text)
            ids.append(self.research.add_asset(legacy_compat=True, user_id=self.user,project_id=self.project,name=text,asset_type='data',source_path=path,storage_mode='managed_copy'))
        with self.manager.transaction() as conn:
            assets = [dict(conn.execute('SELECT * FROM research_assets WHERE id=?',(i,)).fetchone()) for i in ids]
            first = dict(conn.execute('SELECT * FROM asset_versions WHERE asset_id=?',(ids[0],)).fetchone())
        self.assertNotEqual(assets[0]['managed_path'],assets[1]['managed_path'])
        Path(assets[0]['managed_path']).write_text('modified')
        self.research.create_asset_version(user_id=self.user,asset_id=ids[0],version_label='v2')
        self.assertEqual(Path(first['snapshot_path']).read_text(),'one')
        self.research.restore_asset_version(user_id=self.user,asset_id=ids[0],version_id=first['id'])
        with self.manager.transaction() as conn:
            row = conn.execute('SELECT managed_path FROM research_assets WHERE id=?',(ids[0],)).fetchone()
        self.assertEqual(Path(row[0]).read_text(),'one')
        self.research.add_asset_dependency(source_asset_id=ids[0],target_asset_id=ids[1])
        with self.assertRaisesRegex(ValidationError,'循环'):
            self.research.add_asset_dependency(source_asset_id=ids[1],target_asset_id=ids[0])

    def test_finance_local_month_and_goal_status(self):
        account = self.finance.create_account(user_id=self.user,name='现金',account_type='cash',opening_balance_cents=100000)
        self.finance.record_cash_expense(user_id=self.user,account_id=account,amount_cents=1234,occurred_at='2026-09-01T00:30:00+08:00')
        self.assertEqual(self.finance.summary(user_id=self.user,month_key='2026-09').month_expense_cents,1234)
        self.assertEqual(self.finance.summary(user_id=self.user,month_key='2026-08').month_expense_cents,0)
        goal = self.finance.create_savings_goal(user_id=self.user,name='目标',target_cents=100000,current_cents=10000)
        self.finance.set_savings_goal_status(user_id=self.user,goal_id=goal,status='completed')
        with self.manager.transaction() as conn:
            self.assertEqual(conn.execute('SELECT current_cents FROM savings_goals WHERE id=?',(goal,)).fetchone()[0],10000)

    def test_import_preview_dedup_and_atomic_undo(self):
        account = self.finance.create_account(user_id=self.user,name='导入账户',account_type='cash',opening_balance_cents=100000)
        preview = self.personal.import_preview(content='日期,金额,类型,编号\n2026-09-01 00:30:00,12.34,支出,a\n2026-09-02,100,收入,b\ninvalid,5,支出,c\n',
            mapping={'date':'日期','amount':'金额','type':'类型','external_id':'编号'},account_id=account)
        self.assertEqual([r['status'] for r in preview['rows']],['ready','ready','error'])
        first=self.personal.import_confirm(rows=preview['rows'])
        second=self.personal.import_confirm(rows=preview['rows'])
        self.assertEqual((first['created'],second['created']),(2,0))
        self.assertEqual(self.personal.ledger()['summary']['income_cents'],10000)
        self.personal.import_undo(batch_id=first['batch_id'])
        self.assertEqual(self.personal.ledger()['summary']['transaction_count'],0)
        with self.manager.transaction() as conn:
            self.assertEqual(conn.execute('SELECT balance_cents FROM accounts WHERE id=?',(account,)).fetchone()[0],100000)

    def test_splits_refunds_scopes_and_transfer(self):
        account=self.finance.create_account(user_id=self.user,name='个人',account_type='cash',opening_balance_cents=100000)
        group=self.finance.create_account(user_id=self.user,name='课题组',account_type='cash',opening_balance_cents=100000,fund_scope='research_group')
        with self.manager.transaction() as conn:
            categories=[r[0] for r in conn.execute("SELECT id FROM transaction_categories WHERE user_id=? AND transaction_type='expense' LIMIT 2",(self.user,))]
        tx=self.personal.record(account_id=account,amount_cents=1000,occurred_at='2026-09-01T01:00:00+08:00',splits=[dict(category_id=categories[0],amount_cents=600),dict(category_id=categories[1],amount_cents=400)])['transaction_id']
        self.personal.refund(transaction_id=tx,amount_cents=200,occurred_at='2026-09-02T01:00:00+08:00',splits=[dict(category_id=categories[0],amount_cents=200)])
        self.personal.record(account_id=group,amount_cents=2000,occurred_at='2026-09-02T01:00:00+08:00')
        self.finance.transfer(user_id=self.user,from_account_id=account,to_account_id=group,amount_cents=500,occurred_at='2026-09-03T01:00:00+08:00')
        self.finance.create_or_update_budget(user_id=self.user,month_key='2026-09',total_budget_cents=5000)
        summary=self.finance.summary(user_id=self.user,month_key='2026-09')
        self.assertEqual((summary.month_expense_cents,summary.month_budget_spent_cents),(2800,800))
        self.assertEqual(self.personal.ledger(category_id=categories[0])['summary']['expense_cents'],400)
        with self.assertRaises(ValidationError):
            self.personal.refund(transaction_id=tx,amount_cents=900,splits=[dict(category_id=categories[0],amount_cents=900)])
        with self.assertRaises(ValidationError):
            self.finance.delete_transaction_with_reverse(user_id=self.user,transaction_id=tx,confirm_reverse=True,reason='测试')

    def test_schedules_and_reconciliation_do_not_invent_transactions(self):
        account=self.finance.create_account(user_id=self.user,name='生活费',account_type='cash',opening_balance_cents=50000)
        self.personal.schedule(name='月费',payload=dict(account_id=account,transaction_type='expense',amount_cents=1000),frequency='monthly',next_date='2026-01-31')
        overview=self.personal.overview()
        self.assertTrue(overview['pending'])
        self.assertEqual(self.personal.ledger()['summary']['transaction_count'],0)
        occurrence=overview['pending'][0]['id']
        first=self.personal.confirm_occurrence(occurrence_id=occurrence)
        self.assertEqual(first['transaction_id'],self.personal.confirm_occurrence(occurrence_id=occurrence)['transaction_id'])
        result=self.personal.reconcile(account_id=account,actual_cents=48000,checked_ids=[first['transaction_id']])
        self.assertEqual(result['difference_cents'],-1000)
        self.assertEqual(self.personal.ledger()['summary']['transaction_count'],1)

    def test_draft_context_and_bibliography_round_trip(self):
        result=self.reader.bibliography(format='bibtex',content='@article{x, title={A {Nested} Title}, author={Doe, Jane and 王, 明}, year={2025}, doi={10.1234/test}}')
        literature=result['imported'][0]
        self.reader.draft(literature_id=literature,payload={'text':'全局草稿'})
        self.reader.draft(literature_id=literature,project_id=self.project,payload={'text':'项目草稿'})
        self.assertEqual(self.reader.draft(literature_id=literature)['payload']['text'],'全局草稿')
        self.assertEqual(self.reader.draft(literature_id=literature,project_id=self.project)['payload']['text'],'项目草稿')
        with self.assertRaises(ValidationError):
            self.reader.draft(literature_id=literature,payload={'text':'旧窗口'},expected_revision=0)
        exported=self.reader.bibliography(format='ris',literature_ids=[literature])
        duplicate=self.reader.bibliography(format='ris',path=exported['path'])
        self.assertEqual(duplicate['duplicates'],[literature])

    def test_lineage_package_contains_exact_versions(self):
        path=self.root/'data.csv';path.write_text('x,y\n1,2')
        asset=self.research.add_asset(legacy_compat=True, user_id=self.user,project_id=self.project,name='数据',asset_type='data',source_path=path)
        version=self.assets.asset_detail(asset_id=asset)['versions'][0]['id']
        experiment=self.research.record_experiment(user_id=self.user,project_id=self.project,name='实验')
        self.assets.experiment_bind(experiment_id=experiment,bindings=[dict(version_id=version,role='data')],code_commit='abc123',parameters={'seed':42},environment={'python':'3.12'})
        package=self.assets.export_package(project_id=self.project)
        with zipfile.ZipFile(package['path']) as archive:
            manifest=json.loads(archive.read('manifest.json'))
            self.assertEqual(manifest['bindings'][0]['version_id'],version)
            self.assertEqual(archive.read(manifest['versions'][0]['package_path']),path.read_bytes())

    def _pdf(self, name='paper.pdf', text='Reliable experiments need provenance'):
        from pypdf import PdfWriter
        from pypdf.generic import DictionaryObject,NameObject,DecodedStreamObject
        writer=PdfWriter();page=writer.add_blank_page(width=300,height=400)
        font=DictionaryObject({NameObject('/Type'):NameObject('/Font'),NameObject('/Subtype'):NameObject('/Type1'),NameObject('/BaseFont'):NameObject('/Helvetica')})
        page[NameObject('/Resources')]=DictionaryObject({NameObject('/Font'):DictionaryObject({NameObject('/F1'):writer._add_object(font)})})
        content=DecodedStreamObject();content.set_data(f'BT /F1 12 Tf 20 350 Td ({text}) Tj ET'.encode())
        page[NameObject('/Contents')]=writer._add_object(content)
        path=self.root/name
        with path.open('wb') as stream:writer.write(stream)
        return path

    def test_pdf_index_source_search_and_annotation_export(self):
        from pypdf import PdfReader
        imported=self.service.research_workspace.import_pdf(user_id=self.user,path=self._pdf(),storage_mode='managed_copy')
        literature=imported['literature_id']
        state=self.service.open_literature_document(literature_id=literature)
        self.reader.index_pdf(literature_id=literature)
        self.assertEqual(self.reader.search(query='provenance')['items'][0]['page_index'],0)
        note=self.service.save_literature_note(literature_id=literature,title='证据',markdown_text='保留来源',source={'page_index':0,'file_id':state['file_id'],'quote':'Reliable experiments','file_checksum':state['file_checksum']})
        loaded=self.service.list_literature_notes(literature_id=literature)[0]
        self.assertEqual(loaded['source']['file_id'],state['file_id'])
        self.assertEqual(self.reader.search(query='保留')['items'][0]['entity_id'],note)
        self.assertTrue(any(r['entity_id']==note for r in self.reader.search(query='Reliable experiments')['items']))
        self.service.research_workspace.create_annotation(user_id=self.user,literature_id=literature,annotation_type='highlight',page_index=0,selected_text='Reliable',anchor={'normalized_rects':[dict(left=20,top=40,right=80,bottom=55,page_number=1)]})
        exported=self.reader.export_pdf(literature_id=literature)
        self.assertTrue(PdfReader(exported['path']).pages[0]['/Annots'])
        markdown=self.reader.export_notes(literature_ids=[literature])
        self.assertIn(state['file_checksum'],Path(markdown['path']).read_text(encoding='utf-8'))

    def test_ledger_pages_keep_complete_month_totals(self):
        account=self.finance.create_account(user_id=self.user,name='分页',account_type='cash',opening_balance_cents=100000)
        for index in range(47):
            self.personal.record(account_id=account,amount_cents=100+index,occurred_at='2026-09-01T00:30:00+08:00')
        pages=[self.personal.ledger(month_key='2026-09',offset=n,limit=20) for n in (0,20,40)]
        self.assertEqual([len(p['items']) for p in pages],[20,20,7])
        self.assertEqual(len({r['id'] for p in pages for r in p['items']}),47)
        self.assertTrue(all(p['summary']['expense_cents']==sum(range(100,147)) for p in pages))
        self.assertEqual(self.personal.ledger(month_key='2026-08')['summary']['expense_cents'],0)
        self.assertEqual(self.personal.ledger(month_key='2026-09',query='1.23')['summary']['expense_cents'],123)

    def test_changed_pdf_invalidates_index_and_can_repair_anchor(self):
        from pypdf import PdfWriter
        path=self._pdf()
        imported=self.service.research_workspace.import_pdf(user_id=self.user,path=path,storage_mode='reference')
        literature=imported['literature_id']
        self.reader.index_pdf(literature_id=literature)
        self.service.research_workspace.create_annotation(user_id=self.user,literature_id=literature,annotation_type='highlight',page_index=0,selected_text='Reliable',anchor={'normalized_rects':[dict(left=20,top=40,right=80,bottom=55,page_number=1)]})
        self._pdf(text='Changed paper contents')
        self.service.open_literature_document(literature_id=literature)
        annotation=self.service.list_literature_annotations(literature_id=literature)[0]
        self.assertEqual(annotation['anchor_status'],'needs_repair')
        self.assertEqual(self.reader.search(query='provenance')['total'],0)
        self.reader.repair_annotation(literature_id=literature,annotation_id=annotation['id'],page_index=0,selected_text='Changed',anchor={'normalized_rects':[dict(left=20,top=40,right=80,bottom=55,page_number=1)]})
        self.assertEqual(self.service.list_literature_annotations(literature_id=literature)[0]['anchor_status'],'relocated')
        writer=PdfWriter();writer.add_blank_page(width=300,height=400)
        with path.open('wb') as stream:writer.write(stream)
        self.assertEqual(self.reader.index_pdf(literature_id=literature)['status'],'no_text_layer')

    def test_backup_restore_drill_and_receipts(self):
        personal=PersonalWorkbench(self.service);self.addCleanup(personal.close)
        account=self.finance.create_account(user_id=self.user,name='现金',account_type='cash',opening_balance_cents=10000)
        params=dict(account_id=account,amount_cents=100,transaction_type='expense',occurred_at='2026-09-01T12:00:00+08:00')
        first=personal.dispatch('finance/record',dict(params,_operation_id='same-request'))
        second=personal.dispatch('finance/record',dict(params,_operation_id='same-request'))
        self.assertEqual(first,second)
        with self.assertRaises(ValidationError):
            personal.dispatch('finance/record',dict(params,amount_cents=200,_operation_id='same-request'))
        file=self.root/'evidence.txt';file.write_text('evidence')
        self.research.add_asset(legacy_compat=True, user_id=self.user,project_id=self.project,name='材料',asset_type='data',source_path=file)
        backup=personal.backup()
        drill=personal.recovery_drill(path=backup['path'])
        self.assertTrue(drill['valid'])
        self.assertEqual(drill['counts']['transactions'],1)
        self.assertEqual(self.personal.ledger()['summary']['transaction_count'],1)

    def test_failed_import_rolls_back_all_account_effects(self):
        account=self.finance.create_account(user_id=self.user,name='现金',account_type='cash',opening_balance_cents=1000)
        rows=[dict(status='ready',payload=dict(account_id=account,amount_cents=n,transaction_type='expense',occurred_at='2026-09-01T12:00:00Z')) for n in [100,999999]]
        with self.assertRaises(ValidationError):self.personal.import_confirm(rows=rows)
        self.assertEqual(self.personal.ledger()['summary']['transaction_count'],0)
        with self.manager.transaction() as conn:self.assertEqual(conn.execute('SELECT balance_cents FROM accounts WHERE id=?',(account,)).fetchone()[0],1000)

    def test_empty_stages_remain_unknown_and_rollback_independent(self):
        states=self.assets.stages(project_id=self.project)['items']
        self.assertTrue(all(s['status']=='not_started' for s in states))
        self.assets.stages(project_id=self.project,stage='实验验证',status='in_progress')
        self.assets.stages(project_id=self.project,stage='研究问题',status='completed')
        result=self.assets.stages(project_id=self.project,stage='研究问题',status='needs_review')['items']
        self.assertEqual([r['status'] for r in result],['needs_review','not_started','in_progress','not_started','not_started'])

    def test_file_copy_failure_cleans_partial_snapshot(self):
        from unittest.mock import patch
        path=self.root/'sample';path.write_text('data')
        with patch('youth_research.application.asset_lifecycle.shutil.copyfileobj',side_effect=OSError('disk full')):
            with self.assertRaises(OSError):self.research.add_asset(legacy_compat=True, user_id=self.user,project_id=self.project,name='x',asset_type='data',source_path=path,storage_mode='managed_copy')
        self.assertFalse(any((self.root/'assets').rglob('*.*')))
        with self.manager.transaction() as conn:self.assertEqual(conn.execute('SELECT COUNT(*) FROM research_assets').fetchone()[0],0)

    def test_upgrade_legacy_budget_preserves_scope(self):
        from youth_research.infrastructure.database.migration_runner import MigrationRunner
        old=self.root/'old_migrations';old.mkdir()
        source=Path(__file__).parents[1]/'src/youth_research/infrastructure/database/migrations'
        for path in source.glob('*'):
            if path.is_file() and path.name[:3].isdigit() and path.name[:3]<='010':shutil.copy2(path,old/path.name)
        database=self.root/'legacy.db';user=initialize_database(database,migrations_dir=old).default_user_id
        manager=ConnectionManager(database)
        with manager.transaction() as conn:
            conn.execute("INSERT INTO budgets(id,user_id,month_key,total_budget_cents,created_at,updated_at) VALUES ('old-budget',?,'2026-09',5000,datetime('now'),datetime('now'))",(user,))
        MigrationRunner(manager).migrate()
        with manager.transaction() as conn:self.assertEqual(conn.execute("SELECT fund_scope FROM budgets WHERE id='old-budget'").fetchone()[0],'all')

    def test_identical_csv_payments_are_not_collapsed(self):
        account=self.finance.create_account(user_id=self.user,name='导入',account_type='cash',opening_balance_cents=100000)
        preview=self.personal.import_preview(content='date,amount\n2026-09-01,12.34\n2026-09-01,12.34\n',mapping={'date':'date','amount':'amount'},account_id=account)
        first=self.personal.import_confirm(rows=preview['rows'])
        second=self.personal.import_confirm(rows=preview['rows'])
        self.assertEqual((first['created'],second['created']),(2,0))

    def test_background_job_progress_completion_and_cancellation(self):
        from unittest.mock import patch
        personal=PersonalWorkbench(self.service);self.addCleanup(personal.close)
        def slow_index(*,literature_id,progress):
            for index in range(200):
                progress(index,200,'索引测试')
                time.sleep(.01)
            return {'done':True}
        with patch.object(personal.reader,'index_pdf',side_effect=slow_index):
            started=personal.start_job(kind='reader/index',params={'literature_id':'test'})
            time.sleep(.05)
            personal.cancel_job(job_id=started['job_id'])
            deadline=time.monotonic()+5
            while time.monotonic()<deadline:
                job=personal.jobs(job_id=started['job_id'])['items'][0]
                if job['status'] in {'cancelled','failed','completed'}:break
                time.sleep(.02)
            self.assertEqual(job['status'],'cancelled')
        preview=personal.start_job(kind='finance/import_preview',params={'content':'date,amount\n2026-09-01,5'})
        deadline=time.monotonic()+5
        while time.monotonic()<deadline:
            job=personal.jobs(job_id=preview['job_id'])['items'][0]
            if job['status'] in {'completed','failed'}:break
            time.sleep(.02)
        self.assertEqual(job['status'],'completed')

    def test_cancelled_backup_leaves_no_partial_archive(self):
        from youth_research.application.personal_workbench import JobCancelled
        def cancel(*args):raise JobCancelled()
        with self.assertRaises(JobCancelled):self.service.backups.create_backup(user_id=self.user,progress=cancel)
        self.assertEqual(list((self.root/'backups').glob('*')),[])


if __name__ == '__main__':
    unittest.main()
