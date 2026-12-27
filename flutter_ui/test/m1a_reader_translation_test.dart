import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:youth_research_flutter_ui/literature_reader_page.dart';
import 'package:youth_research_flutter_ui/reader_pdf_viewer.dart';

import 'package:youth_research_flutter_ui/models.dart';
import 'package:youth_research_flutter_ui/reader_translation_pane.dart';
import 'package:youth_research_flutter_ui/workbench_components.dart';

import 'test_pdf_fixture.dart';

const _chapter = {
  'block_type': 'heading',
  'page_index': 1,
  'source_text': 'Introduction',
};
const _annotations = <JsonMap>[
  {
    'id': 'normal',
    'annotation_type': 'highlight',
    'selected_text': 'Normal highlight',
    'page_index': 0,
    'visibility_level': 'L2',
    'color_hex': '#F2C94C',
  },
  {
    'id': 'repair',
    'annotation_type': 'underline',
    'selected_text': 'Repair this underline',
    'page_index': 1,
    'visibility_level': 'L1',
    'anchor_status': 'needs_repair',
  },
];

Future<void> mountReader(
  WidgetTester tester, {
  String status = 'text',
  double width = 1400,
  List<JsonMap>? calls,
  List<int>? savedPages,
  List<String>? savedModes,
  String readingMode = "fit_width:continuous",
  List<JsonMap>? savedNotes,
  List<JsonMap> notes = const [],
  File? pdf,
  JsonMap? completedTask,
  bool quotaExceeded = false,
  bool extraTranslationPages = false,
  List<(String, String?)>? readerLoads,
  ValueNotifier<String>? activePaper,
}) async {
  tester.view.devicePixelRatio = 1;
  tester.view.physicalSize = Size(width, 950);
  addTearDown(tester.view.resetDevicePixelRatio);
  addTearDown(tester.view.resetPhysicalSize);
  await tester.binding.setSurfaceSize(Size(width, 950));
  addTearDown(() => tester.binding.setSurfaceSize(null));
  final backend = pdf == null
      ? null
      : TestPdfBackend([
          for (var page = 1; page <= 3; page++) 'Synthetic page $page',
        ]);
  Widget reader(String activeId) => LiteratureReaderPage(
    literature: [
      const {'id': 'paper', 'title': 'Synthetic study'},
      if (activePaper != null)
        const {'id': 'missing', 'title': 'Missing study'},
    ],
    activeLiteratureId: activeId,
    pdfBackend: backend,
    projectId: 'p',
    projects: const [
      {'id': 'p', 'name': 'Project Alpha'},
    ],
    onBack: () {},
    onSelectLiterature: (_) {},
    onResearchSurface: (_) {},
    onOpenDocument: (id, _) async {
      if (id == 'missing') throw StateError('Missing test PDF');
      return {
        'page_index': 0,
        'reading_mode': readingMode,
        'path': pdf?.path ?? '',
      };
    },
    onSaveReaderState: (_, page, _, mode, _, _) async {
      savedModes?.add(mode);
      savedPages?.add(page);
    },
    onLoadAnnotations: (_, project) async {
      readerLoads?.add(('annotations', project));
      return _annotations;
    },
    onSaveAnnotation: (_, _, _, _, _, _, _) async {},
    onDeleteAnnotation: (_) async {},
    onLoadNotes: (_, project) async {
      readerLoads?.add(('notes', project));
      return notes;
    },
    onSaveNote: (_, _, _, _, _) async {},
    onSaveNoteWithSource: (_, _, values) async {
      savedNotes?.add(values);
      return 'note';
    },
    onLinkProject: (_, _) async {},
    onTranslate: (_, _) async => '',
    onWorkbench: (action, params) async {
      calls?.add({'action': action, ...params});
      return switch (action) {
        'reader/structure_inspect' => {
          'text_layer_status': status,
          'page_count': 3,
          'blocks': [_chapter],
        },
        'reader/translation_prepare' => {
          'id': 'pending',
          'status': 'pending_confirmation',
          'page_from': 1,
          'page_to': 1,
          'total_segments': 1,
          'total_chars': 25,
          'used_chars': 0,
          'monthly_limit_chars': 100,
          'quota_exceeded': quotaExceeded,
          'requires_outbound_confirmation': true,
        },
        'reader/translation_cancel' => {'id': 'pending', 'status': 'cancelled'},
        'reader/translation_view' => {
          'task': completedTask,
          'pairs': [
            if (extraTranslationPages)
              for (var i = 0; i < 15; i++)
                {
                  'block': {'page_index': 0, 'source_text': 'Page one $i'},
                },
            {
              'block': _chapter,
              'segment': {
                'id': 's',
                'page_index': 1,
                'translated_text': 'Synthetic translation',
                'source_text': 'Introduction',
                'alignment_type': '1:N',
                'alignment_status': 'uncertain',
                'provider': 'baidu',
                'target_lang': 'zh',
                'engine_version': 'v1',
              },
            },
            {
              'block': {'page_index': 1, 'source_text': 'Missing'},
            },
            if (extraTranslationPages)
              for (var i = 0; i < 15; i++)
                {
                  'block': {'page_index': 1, 'source_text': 'Page two $i'},
                },
          ],
        },
        _ => {},
      };
    },
  );
  await tester.pumpWidget(
    MaterialApp(
      home: activePaper == null
          ? reader('paper')
          : ValueListenableBuilder<String>(
              valueListenable: activePaper,
              builder: (_, id, _) => reader(id),
            ),
    ),
  );
  await tester.pumpAndSettle();
  if (pdf != null) {
    final viewer = tester.widget<ReaderPdfSurface>(
      find.byType(ReaderPdfSurface),
    );
    expect(viewer.controller.pageCount, 3);
  }
}

Future<void> pumpPdf(WidgetTester tester) => tester.pumpAndSettle();

File syntheticPdf() => writeTestPdf([
  for (var page = 1; page <= 3; page++) 'Synthetic page $page',
]);

Future<void> openTool(WidgetTester tester, String label) async {
  await tester.tap(find.text(label).hitTestable().last);
  await tester.pumpAndSettle();
}

void main() {
  testWidgets('page range uses structure count without a loaded viewer', (
    tester,
  ) async {
    await mountReader(tester);
    await openTool(tester, '翻译');
    await tester.tap(find.text('页码范围'));
    await tester.pumpAndSettle();
    final pane = find.byType(ReaderTranslationPane);
    final fields = find.descendant(of: pane, matching: find.byType(TextField));
    await tester.enterText(fields.first, '1');
    await tester.enterText(fields.last, '3');
    await tester.pump();
    final start = find.widgetWithText(FilledButton, '开始翻译');
    expect(tester.widget<FilledButton>(start).onPressed, isNotNull);
    await tester.enterText(fields.last, '4');
    await tester.pump();
    expect(find.text('请输入 1–3 内的有效页码范围'), findsOneWidget);
    expect(tester.widget<FilledButton>(start).onPressed, isNull);
  });

  testWidgets('active saved note editor can confirm project sharing', (
    tester,
  ) async {
    final calls = <JsonMap>[];
    await mountReader(
      tester,
      calls: calls,
      notes: const [
        {
          'id': 'saved-note',
          'title': 'Saved note',
          'markdown_text': 'Saved note body',
          'visibility_level': 'L1',
        },
      ],
    );
    await openTool(tester, '笔记');
    await tester.tap(find.text('Saved note'));
    await tester.pumpAndSettle();
    final editorVisibility = find.text('私人').first;
    await tester.ensureVisible(editorVisibility);
    await tester.tap(editorVisibility);
    await tester.pumpAndSettle();
    expect(find.byType(AppConfirmDialog), findsOneWidget);
    await tester.tap(find.text('确认共享'));
    await tester.pumpAndSettle();
    final share = calls.singleWhere(
      (row) => row['action'] == 'reader/set_visibility',
    );
    expect(share['entity_id'], 'saved-note');
    expect(share['confirmed'], true);
  });

  testWidgets('failed document switch clears previous notes and annotations', (
    tester,
  ) async {
    final activePaper = ValueNotifier('paper');
    addTearDown(activePaper.dispose);
    await mountReader(
      tester,
      activePaper: activePaper,
      notes: const [
        {'id': 'old-note', 'title': 'Previous document note'},
      ],
    );
    await openTool(tester, '笔记');
    expect(find.text('Previous document note'), findsOneWidget);
    await openTool(tester, '批注');
    expect(find.text('Normal highlight'), findsOneWidget);

    activePaper.value = 'missing';
    await tester.pumpAndSettle();
    expect(find.textContaining('Missing test PDF'), findsOneWidget);
    await openTool(tester, '批注');
    expect(find.text('Normal highlight'), findsNothing);
    expect(find.text('Repair this underline'), findsNothing);
    await openTool(tester, '笔记');
    expect(find.text('Previous document note'), findsNothing);
  });

  testWidgets('F01 outline, clamped page entry and scroll mode', (
    tester,
  ) async {
    final pages = <int>[];
    await mountReader(tester, savedPages: pages, pdf: syntheticPdf());
    await tester.tap(find.byTooltip('目录'));
    await pumpPdf(tester);
    await tester.tap(find.text('Introduction'));
    await pumpPdf(tester);
    final field = find.byKey(const Key('reader-page-jump'));
    expect(tester.widget<TextField>(field).controller!.text, '2');
    await tester.enterText(field, '999');
    await tester.testTextInput.receiveAction(TextInputAction.done);
    await pumpPdf(tester);
    expect(tester.widget<TextField>(field).controller!.text, '3');
    expect(pages.last, 2);
    await tester.tap(find.text('连续滚动'));
    await pumpPdf(tester);
    expect(find.text('单页'), findsOneWidget);
  });

  testWidgets('fit page switches layout and restores the saved mode', (
    tester,
  ) async {
    final pdf = syntheticPdf();
    final modes = <String>[];
    final viewer = find.byType(ReaderPdfSurface);
    await mountReader(tester, pdf: pdf, savedModes: modes);
    expect(
      tester.widget<ReaderPdfSurface>(viewer).layout,
      ReaderPdfLayout.continuous,
    );
    await tester.tap(find.text('适宽'));
    await pumpPdf(tester);
    expect(
      tester.widget<ReaderPdfSurface>(viewer).layout,
      ReaderPdfLayout.single,
    );
    expect(modes.last, 'fit_page:single');

    await tester.pumpWidget(const SizedBox.shrink());
    await mountReader(tester, pdf: pdf, readingMode: modes.last);
    await pumpPdf(tester);
    expect(
      tester.widget<ReaderPdfSurface>(viewer).layout,
      ReaderPdfLayout.single,
    );
  });

  testWidgets('no-text PDF disables the full translation scope', (
    tester,
  ) async {
    await mountReader(tester, status: 'no_text');
    await openTool(tester, '翻译');
    final scope = find.widgetWithText(SegmentedButton<String>, '全文');
    expect(
      tester
          .widget<SegmentedButton<String>>(scope)
          .segments
          .singleWhere((segment) => segment.value == 'full')
          .enabled,
      isFalse,
    );
    await tester.tap(find.text('全文'));
    await tester.pump();
    expect(tester.widget<SegmentedButton<String>>(scope).selected, {'page'});
  });

  for (final status in ['no_text', 'corrupted', 'encrypted', 'font_issue']) {
    testWidgets('F02 presents $status and guards unavailable translation', (
      tester,
    ) async {
      await mountReader(tester, status: status);
      if (status == 'corrupted' || status == 'encrypted') {
        expect(find.byType(AppStateView), findsOneWidget);
        if (status == 'corrupted') expect(find.text('重新定位文件'), findsOneWidget);
      } else {
        expect(find.byType(AppBanner), findsOneWidget);
      }
      await openTool(tester, '翻译');
      expect(
        tester
                .widget<FilledButton>(find.widgetWithText(FilledButton, '开始翻译'))
                .onPressed ==
            null,
        status != 'font_issue',
      );
    });
  }

  testWidgets('F03–F04 repair ordering, filter and sharing confirmation', (
    tester,
  ) async {
    final calls = <JsonMap>[];
    final loads = <(String, String?)>[];
    await mountReader(tester, calls: calls, readerLoads: loads);
    expect(loads, [('annotations', 'p'), ('notes', 'p')]);
    await openTool(tester, '批注');
    final repair = find.text('Repair this underline');
    final normal = find.text('Normal highlight');
    await tester.ensureVisible(repair);
    expect(
      tester.getTopLeft(repair).dy,
      lessThan(tester.getTopLeft(normal).dy),
    );
    expect(find.text('重新定位'), findsOneWidget);
    expect(find.text('项目协作'), findsOneWidget);
    await tester.ensureVisible(find.text('私人'));
    await tester.tap(find.text('私人'));
    await tester.pumpAndSettle();
    expect(find.byType(AppConfirmDialog), findsOneWidget);
    expect(find.textContaining('Project Alpha'), findsOneWidget);
    await tester.tap(find.text('确认共享'));
    await tester.pumpAndSettle();
    expect(
      calls.lastWhere(
        (row) => row['action'] == 'reader/set_visibility',
      )['confirmed'],
      true,
    );
    expect(loads, [
      ('annotations', 'p'),
      ('notes', 'p'),
      ('annotations', 'p'),
      ('notes', 'p'),
    ]);
    final color = find.widgetWithText(FilterChip, '#F2C94C');
    await tester.ensureVisible(color);
    await tester.tap(color);
    await tester.pumpAndSettle();
    expect(repair, findsNothing);
    expect(normal, findsOneWidget);
    await tester.tap(color);
    await tester.pumpAndSettle();
    expect(repair, findsOneWidget);
    final filter = find.widgetWithText(FilterChip, '高亮');
    await tester.ensureVisible(filter);
    await tester.tap(filter);
    await tester.pumpAndSettle();
    expect(repair, findsNothing);
    expect(normal, findsOneWidget);
  });

  for (final exceeds in [false, true]) {
    testWidgets('F05–F06 scope summary and quota guard ($exceeds)', (
      tester,
    ) async {
      final calls = <String>[];
      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: Center(
              child: SizedBox(
                width: 500,
                child: ReaderTranslationPane(
                  request: (action, params) async {
                    calls.add(action);
                    if (action == 'reader/translation_prepare') {
                      expect(params['scope_type'], 'full');
                      expect(params['include_options']['references'], true);
                    }
                    return {
                      'id': 't',
                      'total_segments': 2,
                      'total_chars': 42,
                      'page_from': 1,
                      'page_to': 2,
                      'used_chars': 0,
                      'monthly_limit_chars': 100,
                      'quota_exceeded': exceeds,
                      'requires_outbound_confirmation': true,
                    };
                  },
                  literatureId: 'paper',
                  page: 1,
                  pageCount: 2,
                  textStatus: 'text',
                  confidential: false,
                  onView: () {},
                  onTask: (_) {},
                ),
              ),
            ),
          ),
        ),
      );
      await tester.pumpAndSettle();
      await tester.tap(find.text('全文'));
      await tester.tap(find.text('参考文献'));
      await tester.tap(find.text('开始翻译'));
      await tester.pumpAndSettle();
      expect(find.byType(Table), findsOneWidget);
      expect(find.byIcon(Icons.public), findsOneWidget);
      final confirm = find.widgetWithText(FilledButton, '确认并翻译');
      expect(tester.widget<FilledButton>(confirm).onPressed == null, exceeds);
      if (!exceeds) {
        await tester.tap(confirm);
        await tester.pumpAndSettle();
      }
      expect(calls.contains('reader/translation_start'), !exceeds);
    });
  }

  for (final exceeds in [false, true]) {
    testWidgets(
      'dismissing preparation preserves completed translation ($exceeds)',
      (tester) async {
        final calls = <JsonMap>[];
        await mountReader(
          tester,
          calls: calls,
          quotaExceeded: exceeds,
          completedTask: {
            'id': 'completed',
            'status': 'completed',
            'completed_segments': 1,
            'total_segments': 1,
          },
        );
        await tester.tap(find.text('译文'));
        await tester.pumpAndSettle();
        await openTool(tester, '翻译');
        final pane = find.byType(ReaderTranslationPane);
        expect(
          tester.widget<ReaderTranslationPane>(pane).task?['id'],
          'completed',
        );
        await tester.tap(find.text('开始翻译'));
        await tester.pumpAndSettle();
        expect(find.text('确认翻译'), findsOneWidget);
        expect(
          tester.widget<ReaderTranslationPane>(pane).task?['id'],
          'completed',
        );

        if (exceeds) {
          await tester.sendKeyEvent(LogicalKeyboardKey.escape);
        } else {
          await tester.tap(find.text('取消'));
        }
        await tester.pumpAndSettle();
        expect(find.text('确认翻译'), findsNothing);
        expect(
          tester.widget<ReaderTranslationPane>(pane).task?['id'],
          'completed',
        );
        expect(find.text('Synthetic translation'), findsOneWidget);
        expect(
          calls
              .where((call) => call['action'] == 'reader/translation_cancel')
              .single['task_id'],
          'pending',
        );
        expect(
          calls.any((call) => call['action'] == 'reader/translation_start'),
          isFalse,
        );
      },
    );
  }

  for (final available in [false, true]) {
    testWidgets('internal provider reflects quota availability ($available)', (
      tester,
    ) async {
      final calls = <String>[];
      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: ReaderTranslationPane(
              request: (action, _) async {
                calls.add(action);
                return {
                  'internal_available': available,
                  'used_chars': 0,
                  'monthly_limit_chars': 100,
                };
              },
              literatureId: 'paper',
              page: 1,
              pageCount: 2,
              textStatus: 'text',
              confidential: false,
              onView: () {},
              onTask: (_) {},
            ),
          ),
        ),
      );
      await tester.pumpAndSettle();
      expect(calls, ['reader/translation_quota']);
      await tester.tap(find.text('百度翻译'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('内部服务').last);
      await tester.pumpAndSettle();
      final start = find.widgetWithText(FilledButton, '开始翻译');
      expect(tester.widget<FilledButton>(start).onPressed != null, available);
      expect(
        find.text('内部翻译服务暂未配置，请联系管理员'),
        available ? findsNothing : findsOneWidget,
      );
    });
  }

  testWidgets(
    'translation-only page and zoom controls work without a PDF viewer',
    (tester) async {
      await mountReader(tester, width: 1400, extraTranslationPages: true);
      await tester.tap(find.text('译文'));
      await tester.pumpAndSettle();
      final jump = find.byKey(const Key('reader-page-jump'));
      String page() => tester.widget<TextField>(jump).controller!.text;
      Future<void> press(String tooltip) async {
        await tester.tap(find.byTooltip(tooltip));
        await tester.pumpAndSettle();
      }

      expect(find.byType(ReaderPdfSurface), findsNothing);
      await press('下一页');
      expect(page(), '2');
      await press('上一页');
      expect(page(), '1');
      await press('放大');
      expect(find.text('110%'), findsOneWidget);
      await press('缩小');
      expect(find.text('100%'), findsOneWidget);
      await tester.enterText(jump, '3');
      await tester.testTextInput.receiveAction(TextInputAction.done);
      await tester.pumpAndSettle();
      expect(page(), '3');
      await press('返回上一个阅读位置');
      expect(page(), '1');
      expect(tester.takeException(), isNull);
    },
  );

  testWidgets('translated view renders both segments in a split pair', (
    tester,
  ) async {
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: ReaderTranslatedView(
            view: {
              'pairs': [
                {
                  'block': _chapter,
                  'segments': [
                    for (final text in ['First part', 'Second part'])
                      {'translated_text': text, 'alignment_type': '1:N'},
                  ],
                },
              ],
            },
            page: 2,
            onJump: (_, _) {},
            onPageScroll: (_) {},
            onContinue: () {},
            onReport: (_) {},
            onNote: (_, _) {},
          ),
        ),
      ),
    );
    await tester.pumpAndSettle();
    expect(find.text('First part'), findsOneWidget);
    expect(find.text('Second part'), findsOneWidget);
    expect(find.text('1:N'), findsNWidgets(2));
  });

  testWidgets('translation-only scrolling tracks the current page', (
    tester,
  ) async {
    await mountReader(tester, extraTranslationPages: true);
    await tester.tap(find.text('译文'));
    await tester.pumpAndSettle();
    final field = find.byKey(const Key('reader-page-jump'));
    expect(tester.widget<TextField>(field).controller!.text, '1');
    final scroll = find.descendant(
      of: find.byType(ReaderTranslatedView),
      matching: find.byType(SingleChildScrollView),
    );
    await tester.drag(scroll, const Offset(0, -2500));
    await tester.pumpAndSettle();
    expect(tester.widget<TextField>(field).controller!.text, '2');
    await tester.tap(find.text('对照'));
    await tester.pumpAndSettle();
    expect(tester.widget<TextField>(field).controller!.text, '2');
  });

  testWidgets('F06 blocks an external provider for a confidential document', (
    tester,
  ) async {
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: ReaderTranslationPane(
            request: (_, _) async => {},
            literatureId: 'paper',
            page: 1,
            pageCount: 2,
            textStatus: 'text',
            confidential: true,
            onView: () {},
            onTask: (_) {},
          ),
        ),
      ),
    );
    await tester.tap(find.text('内部服务'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('百度翻译').last);
    await tester.pumpAndSettle();
    expect(find.textContaining('机密文献禁止外发'), findsOneWidget);
    expect(
      tester
          .widget<FilledButton>(find.widgetWithText(FilledButton, '开始翻译'))
          .onPressed,
      isNull,
    );
  });

  testWidgets('F07 renders every task state and exposes appropriate controls', (
    tester,
  ) async {
    final actions = <String>[];
    for (final entry in translationStates.entries) {
      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: AppTaskCard(
              task: {
                'status': entry.key,
                'total_segments': 4,
                'completed_segments': 2,
              },
              onAction: actions.add,
              onView: () {},
            ),
          ),
        ),
      );
      expect(
        find.widgetWithText(AppStatusChip, entry.value.$1),
        findsOneWidget,
      );
      expect(find.text('2 / 4 段'), findsOneWidget);
      for (final label in ['暂停', '继续翻译', '取消任务', '重试失败段落']) {
        final control = find.widgetWithText(TextButton, label);
        if (control.evaluate().isNotEmpty) await tester.tap(control);
      }
    }
    expect(actions.toSet(), {'pause', 'resume', 'cancel', 'retry'});
  });

  for (final width in [1400.0, 1050.0]) {
    testWidgets('F08–F10 uses responsive split at $width and retains gaps', (
      tester,
    ) async {
      final calls = <JsonMap>[];
      final notes = <JsonMap>[];
      String? clipboard;
      final messenger = tester.binding.defaultBinaryMessenger;
      messenger.setMockMethodCallHandler(SystemChannels.platform, (call) async {
        if (call.method == 'Clipboard.setData') {
          clipboard = call.arguments['text'] as String;
        }
        return null;
      });
      addTearDown(
        () => messenger.setMockMethodCallHandler(SystemChannels.platform, null),
      );
      await mountReader(tester, width: width, calls: calls, savedNotes: notes);
      await tester.tap(find.text('对照'));
      await tester.pumpAndSettle();
      expect(
        find.byKey(Key(width >= 1120 ? 'reader-split' : 'reader-stacked')),
        findsOneWidget,
      );
      if (width >= 1120) {
        final split = find.byKey(const Key('reader-split'));
        for (final (delta, ratio) in [(2000.0, .7), (-2000.0, .3)]) {
          final row = tester.widget<Row>(split);
          final handle = find.byWidget(row.children[1]);
          await tester.drag(handle, Offset(delta, 0));
          await tester.pumpAndSettle();
          final original = tester.widget<Row>(split).children.first as SizedBox;
          expect(
            original.width,
            closeTo((tester.getSize(split).width - 8) * ratio, .01),
          );
        }
      }
      expect(find.textContaining('未翻译'), findsOneWidget);
      expect(find.byIcon(Icons.warning_amber), findsOneWidget);
      expect(find.text('复制'), findsOneWidget);
      await tester.ensureVisible(find.text('复制'));
      await tester.tap(find.text('复制'));
      expect(clipboard, 'Synthetic translation');
      await tester.tap(find.text('查看原文'));
      await tester.pumpAndSettle();
      expect(find.text('按页同步：第 2 页已同步'), findsOneWidget);
      await tester.tap(find.text('报告错译'));
      await tester.pumpAndSettle();
      expect(find.text('报告错译'), findsWidgets);
      await tester.tap(find.text('保存 · Ctrl+Enter'));
      await tester.pumpAndSettle();
      expect(
        calls.lastWhere(
          (row) => row['action'] == 'reader/translation_report',
        )['segment_id'],
        's',
      );
      for (final (label, source) in [
        ('从译文记笔记', 'translation'),
        ('从原文记笔记', 'original'),
      ]) {
        await tester.ensureVisible(find.text(label));
        await tester.tap(find.text(label));
        await tester.pumpAndSettle();
        await tester.tap(find.text('保存 · Ctrl+Enter'));
        await tester.pumpAndSettle();
        expect(notes.last['source_type'], source);
      }
      await tester.tap(find.text('译文'));
      await tester.pumpAndSettle();
      expect(find.byType(ReaderTranslatedView), findsOneWidget);
      await tester.tap(find.text('原文'));
      await tester.pumpAndSettle();
      expect(find.byType(ReaderTranslatedView), findsNothing);
    });
  }
}
