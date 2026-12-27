from types import SimpleNamespace

import pytest

from youth_research.application.finance_service import FinanceService
from youth_research.application.research_finance import ResearchFinanceService
from youth_research.application.task_calendar_service import ValidationError
from youth_research.infrastructure.database.connection import ConnectionManager
from youth_research.infrastructure.database.initializer import initialize_database
from youth_research.infrastructure.database.migration_runner import MigrationRunner


@pytest.fixture
def ledger(tmp_path):
    path = tmp_path / "research.db"
    user = initialize_database(path).default_user_id
    manager = ConnectionManager(path)
    finance = FinanceService(manager)
    research = ResearchFinanceService(SimpleNamespace(
        connection_manager=manager, life_connection_manager=manager, finance=finance, user_id=user))
    group = research.save_group(name="实验组")["research_group_id"]
    first = research.save_book(research_group_id=group, name="本子一", budget_cents=75)["book_id"]
    second = research.save_book(research_group_id=group, name="本子二")["book_id"]
    return research, first, second


def test_conservation_and_history(ledger):
    research, first, second = ledger
    a = research.create_book_account(book_id=first, name="一号", opening_cents=500)
    b = research.create_book_account(book_id=first, name="二号")
    c = research.create_book_account(book_id=second, name="三号")
    research.record_book_entry(account_id=a, kind="arrival", amount_cents=200)
    research.record_book_entry(account_id=a, kind="expense", amount_cents=100)
    transfer = research.record_internal_transfer(from_account_id=a, to_account_id=b, amount_cents=200)
    assert transfer["same_book"]
    workspace = research.list_workspace()
    assert next(book for book in workspace["books"] if book["id"] == first)["balance_cents"] == 600
    with pytest.raises(ValidationError, match="非零余额"):
        research.set_book_status(book_id=first, status="archived")
    assert not research.record_internal_transfer(from_account_id=a, to_account_id=c, amount_cents=400)["same_book"]
    research.record_internal_transfer(from_account_id=b, to_account_id=c, amount_cents=200)
    with research.manager.transaction() as conn:
        conn.execute("""INSERT INTO book_transfer_requests
            (id,user_id,transfer_ref,source_account_id,target_account_id,source_book_id,target_book_id,
             amount_cents,occurred_at,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            ("request", research.user, "TR-LATER", a, c, first, second, 50,
             "2026-12-01", "2026-12-01", "2026-12-01"))
    with pytest.raises(ValidationError, match="待处理调拨单"):
        research.set_book_status(book_id=first, status="archived")
    with research.manager.transaction() as conn:
        conn.execute("UPDATE book_transfer_requests SET status='cancelled' WHERE id='request'")
    research.set_book_status(book_id=first, status="archived")
    workspace = research.list_workspace()
    group = workspace["groups"][0]
    assert group["collected_balance_cents"] == sum(b["balance_cents"] for b in workspace["books"]) == 600
    assert sum(a["balance_cents"] for a in workspace["accounts"]) == 600
    assert (group["external_income_cents"], group["expense_cents"]) == (200, 100)
    archived = next(book for book in workspace["books"] if book["id"] == first)
    assert (archived["status"], archived["over_budget_cents"]) == ("archived", 25)
    assert len(research.book_transactions(book_id=first, filter_kind="transfer")) == 3


def test_voucher_balances_and_single_expense(ledger):
    research, first, second = ledger
    personal = research.finance.create_account(user_id=research.user, name="个人", account_type="cash",
                                               opening_balance_cents=1000)
    paying = research.create_book_account(book_id=first, name="报销", opening_cents=450)

    def advance(book):
        return research.create_voucher(personal_account_id=personal, book_id=book,
                                       amount_cents=125)["voucher_id"]

    pending = advance(second)
    with pytest.raises(ValidationError, match="待报销"):
        research.set_book_status(book_id=second, status="archived")
    research.cancel_voucher(voucher_id=pending)
    research.set_book_status(book_id=second, status="archived")
    voucher = advance(first)
    empty = research.create_book_account(book_id=first, name="零余额")
    with pytest.raises(ValidationError, match="账户余额不足"):
        research.settle_voucher(voucher_id=voucher, research_account_id=empty)
    assert not research.book_transactions(book_id=first, filter_kind="expense")
    assert [row["id"] for row in research.list_vouchers(status="pending")] == [voucher]
    research.settle_voucher(voucher_id=voucher, research_account_id=paying)
    with pytest.raises(ValidationError, match="仅待报销"):
        research.settle_voucher(voucher_id=voucher, research_account_id=paying)

    with research.manager.read_connection() as conn:
        balance = conn.execute("SELECT balance_cents FROM accounts WHERE id=?", (personal,)).fetchone()
        assert balance[0] == 1000
        personal_rows = conn.execute("SELECT transaction_type, voucher_id FROM transactions WHERE account_id=?",
                                     (personal,)).fetchall()
        assert len(personal_rows) == 4
        assert all(row[0] == "adjustment" and row[1] for row in personal_rows)
    rows = research.book_transactions(book_id=first, filter_kind="expense")
    assert [(row["amount_cents"], row["voucher_id"]) for row in rows] == [(125, voucher)]
    group = research.list_workspace()["groups"][0]
    assert (group["collected_balance_cents"], group["expense_cents"]) == (325, 125)
    assert {row["status"] for row in research.list_vouchers()} == {"settled", "cancelled"}


def test_migration_acknowledgement(ledger):
    research, first, _ = ledger
    research.finance.create_account(user_id=research.user, name="个人", account_type="wechat",
                                    opening_balance_cents=1000)
    research.create_book_account(book_id=first, name="经费", opening_cents=230)
    runner = MigrationRunner(research.manager)
    runner.rollback("020")
    assert runner.migrate() == ["020"]
    status = research.migration_status()
    assert status["has_pending_notice"] and status["has_snapshot"]
    assert status["old_personal_cash_cents"] == 1230
    assert status["new_personal_cash_cents"] == 1000
    assert status["research_moved_cents"] == 230
    assert status["platform_adjustment_cents"] == 0
    assert status["moved_accounts"][0]["name"] == "经费"
    assert status["snapshot"]["old_income_cents"] == 0
    research.acknowledge_migration()
    acknowledged = research.migration_status()
    research.acknowledge_migration()
    assert research.migration_status() == acknowledged
    assert not acknowledged["has_pending_notice"] and acknowledged["has_snapshot"]


def test_bridge_idempotency_and_life_vault(tmp_path, monkeypatch):
    from youth_research.application.life_vault_service import LifeVaultLockedError
    from youth_research.application.resource_ownership import require_owned
    from youth_research.flutter_bridge import Bridge

    monkeypatch.setenv("YOUTH_RESEARCH_DATA_DIR", str(tmp_path / "archive"))
    monkeypatch.delenv("YOUTH_RESEARCH_PINNED_PROFILE", raising=False)
    bridge = Bridge()
    service = bridge.service
    vault = service.life_vault

    def request(route, **params):
        return bridge.dispatch("workbench/finance/" + route, params)

    try:
        account = service.finance.create_account(user_id=service.user_id, name="Personal cash",
                                                 account_type="cash", opening_balance_cents=100)
        vault.enable("stage two local test", lock_after_enable=True)
        with pytest.raises(LifeVaultLockedError):
            request("research_workspace")
        vault.unlock("stage two local test")
        group = request("research_group/save", name="Local group", _operation_id="p1-group")["research_group_id"]
        assert request("research_group/save", name="Local group", _operation_id="p1-group") == {
            "research_group_id": group}
        book = request("research_book/save", research_group_id=group, name="Local book")["book_id"]
        params = dict(personal_account_id=account, book_id=book, amount_cents=45, _operation_id="p1-advance")
        voucher = request("vouchers/create", **params)
        assert request("vouchers/create", **params) == voucher
        with pytest.raises(ValidationError, match="操作标识"):
            request("vouchers/create", **{**params, "amount_cents": 46})
        vault.lock()
        with pytest.raises(LifeVaultLockedError):
            request("vouchers/list")
        vault.unlock("stage two local test")
        assert [item["id"] for item in request("vouchers/list")] == [voucher["voucher_id"]]
        with service.connection_manager.read_connection() as conn:
            require_owned(conn, service.user_id, "research_group", group, vault=vault)
            require_owned(conn, service.user_id, "research_book", book, vault=vault)
            require_owned(conn, service.user_id, "cross_ledger_voucher", voucher["voucher_id"], vault=vault)
            assert conn.execute("SELECT COUNT(*) FROM cross_ledger_vouchers").fetchone()[0] == 0
    finally:
        vault.lock()
        if bridge._personal is not None:
            bridge._personal.close()
