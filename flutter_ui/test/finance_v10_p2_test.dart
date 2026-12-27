import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:youth_research_flutter_ui/finance_page.dart';
import 'package:youth_research_flutter_ui/full_bridge_client.dart';
import 'package:youth_research_flutter_ui/research_finance_page.dart';

class _Bridge extends FullBridgeClient {
  String status = 'pending';

  @override
  Future<Map<String, dynamic>> request(
    String method, [
    Map<String, dynamic> params = const {},
  ]) async {
    const group = {'id': 'g', 'name': '实验组', 'internal_net_offset_cents': 0};
    const book = {
      'id': 'b',
      'group_id': 'g',
      'name': '实验本子',
      'status': 'active',
    };
    return switch (method) {
      'workbench/finance/research_workspace' => {
        'groups': [group],
        'books': [book],
        'accounts': [],
      },
      'workbench/finance/research_report' => {
        'groups': [group],
        'books': [book],
      },
      'workbench/finance/research_transfer_requests/list' => {
        'value': [
          {
            'id': 'r',
            'status': status,
            'source_book_name': '实验本子',
            'target_book_name': '二号本子',
            'source_account_name': '转出',
            'target_account_name': '转入',
            'amount_cents': 20,
          },
        ],
      },
      'workbench/finance/research_transfer_requests/decide' => {
        'status': status = params['decision'] as String,
      },
      'workbench/finance/quality_audit' => {
        'passed_count': 7,
        'total_count': 7,
        'checks': [
          for (var i = 1; i <= 7; i++) {'label': '检查 $i', 'passed': true},
        ],
        'audit_logs': [
          {'action_type': 'update', 'entity_type': 'account', 'reason': '平台拆分'},
        ],
      },
      _ => {},
    };
  }
}

Future<void> _show(WidgetTester tester, Widget child) async {
  tester.view.physicalSize = const Size(1200, 1000);
  tester.view.devicePixelRatio = 1;
  addTearDown(tester.view.resetPhysicalSize);
  addTearDown(tester.view.resetDevicePixelRatio);
  await tester.pumpWidget(MaterialApp(home: Scaffold(body: child)));
  await tester.pumpAndSettle();
}

void main() {
  testWidgets('allocation cap and remaining balance update live', (
    tester,
  ) async {
    await _show(
      tester,
      AccountAllocationsDialog(
        bridge: _Bridge(),
        account: const {
          'account_id': 'a',
          'account_name': '个人现金',
          'balance_cents': 1000,
          'items': [
            {'platform': 'wechat', 'amount_cents': 100},
          ],
        },
      ),
    );
    expect(find.textContaining('未分配 ¥9.00'), findsOneWidget);
    await tester.enterText(find.byType(TextFormField), '1001');
    await tester.pump();
    final save = find.widgetWithText(FilledButton, '保存');
    expect(tester.widget<FilledButton>(save).onPressed, isNull);
    await tester.enterText(find.byType(TextFormField), '999');
    await tester.pump();
    expect(find.textContaining('未分配 ¥0.01'), findsOneWidget);
    expect(tester.widget<FilledButton>(save).onPressed, isNotNull);
  });

  testWidgets(
    'research page approves requests and renders report and spaced form',
    (tester) async {
      await _show(tester, ResearchFinancePage(bridge: _Bridge()));
      expect(find.text('待确认'), findsOneWidget);
      expect(find.text('驳回'), findsOneWidget);
      expect(find.text('撤回'), findsOneWidget);
      await tester.tap(find.text('确认生效'));
      await tester.pumpAndSettle();
      expect(find.text('已生效'), findsOneWidget);
      await tester.tap(find.text('汇总报表'));
      await tester.pumpAndSettle();
      expect(find.textContaining('组内内部划转净抵消'), findsOneWidget);
      await tester.tap(find.text('+ 新建本子'));
      await tester.pumpAndSettle();
      final fields = find.byType(TextFormField);
      expect(fields.evaluate().length, greaterThan(1));
      expect(
        tester.getTopLeft(fields.at(1)).dy -
            tester.getBottomLeft(fields.first).dy,
        greaterThanOrEqualTo(12),
      );
    },
  );

  testWidgets(
    'transfer fields have 12 px gaps and cross-book approval toggle',
    (tester) async {
      await _show(
        tester,
        const TransferDialog(
          sources: {'a': '转出'},
          targets: {'b': '转入'},
          accountBooks: {'a': '1', 'b': '2'},
        ),
      );
      final fields = find.byType(TextField);
      expect(
        tester.getTopLeft(fields.at(1)).dy -
            tester.getBottomLeft(fields.first).dy,
        greaterThanOrEqualTo(12),
      );
      await tester.tap(find.byType(Switch));
      await tester.pumpAndSettle();
      expect(find.text('提交申请'), findsOneWidget);
    },
  );

  testWidgets('audit displays seven checks and finance log', (tester) async {
    await _show(tester, FinanceAuditDialog(bridge: _Bridge()));
    expect(find.text('7/7 通过'), findsOneWidget);
    for (var i = 1; i <= 7; i++) {
      expect(find.text('检查 $i'), findsOneWidget);
    }
    expect(find.text('操作留痕'), findsOneWidget);
    expect(find.textContaining('平台拆分'), findsOneWidget);
  });
}
