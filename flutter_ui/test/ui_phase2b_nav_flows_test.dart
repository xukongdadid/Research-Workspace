import 'dart:async';

import 'package:flutter/gestures.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:youth_research_flutter_ui/asset_manager_page.dart';
import 'package:youth_research_flutter_ui/full_app.dart';
import 'package:youth_research_flutter_ui/finance_page.dart';
import 'package:youth_research_flutter_ui/full_bridge_client.dart';
import 'package:youth_research_flutter_ui/literature_library_page.dart';
import 'package:youth_research_flutter_ui/literature_reader_page.dart';
import 'package:youth_research_flutter_ui/models.dart';
import 'package:youth_research_flutter_ui/personal_finance_page.dart';
import 'package:youth_research_flutter_ui/plan_page.dart';
import 'package:youth_research_flutter_ui/research_progress_page.dart';
import 'package:youth_research_flutter_ui/revised_home.dart';
import 'package:youth_research_flutter_ui/workbench_jobs_page.dart';

class _Bridge extends FullBridgeClient {
  Completer<JsonMap>? progress;

  @override
  Future<JsonMap> request(String method, [JsonMap params = const {}]) async {
    if (method == 'research_progress_snapshot') {
      return progress?.future ??
          {
            'projects': [
              {'id': 'project', 'name': '测试科研项目'},
            ],
          };
    }
    return {};
  }
}

Future<void> _mount(
  WidgetTester tester,
  Widget page, {
  Size size = const Size(1400, 950),
}) async {
  await tester.binding.setSurfaceSize(size);
  addTearDown(() => tester.binding.setSurfaceSize(null));
  await tester.pumpWidget(MaterialApp(home: page));
  await tester.pumpAndSettle();
}

Future<void> _tap(WidgetTester tester, Finder finder) async {
  await tester.ensureVisible(finder);
  await tester.tap(finder);
  await tester.pumpAndSettle();
}

Finder _rail(String label) => find.descendant(
  of: find.byType(HomeProjectTree),
  matching: find.text(label),
);

void _expectRail() {
  for (final label in ['首页', '计划', '个人财务', '课题组财务']) {
    expect(_rail(label), findsOneWidget);
  }
}

void main() {
  testWidgets('workspace breadcrumbs keep the rail and restore parents', (
    tester,
  ) async {
    await _mount(tester, FullAppShell(bridge: _Bridge()));
    await _tap(tester, _rail('科研进展'));
    await _tap(tester, find.text('科研资产管理'));
    expect(find.byType(AssetManagerPage), findsOneWidget);
    _expectRail();

    await _tap(tester, find.text('后台任务'));
    expect(find.byType(WorkbenchJobsPage), findsOneWidget);
    _expectRail();
    await _tap(tester, find.text('返回科研资产管理'));
    expect(find.byType(AssetManagerPage), findsOneWidget);
    await _tap(tester, find.text('返回科研进展'));
    expect(find.byType(ResearchProgressPage), findsOneWidget);

    await _tap(tester, _rail('课题组财务'));
    expect(find.byType(ResearchFinancePage), findsOneWidget);
    await _tap(tester, _rail('个人财务'));
    await _tap(tester, find.text('预算 / 导入 / 对账'));
    expect(find.byType(PersonalFinancePage), findsOneWidget);
    _expectRail();
    await _tap(tester, find.text('返回个人财务'));
    expect(find.byType(FinancePage), findsOneWidget);
    await _tap(tester, find.byTooltip('备份与后台任务'));
    expect(find.byType(WorkbenchJobsPage), findsOneWidget);
    _expectRail();
    await _tap(tester, find.text('返回个人财务'));
    expect(find.byType(FinancePage), findsOneWidget);
  });

  testWidgets('library header exposes all fifteen management actions', (
    tester,
  ) async {
    await _mount(
      tester,
      LiteratureLibraryPage(
        bridge: _Bridge(),
        projects: const [],
        onRead: (_, _) async {},
      ),
    );
    expect(find.byType(AppBar), findsNothing);
    expect(find.text('文献库与证据'), findsOneWidget);
    expect(find.text('导入 PDF'), findsOneWidget);
    expect(find.text('通过 DOI / arXiv 入库'), findsOneWidget);
    await _tap(tester, find.byTooltip('文献管理操作'));
    expect(find.byType(PopupMenuItem<String>), findsNWidgets(15));
    for (final label in [
      '导入 BibTeX',
      '导入 RIS',
      '导出所选 BibTeX',
      '导出所选 RIS',
      '导出所选阅读笔记',
      '重定位所选 PDF',
      '新建文献分类',
      '所选文献放入分类',
      '批量标签',
      '批量改阅读状态',
      '所选加入待读队列',
      '为所选建立全文索引',
      '编辑阅读模板',
      '研究问题与证据',
      '后台任务与备份',
    ]) {
      expect(find.text(label), findsOneWidget);
    }
  });

  testWidgets('pending section request leaves the target structure visible', (
    tester,
  ) async {
    final pending = Completer<JsonMap>();
    await _mount(tester, FullAppShell(bridge: _Bridge()..progress = pending));
    await tester.tap(_rail('科研进展'));
    await tester.pump();
    _expectRail();
    final content = find.byType(ResearchProgressPage);
    expect(content, findsOneWidget);
    final indicator = find.byWidgetPredicate(
      (widget) => widget is LinearProgressIndicator && widget.minHeight == 2,
    );
    expect(indicator, findsOneWidget);
    expect(tester.getBottomLeft(indicator).dy, tester.getTopLeft(content).dy);
    pending.complete({});
    await tester.pumpAndSettle();
    expect(indicator, findsNothing);
    expect(content, findsOneWidget);
  });

  testWidgets('inline plan checkbox and both row menus invoke callbacks', (
    tester,
  ) async {
    var completed = 0;
    var reopened = 0;
    var edited = 0;
    var done = false;
    late StateSetter update;
    await _mount(
      tester,
      Scaffold(
        body: StatefulBuilder(
          builder: (_, setState) {
            update = setState;
            return ResearchPlanPage(
              initialDate: DateTime(2026, 12, 18),
              tasks: [
                {
                  'id': 'task',
                  'title': '测试计划',
                  'due_at': '2026-12-18T12:00:00',
                  'status_code': done ? 'completed' : 'pending',
                },
              ],
              onCreateTask: () {},
              onCreateRecurring: () {},
              onEdit: (_) => edited++,
              onComplete: (_) => update(() {
                completed++;
                done = true;
              }),
              onReopen: (_) => update(() {
                reopened++;
                done = false;
              }),
              onPostpone: (_) {},
              onFail: (_) {},
              onDelete: (_) {},
            );
          },
        ),
      ),
    );
    await _tap(tester, find.text('清单'));
    await _tap(tester, find.text('筛选'));
    await _tap(tester, find.text('显示已结束'));
    final row = find.widgetWithText(ListTile, '测试计划');
    final checkbox = find.descendant(of: row, matching: find.byType(Checkbox));
    await _tap(tester, checkbox);
    expect(completed, 1);
    expect(tester.widget<Checkbox>(checkbox).value, isTrue);

    final more = find.descendant(of: row, matching: find.byTooltip('更多'));
    await _tap(tester, more);
    void expectActions() {
      for (final label in ['编辑', '调整时间', '标记未完成', '删除计划']) {
        expect(
          find.widgetWithText(PopupMenuItem<String>, label),
          findsOneWidget,
        );
      }
    }

    expectActions();
    await _tap(tester, find.widgetWithText(PopupMenuItem<String>, '编辑'));
    expect(edited, 1);

    await tester.tap(
      find.text('测试计划'),
      buttons: kSecondaryMouseButton,
      kind: PointerDeviceKind.mouse,
    );
    await tester.pumpAndSettle();
    expectActions();
    await _tap(tester, find.widgetWithText(PopupMenuItem<String>, '调整时间'));
    await _tap(tester, checkbox);
    expect(reopened, 1);
    expect(tester.widget<Checkbox>(checkbox).value, isFalse);
  });

  testWidgets('asset filters and actions occupy separate bars at 1280×720', (
    tester,
  ) async {
    await _mount(
      tester,
      AssetManagerPage(bridge: _Bridge(), projects: const []),
      size: const Size(1280, 720),
    );
    final action = find.text('导入文件');
    for (final filter in ['项目', '类型', '文件状态', '名称 / 说明', '标签']) {
      expect(
        tester.getBottomLeft(find.text(filter).first).dy,
        lessThan(tester.getTopLeft(action).dy),
      );
    }
    for (final label in ['校验所选 0 项', '项目阶段', '实验版本关联', '导出项目材料包']) {
      expect(find.widgetWithText(OutlinedButton, label), findsOneWidget);
    }
    expect(tester.takeException(), isNull);
  });

  testWidgets('reader groups stay in one row and narrow tools move into More', (
    tester,
  ) async {
    await _mount(
      tester,
      LiteratureReaderPage(
        archivePath: '',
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
      size: const Size(1280, 720),
    );
    final bar = find.byKey(const ValueKey('reader-top-bar'));
    final tools = ['书签', '恢复草稿', '阅读模板', '回到摘录'];
    expect(tester.getSize(bar).height, 54);
    expect(
      find.descendant(of: bar, matching: find.byType(VerticalDivider)),
      findsNWidgets(6),
    );
    for (final label in tools) {
      expect(
        find.descendant(of: bar, matching: find.byTooltip(label)),
        findsOneWidget,
      );
    }
    await tester.binding.setSurfaceSize(const Size(1100, 720));
    await tester.pumpAndSettle();
    for (final label in tools) {
      expect(
        find.descendant(of: bar, matching: find.byTooltip(label)),
        findsNothing,
      );
    }
    await _tap(
      tester,
      find.descendant(of: bar, matching: find.byTooltip('更多')),
    );
    for (final label in tools) {
      expect(find.widgetWithText(PopupMenuItem<String>, label), findsOneWidget);
    }
    expect(tester.getSize(bar).height, 54);
    expect(tester.takeException(), isNull);
  });
}
