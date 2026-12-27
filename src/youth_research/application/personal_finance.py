from __future__ import annotations

import calendar
from contextlib import closing
from itertools import islice
import csv
import hashlib
import io
import json
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from uuid import uuid4

from youth_research.application.finance_analytics import PLATFORM_BUCKET, aggregate, archive_timezone, decorate_transactions
from youth_research.application.finance_service import VALID_PLATFORMS, _iso, _parse_timestamp
from youth_research.application.task_calendar_service import ValidationError
from youth_research.domain.entities.base import utc_now_iso


class PersonalFinance:
    def __init__(self, service):
        self.service = service
        self.manager = getattr(service, 'life_connection_manager', service.connection_manager)
        self.vault = getattr(service, 'life_vault', None)
        self.user = service.user_id
        self.finance = service.finance

    def ledger(self, *, offset=0, limit=50, **filters):
        limit, offset = max(1,min(200,int(limit))), max(0,int(offset))
        with self.manager.transaction() as conn:
            totals, where, args = aggregate(conn,self.user,**filters)
            rows = [dict(r) for r in conn.execute(f'''SELECT t.*,a.name account_name,a.fund_scope account_fund_scope,
                ca.name counterparty_name,ca.fund_scope counterparty_fund_scope,c.name category_name
                FROM transactions t JOIN accounts a ON a.id=t.account_id
                LEFT JOIN accounts ca ON ca.id=t.counterparty_account_id LEFT JOIN transaction_categories c ON c.id=t.category_id
                WHERE {where} ORDER BY julianday(t.occurred_at) DESC,t.created_at DESC,t.id DESC LIMIT ? OFFSET ?''',args+[limit,offset])]
            for row in rows:
                row['splits'] = [dict(r) for r in conn.execute('SELECT s.*,c.name category_name FROM transaction_splits s JOIN transaction_categories c ON c.id=s.category_id WHERE transaction_id=?',(row['id'],))]
            category_totals = []
            category_filters = {k:v for k,v in filters.items() if k != 'category_id'}
            category_rows = conn.execute("SELECT id,name FROM transaction_categories WHERE user_id=? AND transaction_type='expense'",(self.user,)).fetchall()
            for category in [*category_rows, {'id':'__none__','name':'未分类'}]:
                if filters.get('category_id') and filters['category_id'] != category['id']:
                    continue
                amount = aggregate(conn,self.user,category_id=category['id'],**category_filters)[0]['expense_cents']
                if amount:
                    category_totals.append(dict(name=category['name'],expense_cents=amount))
            return dict(items=decorate_transactions(rows,archive_timezone(conn)),summary=totals,category_totals=category_totals,offset=offset,limit=limit,timezone=str(archive_timezone(conn)))

    def _allocation_account(self, conn, account_id):
        account = self.finance._require_active_account(conn, self.user, account_id)
        if account["fund_scope"] != "personal" or not account["is_cash_account"]:
            raise ValidationError("仅个人现金账户支持平台从属拆分")
        return account

    def _allocation_summary(self, conn, account):
        items = [dict(row, label=VALID_PLATFORMS.get(row["platform"], row["platform"]))
                 for row in conn.execute("""SELECT platform,amount_cents FROM account_platform_allocations
                     WHERE user_id=? AND account_id=? ORDER BY platform""", (self.user, account["id"]))]
        allocated = sum(item["amount_cents"] for item in items)
        return dict(account_id=account["id"], account_name=account["name"], items=items,
                    balance_cents=account["balance_cents"], allocated_cents=allocated,
                    unallocated_cents=account["balance_cents"] - allocated)

    def get_platform_allocations(self, *, account_id):
        with self.manager.read_connection() as conn:
            return self._allocation_summary(conn, self._allocation_account(conn, account_id))

    def save_platform_allocations(self, *, account_id, allocations):
        amounts = {}
        for item in allocations:
            platform, amount = item.get("platform"), item.get("amount_cents")
            if not isinstance(platform, str) or platform not in VALID_PLATFORMS:
                raise ValidationError("无效平台")
            if platform in amounts:
                raise ValidationError("平台不能重复")
            self.finance._require_amount(amount, allow_zero=True)
            amounts[platform] = amount
        with self.manager.transaction() as conn:
            account = self._allocation_account(conn, account_id)
            if sum(amounts.values()) > account["balance_cents"]:
                raise ValidationError("平台拆分金额合计不能超过账户当前余额")
            conn.execute("DELETE FROM account_platform_allocations WHERE user_id=? AND account_id=?",
                         (self.user, account_id))
            now = utc_now_iso()
            conn.executemany("""INSERT INTO account_platform_allocations
                (id,user_id,account_id,platform,amount_cents,updated_at) VALUES (?,?,?,?,?,?)""",
                [(uuid4().hex, self.user, account_id, platform, amount, now)
                 for platform, amount in amounts.items()])
            self.finance._log(conn, self.user, "finance", "update", "account", account_id,
                              reason="平台余额拆分")
            return self._allocation_summary(conn, account)

    def platform_auxiliary(self, month_key=None):
        unassigned = '__unassigned__'
        labels = {**VALID_PLATFORMS, unassigned: '未关联'}
        with self.manager.transaction() as conn:
            accounts = {unassigned: []}
            for row in conn.execute("""SELECT * FROM accounts WHERE user_id=? AND is_deleted=0
                AND status='active' AND fund_scope='personal'
                AND is_cash_account=1 AND include_in_available=1 ORDER BY name,id""", (self.user,)):
                accounts.setdefault(row['platform'] or unassigned, []).append(dict(row))
            balances = [
                dict(platform=code, label=labels.get(code, code), account_count=len(items),
                     balance_cents=sum(item['balance_cents'] for item in items), accounts=items)
                for code, items in sorted(accounts.items())
            ]
            filters = dict(fund_scope='personal', month_key=month_key)
            totals, where, args = aggregate(conn, self.user, **filters)
            platforms = {unassigned}
            platforms.update(row[0] for row in conn.execute(f"""SELECT DISTINCT {PLATFORM_BUCKET}
                FROM transactions t JOIN accounts a ON a.id=t.account_id WHERE {where}""", args))
            ledger = []
            for code in sorted(platforms):
                subtotal, _, _ = aggregate(conn, self.user, platform=code, **filters)
                ledger.append(dict(platform=code, label=labels.get(code, code),
                                   transaction_count=subtotal['transaction_count'],
                                   income_cents=subtotal['income_cents'], expense_cents=subtotal['expense_cents']))
            allocations = [self._allocation_summary(conn, row) for row in conn.execute("""
                SELECT a.* FROM accounts a WHERE a.user_id=? AND a.is_deleted=0
                AND a.status='active' AND a.fund_scope='personal' AND a.is_cash_account=1
                AND EXISTS (SELECT 1 FROM account_platform_allocations p
                            WHERE p.account_id=a.id AND p.user_id=a.user_id)
                ORDER BY a.name,a.id""", (self.user,))]
            return dict(account_balances=balances, ledger_summary=ledger,
                        allocations=dict(account_allocations=allocations),
                        total_personal_cash_cents=sum(row['balance_cents'] for row in balances),
                        total_income_cents=totals['income_cents'], total_expense_cents=totals['expense_cents'])

    def record(self, *, account_id, amount_cents, transaction_type='expense', occurred_at=None,
               category_id=None, description=None, splits=None, affects_budget=True, platform: str | None = None):
        with self.manager.transaction() as conn:
            account = self.finance._require_active_account(conn,self.user,account_id)
            occurred_at = occurred_at or utc_now_iso()
            amount_cents = int(amount_cents)
            if transaction_type == 'income':
                if splits:
                    raise ValidationError('目前仅支出支持分类拆分')
                identity = self.finance.record_income(user_id=self.user,account_id=account_id,amount_cents=amount_cents,occurred_at=occurred_at,category_id=category_id,description=description,platform=platform)
            elif transaction_type in {'expense','cash_expense','credit_expense'}:
                method = self.finance.record_credit_expense if account['is_credit_account'] else self.finance.record_cash_expense
                account_key = 'credit_account_id' if account['is_credit_account'] else 'account_id'
                identity = method(user_id=self.user,**{account_key:account_id},amount_cents=amount_cents,occurred_at=occurred_at,category_id=None if splits else category_id,description=description,affects_budget=affects_budget,platform=platform)
                self._save_splits(conn,identity,amount_cents,splits)
            else:
                raise ValidationError('快捷记账仅支持收入和支出；转账及还款请使用对应操作')
            self._preference(conn,'quick_entry',dict(account_id=account_id,category_id=category_id,transaction_type=transaction_type))
            return {'transaction_id':identity}

    def _save_splits(self,conn,identity,amount,splits):
        if not splits:
            return
        if sum(int(s['amount_cents']) for s in splits) != amount:
            raise ValidationError('拆分分类的金额合计必须等于付款金额')
        for item in splits:
            value = int(item['amount_cents'])
            self.finance._require_amount(value)
            self.finance._require_category(conn,self.user,item['category_id'],'expense')
            conn.execute('INSERT INTO transaction_splits VALUES (?,?,?,?)',(str(uuid4()),identity,item['category_id'],value))

    def refund(self, *, transaction_id, amount_cents, occurred_at=None, account_id=None, description=None, splits=None):
        with self.manager.transaction() as conn:
            original = self.finance._require_transaction(conn,self.user,transaction_id)
            amount_cents = int(amount_cents)
            self.finance._require_amount(amount_cents)
            if original['transaction_type'] not in {'cash_expense','credit_expense'}:
                raise ValidationError('退款必须关联原支出')
            refunded = conn.execute('SELECT COALESCE(SUM(amount_cents),0) FROM transactions WHERE refund_of=? AND is_deleted=0',(transaction_id,)).fetchone()[0]
            if refunded+amount_cents > original['amount_cents']:
                raise ValidationError('累计退款不能超过原支出')
            account_id = account_id or original['account_id']
            account = self.finance._require_active_account(conn,self.user,account_id)
            if account['fund_scope'] != self.finance._require_account(conn,self.user,original['account_id'])['fund_scope']:
                raise ValidationError('退款账户须与原支出资金归属一致')
            if account['is_credit_account'] and account_id != original['account_id']:
                raise ValidationError('信用退款只能退回原信用账户')
            occurred_at = _iso(_parse_timestamp(occurred_at or utc_now_iso()))
            scope = 'credit_debt' if account['is_credit_account'] else 'cash_balance'
            direction = 'decrease' if account['is_credit_account'] else 'increase'
            if account['is_credit_account']:
                debt = self.finance._debt_by_account(conn,self.user,account_id)
                if not debt or debt['current_debt_cents'] < amount_cents:
                    raise ValidationError('退款超过当前信用欠款，请选择实际收到退款的现金账户')
                self.finance._adjust_debt(conn,debt['id'],-amount_cents)
            else:
                self.finance._adjust_account_balance(conn,account_id,amount_cents)
            identity = self.finance._insert_transaction(conn,user_id=self.user,transaction_type='adjustment',account_id=account_id,
                amount_cents=amount_cents,occurred_at=occurred_at,category_id=original['category_id'],description=description or '支出退款',
                affects_budget=int(original['affects_budget']),adjustment_direction=direction,adjustment_scope=scope,platform=original["platform"])
            conn.execute('UPDATE transactions SET refund_of=? WHERE id=?',(transaction_id,identity))
            original_splits = conn.execute('SELECT category_id,SUM(amount_cents) amount FROM transaction_splits WHERE transaction_id=? GROUP BY category_id',(transaction_id,)).fetchall()
            if original_splits:
                if not splits:
                    raise ValidationError('原付款包含多个分类，请指定退款的分类拆分')
                self._save_splits(conn,identity,amount_cents,splits)
                for s in conn.execute('SELECT category_id,SUM(amount_cents) amount FROM transaction_splits WHERE transaction_id=? GROUP BY category_id',(identity,)):
                    maximum = next((r['amount'] for r in original_splits if r['category_id']==s['category_id']),0)
                    total = conn.execute('SELECT SUM(s.amount_cents) FROM transaction_splits s JOIN transactions t ON t.id=s.transaction_id WHERE t.refund_of=? AND t.is_deleted=0 AND s.category_id=?',(transaction_id,s['category_id'])).fetchone()[0]
                    if total > maximum:
                        raise ValidationError('分类退款不能超过原分类支出')
            elif splits:
                raise ValidationError('原支出没有拆分，退款自动沿用原分类')
            self.finance._log(conn,self.user,'finance','create','transaction',identity,reason=f'refund_of={transaction_id}')
            return {'transaction_id':identity}

    def budget(self, *, month_key, category_id, amount_cents, fund_scope='personal'):
        self.finance._require_month_key(month_key)
        self.finance._require_amount(int(amount_cents),allow_zero=True)
        if fund_scope not in {'personal','research_group','all'}:
            raise ValidationError('资金范围无效')
        with self.manager.transaction() as conn:
            self.finance._require_category(conn,self.user,category_id,'expense')
            conn.execute('''INSERT INTO category_budgets VALUES (?,?,?,?,?,?,?) ON CONFLICT(user_id,month_key,category_id,fund_scope)
                DO UPDATE SET amount_cents=excluded.amount_cents,updated_at=excluded.updated_at''',
                (str(uuid4()),self.user,month_key,category_id,fund_scope,int(amount_cents),utc_now_iso()))
        return {'saved':True}

    def overview(self):
        with self.manager.transaction() as conn:
            budgets = [dict(r) for r in conn.execute('SELECT b.*,c.name category_name FROM category_budgets b JOIN transaction_categories c ON c.id=b.category_id WHERE b.user_id=? ORDER BY month_key DESC',(self.user,))]
            for budget in budgets:
                budget['spent_cents'] = aggregate(conn,self.user,month_key=budget['month_key'],category_id=budget['category_id'],fund_scope=budget['fund_scope'])[0]['spent_cents']
                budget['remaining_cents'] = budget['amount_cents']-budget['spent_cents']
            self._generate_occurrences(conn)
            return dict(category_budgets=budgets,
                schedules=[dict(r) for r in conn.execute('SELECT * FROM finance_schedules WHERE user_id=? ORDER BY next_date',(self.user,))],
                pending=[dict(r) for r in conn.execute("SELECT o.*,s.name,s.payload_json FROM finance_occurrences o JOIN finance_schedules s ON s.id=o.schedule_id WHERE s.user_id=? AND o.status='pending' ORDER BY due_date",(self.user,))],
                imports=[dict(r) for r in conn.execute('SELECT b.*,COUNT(t.id) transaction_count FROM finance_import_batches b LEFT JOIN transactions t ON t.import_batch_id=b.id AND t.is_deleted=0 WHERE b.user_id=? GROUP BY b.id ORDER BY b.created_at DESC',(self.user,))],
                defaults=self._get_preference(conn,'quick_entry',{}))

    def schedule(self, *, name, payload, frequency, next_date, schedule_id=None, active=True):
        if not name.strip() or frequency not in {'daily','weekly','monthly','yearly'}:
            raise ValidationError('周期名称或频率无效')
        moment = date.fromisoformat(next_date)
        if payload.get('transaction_type') not in {'income','expense'}:
            raise ValidationError('周期模板仅支持收入和支出')
        self.finance._require_amount(int(payload['amount_cents']))
        with self.manager.transaction() as conn:
            self.finance._require_active_account(conn,self.user,payload['account_id'])
            self.finance._require_category(conn,self.user,payload.get('category_id'),'income' if payload['transaction_type']=='income' else 'expense')
            if schedule_id:
                if not conn.execute('SELECT 1 FROM finance_schedules WHERE id=? AND user_id=?',(schedule_id,self.user)).fetchone():
                    raise ValidationError('周期模板不存在')
                conn.execute('UPDATE finance_schedules SET name=?,payload_json=?,frequency=?,next_date=?,anchor_day=?,active=?,updated_at=? WHERE id=?',(name,json.dumps(payload),frequency,next_date,moment.day,int(active),utc_now_iso(),schedule_id))
            else:
                schedule_id = str(uuid4())
                conn.execute('INSERT INTO finance_schedules VALUES (?,?,?,?,?,?,?,?,?)',(schedule_id,self.user,name,json.dumps(payload),frequency,next_date,moment.day,int(active),utc_now_iso()))
            return {'schedule_id':schedule_id}

    def _generate_occurrences(self,conn):
        today = datetime.now(archive_timezone(conn)).date()
        for row in conn.execute('SELECT * FROM finance_schedules WHERE user_id=? AND active=1',(self.user,)).fetchall():
            moment = date.fromisoformat(row['next_date'])
            count = 0
            while moment<=today and count<1000:
                conn.execute('INSERT OR IGNORE INTO finance_occurrences(id,schedule_id,due_date) VALUES (?,?,?)',(str(uuid4()),row['id'],moment.isoformat()))
                frequency = row['frequency']
                if frequency in {'daily','weekly'}:
                    moment += timedelta(days=1 if frequency=='daily' else 7)
                else:
                    month = moment.month+1 if frequency=='monthly' else moment.month
                    year = moment.year+(1 if frequency=='yearly' or month>12 else 0)
                    month = 1 if month>12 else month
                    moment = date(year,month,min(row['anchor_day'],calendar.monthrange(year,month)[1]))
                count += 1
            conn.execute('UPDATE finance_schedules SET next_date=? WHERE id=?',(moment.isoformat(),row['id']))

    def confirm_occurrence(self, *, occurrence_id, skip=False, occurred_at=None):
        with self.manager.transaction() as conn:
            row = conn.execute('SELECT o.*,s.payload_json FROM finance_occurrences o JOIN finance_schedules s ON s.id=o.schedule_id WHERE o.id=? AND s.user_id=?',(occurrence_id,self.user)).fetchone()
            if not row:
                raise ValidationError('待确认记录不存在')
            if row['status']!='pending':
                return {'transaction_id':row['transaction_id'],'status':row['status']}
            identity = None
            if not skip:
                payload = json.loads(row['payload_json'])
                payload['occurred_at'] = occurred_at or datetime.fromisoformat(row['due_date']).replace(hour=12,tzinfo=archive_timezone(conn)).isoformat()
                identity = self.record(**payload)['transaction_id']
            conn.execute('UPDATE finance_occurrences SET status=?,transaction_id=? WHERE id=?',('skipped' if skip else 'confirmed',identity,occurrence_id))
            return {'transaction_id':identity,'status':'skipped' if skip else 'confirmed'}

    def reconcile(self, *, account_id, actual_cents=None, checked_ids=None, notes=None):
        with self.manager.transaction() as conn:
            account = self.finance._require_account(conn,self.user,account_id)
            for identity in checked_ids or []:
                transaction = self.finance._require_transaction(conn,self.user,identity)
                if account_id not in {transaction['account_id'],transaction['counterparty_account_id']}:
                    raise ValidationError('勾选流水不属于本账户')
            for identity in checked_ids or []:
                conn.execute('UPDATE transactions SET reconciled_at=? WHERE id=?',(utc_now_iso(),identity))
            debt = self.finance._debt_by_account(conn,self.user,account_id) if account['is_credit_account'] else None
            ledger = debt['current_debt_cents'] if debt else account['balance_cents']
            result = dict(ledger_cents=ledger,actual_cents=actual_cents,difference_cents=None if actual_cents is None else int(actual_cents)-ledger)
            if actual_cents is not None:
                self.finance._require_amount(int(actual_cents),allow_zero=True)
                conn.execute('INSERT INTO reconciliations VALUES (?,?,?,?,?,?,?)',(str(uuid4()),self.user,account_id,int(actual_cents),ledger,utc_now_iso(),notes))
            result['unchecked'] = [dict(r) for r in conn.execute('SELECT * FROM transactions WHERE user_id=? AND (account_id=? OR counterparty_account_id=?) AND is_deleted=0 AND reconciled_at IS NULL ORDER BY occurred_at DESC LIMIT 200',(self.user,account_id,account_id))]
            return result

    def import_preview(self, *, path=None, content=None, mapping=None, account_id=None, source='CSV', encoding='utf-8-sig', progress=None):
        if self.vault is not None:
            self.vault.require_unlocked()
        if path:
            from .resource_ownership import authenticated_import_mode, import_archive_root, validate_import_source_path

            manager = self.service.connection_manager
            with manager.read_connection() as conn:
                path = validate_import_source_path(
                    conn, import_archive_root(manager, self.vault), self.user, path,
                    authenticated=authenticated_import_mode(conn, self.vault),
                )
            if Path(path).stat().st_size>25*1024*1024:
                raise ValidationError('CSV 超过 25 MB，请拆分后导入')
            content = Path(path).read_text(encoding=encoding)
        if content is None:
            raise ValidationError('请选择 CSV 文件')
        try:
            dialect = csv.Sniffer().sniff(content[:8192],delimiters=',;\t')
        except csv.Error:
            dialect = csv.excel
        reader = csv.DictReader(io.StringIO(content),dialect=dialect)
        headers = reader.fieldnames or []
        if not mapping:
            return {'headers':headers,'sample':list(islice(reader,10)),'rows':[]}
        rows = []
        identities = {}
        matched_ids = set()
        with closing(self.manager.connect()) as conn:
            account = self.finance._require_active_account(conn,self.user,account_id)
            for line,raw in enumerate(reader,2):
                if progress:
                    progress(line-2,0,f'预览第 {line} 行')
                entry = dict(line=line,raw=raw,status='ready')
                try:
                    if line>20001:
                        raise ValidationError('单批最多 20000 条，请拆分文件')
                    text = str(raw.get(mapping['amount'],'')).strip().replace(',','').replace('￥','').replace('¥','')
                    value = Decimal(text)
                    if not value.is_finite() or value==0 or value*100 != (value*100).to_integral_value():
                        raise ValidationError('金额必须为非零、至多两位小数')
                    amount = int(abs(value)*100)
                    kind = str(raw.get(mapping.get('type',''),'')).strip().lower()
                    kind = 'income' if kind in {'income','收入','收款'} or (not kind and value>0 and mapping.get('signed')) else 'expense' if kind in {'expense','支出','付款','消费',''} else None
                    if kind is None:
                        raise ValidationError('仅导入收入/支出；退款、转账和还款需使用专门操作')
                    moment = datetime.fromisoformat(str(raw.get(mapping['date'],'')).strip().replace('/','-').replace('Z','+00:00'))
                    if moment.tzinfo is None:
                        moment = moment.replace(tzinfo=archive_timezone(conn))
                    external_id = str(raw.get(mapping.get('external_id',''),'')).strip() or None
                    category_name = str(raw.get(mapping.get('category',''),'')).strip()
                    category = conn.execute('SELECT id FROM transaction_categories WHERE user_id=? AND name=? AND transaction_type=? AND is_deleted=0',(self.user,category_name,kind)).fetchone() if category_name else None
                    if category_name and not category:
                        raise ValidationError(f'分类不存在：{category_name}，请先创建或取消分类映射')
                    payload = dict(account_id=account_id,amount_cents=amount,occurred_at=_iso(moment),transaction_type=kind,
                        category_id=category['id'] if category else None,description=str(raw.get(mapping.get('description',''),'')) or None)
                    digest = hashlib.sha256(json.dumps(payload,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
                    identities[digest] = identities.get(digest,0)+1
                    external_id = external_id or f'dws:{digest}:{identities[digest]}'
                    entry.update(payload=payload,external_id=external_id)
                    match = self._import_match(conn,payload,source,external_id,matched_ids)
                    if match:
                        matched_ids.add(match['id'])
                        if match['external_id'] and (match['account_id'] != account_id or match['amount_cents'] != amount):
                            raise ValidationError('来源编号已存在，但账户或金额不同，请核对原账单')
                        entry.update(status='duplicate' if match['external_id'] else 'match_candidate',match_id=match['id'])
                except (ValueError,KeyError,InvalidOperation,ValidationError) as error:
                    entry.update(status='error',error=str(error))
                rows.append(entry)
                if line>20001:
                    break
        return dict(headers=headers,rows=rows,source=source,account_id=account_id)

    def _import_match(self,conn,payload,source,external_id,exclude_ids=()):
        if external_id:
            row = conn.execute('SELECT * FROM transactions WHERE user_id=? AND external_source=? AND external_id=? AND is_deleted=0',(self.user,source,external_id)).fetchone()
            if row:
                return row
        kind = 'income' if payload['transaction_type']=='income' else None
        exclusions = '' if not exclude_ids else ' AND id NOT IN (' + ','.join('?' for _ in exclude_ids) + ')'
        return conn.execute('''SELECT * FROM transactions WHERE user_id=? AND account_id=? AND amount_cents=?
            AND is_deleted=0 AND external_id IS NULL AND refund_of IS NULL AND ((?='income' AND transaction_type='income') OR (? IS NULL AND transaction_type IN ('cash_expense','credit_expense')))
            AND ABS(julianday(occurred_at)-julianday(?))<1.0/86400 AND COALESCE(description,'')=COALESCE(?,'')''' + exclusions + ' ORDER BY created_at LIMIT 1',
            (self.user,payload['account_id'],payload['amount_cents'],kind,kind,payload['occurred_at'],payload.get('description'),*exclude_ids)).fetchone()

    def import_confirm(self, *, rows, source='CSV'):
        if not source.strip() or len(rows)>20000:
            raise ValidationError('导入来源无效或批次过大')
        with self.manager.transaction() as conn:
            batch = str(uuid4())
            conn.execute('INSERT INTO finance_import_batches(id,user_id,source,created_at) VALUES (?,?,?,?)',(batch,self.user,source,utc_now_iso()))
            created = matched = skipped = 0
            identities = {}
            matched_ids = set()
            for row in rows:
                if row.get('status')=='error' or row.get('decision')=='skip':
                    skipped += 1; continue
                payload, external_id = row['payload'], row.get('external_id')
                self.finance._require_active_account(conn,self.user,payload['account_id'])
                digest = hashlib.sha256(json.dumps(payload,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
                identities[digest] = identities.get(digest,0)+1
                external_id = external_id or f'dws:{digest}:{identities[digest]}'
                match = self._import_match(conn,payload,source,external_id,matched_ids)
                if match:
                    if match['external_id'] or row.get('decision','match')=='match':
                        matched += 1
                        matched_ids.add(match['id'])
                        # Manual rows stay independent of this batch; undo must never delete them.
                        continue
                # Content identity makes repeated imports without bank IDs idempotent.
                identity_key = external_id or hashlib.sha256(json.dumps(payload,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
                if conn.execute('SELECT 1 FROM transactions WHERE user_id=? AND external_source=? AND external_id=? AND is_deleted=0',(self.user,source,identity_key)).fetchone():
                    matched += 1; continue
                identity = self.record(**payload)['transaction_id']
                conn.execute('UPDATE transactions SET import_batch_id=?,external_source=?,external_id=? WHERE id=?',(batch,source,identity_key,identity))
                created += 1
            return dict(batch_id=batch,created=created,matched=matched,skipped=skipped)

    def import_undo(self, *, batch_id):
        with self.manager.transaction() as conn:
            row = conn.execute('SELECT * FROM finance_import_batches WHERE id=? AND user_id=?',(batch_id,self.user)).fetchone()
            if not row:
                raise ValidationError('导入批次不存在')
            if row['undone_at']:
                return {'undone':0}
            rows = conn.execute('SELECT id FROM transactions WHERE import_batch_id=? AND is_deleted=0 ORDER BY created_at DESC,rowid DESC',(batch_id,)).fetchall()
            for transaction in rows:
                self.finance.delete_transaction_with_reverse(user_id=self.user,transaction_id=transaction['id'],confirm_reverse=True,reason=f'撤销导入批次 {batch_id}')
            conn.execute('UPDATE finance_import_batches SET undone_at=? WHERE id=?',(utc_now_iso(),batch_id))
            return {'undone':len(rows)}

    def _preference(self,conn,key,value):
        conn.execute('INSERT INTO archive_preferences VALUES (?,?,?) ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json,updated_at=excluded.updated_at',(f'{self.user}:{key}',json.dumps(value,ensure_ascii=False),utc_now_iso()))

    def _get_preference(self,conn,key,default):
        row = conn.execute('SELECT value_json FROM archive_preferences WHERE key=?',(f'{self.user}:{key}',)).fetchone()
        return json.loads(row[0]) if row else default
