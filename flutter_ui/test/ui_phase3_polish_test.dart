import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:youth_research_flutter_ui/app.dart';
import 'package:youth_research_flutter_ui/full_app.dart';
import 'package:youth_research_flutter_ui/full_bridge_client.dart';
import 'package:youth_research_flutter_ui/literature_library_page.dart';
import 'package:youth_research_flutter_ui/literature_reader_page.dart';
import 'package:youth_research_flutter_ui/models.dart';
import 'package:youth_research_flutter_ui/plan_page.dart';
import 'package:youth_research_flutter_ui/profile_settings.dart';
import 'package:youth_research_flutter_ui/research_progress_page.dart';
import 'package:youth_research_flutter_ui/review_sync_panel.dart';
import 'package:youth_research_flutter_ui/revised_home.dart';
import 'package:youth_research_flutter_ui/workbench_jobs_page.dart';
import 'package:youth_research_flutter_ui/workbench_widgets.dart';

class _Bridge extends FullBridgeClient {
  final settings = <String, dynamic>{};
  List<JsonMap> jobs = [];
  List<JsonMap> literature = [];

  @override
  Future<JsonMap> request(String method, [JsonMap params = const {}]) async {
    if (method == 'set_setting') {
      settings[params['key'] as String] = params['value'];
    }
    return switch (method) {
      'settings_snapshot' => settings,
      'home_snapshot' => {},
      'workbench/reader/library' => {
        'items': literature,
        'total': literature.length,
      },
      'workbench/jobs/list' => {'items': jobs},
      _ => {'items': []},
    };
  }
}

Future<void> _mount(
  WidgetTester tester,
  Widget page, {
  Size size = const Size(1280, 720),
  Brightness brightness = Brightness.light,
}) async {
  await tester.binding.setSurfaceSize(size);
  addTearDown(() => tester.binding.setSurfaceSize(null));
  await tester.pumpWidget(
    MaterialApp(
      theme: ThemeData(brightness: brightness),
      home: Scaffold(body: page),
    ),
  );
  await tester.pumpAndSettle();
}

Future<void> _ctrl(WidgetTester tester, LogicalKeyboardKey key) async {
  await tester.sendKeyDownEvent(LogicalKeyboardKey.controlLeft);
  await tester.sendKeyEvent(key);
  await tester.sendKeyUpEvent(LogicalKeyboardKey.controlLeft);
  await tester.pumpAndSettle();
}

void main() {
  testWidgets('Reader archive badge and separators follow both themes', (
    tester,
  ) async {
    for (final brightness in Brightness.values) {
      await _mount(
        tester,
        LiteratureReaderPage(
          archivePath: '',
          archiveBadge: const ArchiveBanner(
            session: {
              'storage': {'kind': 'test', 'name': '样例'},
            },
          ),
          literature: const [],
          activeLiteratureId: null,
          projectId: null,
          projects: const [],
          onBack: () {},
          onSelectLiterature: (_) {},
          onResearchSurface: (_) {},
          onOpenDocument: (_, _) async => {},
          onSaveReaderState: (_, _, _, _, _, _) async {},
          onLoadAnnotations: (_, _) async => [],
          onSaveAnnotation: (_, _, _, _, _, _, _) async {},
          onDeleteAnnotation: (_) async {},
          onLoadNotes: (_, _) async => [],
          onSaveNote: (_, _, _, _, _) async {},
          onSaveNoteWithSource: (_, _, _) async => 'note',
          onLinkProject: (_, _) async {},
          onTranslate: (_, _) async => '',
          onAiAssist: (_, _, _, _) async => {},
        ),
        brightness: brightness,
      );
      final palette = AppPalette(brightness);
      final bar = find.byKey(const ValueKey('reader-top-bar'));
      final badge = find.descendant(
        of: bar,
        matching: find.byKey(const Key('archive-banner')),
      );
      expect(tester.widget<Material>(badge).color, palette.surfaceAlt);
      final label = find.descendant(of: badge, matching: find.text('测试 · 样例'));
      expect(tester.widget<Text>(label).style?.color, palette.ink);
      expect(tester.getSize(bar), const Size(1280, 54));
      final flask = find.descendant(
        of: badge,
        matching: find.byIcon(Icons.science_outlined),
      );
      expect(tester.widget<Icon>(flask).color, palette.muted);
      final separators = find.descendant(
        of: bar,
        matching: find.byType(VerticalDivider),
      );
      expect(separators, findsNWidgets(6));
      for (var index = 0; index < 6; index++) {
        final separator = separators.at(index);
        expect(tester.getSize(separator).height, 22);
        expect(tester.widget<VerticalDivider>(separator).color, palette.line);
      }
    }
  });

  for (final size in const [
    Size(1024, 640),
    Size(1280, 720),
    Size(1920, 1080),
  ]) {
    testWidgets('Sidebar fits ${size.width} × ${size.height}', (tester) async {
      await _mount(tester, FullAppShell(bridge: _Bridge()), size: size);
      final tree = find.byType(HomeProjectTree);
      final compact = size.width < 1120;
      expect(tester.getSize(tree).width, compact ? 72 : 250);
      final settings = find.descendant(
        of: tree,
        matching: find.byTooltip('设置与偏好'),
      );
      expect(settings.hitTestable(), findsOneWidget);
      expect(tester.getBottomLeft(settings).dy, greaterThan(size.height - 64));
      expect(find.byTooltip('计划').hitTestable(), findsOneWidget);
      expect(tester.takeException(), isNull);
      await tester.tap(find.byTooltip(compact ? '展开侧栏' : '收起侧栏'));
      await tester.pumpAndSettle();
      expect(tester.getSize(tree).width, compact ? 250 : 72);
      expect(tester.takeException(), isNull);
    });
  }

  testWidgets('Library menu groups all 15 actions', (tester) async {
    await _mount(
      tester,
      LiteratureLibraryPage(
        bridge: _Bridge(),
        projects: const [],
        onRead: (_, _) async {},
      ),
    );
    await tester.tap(find.byTooltip('文献管理操作'));
    await tester.pumpAndSettle();
    expect(find.byType(PopupMenuDivider), findsNWidgets(4));
    final items = tester.widgetList<PopupMenuItem<String>>(
      find.byType(PopupMenuItem<String>),
    );
    expect(items.map((item) => item.value), [
      'import_bibtex',
      'import_ris',
      'export_bibtex',
      'export_ris',
      'export_notes',
      'batch_tags',
      'batch_status',
      'queue',
      'index',
      'relocate',
      'collection',
      'assign',
      'templates',
      'evidence',
      'jobs',
    ]);
    expect(items.map((item) => (item.child as Text).data), [
      '导入 BibTeX',
      '导入 RIS',
      '导出所选 BibTeX',
      '导出所选 RIS',
      '导出所选阅读笔记',
      '批量标签',
      '批量改阅读状态',
      '所选加入待读队列',
      '为所选建立全文索引',
      '重定位所选 PDF',
      '新建文献分类',
      '所选文献放入分类',
      '编辑阅读模板',
      '研究问题与证据',
      '后台任务与备份',
    ]);
  });

  testWidgets('Library header, metadata and contextual selection', (
    tester,
  ) async {
    final bridge = _Bridge()
      ..literature = [
        {
          'id': 'paper',
          'title': '缺少元数据的文献',
          'authors': '',
          'publication_year': '',
          'doi': '',
          'index_status': 'not_indexed',
        },
      ];
    await _mount(
      tester,
      LiteratureLibraryPage(
        bridge: bridge,
        projects: const [],
        onRead: (_, _) async {},
      ),
    );
    expect(tester.getSize(find.byType(WorkspaceHeader)).width, 1280);
    expect(find.text('批量导入 PDF'), findsNothing);
    expect(find.text('导入 PDF'), findsOneWidget);
    expect(find.text('通过 DOI / arXiv 入库'), findsOneWidget);
    final row = find.widgetWithText(ListTile, '缺少元数据的文献');
    expect((tester.widget<ListTile>(row).subtitle as Text).data, '尚未建立全文索引');
    final index = find.text('为所选建立全文索引');
    expect(index, findsNothing);
    await tester.tap(find.descendant(of: row, matching: find.byType(Checkbox)));
    await tester.pumpAndSettle();
    expect(find.text('已选 1 篇'), findsOneWidget);
    expect(index, findsOneWidget);
    await tester.tap(find.text('取消选择'));
    await tester.pumpAndSettle();
    expect(index, findsNothing);
    expect(tester.widget<Checkbox>(find.byType(Checkbox)).value, isFalse);
  });

  testWidgets('Home reminders omit the custom category prefix', (tester) async {
    await _mount(
      tester,
      RevisedHomePage(
        snapshot: HomeSnapshot.fromJson({
          'dashboard': {
            'countdown_items': [
              {
                'title': '毕业答辩',
                'category': '自定义',
                'days_left': 925,
                'due_date': '2029-06-30',
              },
            ],
          },
        }),
        error: null,
        onRetry: () async {},
        onCreateTask: () {},
        onCompleteTask: (_) async {},
        onPostponeTask: (_) async {},
        onSelectSection: (_) {},
      ),
    );
    expect(find.text('毕业答辩'), findsOneWidget);
    expect(find.textContaining('[自定义]'), findsNothing);
  });

  testWidgets('Palette empty state and keyboard selection', (tester) async {
    final bridge = _Bridge();
    JsonMap? result;
    await _mount(
      tester,
      Builder(
        builder: (context) => TextButton(
          child: const Text('Open'),
          onPressed: () async {
            result = await showDialog<JsonMap>(
              context: context,
              builder: (_) => CommandPaletteDialog(bridge: bridge),
            );
          },
        ),
      ),
    );
    await tester.tap(find.text('Open'));
    await tester.pumpAndSettle();
    final field = find.byType(TextField);
    await tester.enterText(field, 'no matching command');
    await tester.pump(const Duration(milliseconds: 250));
    expect(find.text('没有找到匹配内容或命令'), findsOneWidget);
    await tester.enterText(field, '');
    await tester.pumpAndSettle();
    expect(find.text('命令'), findsOneWidget);
    await tester.sendKeyEvent(LogicalKeyboardKey.arrowDown);
    await tester.sendKeyEvent(LogicalKeyboardKey.arrowDown);
    await tester.pumpAndSettle();
    expect(
      tester.widget<ListTile>(find.widgetWithText(ListTile, '记一笔')).selected,
      isTrue,
    );
    await tester.sendKeyEvent(LogicalKeyboardKey.enter);
    await tester.pumpAndSettle();
    expect(result?['entity_id'], 'finance');
  });

  testWidgets('Notification popover closes on an outside tap', (tester) async {
    await _mount(tester, FullAppShell(bridge: _Bridge()));
    await tester.tap(find.byTooltip('应用内通知'));
    await tester.pumpAndSettle();
    expect(find.text('应用内通知'), findsOneWidget);
    expect(find.text('暂无提醒'), findsOneWidget);
    expect(find.byType(AlertDialog), findsNothing);
    await tester.tapAt(const Offset(275, 680));
    await tester.pumpAndSettle();
    expect(find.text('暂无提醒'), findsNothing);
  });

  testWidgets('Appearance saves silently', (tester) async {
    final bridge = _Bridge();
    await _mount(tester, FullAppShell(bridge: bridge));
    await tester.tap(find.byTooltip('设置与偏好'));
    await tester.pumpAndSettle();
    final dark = find.text('深色');
    await tester.ensureVisible(dark);
    await tester.tap(dark);
    await tester.pumpAndSettle();
    expect(bridge.settings['appearance.theme'], 'dark');
    expect(find.text('设置已保存'), findsNothing);
  });

  testWidgets('Job pill shows its job name and expires on completion', (
    tester,
  ) async {
    final job = {'id': 'j', 'kind': 'reader/index', 'total': 10, 'progress': 3};
    final bridge = _Bridge()
      ..jobs = [
        {...job, 'status': 'running'},
      ];
    await _mount(tester, FloatingJobTracker(bridge: bridge));
    await tester.pump(const Duration(milliseconds: 750));
    await tester.pump();
    expect(find.text('全文索引 · 30%'), findsOneWidget);
    bridge.jobs = [
      {...job, 'status': 'completed'},
    ];
    await tester.pump(const Duration(milliseconds: 750));
    await tester.pump();
    expect(find.text('全文索引 · 100%'), findsOneWidget);
    expect(find.byTooltip('关闭进度'), findsOneWidget);
    await tester.pump(const Duration(seconds: 4));
    expect(find.text('全文索引 · 100%'), findsNothing);
  });

  testWidgets('Review sync and project menu affordances', (tester) async {
    await _mount(
      tester,
      ReviewSyncPanel(bridge: _Bridge(), module: 'plan', onOpenReview: (_) {}),
    );
    expect(find.text('今日复盘联动'), findsOneWidget);
    expect(find.textContaining('点击展开'), findsNothing);
    await _mount(
      tester,
      ResearchProgressPage(
        projects: const [
          {'id': 'p', 'name': '项目'},
        ],
        activities: const [],
        relationCounts: const {},
        activeProjectId: 'p',
        onSelectProject: (_) {},
        onCreate: () {},
        onEdit: (_) {},
        onDetail: (_) {},
        onExperiment: (_) {},
        onAsset: (_) {},
        onRecordReading: () {},
        onSelectStage: (_, _, _) {},
      ),
    );
    expect(
      find.descendant(
        of: find.widgetWithText(AppMenuButton<String>, '切换项目'),
        matching: find.byIcon(Icons.keyboard_arrow_down),
      ),
      findsOneWidget,
    );
  });

  testWidgets('Desktop shortcuts create and navigate to plans', (tester) async {
    await _mount(tester, FullAppShell(bridge: _Bridge()));
    await _ctrl(tester, LogicalKeyboardKey.keyN);
    expect(find.widgetWithText(AlertDialog, '新增计划'), findsOneWidget);
    await tester.tap(find.text('取消'));
    await tester.pumpAndSettle();
    await _ctrl(tester, LogicalKeyboardKey.digit2);
    expect(find.byType(ResearchPlanPage), findsOneWidget);
    expect(tester.takeException(), isNull);
  });
}
