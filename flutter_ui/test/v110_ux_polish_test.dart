import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:youth_research_flutter_ui/full_app.dart';
import 'package:youth_research_flutter_ui/full_bridge_client.dart';
import 'package:youth_research_flutter_ui/literature_reader_page.dart';
import 'package:youth_research_flutter_ui/models.dart';
import 'package:youth_research_flutter_ui/plan_page.dart';
import 'package:youth_research_flutter_ui/workbench_jobs_page.dart';

class _Bridge extends FullBridgeClient {
  final settings = <String, dynamic>{};
  final searches = <Object?>[];
  String? jobStatus;
  bool failStartup = false;

  @override
  Future<JsonMap> request(String method, [JsonMap params = const {}]) async {
    switch (method) {
      case 'session/current':
        if (failStartup) throw FullBridgeException('Python 没有安装');
        return {};
      case 'settings_snapshot':
        return {...settings};
      case 'set_setting':
        settings[params['key'] as String] = params['value'];
        return {};
      case 'search':
        searches.add(params['query']);
        return {
          'items': [
            {'title': 'Mock result', 'entity_type': 'task', 'entity_id': 'one'},
          ],
        };
      case 'workbench/jobs/cancel':
        jobStatus = 'cancelled';
        return {};
      case 'workbench/jobs/list':
        return {
          'items': [
            if (jobStatus != null)
              {'id': 'job', 'status': jobStatus, 'progress': 2, 'total': 4},
          ],
        };
      default:
        return {};
    }
  }
}

Future<void> _largeViewport(WidgetTester tester) async {
  await tester.binding.setSurfaceSize(const Size(1400, 950));
  addTearDown(() => tester.binding.setSurfaceSize(null));
}

void main() {
  testWidgets('appearance controls immediately update and persist the theme', (
    tester,
  ) async {
    final bridge = _Bridge();
    await _largeViewport(tester);
    await tester.pumpWidget(FullYouthResearchApp(bridge: bridge));
    await tester.pumpAndSettle();
    await tester.tap(find.text('设置与偏好').first);
    await tester.pumpAndSettle();
    ThemeData theme() =>
        tester.widget<MaterialApp>(find.byType(MaterialApp)).theme!;
    for (final (label, key, value) in [
      ('深色', 'appearance.theme', 'dark'),
      ('紧凑', 'appearance.density', 'compact'),
      ('浅色', 'appearance.theme', 'light'),
      ('舒适', 'appearance.density', 'comfortable'),
    ]) {
      final button = find.text(label);
      await tester.ensureVisible(button);
      await tester.tap(button);
      await tester.pumpAndSettle();
      await tester.pump(const Duration(seconds: 2));
      expect(bridge.settings[key], value);
      if (key == 'appearance.theme') {
        expect(
          theme().brightness,
          value == 'dark' ? Brightness.dark : Brightness.light,
        );
      } else {
        expect(
          theme().visualDensity,
          value == 'compact' ? VisualDensity.compact : VisualDensity.standard,
        );
      }
    }
  });

  testWidgets('Ctrl+K filters quick commands and opens a matched task', (
    tester,
  ) async {
    final bridge = _Bridge();
    await _largeViewport(tester);
    await tester.pumpWidget(FullYouthResearchApp(bridge: bridge));
    await tester.pumpAndSettle();
    await tester.sendKeyDownEvent(LogicalKeyboardKey.controlLeft);
    await tester.sendKeyEvent(LogicalKeyboardKey.keyK);
    await tester.sendKeyUpEvent(LogicalKeyboardKey.controlLeft);
    await tester.pumpAndSettle();
    expect(find.text('新建计划'), findsWidgets);
    final input = find.descendant(
      of: find.byType(CommandPaletteDialog),
      matching: find.byType(TextField),
    );
    await tester.enterText(input, 'mock');
    await tester.pump(const Duration(milliseconds: 220));
    await tester.pumpAndSettle();
    expect(bridge.searches, ['mock']);
    expect(
      find.descendant(
        of: find.byType(CommandPaletteDialog),
        matching: find.text('新建计划'),
      ),
      findsNothing,
    );
    await tester.tap(find.text('Mock result'));
    await tester.pumpAndSettle();
    expect(find.byType(CommandPaletteDialog), findsNothing);
    expect(find.byType(ResearchPlanPage), findsOneWidget);
  });

  for (final (status, label) in [
    ('completed', '已完成 · 100%'),
    ('failed', '失败 · 50%'),
    ('cancelled', '已取消 · 50%'),
  ]) {
    testWidgets('job pill handles $status without changing routes', (
      tester,
    ) async {
      final bridge = _Bridge()..jobStatus = 'running';
      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: Column(
              children: [
                const Text('Current page'),
                FloatingJobTracker(bridge: bridge),
              ],
            ),
          ),
        ),
      );
      await tester.pump(const Duration(milliseconds: 800));
      await tester.pump();
      expect(find.text('处理中 · 50%'), findsOneWidget);
      if (status == 'cancelled') {
        await tester.tap(find.text('取消'));
      } else {
        bridge.jobStatus = status;
      }
      await tester.pump(const Duration(milliseconds: 800));
      await tester.pump();
      expect(find.text(label), findsOneWidget);
      await tester.tap(find.byTooltip('关闭进度'));
      await tester.pump();
      expect(find.text(label), findsNothing);
      expect(find.text('Current page'), findsOneWidget);
    });
  }

  testWidgets('plan batches selected tasks and supports drag rescheduling', (
    tester,
  ) async {
    await _largeViewport(tester);
    final day = DateTime(2030, 1, 1);
    final tasks = [
      {'id': 'a', 'title': 'Plan A', 'due_at': day.toIso8601String()},
      {'id': 'b', 'title': 'Plan B', 'due_at': day.toIso8601String()},
    ];
    List<JsonMap>? checked;
    DateTime? target;
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: ResearchPlanPage(
            tasks: tasks,
            initialDate: day,
            onCreateTask: () {},
            onCreateRecurring: () {},
            onEdit: (_) {},
            onComplete: (_) {},
            onPostpone: (_) {},
            onFail: (_) {},
            onDelete: (_) {},
            onBatch: (action, selected) async {
              expect(action, 'complete');
              checked = selected;
            },
            onRescheduleToDay: (_, date) => target = date,
          ),
        ),
      ),
    );
    await tester.pumpAndSettle();
    await tester.tap(find.text('批量管理'));
    await tester.pumpAndSettle();
    for (final id in ['a', 'b']) {
      await tester.tap(find.byKey(ValueKey('plan-select-$id')).first);
    }
    await tester.pump();
    await tester.tap(find.text('批量完成'));
    await tester.pumpAndSettle();
    expect(checked, tasks);
    await tester.tap(find.text('退出批量管理'));
    await tester.pumpAndSettle();
    final pill = find.byType(Draggable<JsonMap>).first;
    final destination = find.byKey(const ValueKey('plan-day-2030-1-2'));
    final start = tester.getCenter(pill);
    final end = tester.getCenter(destination);
    final gesture = await tester.startGesture(start);
    await gesture.moveBy(const Offset(20, 0));
    await tester.pump();
    await gesture.moveTo(end);
    await tester.pump();
    await gesture.up();
    await tester.pumpAndSettle();
    expect(target, DateTime(2030, 1, 2));
  });

  testWidgets(
    'reader clamps initial panel width and reports completed resize',
    (tester) async {
      await _largeViewport(tester);
      tester.view.devicePixelRatio = 1;
      tester.view.physicalSize = const Size(1400, 950);
      addTearDown(tester.view.resetPhysicalSize);
      addTearDown(tester.view.resetDevicePixelRatio);
      final temp = Directory.systemTemp.createTempSync('dws-ux-reader-');
      addTearDown(() => temp.deleteSync(recursive: true));
      double? saved;
      await tester.pumpWidget(
        MaterialApp(
          home: LiteratureReaderPage(
            archivePath: temp.path,
            initialPanelWidth: 999,
            onPanelWidthChanged: (value) => saved = value,
            literature: const [
              {'id': 'paper', 'title': 'Paper'},
            ],
            activeLiteratureId: 'paper',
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
            onLinkProject: (_, _) async {},
            onTranslate: (_, _) async => '',
          ),
        ),
      );
      await tester.pumpAndSettle();
      await tester.tap(find.text('笔记').first);
      await tester.pumpAndSettle();
      final handle = find.byKey(const Key('reader-panel-resize'));
      expect(tester.getCenter(handle).dx, closeTo(682, 2));
      await tester.drag(handle, const Offset(80, 0));
      await tester.pumpAndSettle();
      expect(saved, inInclusiveRange(320, 719));
    },
  );

  testWidgets('startup failure displays Python recovery controls', (
    tester,
  ) async {
    await tester.pumpWidget(
      MaterialApp(home: FullAppShell(bridge: _Bridge()..failStartup = true)),
    );
    await tester.pumpAndSettle();
    expect(find.text('选择 Python 解释器'), findsOneWidget);
    expect(find.text('复制诊断信息'), findsOneWidget);
    expect(find.text('保存并重试'), findsOneWidget);
  });
}
