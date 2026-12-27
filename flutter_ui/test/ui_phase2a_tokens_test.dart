import 'dart:math' as math;

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:youth_research_flutter_ui/design_tokens.dart';
import 'package:youth_research_flutter_ui/finance_page.dart';
import 'package:youth_research_flutter_ui/formatters.dart';
import 'package:youth_research_flutter_ui/full_app.dart';
import 'package:youth_research_flutter_ui/full_bridge_client.dart';
import 'package:youth_research_flutter_ui/local_dates.dart';
import 'package:youth_research_flutter_ui/models.dart';
import 'package:youth_research_flutter_ui/personal_finance_page.dart';

const _account = {
  'id': 'bank',
  'name': '银行',
  'status': 'active',
  'is_cash_account': 1,
};

class _Bridge extends FullBridgeClient {
  @override
  Future<JsonMap> request(String method, [JsonMap params = const {}]) async =>
      switch (method) {
        'workflow_snapshot' => {
          'data': {
            'accounts': [_account],
          },
        },
        'workbench/finance/ledger' => {
          'items': [
            {
              'id': 'income',
              'description': '奖学金',
              'transaction_type': 'income',
              'amount_cents': 123400,
              'local_date': '2026-12-18',
            },
            {
              'id': 'expense',
              'description': '图书',
              'transaction_type': 'cash_expense',
              'amount_cents': 56520,
              'local_date': '2026-12-18',
            },
          ],
        },
        'list_papers' => {
          'value': [
            {'id': 'a', 'title': '成果 A', 'lifecycle_status': 'draft'},
            {'id': 'b', 'title': '成果 B', 'lifecycle_status': 'writing'},
          ],
        },
        'list_advisor_items' => {
          'value': [
            {'id': 'a', 'title': '导师事项', 'status': 'open'},
          ],
        },
        _ => {},
      };
}

double _contrast(Color a, Color b) {
  final x = a.computeLuminance(), y = b.computeLuminance();
  return (math.max(x, y) + .05) / (math.min(x, y) + .05);
}

Future<void> _mount(
  WidgetTester tester,
  Widget child, {
  Size size = const Size(1400, 950),
}) async {
  await tester.binding.setSurfaceSize(size);
  addTearDown(() => tester.binding.setSurfaceSize(null));
  await tester.pumpWidget(
    MaterialApp(theme: appTheme(Brightness.dark), home: child),
  );
  await tester.pumpAndSettle();
}

void main() {
  for (final brightness in Brightness.values) {
    test('$brightness semantic text and input border contrast', () {
      final p = AppPalette(brightness);
      for (final foreground in [
        p.accent,
        p.danger,
        p.warning,
        p.success,
        p.ink,
        p.muted,
        p.financeIncome,
        p.financeExpense,
      ]) {
        expect(_contrast(foreground, p.surface), greaterThanOrEqualTo(4.5));
      }
      for (final (foreground, background) in [
        (p.accentOnSoft, p.accentSoft),
        (p.danger, p.dangerSoft),
        (p.warning, p.warningSoft),
        (p.success, p.successSoft),
        (p.financeIncome, p.financeIncomeSoft),
        (p.financeExpense, p.financeExpenseSoft),
        (p.ink, p.surfaceAlt),
        (p.muted, p.surfaceAlt),
      ]) {
        expect(_contrast(foreground, background), greaterThanOrEqualTo(4.5));
      }
      expect(_contrast(p.border, p.surface), greaterThanOrEqualTo(3));
    });
  }

  test('technical values have readable formatting', () {
    expect(shortChecksum('01234567${'a' * 48}89abcdef'), '01234567…89abcdef');
    expect(localDateTimeLabel('2026-12-18T14:30:00'), '2026年12月18日 14:30');
    expect(financeMoney(-500), '−¥5.00');
  });

  testWidgets('dark shell renders localized paper and advisor statuses', (
    tester,
  ) async {
    await _mount(tester, FullAppShell(bridge: _Bridge()));
    final theme = Theme.of(tester.element(find.byType(FullAppShell)));
    expect(theme.scaffoldBackgroundColor, const Color(0xFF12141C));
    expect(theme.colorScheme.surface, const Color(0xFF1B1E28));
    await tester.tap(find.text('成果管理').first);
    await tester.pumpAndSettle();
    expect(find.textContaining('草稿'), findsWidgets);
    expect(find.textContaining('撰写中'), findsWidgets);
    expect(find.textContaining('draft'), findsNothing);
    await tester.tap(find.text('导师').first);
    await tester.pumpAndSettle();
    expect(find.text('待处理'), findsWidgets);
    expect(find.text('open'), findsNothing);
    expect(advisorStatuses['waiting_reply'], '待回复');
    expect(tester.takeException(), isNull);
  });

  testWidgets('ledger rows use signed green income and red expenses', (
    tester,
  ) async {
    await _mount(tester, Scaffold(body: FinancePage(bridge: _Bridge())));
    const palette = AppPalette(Brightness.dark);
    for (final (label, color) in [
      ('+¥1,234.00', palette.financeIncome),
      ('−¥565.20', palette.financeExpense),
    ]) {
      expect(
        tester
            .widgetList<Text>(find.text(label))
            .any((text) => text.style?.color == color),
        isTrue,
      );
    }
    expect(tester.takeException(), isNull);
  });

  testWidgets('QuickEntry resolves outlined inputs and selects date and time', (
    tester,
  ) async {
    final bridge = _Bridge();
    await _mount(
      tester,
      Scaffold(
        body: Builder(
          builder: (context) => TextButton(
            onPressed: () => showQuickEntry(
              context,
              bridge,
              {
                'accounts': [_account],
              },
              copy: {'account_id': 'bank'},
            ),
            child: const Text('打开'),
          ),
        ),
      ),
    );
    await tester.tap(find.text('打开'));
    await tester.pumpAndSettle();
    for (final element in find.byType(InputDecorator).evaluate()) {
      final input = element.widget as InputDecorator;
      expect(
        input.decoration
            .applyDefaults(Theme.of(element).inputDecorationTheme)
            .border,
        isA<OutlineInputBorder>(),
      );
    }
    await tester.tap(find.text('时间与分类拆分'));
    await tester.pumpAndSettle();
    final selector = find.widgetWithIcon(
      OutlinedButton,
      Icons.calendar_today_outlined,
    );
    await tester.ensureVisible(selector);
    await tester.tap(selector);
    await tester.pumpAndSettle();
    expect(find.byType(DatePickerDialog), findsOneWidget);
    await tester.tap(find.text('OK'));
    await tester.pumpAndSettle();
    expect(find.byType(TimePickerDialog), findsOneWidget);
    await tester.tap(find.text('OK'));
    await tester.pumpAndSettle();
    expect(
      find.textContaining(RegExp(r'发生时间 · \d{4}-\d{2}-\d{2} \d{2}:\d{2}')),
      findsOneWidget,
    );
    expect(tester.takeException(), isNull);
  });

  testWidgets(
    'QuickEntry aligns controls cleanly with green-in red-out semantics and inline create account',
    (tester) async {
      await _mount(
        tester,
        Scaffold(
          body: Builder(
            builder: (context) => TextButton(
              onPressed: () => showQuickEntry(context, _Bridge(), {
                'accounts': [_account],
              }),
              child: const Text('打开'),
            ),
          ),
        ),
        size: const Size(1280, 800),
      );
      await tester.tap(find.text('打开'));
      await tester.pumpAndSettle();

      Finder input(String label) => find.byWidgetPredicate(
        (widget) =>
            widget is InputDecorator && widget.decoration.labelText == label,
      );
      final segments = find.byType(SegmentedButton<String>);
      final amount = input('金额（元）');
      final palette = AppPalette.of(tester.element(amount));
      expect(tester.getSize(segments).width, greaterThanOrEqualTo(400));
      expect(tester.getSize(segments).width, tester.getSize(amount).width);

      final account = tester.getRect(input('账户'));
      final create = tester.getRect(
        find.widgetWithText(OutlinedButton, '新建账户'),
      );
      final category = tester.getRect(input('分类'));
      final note = tester.getRect(input('备注（可选）'));
      expect(create.left, greaterThan(account.right));
      expect(create.top, lessThan(account.bottom));
      expect(create.bottom, greaterThan(account.top));
      expect(category.top - account.bottom, greaterThanOrEqualTo(12));
      expect(note.top - category.bottom, greaterThanOrEqualTo(12));

      void expectDirection(String prefix, Color tone, Color background) {
        final decoration = tester.widget<InputDecorator>(amount).decoration;
        expect(decoration.prefixText, prefix);
        expect(decoration.prefixStyle?.color, tone);
        final style = tester.widget<SegmentedButton<String>>(segments).style!;
        expect(style.foregroundColor?.resolve({WidgetState.selected}), tone);
        expect(
          style.backgroundColor?.resolve({WidgetState.selected}),
          background,
        );
      }

      expectDirection(
        '− ¥ ',
        palette.financeExpense,
        palette.financeExpenseSoft,
      );
      await tester.tap(find.text('收入'));
      await tester.pumpAndSettle();
      expectDirection('+ ¥ ', palette.financeIncome, palette.financeIncomeSoft);
      await tester.tap(find.text('支出'));
      await tester.pumpAndSettle();
      expectDirection(
        '− ¥ ',
        palette.financeExpense,
        palette.financeExpenseSoft,
      );

      final label = tester.getRect(find.text('保存后继续记下一笔'));
      final check = tester.getRect(find.byType(Checkbox));
      expect(label.left - check.right, inInclusiveRange(0, 16));
      expect(label.center.dy, closeTo(check.center.dy, 1));
      final tile = tester.widget<ExpansionTile>(find.byType(ExpansionTile));
      expect(
        (tile.subtitle as Text).data,
        matches(RegExp(r'^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$')),
      );
      expect(tester.takeException(), isNull);
    },
  );
}
