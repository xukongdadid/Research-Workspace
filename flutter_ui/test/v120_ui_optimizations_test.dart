import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:youth_research_flutter_ui/finance_page.dart';
import 'package:youth_research_flutter_ui/app.dart';
import 'package:youth_research_flutter_ui/app_feedback.dart';
import 'package:youth_research_flutter_ui/revised_home.dart';
import 'package:youth_research_flutter_ui/full_app.dart';
import 'package:youth_research_flutter_ui/full_bridge_client.dart';
import 'package:youth_research_flutter_ui/models.dart';
import 'package:youth_research_flutter_ui/research_progress_page.dart';

class _Bridge extends FullBridgeClient {
  String? task;
  String? reopened;
  final batches = <JsonMap>[];
  final restores = <JsonMap>[];
  bool deleted = false;

  @override
  Future<JsonMap> request(String method, [JsonMap params = const {}]) async {
    switch (method) {
      case 'create_task':
        task = params['title'] as String;
      case 'list_tasks':
        final now = DateTime.now();
        return {
          'value': [
            if (!deleted)
              {'id': 'p1', 'title': '待删除计划', 'due_at': now.toIso8601String()},
          ],
        };
      case 'tasks/batch':
        batches.add(params);
        deleted = true;
      case 'workflow_execute':
        restores.add(params);
        deleted = false;
      case 'home_snapshot':
        return {
          'tasks': [
            {'id': 'completed', 'title': '已完成计划', 'status_code': 'completed'},
          ],
        };
      case 'reopen_task':
        reopened = params['task_id'] as String;
      case 'workflow_snapshot':
        return {
          'data': {'accounts': []},
        };
      case 'workbench/finance/ledger':
        return {'items': []};
    }
    return {};
  }
}

Future<void> _desktop(WidgetTester tester, Widget page) async {
  await tester.binding.setSurfaceSize(const Size(1400, 950));
  addTearDown(() => tester.binding.setSurfaceSize(null));
  await tester.pumpWidget(MaterialApp(home: Scaffold(body: page)));
  await tester.pumpAndSettle();
}

void main() {
  test('Phase 1 light tokens meet WCAG contrast on white', () {
    for (final color in [kAccent, kCoral, kGold, kMint, kInk, kMuted]) {
      expect(
        1.05 / (color.computeLuminance() + .05),
        greaterThanOrEqualTo(4.5),
      );
    }
    expect(1.05 / (kBorder.computeLuminance() + .05), greaterThanOrEqualTo(3));
  });

  testWidgets('empty plan title keeps dialog open and focuses title', (
    tester,
  ) async {
    final bridge = _Bridge();
    await _desktop(tester, FullAppShell(bridge: bridge));
    await tester.tap(find.text('新增计划').first);
    await tester.pumpAndSettle();
    await tester.tap(find.text('创建计划'));
    await tester.pumpAndSettle();
    expect(find.byType(AlertDialog), findsOneWidget);
    expect(find.text('请填写计划名称'), findsOneWidget);
    expect(
      tester
          .widget<TextField>(find.byType(TextField).first)
          .focusNode!
          .hasFocus,
      isTrue,
    );
    expect(bridge.task, isNull);
    await tester.enterText(find.byType(TextField).first, '修订计划');
    await tester.pump();
    expect(find.text('请填写计划名称'), findsNothing);
  });

  testWidgets('batch delete can be cancelled then confirmed and undone', (
    tester,
  ) async {
    final bridge = _Bridge();
    await _desktop(tester, FullAppShell(bridge: bridge));
    Future<void> tap(String text) async {
      await tester.tap(find.text(text).first);
      await tester.pumpAndSettle();
    }

    await tap('计划');
    await tap('批量管理');
    await tester.tap(find.byKey(const ValueKey('plan-select-p1')).first);
    await tester.pump();
    await tap('批量删除');
    expect(find.textContaining('确定要删除已选的 1 条计划吗'), findsOneWidget);
    await tap('取消');
    expect(bridge.batches, isEmpty);
    await tap('批量删除');
    await tap('确认删除');
    expect(bridge.batches.single, {
      'action': 'delete',
      'task_ids': ['p1'],
    });
    expect(find.text('已删除所选 1 条计划'), findsOneWidget);
    await tap('撤销');
    expect(bridge.restores.single, {
      'action': 'restore_deleted_item',
      'values': {'item_key': 'direct:task:p1'},
    });
    await tester.pump(const Duration(seconds: 2));
  });

  testWidgets('home materials link opens results', (tester) async {
    AppSection? selected;
    await _desktop(
      tester,
      RevisedHomePage(
        snapshot: HomeSnapshot.fromJson({
          'visible_cards': ['papers'],
        }),
        error: null,
        onRetry: () async {},
        onCreateTask: () {},
        onCompleteTask: (_) async {},
        onReopenTask: (_) async {},
        onPostponeTask: (_) async {},
        onSelectSection: (section) => selected = section,
      ),
    );
    final link = find.text('查看全部');
    await tester.ensureVisible(link);
    await tester.tap(link);
    expect(selected, AppSection.results);
  });

  testWidgets(
    'normal toast expires at two seconds and errors remain readable',
    (tester) async {
      final message = List.generate(8, (i) => '第 ${i + 1} 行消息').join('\n');
      await _desktop(
        tester,
        Builder(
          builder: (context) => Column(
            children: [
              TextButton(
                onPressed: () => showAppToast(context, '已保存'),
                child: const Text('保存'),
              ),
              TextButton(
                onPressed: () => showAppToast(
                  context,
                  message,
                  isError: true,
                  detail: '诊断文本',
                ),
                child: const Text('错误'),
              ),
            ],
          ),
        ),
      );
      final toast = find.byKey(const Key('app-toast'));
      await tester.tap(find.text('保存'));
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 1999));
      expect(toast, findsOneWidget);
      await tester.pump(const Duration(milliseconds: 1));
      expect(toast, findsNothing);
      await tester.tap(find.text('错误'));
      await tester.pump();
      await tester.pump(const Duration(seconds: 11));
      final body = tester.widget<Text>(find.text(message));
      expect(body.maxLines, isNull);
      expect(body.overflow, isNot(TextOverflow.ellipsis));
      await tester.tap(find.text('查看详情'));
      await tester.pump();
      expect(find.text('诊断文本'), findsOneWidget);
      await tester.ensureVisible(find.text('收起详情'));
      await tester.tap(find.text('收起详情'));
      await tester.pump();
      expect(find.text('诊断文本'), findsNothing);
      await tester.tap(find.byTooltip('关闭'));
      await tester.pump();
      expect(toast, findsNothing);
    },
  );

  testWidgets('create plan survives dialog exit animation', (tester) async {
    final bridge = _Bridge();
    await _desktop(tester, FullAppShell(bridge: bridge));
    await tester.tap(find.text('新增计划').first);
    await tester.pumpAndSettle();
    await tester.enterText(find.byType(TextField).first, '分析数据');
    await tester.tap(find.text('创建计划'));
    await tester.pumpAndSettle();
    await tester.pump(const Duration(seconds: 2));
    expect(bridge.task, '分析数据');
    expect(tester.takeException(), isNull);
  });

  testWidgets('research edit and each stage menu are interactive', (
    tester,
  ) async {
    var edits = 0;
    final changes = <String>[];
    await _desktop(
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
        onEdit: (_) => edits++,
        onDetail: (_) {},
        onExperiment: (_) {},
        onAsset: (_) {},
        onRecordReading: () {},
        onSelectStage: (_, stage, status) => changes.add('$stage/$status'),
      ),
    );
    await tester.tap(find.byTooltip('快捷操作'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('编辑项目'));
    await tester.pumpAndSettle();
    expect(edits, 1);
    const stages = ['研究问题', '文献证据', '实验验证', '成果整理', '论文提交'];
    for (final stage in stages) {
      await tester.tap(find.byTooltip(stage));
      await tester.pumpAndSettle();
      await tester.tap(find.text('需要重新验证'));
      await tester.pumpAndSettle();
    }
    expect(changes, [for (final stage in stages) '$stage/needs_review']);
  });

  testWidgets('home reopens completed plan and hides the points mall', (
    tester,
  ) async {
    final bridge = _Bridge();
    await _desktop(tester, FullAppShell(bridge: bridge));
    expect(find.text('积分商城'), findsNothing);
    await tester.tap(find.text('撤销'));
    await tester.pumpAndSettle();
    expect(bridge.reopened, 'completed');
    await tester.pump(const Duration(seconds: 2));
  });

  testWidgets('finance shows onboarding with no accounts', (tester) async {
    await _desktop(tester, FinancePage(bridge: _Bridge()));
    expect(find.text('新建个人账户'), findsOneWidget);
    expect(find.text('还没有个人账户。先创建一个账户开始记录'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });
}
