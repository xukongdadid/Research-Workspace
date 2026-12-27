import pytest

from test_finance_v10_p1 import ledger
from youth_research.application.personal_finance import PersonalFinance
from youth_research.application.task_calendar_service import ValidationError


def test_allocations_approval_report_and_audit(ledger):
    research, first, second = ledger
    personal = PersonalFinance(research.service)
    finance = research.finance
    cash = finance.create_account(user_id=research.user, name="Cash", account_type="cash",
                                  opening_balance_cents=1000)
    credit = finance.create_account(user_id=research.user, name="Credit", account_type="credit_card")
    source = research.create_book_account(book_id=first, name="Source", opening_cents=700)
    target = research.create_book_account(book_id=second, name="Target")

    def allocate(account, *items):
        return personal.save_platform_allocations(account_id=account, allocations=[
            dict(platform=platform, amount_cents=amount) for platform, amount in items
        ])

    for account, items in [
        (cash, [('wechat', 1001)]), (cash, [('wechat', -1)]),
        (cash, [('wechat', 1), ('wechat', 2)]), (cash, [('__unassigned__', 3)]),
        (source, [('wechat', 1)]), (credit, [('wechat', 1)]),
    ]:
        with pytest.raises(ValidationError):
            allocate(account, *items)
    split = allocate(cash, ('wechat', 400), ('alipay', 100))
    assert split['allocated_cents'] + split['unallocated_cents'] == split['balance_cents'] == 1000
    assert personal.get_platform_allocations(account_id=cash) == split
    auxiliary = personal.platform_auxiliary()
    assert auxiliary['total_personal_cash_cents'] == 1000
    assert auxiliary['allocations']['account_allocations'] == [split]
    with pytest.raises(ValidationError, match="请先调整平台拆分"):
        personal.record(account_id=cash, amount_cents=501)

    def balances():
        accounts = research.list_workspace()['accounts']
        return {row['id']: row['balance_cents'] for row in accounts}

    before = balances()
    for decision in ['rejected', 'cancelled', 'approved']:
        request = research.create_transfer_request(from_account_id=source, to_account_id=target,
                                                    amount_cents=200)
        request_id = request['request_id']
        assert research.list_transfer_requests(book_id=second, status='pending')[0]['id'] == request_id
        assert balances() == before
        assert not research.book_transactions(filter_kind='transfer')
        with pytest.raises(ValidationError, match="待处理调拨单"):
            research.set_book_status(book_id=second, status='archived')
        result = research.decide_transfer_request(request_id=request_id, decision=decision)
        with pytest.raises(ValidationError, match="仅待确认"):
            research.decide_transfer_request(request_id=request_id, decision=decision)
        if decision != 'approved':
            assert balances() == before
            assert result['transaction_id'] is None

    assert balances() == {source: 500, target: 200}
    tx, = research.book_transactions(filter_kind='transfer')
    assert tx['id'] == result['transaction_id']
    assert tx['transfer_ref'] == request['transfer_ref']
    voucher = research.create_voucher(personal_account_id=cash, book_id=first, amount_cents=75)
    research.settle_voucher(**voucher, research_account_id=source)

    report = research.research_report()
    group, = report['groups']
    assert group['internal_in_cents'] == group['internal_out_cents'] == 200
    assert group['internal_net_offset_cents'] == 0
    assert group['collected_balance_cents'] == sum(b['balance_cents'] for b in report['books']) == 625
    audit = research.quality_audit()
    assert audit['all_passed'], audit['checks']
    assert audit['passed_count'] == audit['total_count'] == 7
    assert any(log['entity_type'] == 'book_transfer_request' for log in audit['audit_logs'])


def test_approval_revalidates_balance_and_leaves_request_pending(ledger):
    research, first, second = ledger
    source = research.create_book_account(book_id=first, name="Source", opening_cents=100)
    target = research.create_book_account(book_id=second, name="Target")
    request = research.create_transfer_request(from_account_id=source, to_account_id=target, amount_cents=100)
    research.record_book_entry(account_id=source, kind='expense', amount_cents=1)
    with pytest.raises(ValidationError, match="账户余额不足"):
        research.decide_transfer_request(request_id=request['request_id'], decision='approved')
    assert research.list_transfer_requests(status='pending')[0]['transaction_id'] is None
    assert not research.book_transactions(filter_kind='transfer')
