import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:youth_research_flutter_ui/literature_reader_page.dart';
import 'package:youth_research_flutter_ui/reader_pdf_viewer.dart';
import 'package:youth_research_flutter_ui/reader_pdf_overlays.dart';

import 'package:youth_research_flutter_ui/models.dart';

import 'test_pdf_fixture.dart';

void main() {
  testWidgets('Markdown headings and inline styles render without delimiters', (
    tester,
  ) async {
    await tester.pumpWidget(
      const MaterialApp(
        home: Scaffold(
          body: MarkdownNoteView(
            '# Title\n## Heading\n**bold**\n`code`\n- list',
          ),
        ),
      ),
    );
    for (final text in ['Title', 'Heading', 'bold', 'code', '• list']) {
      expect(find.text(text, findRichText: true), findsOneWidget);
    }
    expect(find.textContaining('##', findRichText: true), findsNothing);
    expect(MarkdownNoteView.summary('## Heading\n**bold**'), 'Heading bold');
  });

  testWidgets('Q7 reader controls share one compact row', (tester) async {
    await _mountReader(tester);
    final bar = find.byKey(const ValueKey('reader-top-bar'));
    expect(tester.getSize(bar).height, lessThanOrEqualTo(56));
    final center = tester.getCenter(bar).dy;
    for (final label in [
      '上一页',
      '下一页',
      '缩小',
      '放大',
      '文内搜索',
      '书签',
      '恢复草稿',
      '阅读模板',
      '更多',
    ]) {
      final control = find.descendant(of: bar, matching: find.byTooltip(label));
      expect(control, findsOneWidget);
      expect(tester.getCenter(control).dy, closeTo(center, 1));
    }
  });

  testWidgets('Q8 note cards and preview compile Markdown and editing saves', (
    tester,
  ) async {
    final saved = <String>[];
    await _mountReader(tester, savedNotes: saved);
    await _tap(tester, find.text('笔记').last);
    expect(find.text('核心观点'), findsOneWidget);
    expect(find.textContaining('##'), findsNothing);
    await _tap(tester, find.text('来源笔记'));
    await _tap(tester, find.text('预览'));
    expect(
      find.descendant(
        of: find.byType(MarkdownNoteView),
        matching: find.text('核心观点', findRichText: true),
      ),
      findsOneWidget,
    );
    expect(find.textContaining('##', findRichText: true), findsNothing);
    await _tap(tester, find.text('编辑'));
    for (final label in ['H2', 'B', '引用', '列表', '代码']) {
      expect(find.text(label), findsOneWidget);
    }
    await tester.enterText(
      find.widgetWithText(TextField, '写下你的想法、问题或要点…'),
      '## 修改',
    );
    await _tap(tester, find.text('保存修改'));
    expect(saved, ['## 修改']);
  });

  testWidgets('Q8 PDF placement saves styles and editing replaces the box', (
    tester,
  ) async {
    final annotations = <JsonMap>[];
    final controller = await _mountReader(
      tester,
      pdf: _pdfFixture(),
      annotations: annotations,
    );
    final placement = find.widgetWithIcon(IconButton, Icons.text_fields);
    await _tap(tester, placement);
    expect(tester.widget<IconButton>(placement).isSelected, isTrue);
    expect(find.textContaining('已进入文字批注放置模式'), findsOneWidget);
    final page = tester.getRect(find.byKey(TestPdfBackend.pageKey));
    await tester.tapAt(
      page.topLeft + Offset(90 / 595 * page.width, 90 / 842 * page.height),
    );
    await _pumpTransition(tester);
    final dialog = find.byType(AlertDialog);
    await tester.enterText(
      find.descendant(of: dialog, matching: find.byType(TextField)),
      '贴入文字',
    );
    for (final (field, choice) in [
      ('字号', '18'),
      ('文字颜色', '红色'),
      ('背景底色', '暖黄便签'),
    ]) {
      await _tap(
        tester,
        find.byWidgetPredicate(
          (widget) =>
              widget is InputDecorator && widget.decoration.labelText == field,
        ),
      );
      await _tap(tester, find.text(choice).last);
    }
    await _tap(tester, find.text('加粗'));
    await _tap(tester, find.text('添加'));
    expect(annotations.single, containsPair('annotation_type', 'text_box'));
    expect(annotations.single, containsPair('color_hex', '#AD2530'));
    expect(
      annotations.single['tags'],
      containsAll(['style:font_size:18', 'style:bg:#FFF8D6', 'style:bold:1']),
    );
    expect(tester.widget<IconButton>(placement).isSelected, isFalse);
    expect(find.textContaining('已进入文字批注放置模式'), findsNothing);
    await tester.tap(find.text('贴入文字'));
    await _pumpTransition(tester);
    await tester.enterText(
      find.descendant(of: dialog, matching: find.byType(TextField)),
      '替换文字',
    );
    await _tap(tester, find.text('保存修改'));
    expect(find.text('删除批注'), findsNothing);
    expect(annotations.single, containsPair('comment_text', '替换文字'));
    expect(
      controller!.overlays.value.whereType<ReaderTextBox>().single.text,
      '替换文字',
    );
    await tester.pumpWidget(const SizedBox.shrink());
  });

  testWidgets('Q8 PDF note marker opens Markdown and locates its editor', (
    tester,
  ) async {
    final controller = await _mountReader(tester, pdf: _pdfFixture());
    final marker = controller!.overlays.value
        .whereType<ReaderNoteMarker>()
        .single;
    expect(marker.pageNumber, 1);
    await tester.tap(find.byIcon(Icons.comment_outlined).first);
    await _pumpTransition(tester);
    expect(find.widgetWithText(AlertDialog, '来源笔记'), findsOneWidget);
    expect(find.text('核心观点', findRichText: true), findsOneWidget);
    await _tap(tester, find.text('定位编辑'));
    expect(find.text('正在编辑已保存笔记'), findsOneWidget);
    await tester.pumpWidget(const SizedBox.shrink());
  });

  testWidgets('Q9 assistant presets, custom request, reply and empty context', (
    tester,
  ) async {
    final requests = <(String, String, String, String?)>[];
    await _mountReader(tester, requests: requests);
    await _tap(tester, find.text('AI文献助手').first);
    expect(find.text('助手任务'), findsNothing);
    expect(find.textContaining('先预览脱敏提示词'), findsNothing);
    await _tap(tester, find.byTooltip('悬浮窗'));
    expect(find.byTooltip('停靠右侧'), findsOneWidget);
    await _tap(tester, find.text('预设提示词'));
    for (final choice in ['内容解读', '术语解释', '上下文关联', '研究启示']) {
      expect(find.text(choice), findsOneWidget);
    }
    await _tap(tester, find.text('术语解释'));
    await _tap(tester, find.byTooltip('停靠右侧'));
    expect(find.byTooltip('悬浮窗'), findsOneWidget);
    final composer = find.widgetWithText(TextField, '输入你的问题');
    await tester.enterText(composer, '');
    await _tap(tester, composer);
    expect(find.byType(AlertDialog), findsNothing);
    await tester.enterText(composer, '自定义研究问题');
    await _tap(tester, find.text('文献摘要'));
    await tester.tap(find.byTooltip('发送'));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 300));
    await _tap(tester, find.byType(CheckboxListTile));
    await _tap(tester, find.text('确认解读'));
    expect(requests, [
      ('document', 'custom:自定义研究问题', 'paper', 'Study abstract'),
    ]);
    expect(find.text('解读结果', findRichText: true), findsOneWidget);
    expect(find.text('复制'), findsOneWidget);
    expect(find.text('写入笔记'), findsOneWidget);
    await _tap(tester, find.text('当前页面'));
    await _tap(tester, find.byTooltip('发送'));
    expect(find.text('请先选择文字，或打开含有可提取文字的 PDF 页面。'), findsOneWidget);
    expect(requests, hasLength(1));
  });
}

Future<void> _tap(WidgetTester tester, Finder finder) async {
  await tester.ensureVisible(finder);
  await tester.tap(finder);
  await _pumpTransition(tester);
}

Future<void> _pumpTransition(WidgetTester tester) async {
  await tester.pump();
  await tester.pump(const Duration(milliseconds: 350));
  await tester.pump();
}

File _pdfFixture() => writeTestPdf(['']);

Future<ReaderPdfController?> _mountReader(
  WidgetTester tester, {
  File? pdf,
  List<JsonMap>? annotations,
  List<String>? savedNotes,
  List<(String, String, String, String?)>? requests,
}) async {
  await tester.binding.setSurfaceSize(const Size(1400, 950));
  addTearDown(() => tester.binding.setSurfaceSize(null));
  final rows = annotations ?? <JsonMap>[];
  var annotationId = 0;
  await tester.pumpWidget(
    MaterialApp(
      home: LiteratureReaderPage(
        literature: const [
          {'id': 'paper', 'title': 'Study', 'abstract': 'Study abstract'},
        ],
        activeLiteratureId: 'paper',
        pdfBackend: pdf == null ? null : TestPdfBackend(['']),
        projectId: null,
        projects: const [],
        onBack: () {},
        onSelectLiterature: (_) {},
        onResearchSurface: (_) {},
        onOpenDocument: (_, _) async => {'path': pdf?.path ?? ''},
        onSaveReaderState: (_, _, _, _, _, _) async {},
        onLoadAnnotations: (_, _) async => [...rows],
        onSaveAnnotation: (_, note, page, anchor, type, color, tags) async {
          rows.add({
            'id': 'box-${++annotationId}',
            'comment_text': note,
            'page_index': page,
            ...anchor,
            'annotation_type': type,
            'color_hex': color,
            'tags': tags,
          });
        },
        onDeleteAnnotation: (id) async =>
            rows.removeWhere((row) => row['id'] == id),
        onLoadNotes: (_, _) async => [
          {
            'id': 'note',
            'title': '来源笔记',
            'markdown_text': savedNotes?.lastOrNull ?? '## 核心观点',
            'source': {'page_index': 0},
          },
        ],
        onSaveNote: (_, markdown, _, _, _) async => savedNotes?.add(markdown),
        onSaveNoteWithSource: (_, _, values) async {
          savedNotes?.add(values['markdown_text'] as String);
          return 'note';
        },
        onLinkProject: (_, _) async {},
        onTranslate: (_, _) async => '',
        onAiAssist: (scope, task, id, context) async {
          requests?.add((scope, task, id, context));
          return {'response_text': '## 解读结果'};
        },
      ),
    ),
  );
  if (pdf == null) {
    await _pumpTransition(tester);
    return null;
  }
  await _pumpTransition(tester);
  final controller = tester
      .widget<ReaderPdfSurface>(find.byType(ReaderPdfSurface))
      .controller;
  expect(controller.pageCount, 1);
  expect(controller.overlays.value.whereType<ReaderNoteMarker>(), hasLength(1));
  return controller;
}
