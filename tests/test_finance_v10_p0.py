import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from youth_research.application.finance_service import FinanceService
from youth_research.application.personal_finance import PersonalFinance
from youth_research.application.task_calendar_service import ValidationError
from youth_research.infrastructure.database.connection import ConnectionManager
from youth_research.infrastructure.database.initializer import initialize_database
from youth_research.infrastructure.database.migration_runner import MigrationRunner


class FinanceArchitectureTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        path = Path(temp.name) / "finance.db"
        self.user = initialize_database(path).default_user_id
        self.manager = ConnectionManager(path)
        self.finance = FinanceService(self.manager)
        self.personal = PersonalFinance(SimpleNamespace(
            connection_manager=self.manager, user_id=self.user, finance=self.finance,
        ))

    def account(self, account_type="cash", **fields):
        return self.finance.create_account(
            user_id=self.user, name=account_type, account_type=account_type, **fields,
        )

    def test_personal_account_rejects_book_binding(self):
        message = "个人账户不能绑定课题本子"
        with self.assertRaisesRegex(ValidationError, message):
            self.account(book_id="book-id")

        account_id = self.account()
        with self.assertRaisesRegex(ValidationError, message):
            self.finance.update_account(
                user_id=self.user, account_id=account_id, name="wallet",
                book_id="book-id",
            )

    def test_legacy_upgrade_preserves_balances_and_platform_history(self):
        wechat = self.account("wechat", opening_balance_cents=1000)
        research = self.account(fund_scope="research_group", opening_balance_cents=400)
        tx = self.personal.record(account_id=wechat, amount_cents=200, transaction_type="income")["transaction_id"]
        runner = MigrationRunner(self.manager)
        runner.rollback("020")
        self.assertEqual(runner.migrate(), ["020"])
        self.finance.update_account(user_id=self.user, account_id=wechat, name="wallet", platform="alipay")
        self.assertEqual(runner.migrate(), [])
        with self.manager.read_connection() as conn:
            account = conn.execute("SELECT * FROM accounts WHERE id=?", (wechat,)).fetchone()
            self.assertEqual((account["platform"], account["pre_migration_platform"]), ("alipay", "wechat"))
            self.assertEqual(conn.execute("SELECT platform FROM transactions WHERE id=?", (tx,)).fetchone()[0], "wechat")
            book = conn.execute("""SELECT b.name FROM accounts a JOIN research_books b ON b.id=a.book_id
                WHERE a.id=?""", (research,)).fetchone()
            self.assertEqual(book[0], "历史课题经费本子")
            snapshot = conn.execute("SELECT * FROM finance_migration_snapshots").fetchone()
            self.assertEqual(snapshot["platform_adjustment_cents"], 0)
            self.assertEqual(snapshot["old_personal_cash_cents"], 1600)
            self.assertEqual(snapshot["new_personal_cash_cents"], 1200)

    def test_platform_auxiliary_reconciles_with_scoped_overview(self):
        wallet = self.account("wallet", opening_balance_cents=1000)
        self.account(opening_balance_cents=800, include_in_available=False)
        self.account("credit_card", opening_balance_cents=300)
        research = self.account(fund_scope="research_group", opening_balance_cents=700, platform="wechat")
        disabled = self.account(opening_balance_cents=900)
        self.finance.set_account_status(user_id=self.user, account_id=disabled, status="disabled")
        self.personal.record(account_id=wallet, amount_cents=200, transaction_type="income", platform="alipay")
        self.personal.record(account_id=research, amount_cents=600, transaction_type="income", platform="alipay")
        tx = self.personal.record(account_id=wallet, amount_cents=100, platform="wechat")["transaction_id"]
        self.personal.refund(transaction_id=tx, amount_cents=40)
        summary = self.finance.summary(user_id=self.user, month_key="2026-12")
        panel = self.personal.platform_auxiliary()
        self.assertEqual(summary.personal_available_cash_cents, 1140)
        self.assertEqual(summary.personal_credit_debt_cents, 300)
        self.assertEqual(summary.personal_excluded_cash_cents, 1700)
        self.assertEqual(panel["total_personal_cash_cents"], summary.personal_available_cash_cents)
        self.assertEqual(sum(row["balance_cents"] for row in panel["account_balances"]), 1140)
        self.assertEqual(panel["account_balances"][0]["platform"], "__unassigned__")
        self.assertEqual(sum(row["income_cents"] for row in panel["ledger_summary"]), summary.personal_income_cents)
        self.assertEqual(sum(row["expense_cents"] for row in panel["ledger_summary"]), summary.personal_expense_cents)
        self.assertEqual(self.personal.ledger(platform="wechat")["summary"]["expense_cents"], 60)
        self.assertEqual(self.personal.ledger(platform="__unassigned__")["summary"]["income_cents"], 600)
