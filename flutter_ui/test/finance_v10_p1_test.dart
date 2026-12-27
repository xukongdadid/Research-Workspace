import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:youth_research_flutter_ui/finance_page.dart';
import 'package:youth_research_flutter_ui/full_bridge_client.dart';
import 'package:youth_research_flutter_ui/research_finance_page.dart';

class _Bridge extends FullBridgeClient {
  bool acknowledged = false;
  final filters = <Map<String, dynamic>>[];

  @override
  Future<Map<String, dynamic>> request(
    String method, [
    Map<String, dynamic> params = const {},
  ]) async {
    switch (method) {
      case 'workbench/finance/migration_status':
        return {
          'has_pending_notice': !acknowledged,
          'has_snapshot': true,
          'old_personal_cash_cents': 500,
          'research_moved_cents': 200,
          'moved_account_count': 1,
          'new_personal_cash_cents': 300,
          'moved_accounts': [
            {'name': '原经费账户', 'balance_cents': 200},
          ],
          'snapshot': {'old_income_cents': 800, 'old_expense_cents': 300},
        };
      case 'workbench/finance/migration_ack':
        acknowledged = true;
        return {};
      case 'workbench/finance/research_workspace':
        return {
          'groups': [
            {
              'id': 'g',
              'name': '实验组',
              'collected_balance_cents': 500,
              'expense_cents': 200,
              'external_income_cents': 700,
              'book_count': 2,
              'account_count': 2,
            },
          ],
          'books': [
            {
              'id': 'b1',
              'group_id': 'g',
              'name': '实验一',
              'status': 'active',
              'budget_pct': 110,
              'over_budget_cents': 100,
            },
            {'id': 'b2', 'group_id': 'g', 'name': '实验二', 'status': 'active'},
          ],
          'accounts': [
            {
              'id': 'a1',
              'book_id': 'b1',
              'name': '账户一',
              'status': 'active',
              'is_cash_account': 1,
            },
            {
              'id': 'a2',
              'book_id': 'b2',
              'name': '账户二',
              'status': 'active',
              'is_cash_account': 1,
            },
          ],
        };
      case 'workbench/finance/research_book/transactions':
        filters.add(params);
        return {
          'value': [
            {
              'transaction_type': 'transfer',
              'transfer_ref': 'TR-TEST',
              'amount_cents': 200,
            },
          ],
        };
      case 'workbench/finance/vouchers/list':
        return {
          'value': [
            {
              'id': 'v1',
              'voucher_no': 'W-2026-001',
              'book_id': 'b2',
              'book_name': '实验二',
              'personal_account_name': '个人现金',
              'amount_cents': 100,
              'status': 'pending',
            },
          ],
        };
      default:
        return {};
    }
  }
}

Future<void> _surface(WidgetTester tester, Size size, Widget body) async {
  await tester.binding.setSurfaceSize(size);
  addTearDown(() => tester.binding.setSurfaceSize(null));
  await tester.pumpWidget(MaterialApp(home: Scaffold(body: body)));
  await tester.pumpAndSettle();
}

void main() {
  testWidgets('migration gates new totals and remains accessible', (
    tester,
  ) async {
    final bridge = _Bridge();
    await _surface(tester, const Size(1280, 900), FinancePage(bridge: bridge));
    expect(find.byType(MigrationNoticeDialog), findsOneWidget);
    for (final (label, value) in [
      ('旧个人总额', '¥5.00'),
      ('移入课题组', '−¥2.00（1 个账户）'),
      ('平台展示调整', '¥0.00（辅助视图）'),
      ('新个人总额', '¥3.00'),
    ]) {
      final row = find.ancestor(of: find.text(label), matching: find.byType(Row)).first;
      expect(find.descendant(of: row, matching: find.text(value)), findsOneWidget);
    }
    await tester.tap(find.text('查看变更明细'));
    await tester.pumpAndSettle();
    expect(find.text('原经费账户'), findsOneWidget);
    expect(find.text('旧口径 · 只读'), findsOneWidget);
    expect(bridge.acknowledged, isFalse);
    await tester.tap(find.text('我已了解'));
    await tester.pumpAndSettle();
    expect(bridge.acknowledged, isTrue);
    await tester.tap(find.text('口径说明'));
    await tester.pumpAndSettle();
    expect(find.text('旧口径 · 只读'), findsOneWidget);
  });

  testWidgets('books switch and vouchers show both sides', (tester) async {
    final bridge = _Bridge();
    await _surface(
      tester,
      const Size(1280, 1000),
      ResearchFinancePage(bridge: bridge),
    );
    expect(find.text('归集余额（仅展示）'), findsOneWidget);
    expect(find.text('各本子余额独立，不可互相抵补；内部划转已在组级汇总中抵消。'), findsOneWidget);
    expect(find.text('独立余额'), findsOneWidget);
    expect(find.text('内部划转 · 不计收支 · TR-TEST'), findsOneWidget);
    expect(find.textContaining('平台'), findsNothing);
    await tester.tap(find.text('实验二'));
    await tester.pumpAndSettle();
    expect(find.text('账户二'), findsOneWidget);
    expect(bridge.filters.last, {'book_id': 'b2', 'filter_kind': 'all'});
    await tester.tap(find.text('往来与报销'));
    await tester.pumpAndSettle();
    expect(find.textContaining('W-2026-001'), findsOneWidget);
    expect(find.textContaining('不计个人支出/收入'), findsOneWidget);
    expect(find.textContaining('报销确认后计支出'), findsOneWidget);
    expect(find.text('待报销'), findsOneWidget);
  });

  testWidgets('narrow books collapse to a dropdown', (tester) async {
    await _surface(
      tester,
      const Size(850, 1100),
      ResearchFinancePage(bridge: _Bridge()),
    );
    expect(find.byKey(const Key('research-book-selector')), findsOneWidget);
  });

  testWidgets('transfer preview updates to the cent', (tester) async {
    await _surface(
      tester,
      const Size(800, 700),
      const TransferDialog(
        sources: {'a1': '账户一'},
        targets: {'a1': '账户一', 'a2': '账户二'},
      ),
    );
    await tester.enterText(find.widgetWithText(TextField, '金额（元）'), '12.34');
    await tester.pump();
    expect(find.textContaining('转出账户 −¥12.34；转入账户 +¥12.34'), findsOneWidget);
    expect(find.textContaining('跨本子划转不改变组级归集余额'), findsOneWidget);
  });
}
