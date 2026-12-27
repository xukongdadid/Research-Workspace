"""Local research books and atomic cross-ledger accounting."""
import json
from uuid import uuid4

from .finance_service import _iso, _parse_timestamp
from .task_calendar_service import ValidationError
from youth_research.domain.entities.base import utc_now_iso

MIGRATION_KEY = "v120_to_test_v10"


class ResearchFinanceService:
    def __init__(self, service):
        self.manager = getattr(service, "life_connection_manager", service.connection_manager)
        self.finance = service.finance
        self.user = service.user_id
        self.service = service

    def migration_status(self):
        with self.manager.read_connection() as conn:
            row = conn.execute(
                "SELECT * FROM finance_migration_snapshots WHERE user_id=? AND migration_key=?",
                (self.user, MIGRATION_KEY),
            ).fetchone()
        result = dict(row) if row else {}
        summary = json.loads(result.pop("summary_json", "{}"))
        snapshot = json.loads(result.pop("snapshot_json", "{}"))
        for key in ("old_personal_cash_cents", "new_personal_cash_cents", "research_moved_cents",
                    "platform_adjustment_cents", "moved_account_count"):
            result.setdefault(key, 0)
        return {**result, "has_pending_notice": bool(row and row["acknowledged_at"] is None),
                "has_snapshot": row is not None, "moved_accounts": summary.get("moved_accounts", []),
                "snapshot": snapshot, "acknowledged_at": result.get("acknowledged_at"),
                "created_at": result.get("created_at")}

    def acknowledge_migration(self):
        with self.manager.transaction() as conn:
            conn.execute("""UPDATE finance_migration_snapshots SET acknowledged_at=?
                WHERE user_id=? AND migration_key=? AND acknowledged_at IS NULL""",
                (utc_now_iso(), self.user, MIGRATION_KEY))

    def _owned(self, conn, table, identity):
        lifecycle = "" if table in {"cross_ledger_vouchers", "book_transfer_requests"} else " AND is_deleted=0"
        row = conn.execute(f"SELECT * FROM {table} WHERE id=? AND user_id=?{lifecycle}",
                           (identity, self.user)).fetchone()
        if row is None:
            raise ValidationError("记录不存在")
        return row

    def _book(self, conn, book_id):
        book = self._owned(conn, "research_books", book_id)
        if book["status"] != "active":
            raise ValidationError("本子已归档")
        return book

    def _cash(self, conn, account_id, scope, book_id=None):
        row = self.finance._require_active_account(conn, self.user, account_id)
        if (row["fund_scope"] != scope or not row["is_cash_account"]
                or (book_id is not None and row["book_id"] != book_id)):
            raise ValidationError("请选择对应账本的现金账户")
        return row

    def list_workspace(self):
        with self.manager.transaction() as conn:
            groups = self._rows(conn, "research_groups")
            books = self._rows(conn, "research_books")
            accounts = self._rows(conn, "accounts", "AND fund_scope='research_group'")
            transactions = self._transactions(conn)
        by_book = {book["id"]: book for book in books}
        totals = ("balance_cents", "external_income_cents", "expense_cents",
                  "internal_in_cents", "internal_out_cents", "account_count")
        for book in books:
            book.update(dict.fromkeys(totals, 0))
        for account in accounts:
            book = by_book.get(account["book_id"])
            if book is not None:
                book["account_count"] += 1
                if account["is_cash_account"] and account["include_in_available"] and account["status"] == "active":
                    book["balance_cents"] += account["balance_cents"]
        for row in transactions:
            source = by_book.get(row["source_book"])
            target = by_book.get(row["target_book"])
            amount = row["amount_cents"]
            kind = row["transaction_type"]
            if kind == "transfer":
                if source is not None:
                    source["internal_out_cents"] += amount
                if target is not None:
                    target["internal_in_cents"] += amount
            elif source is not None:
                if row["refund_of"] is not None:
                    source["expense_cents"] -= amount
                elif kind == "income":
                    source["external_income_cents"] += amount
                elif kind in {"cash_expense", "credit_expense"}:
                    source["expense_cents"] += amount
        for book in books:
            budget, expense = book["budget_cents"], book["expense_cents"]
            book.update(negative_balance=book["balance_cents"] < 0,
                        over_budget_cents=max(0, expense - budget) if budget is not None else 0,
                        budget_pct=100 * expense / budget if budget else None)
        for group in groups:
            members = [book for book in books if book["group_id"] == group["id"]]
            group.update({key: sum(book[key] for book in members)
                          for key in ("external_income_cents", "expense_cents", "account_count")})
            group.update(book_count=len(members), collected_balance_cents=sum(b["balance_cents"] for b in members))
        return {"groups": groups, "books": books, "accounts": accounts}

    def _rows(self, conn, table, predicate=""):
        return [dict(row) for row in conn.execute(
            f"SELECT * FROM {table} WHERE user_id=? AND is_deleted=0 {predicate} ORDER BY created_at,id",
            (self.user,))]

    def _save(self, conn, table, identity, fields):
        now = utc_now_iso()
        if identity is None:
            identity = uuid4().hex
            values = dict(id=identity, user_id=self.user, created_at=now, updated_at=now, **fields)
            placeholders = ",".join("?" for _ in values)
            conn.execute(f"INSERT INTO {table} ({','.join(values)}) VALUES ({placeholders})",
                         tuple(values.values()))
        else:
            self._owned(conn, table, identity)
            assignments = ",".join(f"{name}=?" for name in fields)
            conn.execute(f"UPDATE {table} SET {assignments},updated_at=?,version=version+1 WHERE id=?",
                         (*fields.values(), now, identity))
        return identity

    def save_group(self, *, research_group_id=None, name, description=None):
        name = name.strip()
        if not 1 <= len(name) <= 80:
            raise ValidationError("课题组名称须为 1–80 字符")
        with self.manager.transaction() as conn:
            identity = self._save(conn, "research_groups", research_group_id, dict(name=name, description=description))
        return {"research_group_id": identity}

    def save_book(self, *, book_id=None, research_group_id=None, name, project_code="", leader_name="",
                  funding_source="", period_start=None, period_end=None, budget_cents=None, notes=None):
        name, project_code = name.strip(), project_code.strip()
        if not name:
            raise ValidationError("本子名称不能为空")
        if budget_cents is not None:
            self.finance._require_amount(budget_cents, allow_zero=True)
        with self.manager.transaction() as conn:
            if book_id is not None:
                group_id = self._owned(conn, "research_books", book_id)["group_id"]
                if research_group_id is not None and research_group_id != group_id:
                    raise ValidationError("本子归属不能更改")
            else:
                group_id = research_group_id
            self._owned(conn, "research_groups", group_id)
            duplicate = conn.execute("""SELECT 1 FROM research_books WHERE group_id=? AND user_id=?
                AND is_deleted=0 AND id<>? AND (name=? OR (?<>'' AND project_code=?))""",
                (group_id, self.user, book_id or "", name, project_code, project_code)).fetchone()
            identity = self._save(conn, "research_books", book_id, dict(
                group_id=group_id, name=name, project_code=project_code, leader_name=leader_name,
                funding_source=funding_source, period_start=period_start, period_end=period_end,
                budget_cents=budget_cents, notes=notes))
        return {"book_id": identity, "duplicate_warning": "同组内存在同名或同编号本子" if duplicate else None}

    def set_book_status(self, *, book_id, status):
        if status not in {"active", "archived"}:
            raise ValidationError("无效本子状态")
        with self.manager.transaction() as conn:
            self._owned(conn, "research_books", book_id)
            if status == "archived":
                guards = (
                    ("accounts", "book_id=? AND is_deleted=0 AND is_cash_account=1 AND balance_cents<>0",
                     (book_id,), "本子下仍有非零余额账户，请先调拨或结清后再归档"),
                    ("cross_ledger_vouchers", "book_id=? AND status='pending'",
                     (book_id,), "本子下仍有待报销往来单，请先结算或取消后再归档"),
                    ("book_transfer_requests", "(source_book_id=? OR target_book_id=?) AND status='pending'",
                     (book_id, book_id), "本子下仍有待处理调拨单"),
                )
                for table, predicate, args, message in guards:
                    if conn.execute(f"SELECT 1 FROM {table} WHERE user_id=? AND {predicate}",
                                    (self.user, *args)).fetchone():
                        raise ValidationError(message)
            self._save(conn, "research_books", book_id, dict(status=status))

    def create_book_account(self, *, book_id, name, account_type="bank", opening_cents=0,
                            institution=None, masked_account_no=None, notes=None):
        if account_type not in {"bank", "cash", "other_cash"}:
            raise ValidationError("请选择课题本子的现金账户类型")
        with self.manager.transaction() as conn:
            if self._owned(conn, "research_books", book_id)["status"] == "archived":
                raise ValidationError("已归档本子不能新建账户")
            return self.finance.create_account(
                user_id=self.user, name=name, account_type=account_type, opening_balance_cents=opening_cents,
                institution=institution, masked_account_no=masked_account_no, notes=notes,
                fund_scope="research_group", platform=None, book_id=book_id)

    def _transactions(self, conn, predicate="", args=(), limit=None):
        sql = """SELECT t.*, a.name AS account_name, c.name AS counterparty_name,
            b.id AS source_book, d.id AS target_book, b.name AS book_name, d.name AS counterparty_book_name,
            CASE WHEN t.voucher_id IS NOT NULL THEN '往来结算'
                 WHEN t.transaction_type='transfer' THEN '内部划转'
                 WHEN t.transaction_type='income' AND t.refund_of IS NULL THEN '到账'
                 ELSE '支出' END AS direction_label
            FROM transactions t
            JOIN accounts a ON a.id=t.account_id AND a.user_id=t.user_id
            LEFT JOIN accounts c ON c.id=t.counterparty_account_id AND c.user_id=t.user_id
            LEFT JOIN research_books b ON b.id=a.book_id AND b.user_id=t.user_id AND b.is_deleted=0
            LEFT JOIN research_books d ON d.id=c.book_id AND d.user_id=t.user_id AND d.is_deleted=0
            WHERE t.user_id=? AND t.is_deleted=0 AND (b.id IS NOT NULL OR d.id IS NOT NULL)"""
        sql += predicate + " ORDER BY t.occurred_at DESC,t.id DESC"
        if limit is not None:
            sql += " LIMIT ?"
            args = (*args, limit)
        return [dict(row) for row in conn.execute(sql, (self.user, *args))]

    def book_transactions(self, *, book_id=None, research_group_id=None, filter_kind="all", limit=200):
        filters = {"all": "", "expense": " AND (t.transaction_type IN ('cash_expense','credit_expense') OR t.refund_of IS NOT NULL)",
                   "arrival": " AND t.transaction_type='income' AND t.refund_of IS NULL",
                   "transfer": " AND t.transaction_type='transfer'"}
        if filter_kind not in filters or type(limit) is not int or not 1 <= limit <= 1000:
            raise ValidationError("无效流水筛选")
        predicate, args = filters[filter_kind], ()
        with self.manager.read_connection() as conn:
            if book_id is not None:
                self._owned(conn, "research_books", book_id)
                predicate += " AND (b.id=? OR d.id=?)"
                args += (book_id, book_id)
            if research_group_id is not None:
                self._owned(conn, "research_groups", research_group_id)
                predicate += " AND (b.group_id=? OR d.group_id=?)"
                args += (research_group_id, research_group_id)
            return self._transactions(conn, predicate, args, limit)

    def record_book_entry(self, *, account_id, kind, amount_cents, category_id=None,
                          occurred_at=None, description=None):
        with self.manager.transaction() as conn:
            account = self._cash(conn, account_id, "research_group")
            self._book(conn, account["book_id"])
            params = dict(user_id=self.user, account_id=account_id, amount_cents=amount_cents,
                          category_id=category_id, occurred_at=occurred_at or utc_now_iso(),
                          description=description, platform=None)
            if kind == "arrival":
                return self.finance.record_income(**params)
            if kind == "expense":
                return self.finance.record_cash_expense(**params, affects_budget=False)
            raise ValidationError("无效本子流水类型")

    def record_internal_transfer(self, *, from_account_id, to_account_id, amount_cents,
                                 occurred_at=None, notes=None):
        with self.manager.transaction() as conn:
            source = self._cash(conn, from_account_id, "research_group")
            target = self._cash(conn, to_account_id, "research_group")
            source_book = self._book(conn, source["book_id"])
            target_book = self._book(conn, target["book_id"])
            if source_book["group_id"] != target_book["group_id"]:
                raise ValidationError("内部划转须在同一课题组内")
            ref = f"TR-{uuid4().hex[:8].upper()}"
            identity = self.finance.transfer(user_id=self.user, from_account_id=from_account_id,
                to_account_id=to_account_id, amount_cents=amount_cents,
                occurred_at=occurred_at or utc_now_iso(), description=notes)
            conn.execute("UPDATE transactions SET transfer_ref=? WHERE id=?", (ref, identity))
            return dict(transaction_id=identity, transfer_ref=ref, same_book=source_book["id"] == target_book["id"])

    def _request_accounts(self, conn, from_id, to_id, amount):
        self.finance._require_amount(amount)
        source = self._cash(conn, from_id, "research_group")
        target = self._cash(conn, to_id, "research_group")
        source_book = self._book(conn, source["book_id"])
        target_book = self._book(conn, target["book_id"])
        if source_book["id"] == target_book["id"] or source_book["group_id"] != target_book["group_id"]:
            raise ValidationError("调拨申请须在同一课题组的不同本子间发起")
        self.finance._ensure_sufficient_balance(source, amount)
        return source_book["id"], target_book["id"]

    def list_transfer_requests(self, *, research_group_id=None, book_id=None, status=None):
        if status not in {None, "pending", "approved", "rejected", "cancelled"}:
            raise ValidationError("无效调拨状态")
        with self.manager.read_connection() as conn:
            if research_group_id is not None:
                self._owned(conn, "research_groups", research_group_id)
            if book_id is not None:
                self._owned(conn, "research_books", book_id)
            return [dict(row) for row in conn.execute("""
                SELECT r.*, a.name source_account_name, c.name target_account_name,
                       b.name source_book_name, d.name target_book_name
                FROM book_transfer_requests r
                JOIN accounts a ON a.id=r.source_account_id AND a.user_id=r.user_id
                JOIN accounts c ON c.id=r.target_account_id AND c.user_id=r.user_id
                JOIN research_books b ON b.id=r.source_book_id AND b.user_id=r.user_id
                JOIN research_books d ON d.id=r.target_book_id AND d.user_id=r.user_id
                WHERE r.user_id=? AND (? IS NULL OR b.group_id=?)
                AND (? IS NULL OR b.id=? OR d.id=?) AND (? IS NULL OR r.status=?)
                ORDER BY r.created_at DESC,r.id DESC""",
                (self.user, research_group_id, research_group_id, book_id, book_id, book_id, status, status))]

    def create_transfer_request(self, *, from_account_id, to_account_id, amount_cents,
                                occurred_at=None, notes=None):
        now = utc_now_iso()
        occurred_at = _iso(_parse_timestamp(occurred_at or now))
        identity = uuid4().hex
        ref = f"TRQ-{identity[:8].upper()}"
        with self.manager.transaction() as conn:
            source_book, target_book = self._request_accounts(conn, from_account_id, to_account_id, amount_cents)
            conn.execute("""INSERT INTO book_transfer_requests
                (id,user_id,transfer_ref,source_account_id,target_account_id,source_book_id,target_book_id,
                 amount_cents,occurred_at,notes,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (identity, self.user, ref, from_account_id, to_account_id, source_book, target_book,
                 amount_cents, occurred_at, notes, now, now))
            self.finance._log(conn, self.user, "finance", "create", "book_transfer_request", identity)
        return dict(request_id=identity, transfer_ref=ref, status="pending")

    def decide_transfer_request(self, *, request_id, decision, decision_notes=None):
        if decision not in {"approved", "rejected", "cancelled"}:
            raise ValidationError("无效调拨决定")
        now = utc_now_iso()
        with self.manager.transaction() as conn:
            req = self._owned(conn, "book_transfer_requests", request_id)
            if req["status"] != "pending":
                raise ValidationError("仅待确认调拨申请可处理")
            tx = None
            if decision == "approved":
                source, target = req["source_account_id"], req["target_account_id"]
                books = self._request_accounts(conn, source, target, req["amount_cents"])
                if books != (req["source_book_id"], req["target_book_id"]):
                    raise ValidationError("调拨账户归属已更改")
                tx = self.finance.transfer(user_id=self.user, from_account_id=source, to_account_id=target,
                    amount_cents=req["amount_cents"], occurred_at=req["occurred_at"], description=req["notes"])
                conn.execute("UPDATE transactions SET transfer_ref=? WHERE id=?", (req["transfer_ref"], tx))
            conn.execute("""UPDATE book_transfer_requests SET status=?,decided_at=?,decision_notes=?,
                transaction_id=?,updated_at=? WHERE id=?""", (decision, now, decision_notes, tx, now, request_id))
            self.finance._log(conn, self.user, "finance", "update", "book_transfer_request", request_id,
                              reason=decision)
        return dict(request_id=request_id, status=decision, transaction_id=tx, transfer_ref=req["transfer_ref"])

    def research_report(self, *, research_group_id=None):
        workspace = self.list_workspace()
        groups, books = [], []
        fields = ("name", "project_code", "status", "budget_cents", "external_income_cents",
                  "expense_cents", "internal_in_cents", "internal_out_cents", "balance_cents",
                  "budget_pct", "over_budget_cents", "negative_balance")
        for group in workspace["groups"]:
            if research_group_id is not None and group["id"] != research_group_id:
                continue
            members = [b for b in workspace["books"] if b["group_id"] == group["id"]]
            books.extend(dict(book_id=b["id"], group_id=group["id"], group_name=group["name"],
                              **{field: b[field] for field in fields}) for b in members)
            incoming = sum(b["internal_in_cents"] for b in members)
            outgoing = sum(b["internal_out_cents"] for b in members)
            groups.append(dict(group, budget_cents=sum(b["budget_cents"] or 0 for b in members),
                               internal_in_cents=incoming, internal_out_cents=outgoing,
                               internal_net_offset_cents=incoming - outgoing))
        if research_group_id is not None and not groups:
            raise ValidationError("记录不存在")
        return dict(groups=groups, books=books)

    def quality_audit(self):
        from .finance_analytics import aggregate
        from .personal_finance import PersonalFinance

        checks = []

        def check(key, label, expected, actual, detail):
            checks.append(dict(key=key, label=label, passed=expected == actual,
                               expected=expected, actual=actual, detail=detail))

        with self.manager.transaction() as conn:
            cash = conn.execute("""SELECT COALESCE(SUM(balance_cents),0) FROM accounts
                WHERE user_id=? AND fund_scope='personal' AND status='active' AND is_deleted=0
                AND is_cash_account=1 AND include_in_available=1""", (self.user,)).fetchone()[0]
            summary = self.finance.summary(user_id=self.user, month_key=utc_now_iso()[:7])
            auxiliary = PersonalFinance(self.service).platform_auxiliary()
            ledger = aggregate(conn, self.user, fund_scope="personal")[0]
            check("personal_cash_equation", "个人现金总额", cash, summary.personal_available_cash_cents,
                  "纳入可用余额的活跃个人现金账户")
            check("platform_account_reconcile", "平台账户余额", summary.personal_available_cash_cents,
                  sum(row["balance_cents"] for row in auxiliary["account_balances"]), "平台余额分组")
            money_fields = ("income_cents", "expense_cents")
            check("platform_ledger_reconcile", "平台流水收支", {key: ledger[key] for key in money_fields},
                  {key: sum(row[key] for row in auxiliary["ledger_summary"]) for key in money_fields},
                  "个人流水全时段")
            invalid = [row[0] for row in conn.execute("""
                SELECT a.id FROM accounts a JOIN account_platform_allocations p ON p.account_id=a.id
                WHERE a.user_id=? AND a.fund_scope='personal' AND a.is_cash_account=1
                GROUP BY a.id HAVING SUM(p.amount_cents)>a.balance_cents OR MIN(p.amount_cents)<0
                ORDER BY a.id""", (self.user,))]
            check("platform_allocation_bounds", "平台拆分边界", [], invalid, "越界账户编号")
            report = self.research_report()
            book_mismatches, offsets = {}, {}
            for group in report["groups"]:
                group_id = group["id"]
                books = [book for book in report["books"] if book["group_id"] == group_id]
                for book in books:
                    account_total = conn.execute("""SELECT COALESCE(SUM(balance_cents),0) FROM accounts
                        WHERE user_id=? AND book_id=? AND fund_scope='research_group' AND is_deleted=0
                        AND status='active' AND is_cash_account=1 AND include_in_available=1""",
                        (self.user, book["book_id"])).fetchone()[0]
                    if account_total != book["balance_cents"]:
                        book_mismatches[book["book_id"]] = [book["balance_cents"], account_total]
                book_total = sum(book["balance_cents"] for book in books)
                if book_total != group["collected_balance_cents"]:
                    book_mismatches[group_id] = [group["collected_balance_cents"], book_total]
                if group["internal_net_offset_cents"]:
                    offsets[group_id] = group["internal_net_offset_cents"]
            orphan_accounts = [row[0] for row in conn.execute("""
                SELECT a.id FROM accounts a LEFT JOIN research_books b
                  ON b.id=a.book_id AND b.user_id=a.user_id AND b.is_deleted=0
                LEFT JOIN research_groups g ON g.id=b.group_id AND g.user_id=a.user_id AND g.is_deleted=0
                WHERE a.user_id=? AND a.fund_scope='research_group' AND a.is_deleted=0
                AND a.status='active' AND a.is_cash_account=1 AND a.include_in_available=1
                AND g.id IS NULL ORDER BY a.id""", (self.user,))]
            if orphan_accounts:
                book_mismatches["orphan_accounts"] = orphan_accounts
            check("research_book_conservation", "课题组与本子余额", {}, book_mismatches, "余额差异与未归集账户")
            check("research_transfer_offset", "组内划转抵消", {}, offsets, "各组非零划转净额")
            invalid_vouchers = [row[0] for row in conn.execute("""
                SELECT v.id FROM cross_ledger_vouchers v
                LEFT JOIN transactions t ON t.user_id=v.user_id AND t.voucher_id=v.id
                     AND t.is_deleted=0 AND t.transaction_type='cash_expense'
                LEFT JOIN accounts a ON a.id=t.account_id AND a.user_id=v.user_id
                WHERE v.user_id=? AND v.status='settled' GROUP BY v.id
                HAVING COUNT(t.id)<>1 OR SUM(CASE WHEN t.id=v.research_tx_id
                    AND t.amount_cents=v.amount_cents AND t.refund_of IS NULL
                    AND a.fund_scope='research_group' AND a.book_id=v.book_id
                    AND a.id=v.research_account_id THEN 1 ELSE 0 END)<>1
                ORDER BY v.id""", (self.user,))]
            leaking = [row[0] for row in conn.execute("""
                SELECT t.id FROM transactions t JOIN accounts a ON a.id=t.account_id
                WHERE t.user_id=? AND a.fund_scope='personal' AND t.is_deleted=0
                AND t.voucher_id IS NOT NULL AND t.transaction_type='adjustment'
                AND t.refund_of IS NOT NULL ORDER BY t.id""", (self.user,))]
            check("voucher_neutrality", "往来凭证收支中性", {"vouchers": [], "adjustments": []},
                  {"vouchers": invalid_vouchers, "adjustments": leaking}, "异常往来单和个人调整流水")
            logs = [dict(row) for row in conn.execute("""SELECT * FROM operation_logs
                WHERE user_id=? AND module_name='finance' ORDER BY occurred_at DESC,id DESC LIMIT 25""",
                (self.user,))]
        passed = sum(row["passed"] for row in checks)
        return dict(all_passed=passed == len(checks), passed_count=passed, total_count=len(checks),
                    checks=checks, audit_logs=logs)

    def list_vouchers(self, *, book_id=None, status=None):
        if status not in {None, "pending", "settled", "cancelled"}:
            raise ValidationError("无效往来单状态")
        with self.manager.read_connection() as conn:
            if book_id is not None:
                self._owned(conn, "research_books", book_id)
            return [dict(row) for row in conn.execute("""SELECT v.*, p.name AS personal_account_name,
                r.name AS research_account_name, b.name AS book_name FROM cross_ledger_vouchers v
                JOIN accounts p ON p.id=v.personal_account_id
                LEFT JOIN accounts r ON r.id=v.research_account_id
                JOIN research_books b ON b.id=v.book_id
                WHERE v.user_id=? AND (? IS NULL OR v.book_id=?) AND (? IS NULL OR v.status=?)
                ORDER BY v.occurred_at DESC,v.voucher_no DESC""",
                (self.user, book_id, book_id, status, status))]

    def _adjust(self, conn, voucher_id, account_id, amount, direction, occurred_at, notes):
        identity = self.finance._insert_transaction(
            conn, user_id=self.user, transaction_type="adjustment", account_id=account_id,
            amount_cents=amount, occurred_at=occurred_at, description=notes, affects_budget=0,
            adjustment_scope="cash_balance", adjustment_direction=direction)
        conn.execute("UPDATE transactions SET voucher_id=? WHERE id=?", (voucher_id, identity))
        self.finance._adjust_account_balance(conn, account_id, amount if direction == "increase" else -amount)
        return identity

    def create_voucher(self, *, voucher_type="advance", personal_account_id, book_id, amount_cents,
                       research_account_id=None, occurred_at=None, notes=None):
        if voucher_type not in {"advance", "reimburse", "repay"}:
            raise ValidationError("无效往来单类型")
        self.finance._require_amount(amount_cents)
        now = utc_now_iso()
        occurred_at = occurred_at or now
        identity = uuid4().hex
        with self.manager.transaction() as conn:
            personal = self._cash(conn, personal_account_id, "personal")
            self._book(conn, book_id)
            if research_account_id is not None:
                self._cash(conn, research_account_id, "research_group", book_id)
            self.finance._ensure_sufficient_balance(personal, amount_cents)
            prefix = f"W-{now[:4]}-"
            sequence = conn.execute("""SELECT COALESCE(MAX(CAST(substr(voucher_no,8) AS INTEGER)),0)
                FROM cross_ledger_vouchers WHERE user_id=? AND voucher_no LIKE ?""",
                (self.user, prefix + "%")).fetchone()[0] + 1
            conn.execute("""INSERT INTO cross_ledger_vouchers(id,user_id,voucher_no,voucher_type,
                personal_account_id,book_id,research_account_id,amount_cents,occurred_at,notes,created_at,updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""", (identity, self.user, f"{prefix}{sequence:03d}", voucher_type,
                personal_account_id, book_id, research_account_id, amount_cents, occurred_at, notes, now, now))
            tx = self._adjust(conn, identity, personal_account_id, amount_cents, "decrease", occurred_at, notes)
            conn.execute("UPDATE cross_ledger_vouchers SET personal_tx_id=? WHERE id=?", (tx, identity))
        return {"voucher_id": identity}

    def _pending(self, conn, voucher_id):
        voucher = self._owned(conn, "cross_ledger_vouchers", voucher_id)
        if voucher["status"] != "pending":
            raise ValidationError("仅待报销往来单可处理")
        return voucher

    def settle_voucher(self, *, voucher_id, research_account_id=None, occurred_at=None, notes=None):
        now = utc_now_iso()
        occurred_at = occurred_at or now
        with self.manager.transaction() as conn:
            voucher = self._pending(conn, voucher_id)
            self._book(conn, voucher["book_id"])
            account_id = research_account_id or voucher["research_account_id"]
            self._cash(conn, account_id, "research_group", voucher["book_id"])
            self._cash(conn, voucher["personal_account_id"], "personal")
            category = conn.execute("""SELECT id FROM transaction_categories
                WHERE user_id=? AND transaction_type='expense' AND is_deleted=0
                ORDER BY (name='学习科研') DESC, id LIMIT 1""", (self.user,)).fetchone()
            tx = self.finance.record_cash_expense(user_id=self.user, account_id=account_id,
                amount_cents=voucher["amount_cents"], occurred_at=occurred_at, description=notes,
                category_id=category[0] if category else None, affects_budget=False, platform=None)
            conn.execute("UPDATE transactions SET voucher_id=? WHERE id=?", (voucher_id, tx))
            self._adjust(conn, voucher_id, voucher["personal_account_id"], voucher["amount_cents"],
                         "increase", occurred_at, notes)
            conn.execute("""UPDATE cross_ledger_vouchers SET status='settled',settled_at=?,
                research_account_id=?,research_tx_id=?,updated_at=? WHERE id=?""",
                (occurred_at, account_id, tx, now, voucher_id))

    def cancel_voucher(self, *, voucher_id, reason=None):
        now = utc_now_iso()
        with self.manager.transaction() as conn:
            voucher = self._pending(conn, voucher_id)
            self._cash(conn, voucher["personal_account_id"], "personal")
            self._adjust(conn, voucher_id, voucher["personal_account_id"], voucher["amount_cents"],
                         "increase", now, reason)
            conn.execute("UPDATE cross_ledger_vouchers SET status='cancelled',updated_at=? WHERE id=?",
                         (now, voucher_id))
