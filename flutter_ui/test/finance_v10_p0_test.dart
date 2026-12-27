import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:youth_research_flutter_ui/design_tokens.dart';
import 'package:youth_research_flutter_ui/finance_page.dart';
import 'package:youth_research_flutter_ui/full_bridge_client.dart';

class _FinanceBridge extends FullBridgeClient {
  @override
  Future<Map<String, dynamic>> request(
    String method, [
    Map<String, dynamic> params = const {},
  ]) async {
    return switch (method) {
      'workflow_snapshot' => {
        'summary': {
          'available_cash_cents': 99999,
          'personal_available_cash_cents': 1000,
          'personal_cash_account_count': 1,
          'personal_income_cents': 2000,
          'personal_expense_cents': 300,
        },
        'data': {
          'accounts': [
            {'id': 'personal', 'name': '现金', 'fund_scope': 'personal'},
            {'id': 'research', 'name': '实验室现金', 'fund_scope': 'research_group'},
          ],
        },
      },
      'workbench/finance/platform_auxiliary' => {
        'total_personal_cash_cents': 1000,
        'total_income_cents': 2000,
        'total_expense_cents': 300,
        'account_balances': [
          {'platform': '__unassigned__', 'label': '未关联', 'balance_cents': 1000, 'account_count': 1},
        ],
        'ledger_summary': [
          {'platform': '__unassigned__', 'label': '未关联', 'income_cents': 2000, 'expense_cents': 300, 'transaction_count': 2},
        ],
      },
      _ => {},
    };
  }
}

void main() {
  test('finance polarity and ledger identity tokens', () {
    const light = AppPalette(Brightness.light);
    const dark = AppPalette(Brightness.dark);
    expect(light.financeIncome, const Color(0xFF0F6B63));
    expect(light.financeExpense, const Color(0xFFB42318));
    expect(light.personalAccent, const Color(0xFF155E75));
    expect(light.researchAccent, const Color(0xFF8A4B24));
    expect(dark.financeIncome, const Color(0xFF63D2C1));
    expect(dark.financeExpense, const Color(0xFFFF9E93));
    expect(dark.personalAccent, const Color(0xFF6FC7DB));
    expect(dark.researchAccent, const Color(0xFFD59A6E));
  });

  testWidgets('personal anchors stay scoped while the right panel is open', (tester) async {
    await tester.binding.setSurfaceSize(const Size(1280, 900));
    addTearDown(() => tester.binding.setSurfaceSize(null));
    await tester.pumpWidget(MaterialApp(home: Scaffold(body: FinancePage(bridge: _FinanceBridge()))));
    await tester.pumpAndSettle();
    expect(find.text('剩余总额 · 全部平台'), findsOneWidget);
    expect(find.text('累计收入'), findsOneWidget);
    expect(find.text('累计支出'), findsOneWidget);
    expect(find.text('¥10.00'), findsOneWidget);
    expect(find.text('¥999.99'), findsNothing);
    await tester.tap(find.text('按平台查看（辅助）'));
    await tester.pumpAndSettle();
    expect(tester.getTopLeft(find.byType(PlatformSheet)).dx, 860);
    expect(find.text('未关联'), findsOneWidget);
    await tester.tap(find.text('流水明细'));
    await tester.pumpAndSettle();
    expect(find.text('全部（= 个人累计收支）'), findsOneWidget);
    await tester.sendKeyEvent(LogicalKeyboardKey.escape);
    await tester.pumpAndSettle();
    expect(find.byType(PlatformSheet), findsNothing);
    expect(find.text('¥10.00'), findsOneWidget);
  });
}
