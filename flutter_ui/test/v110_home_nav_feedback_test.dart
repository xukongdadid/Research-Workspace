import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:youth_research_flutter_ui/app_feedback.dart';
import 'package:youth_research_flutter_ui/full_app.dart';
import 'package:youth_research_flutter_ui/full_bridge_client.dart';
import 'package:youth_research_flutter_ui/models.dart';
import 'package:youth_research_flutter_ui/plan_page.dart';
import 'package:youth_research_flutter_ui/revised_home.dart';
import 'package:youth_research_flutter_ui/workflow_workbench.dart';

class _Bridge extends FullBridgeClient {
  @override
  Future<JsonMap> request(String method, [JsonMap params = const {}]) async =>
      {};
}

Future<void> _mount(WidgetTester tester, Widget page) async {
  await tester.binding.setSurfaceSize(const Size(1400, 950));
  addTearDown(() => tester.binding.setSurfaceSize(null));
  await tester.pumpWidget(MaterialApp(home: Scaffold(body: page)));
  await tester.pumpAndSettle();
}

const _completed = {'id': 'done', 'title': '完成稿件', 'status_code': 'completed'};

void main() {
  for (final days in [3, 926]) {
    testWidgets('home uses deadline urgency for $days days', (tester) async {
      var reopened = 0;
      await _mount(
        tester,
        RevisedHomePage(
          snapshot: HomeSnapshot.fromJson({
            'dashboard': {
              'countdown_items': [
                {'days_left': days, 'title': '论文截止', 'category': '论文节点'},
              ],
            },
            'tasks': [_completed],
          }),
          error: null,
          onRetry: () async {},
          onCreateTask: () {},
          onCompleteTask: (_) async {},
          onReopenTask: (_) async {
            reopened++;
          },
          onPostponeTask: (_) async {},
          onSelectSection: (_) {},
        ),
      );
      expect(
        find.text('本周有需要推进的事项'),
        days == 3 ? findsOneWidget : findsNothing,
      );
      if (days == 926) {
        expect(find.textContaining('远期'), findsOneWidget);
        expect(find.textContaining('926 天'), findsOneWidget);
      }
      expect(find.text('7 日计划完成趋势'), findsNothing);
      final checkbox = find.byType(Checkbox).first;
      expect(tester.widget<Checkbox>(checkbox).onChanged, isNotNull);
      await tester.tap(checkbox);
      await tester.tap(find.text('撤销'));
      expect(reopened, 2);
    });
  }

  testWidgets('plan task dialog reopens completed items', (tester) async {
    JsonMap? reopened;
    await _mount(
      tester,
      ResearchPlanPage(
        initialDate: DateTime(2026, 12, 17),
        tasks: [
          {
            ..._completed,
            'due_at': '2026-12-17T12:00:00',
            'completed_at': '2026-12-17T12:00:00',
          },
        ],
        onCreateTask: () {},
        onCreateRecurring: () {},
        onEdit: (_) {},
        onComplete: (_) {},
        onReopen: (task) => reopened = task,
        onPostpone: (_) {},
        onFail: (_) {},
        onDelete: (_) {},
      ),
    );
    await tester.tap(find.text('筛选'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('显示已结束'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('完成稿件').first);
    await tester.pumpAndSettle();
    await tester.tap(find.text('撤销完成'));
    await tester.pumpAndSettle();
    expect(reopened?['id'], 'done');
  });

  testWidgets('shell hides the points mall', (tester) async {
    await _mount(tester, FullAppShell(bridge: _Bridge()));
    expect(find.text('首页'), findsOneWidget);
    expect(find.text('积分商城'), findsNothing);
  });

  testWidgets('workflow has no module navigation chips', (tester) async {
    await _mount(
      tester,
      WorkflowWorkbench(
        bridge: _Bridge(),
        section: 'tasks',
        onSelect: (_) {},
        onOpenLiterature: (_) {},
      ),
    );
    for (final label in ['个人财务', '日历事件', '文献库', '数据管理']) {
      expect(find.widgetWithText(ChoiceChip, label), findsNothing);
    }
  });

  testWidgets('feedback floats, supports undo and expires', (tester) async {
    var undos = 0;
    await _mount(
      tester,
      Builder(
        builder: (context) => Center(
          child: TextButton(
            onPressed: () =>
                showAppToast(context, '计划已完成', onUndo: () => undos++),
            child: const Text('完成'),
          ),
        ),
      ),
    );
    final toast = find.byKey(const Key('app-toast'));
    await tester.tap(find.text('完成'));
    await tester.pump();
    expect(tester.getSize(toast).width, lessThanOrEqualTo(360));
    expect(tester.getTopRight(toast), const Offset(1384, 16));
    expect(find.byType(SnackBar), findsNothing);
    await tester.tap(find.text('撤销'));
    await tester.pump();
    expect(undos, 1);
    expect(toast, findsNothing);
    await tester.tap(find.text('完成'));
    await tester.pump();
    await tester.pump(const Duration(seconds: 2));
    expect(toast, findsOneWidget);
    await tester.pump(const Duration(seconds: 3));
    expect(toast, findsNothing);
  });
}
