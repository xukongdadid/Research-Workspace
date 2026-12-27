import 'dart:io';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:youth_research_flutter_ui/reader_draft_store.dart';
import 'package:youth_research_flutter_ui/literature_reader_page.dart';
import 'package:youth_research_flutter_ui/finance_page.dart';

void main() {
  test(
    'journal isolates archive, literature, project and note; Chinese survives restart',
    () {
      final root = Directory.systemTemp.createTempSync('dws-drafts-');
      addTearDown(() => root.deleteSync(recursive: true));
      final store = ReaderDraftStore(root.path);
      store.save('paper-a', null, 'new', {'text': '研究问题：α 与 β'});
      store.save('paper-a', 'project', 'new', {'text': '项目证据'});
      store.save('paper-b', null, 'new', {'text': '另一篇'});
      final reopened = ReaderDraftStore(root.path);
      expect(
        reopened.read('paper-a', null, 'new')!['payload']['text'],
        '研究问题：α 与 β',
      );
      expect(
        reopened.read('paper-a', 'project', 'new')!['payload']['text'],
        '项目证据',
      );
      expect(
        ReaderDraftStore(
          '${root.path}/other-archive',
        ).read('paper-a', null, 'new'),
        isNull,
      );
      store.save('paper-a', null, 'new', {'text': '更新后的草稿'});
      expect(
        reopened.read('paper-a', null, 'new')!['payload']['text'],
        '更新后的草稿',
      );
    },
  );

  test('refund reduces consumption while transfer stays outside spending', () {
    final totals = FinanceTotals.fromRows([
      {
        'transaction_type': 'cash_expense',
        'amount_cents': 1234,
        'affects_budget': 1,
      },
      {
        'transaction_type': 'adjustment',
        'refund_of': 'original',
        'amount_cents': 234,
        'affects_budget': 1,
      },
      {
        'transaction_type': 'transfer',
        'amount_cents': 10000,
        'affects_budget': 0,
      },
    ]);
    expect(totals.expense, 1000);
    expect(totals.budgetSpent, 1000);
    expect(totals.income, 0);
  });

  testWidgets(
    'reader restores drafts when PDF is missing and retains editing after save',
    (tester) async {
      final root = Directory.systemTemp.createTempSync('dws-reader-widget-');
      addTearDown(() => root.deleteSync(recursive: true));
      final store = ReaderDraftStore(root.path);
      store.save('paper-a', null, 'new', {
        'text': '第一篇草稿',
        'title': '研究记录',
        'saved_text': '',
      });
      store.save('paper-b', null, 'new', {
        'text': '第二篇草稿',
        'title': '研究记录',
        'saved_text': '',
      });
      await tester.binding.setSurfaceSize(const Size(1400, 900));
      addTearDown(() => tester.binding.setSurfaceSize(null));
      Widget reader(String active) => MaterialApp(
        home: LiteratureReaderPage(
          key: const ValueKey('reader'),
          archivePath: root.path,
          literature: const [
            {'id': 'paper-a', 'title': 'Paper A'},
            {'id': 'paper-b', 'title': 'Paper B'},
          ],
          activeLiteratureId: active,
          projectId: null,
          projects: const [],
          onBack: () {},
          onSelectLiterature: (_) {},
          onResearchSurface: (_) {},
          onOpenDocument: (_, _) async => throw StateError('PDF missing'),
          onSaveReaderState: (_, _, _, _, _, _) async {},
          onLoadAnnotations: (_, _) async => [],
          onSaveAnnotation: (_, _, _, _, _, _, _) async {},
          onDeleteAnnotation: (_) async {},
          onLoadNotes: (_, _) async => [],
          onSaveNote: (_, _, _, _, _) async {},
          onSaveNoteWithSource: (_, _, _) async => 'saved-note',
          onLinkProject: (_, _) async {},
          onTranslate: (_, _) async => '',
        ),
      );
      await tester.pumpWidget(reader('paper-a'));
      await tester.pumpAndSettle();
      expect(find.text('第一篇草稿'), findsOneWidget);
      final editor = find.byWidgetPredicate(
        (w) => w is TextField && w.controller?.text == '第一篇草稿',
      );
      await tester.enterText(editor, '第一篇继续补充');
      await tester.pumpWidget(reader('paper-b'));
      await tester.pumpAndSettle();
      expect(find.text('第二篇草稿'), findsOneWidget);
      await tester.pumpWidget(reader('paper-a'));
      await tester.pumpAndSettle();
      expect(find.text('第一篇继续补充'), findsOneWidget);
      final save = find.widgetWithText(FilledButton, '保存笔记');
      expect(save, findsOneWidget);
      await tester.ensureVisible(save);
      await tester.tap(save);
      await tester.pumpAndSettle();
      expect(find.text('第一篇继续补充'), findsOneWidget);
      await tester.pumpWidget(const SizedBox());
      expect(store.read('paper-a', null, 'new')!['payload']['text'], '第一篇继续补充');
    },
  );
}
