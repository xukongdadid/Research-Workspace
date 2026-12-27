import 'dart:async';
import 'dart:convert';

import 'package:flutter/material.dart';

import 'app.dart';
import 'models.dart';
import 'local_dates.dart';
import 'home_countdown.dart';

class RevisedHomePage extends StatelessWidget {
  const RevisedHomePage({
    super.key,
    required this.snapshot,
    required this.error,
    required this.onRetry,
    required this.onCreateTask,
    required this.onCompleteTask,
    this.onReopenTask,
    required this.onPostponeTask,
    required this.onSelectSection,
    this.onConfigureCards,
    this.onAddCountdown,
    this.onManageCountdowns,
    this.onEditCountdown,
  });

  final HomeSnapshot? snapshot;
  final String? error;
  final Future<void> Function() onRetry;
  final VoidCallback onCreateTask;
  final Future<void> Function(JsonMap task) onCompleteTask;
  final Future<void> Function(JsonMap task)? onReopenTask;
  final Future<void> Function(JsonMap task) onPostponeTask;
  final ValueChanged<AppSection> onSelectSection;
  final VoidCallback? onConfigureCards;
  final VoidCallback? onAddCountdown, onManageCountdowns;
  final ValueChanged<JsonMap>? onEditCountdown;

  @override
  Widget build(BuildContext context) {
    final data = snapshot;
    if (data == null) {
      return Center(
        child: Container(
          padding: const EdgeInsets.all(24),
          decoration: BoxDecoration(
            color: AppPalette.of(context).surface,
            borderRadius: BorderRadius.circular(AppRadius.card),
            border: Border.all(color: AppPalette.of(context).line),
          ),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              Icon(
                Icons.cloud_off_rounded,
                color: AppPalette.of(context).muted,
                size: 34,
              ),
              const SizedBox(height: 12),
              Text(
                error ?? '暂时无法读取首页数据',
                style: TextStyle(
                  color: AppPalette.of(context).ink,
                  fontWeight: FontWeight.w600,
                ),
              ),
              const SizedBox(height: 16),
              OutlinedButton(onPressed: onRetry, child: const Text('重新连接')),
            ],
          ),
        ),
      );
    }

    return LayoutBuilder(
      builder: (context, constraints) {
        final mainCards = <Widget>[
          if (data.showHomeCard('tasks'))
            _ActionQueue(
              snapshot: data,
              onCreateTask: onCreateTask,
              onCompleteTask: onCompleteTask,
              onReopenTask: onReopenTask,
              onPostponeTask: onPostponeTask,
              onSelectPlan: () => onSelectSection(AppSection.plan),
            ),
          if (data.showHomeCard('reminders')) _LowerReminder(snapshot: data),
          if (data.showHomeCard('overview')) _LowerThread(snapshot: data),
          if (data.showHomeCard('state'))
            _DailyStateCard(
              snapshot: data,
              onOpen: () => onSelectSection(AppSection.growth),
            ),
          if (data.showHomeCard('review'))
            _LowerGrowth(
              snapshot: data,
              onSelectGrowth: () => onSelectSection(AppSection.growth),
            ),
        ];
        final railCards = <Widget>[
          if (data.showHomeCard('countdown'))
            HomeCountdownCard(
              items: data.customCountdowns,
              onAdd: onAddCountdown,
              onManage: onManageCountdowns,
              onEdit: onEditCountdown,
            ),
          if (data.showHomeCard('research'))
            _RailProgress(
              snapshot: data,
              onSelectProgress: () => onSelectSection(AppSection.progress),
            ),
          if (data.showHomeCard('papers'))
            _RailMaterials(
              snapshot: data,
              onSelectResults: () => onSelectSection(AppSection.results),
            ),
        ];
        Widget stack(List<Widget> cards) => Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            for (var i = 0; i < cards.length; i++)
              Padding(
                padding: EdgeInsets.only(
                  bottom: i == cards.length - 1 ? 0 : 22,
                ),
                child: cards[i],
              ),
          ],
        );
        final compact = constraints.maxWidth < 980;
        return SingleChildScrollView(
          padding: EdgeInsets.fromLTRB(
            compact ? 20 : 32,
            26,
            compact ? 20 : 32,
            40,
          ),
          child: Center(
            child: ConstrainedBox(
              key: const ValueKey('home-fluid-content'),
              constraints: const BoxConstraints(maxWidth: 1440),
              child: SizedBox(
                width: double.infinity,
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.stretch,
                  children: [
                    Row(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Expanded(
                          child: Column(
                            crossAxisAlignment: CrossAxisAlignment.stretch,
                            children: [_RevisedGreeting(snapshot: data)],
                          ),
                        ),
                        const SizedBox(width: 10),
                        IconButton(
                          key: const Key('home-card-settings'),
                          tooltip: '首页卡片',
                          onPressed: onConfigureCards,
                          icon: Icon(
                            Icons.dashboard_customize_outlined,
                            color: AppPalette.of(context).accent,
                          ),
                        ),
                      ],
                    ),
                    const SizedBox(height: 20),
                    Divider(height: 1, color: AppPalette.of(context).line),
                    const SizedBox(height: 20),
                    if (mainCards.isEmpty && railCards.isEmpty)
                      Padding(
                        padding: const EdgeInsets.all(30),
                        child: Column(
                          children: [
                            Text(
                              '首页卡片已隐藏',
                              style: TextStyle(
                                fontSize: 16,
                                color: AppPalette.of(context).muted,
                              ),
                            ),
                            TextButton(
                              onPressed: onConfigureCards,
                              child: const Text('选择显示卡片'),
                            ),
                          ],
                        ),
                      )
                    else if (compact || mainCards.isEmpty || railCards.isEmpty)
                      stack([...mainCards, ...railCards])
                    else
                      Row(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Expanded(child: stack(mainCards)),
                          const SizedBox(width: 28),
                          SizedBox(
                            width: (constraints.maxWidth * .25).clamp(
                              320.0,
                              480.0,
                            ),
                            child: stack(railCards),
                          ),
                        ],
                      ),
                  ],
                ),
              ),
            ),
          ),
        );
      },
    );
  }
}

class HomeProjectTree extends StatefulWidget {
  const HomeProjectTree({
    super.key,
    required this.active,
    required this.onSelect,
    this.onWorkspace,
    this.activeWorkspace,
    this.windowWidth,
  });

  final AppSection active;
  final ValueChanged<AppSection> onSelect;
  final ValueChanged<String>? onWorkspace;
  final String? activeWorkspace;
  final double? windowWidth;

  @override
  State<HomeProjectTree> createState() => _HomeProjectTreeState();
}

class _HomeProjectTreeState extends State<HomeProjectTree> {
  bool? _collapsed;
  AppSection get active => widget.active;
  String? get activeWorkspace => widget.activeWorkspace;
  ValueChanged<AppSection> get onSelect => widget.onSelect;
  ValueChanged<String>? get onWorkspace => widget.onWorkspace;

  @override
  Widget build(BuildContext context) {
    final collapsed =
        _collapsed ??
        (widget.windowWidth ?? MediaQuery.sizeOf(context).width) < 1120;
    final toggle = IconButton(
      tooltip: collapsed ? '展开侧栏' : '收起侧栏',
      icon: Icon(collapsed ? Icons.chevron_right : Icons.chevron_left),
      onPressed: () => setState(() => _collapsed = !collapsed),
    );
    final settings = _TreeItem(
      compact: collapsed,
      icon: Icons.settings_outlined,
      label: '设置与偏好',
      selected: activeWorkspace == null && active == AppSection.preferences,
      onTap: () => onSelect(AppSection.preferences),
    );
    return Container(
      width: collapsed ? 72 : 250,
      color: AppPalette.of(context).surface,
      padding: collapsed
          ? const EdgeInsets.all(8)
          : const EdgeInsets.fromLTRB(20, 12, 18, 12),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Align(alignment: Alignment.centerRight, child: toggle),
          Expanded(
            child: SingleChildScrollView(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  if (!collapsed) const _TreeBrand(),
                  if (!collapsed) const SizedBox(height: 26),
                  _TreeItem(
                    compact: collapsed,
                    icon: Icons.home_rounded,
                    label: '首页',
                    selected:
                        activeWorkspace == null && active == AppSection.home,
                    onTap: () => onSelect(AppSection.home),
                  ),
                  if (!collapsed) const SizedBox(height: 25),
                  if (!collapsed) const _TreeGroupLabel('工作台'),
                  _TreeItem(
                    compact: collapsed,
                    icon: Icons.assignment_outlined,
                    label: '计划',
                    selected:
                        activeWorkspace == null && active == AppSection.plan,
                    onTap: () => onSelect(AppSection.plan),
                  ),
                  _TreeItem(
                    compact: collapsed,
                    icon: Icons.rule_outlined,
                    label: '计划规则与周期',
                    selected: activeWorkspace == 'tasks',
                    onTap: onWorkspace == null
                        ? null
                        : () => onWorkspace!('tasks'),
                  ),
                  _TreeItem(
                    compact: collapsed,
                    icon: Icons.track_changes_rounded,
                    label: '科研进展',
                    selected:
                        activeWorkspace == null &&
                        active == AppSection.progress,
                    onTap: () => onSelect(AppSection.progress),
                  ),
                  _TreeItem(
                    compact: collapsed,
                    icon: Icons.folder_open_outlined,
                    label: '成果管理',
                    selected:
                        activeWorkspace == null && active == AppSection.results,
                    onTap: () => onSelect(AppSection.results),
                  ),
                  if (!collapsed) const SizedBox(height: 18),
                  if (!collapsed) const _TreeGroupLabel('协作'),
                  _TreeItem(
                    compact: collapsed,
                    icon: Icons.person_outline_rounded,
                    label: '导师',
                    selected:
                        activeWorkspace == null && active == AppSection.advisor,
                    onTap: () => onSelect(AppSection.advisor),
                  ),
                  _TreeItem(
                    compact: collapsed,
                    icon: Icons.auto_awesome_rounded,
                    label: 'AI助手',
                    selected:
                        activeWorkspace == null && active == AppSection.ai,
                    onTap: () => onSelect(AppSection.ai),
                  ),
                  if (!collapsed) const SizedBox(height: 18),
                  if (!collapsed) const _TreeGroupLabel('生活'),
                  _TreeItem(
                    compact: collapsed,
                    icon: Icons.person_outline_rounded,
                    label: '个人财务',
                    selected: activeWorkspace == 'finance',
                    onTap: onWorkspace == null
                        ? null
                        : () => onWorkspace!('finance'),
                  ),
                  _TreeItem(
                    compact: collapsed,
                    icon: Icons.menu_book_outlined,
                    label: '课题组财务',
                    selected: activeWorkspace == 'research_finance',
                    onTap: onWorkspace == null
                        ? null
                        : () => onWorkspace!('research_finance'),
                  ),
                  if (!collapsed) const SizedBox(height: 18),
                  if (!collapsed) const _TreeGroupLabel('成长'),
                  _TreeItem(
                    compact: collapsed,
                    icon: Icons.edit_note_rounded,
                    label: '每日复盘',
                    selected:
                        activeWorkspace == null && active == AppSection.growth,
                    onTap: () => onSelect(AppSection.growth),
                  ),
                ],
              ),
            ),
          ),
          Divider(height: 1, color: AppPalette.of(context).line),
          const SizedBox(height: 8),
          settings,
        ],
      ),
    );
  }
}

class _TreeBrand extends StatelessWidget {
  const _TreeBrand();

  @override
  Widget build(BuildContext context) => Row(
    children: [
      Container(
        width: 42,
        height: 42,
        decoration: BoxDecoration(
          color: AppPalette.of(context).accent,
          borderRadius: BorderRadius.circular(12),
        ),
        child: Icon(
          Icons.auto_awesome_rounded,
          color: AppPalette.of(context).surface,
          size: 23,
        ),
      ),
      const SizedBox(width: 11),
      Expanded(
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text(
              '科研工作站',
              style: TextStyle(
                color: AppPalette.of(context).ink,
                fontSize: 16,
                fontWeight: FontWeight.w700,
              ),
            ),
            SizedBox(height: 3),
            Text(
              'Research Workspace',
              style: TextStyle(
                color: AppPalette.of(context).muted,
                fontSize: 13,
              ),
            ),
          ],
        ),
      ),
    ],
  );
}

class _TreeGroupLabel extends StatelessWidget {
  const _TreeGroupLabel(this.label);

  final String label;

  @override
  Widget build(BuildContext context) => Padding(
    padding: const EdgeInsets.only(left: 6, bottom: 5),
    child: Text(
      label,
      style: TextStyle(
        color: AppPalette.of(context).muted,
        fontSize: 14,
        fontWeight: FontWeight.w600,
      ),
    ),
  );
}

class _TreeItem extends StatelessWidget {
  const _TreeItem({
    required this.icon,
    required this.label,
    required this.selected,
    this.compact = false,
    this.onTap,
  });

  final bool compact;
  final IconData icon;
  final String label;
  final bool selected;
  final VoidCallback? onTap;

  @override
  Widget build(BuildContext context) {
    final content = Padding(
      padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 8),
      child: Row(
        mainAxisAlignment: compact
            ? MainAxisAlignment.center
            : MainAxisAlignment.start,
        children: [
          Icon(
            icon,
            size: 21,
            color: selected
                ? AppPalette.of(context).accent
                : AppPalette.of(context).ink.withOpacity(.66),
          ),
          if (!compact) const SizedBox(width: 13),
          if (!compact)
            Text(
              label,
              style: TextStyle(
                color: selected
                    ? AppPalette.of(context).accent
                    : AppPalette.of(context).ink.withOpacity(.78),
                fontSize: 14,
                fontWeight: selected ? FontWeight.w700 : FontWeight.w500,
              ),
            ),
        ],
      ),
    );
    return Tooltip(
      message: label,
      child: Material(
        color: selected
            ? AppPalette.of(context).accentSoft
            : Colors.transparent,
        borderRadius: BorderRadius.circular(10),
        child: InkWell(
          onTap: onTap,
          borderRadius: BorderRadius.circular(10),
          child: content,
        ),
      ),
    );
  }
}

class _RevisedGreeting extends StatelessWidget {
  const _RevisedGreeting({required this.snapshot});

  final HomeSnapshot snapshot;

  @override
  Widget build(BuildContext context) => Row(
    crossAxisAlignment: CrossAxisAlignment.end,
    children: [
      Expanded(
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text(
              '你好，${snapshot.displayName}！',
              style: TextStyle(
                fontSize: 30,
                fontWeight: FontWeight.w700,
                color: AppPalette.of(context).ink,
                letterSpacing: -.5,
              ),
            ),
            const SizedBox(height: 8),
            Text(
              '${snapshot.levelName} · 连续完成 ${snapshot.streakDays} 天 · ${snapshot.lunarHint}',
              style: TextStyle(
                fontSize: 14,
                color: AppPalette.of(context).muted,
              ),
            ),
          ],
        ),
      ),
      Column(
        crossAxisAlignment: CrossAxisAlignment.end,
        children: [
          Row(
            children: [
              Icon(
                Icons.calendar_today_rounded,
                size: 18,
                color: AppPalette.of(context).accent,
              ),
              const SizedBox(width: 9),
              Text(
                snapshot.dateLabel,
                style: TextStyle(
                  color: AppPalette.of(context).ink,
                  fontSize: 14,
                  fontWeight: FontWeight.w700,
                ),
              ),
            ],
          ),
          const SizedBox(height: 7),
        ],
      ),
    ],
  );
}

class _ActionQueue extends StatelessWidget {
  const _ActionQueue({
    required this.snapshot,
    required this.onCreateTask,
    required this.onCompleteTask,
    this.onReopenTask,
    required this.onPostponeTask,
    required this.onSelectPlan,
  });

  final HomeSnapshot snapshot;
  final VoidCallback onCreateTask;
  final Future<void> Function(JsonMap task) onCompleteTask;
  final Future<void> Function(JsonMap task)? onReopenTask;
  final Future<void> Function(JsonMap task) onPostponeTask;
  final VoidCallback onSelectPlan;

  @override
  Widget build(BuildContext context) {
    final tasks = snapshot.tasks.take(6).toList();
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Row(
          children: [
            Icon(
              Icons.assignment_outlined,
              color: AppPalette.of(context).ink,
              size: 21,
            ),
            const SizedBox(width: 10),
            Text(
              '行动队列',
              style: TextStyle(
                color: AppPalette.of(context).ink,
                fontSize: 18,
                fontWeight: FontWeight.w700,
              ),
            ),
            const Spacer(),
            Text(
              '${tasks.length} 项',
              style: TextStyle(
                color: AppPalette.of(context).muted,
                fontSize: 14,
              ),
            ),
          ],
        ),
        const SizedBox(height: 11),
        Container(
          decoration: BoxDecoration(
            color: AppPalette.of(context).surface,
            borderRadius: BorderRadius.circular(AppRadius.card),
            border: Border.all(color: AppPalette.of(context).line),
          ),
          child: Column(
            children: [
              if (tasks.isEmpty)
                const Padding(
                  padding: EdgeInsets.symmetric(vertical: 42, horizontal: 20),
                  child: _FlatEmpty(
                    icon: Icons.check_circle_outline_rounded,
                    text: '暂无计划，先在计划模块创建一个可执行事项。',
                  ),
                )
              else
                ...tasks.map(
                  (task) => _QueueRow(
                    task: task,
                    onComplete: onCompleteTask,
                    onReopen: onReopenTask,
                    onPostpone: onPostponeTask,
                  ),
                ),
              Padding(
                padding: const EdgeInsets.fromLTRB(14, 11, 14, 12),
                child: Row(
                  children: [
                    TextButton(
                      onPressed: onSelectPlan,
                      style: TextButton.styleFrom(
                        foregroundColor: AppPalette.of(context).accent,
                        padding: EdgeInsets.zero,
                      ),
                      child: const Text('查看全部计划与任务  ›'),
                    ),
                    const Spacer(),
                    TextButton(
                      onPressed: onCreateTask,
                      style: TextButton.styleFrom(
                        foregroundColor: AppPalette.of(context).accent,
                        padding: EdgeInsets.zero,
                      ),
                      child: const Text('新增计划'),
                    ),
                  ],
                ),
              ),
            ],
          ),
        ),
      ],
    );
  }
}

class _QueueRow extends StatelessWidget {
  const _QueueRow({
    required this.task,
    required this.onComplete,
    this.onReopen,
    required this.onPostpone,
  });

  final JsonMap task;
  final Future<void> Function(JsonMap task) onComplete;
  final Future<void> Function(JsonMap task)? onReopen;
  final Future<void> Function(JsonMap task) onPostpone;

  @override
  Widget build(BuildContext context) {
    final completed = taskCompleted(task);
    final importance = _importanceLabel(task);
    return Container(
      padding: const EdgeInsets.fromLTRB(13, 12, 9, 12),
      decoration: BoxDecoration(
        border: Border(bottom: BorderSide(color: AppPalette.of(context).line)),
      ),
      child: Row(
        children: [
          SizedBox(
            width: 26,
            child: Checkbox(
              value: completed,
              onChanged: completed
                  ? (onReopen == null
                        ? null
                        : (_) => unawaited(onReopen!(task)))
                  : (_) => unawaited(onComplete(task)),
              activeColor: AppPalette.of(context).accent,
              side: BorderSide(color: AppPalette.of(context).border),
              shape: RoundedRectangleBorder(
                borderRadius: BorderRadius.circular(5),
              ),
              visualDensity: VisualDensity.compact,
            ),
          ),
          const SizedBox(width: 9),
          Expanded(
            flex: 6,
            child: Text(
              taskTitle(task),
              maxLines: 1,
              overflow: TextOverflow.ellipsis,
              style: TextStyle(
                color: completed
                    ? AppPalette.of(context).muted
                    : AppPalette.of(context).ink,
                fontSize: 15,
                fontWeight: FontWeight.w600,
                decoration: completed ? TextDecoration.lineThrough : null,
              ),
            ),
          ),
          const SizedBox(width: 8),
          Expanded(
            flex: 2,
            child: Align(
              alignment: Alignment.centerLeft,
              child: Tooltip(
                message: importance,
                child: Semantics(
                  label: importance,
                  child: Container(
                    padding: const EdgeInsets.all(AppSpace.xs),
                    decoration: BoxDecoration(
                      color: appPriorityBackground(
                        AppPalette.of(context),
                        importance.contains('高')
                            ? 'high'
                            : importance.contains('低')
                            ? 'low'
                            : 'medium',
                      ),
                      borderRadius: BorderRadius.circular(AppRadius.tag),
                      border: importance.contains('低')
                          ? Border.all(color: AppPalette.of(context).line)
                          : null,
                    ),
                    child: Icon(
                      importance.contains('高')
                          ? Icons.flag_rounded
                          : importance.contains('低')
                          ? Icons.keyboard_arrow_down_rounded
                          : Icons.remove_rounded,
                      size: 20,
                      color: _importanceColor(context, importance),
                    ),
                  ),
                ),
              ),
            ),
          ),
          Expanded(
            flex: 2,
            child: Text(
              _queueDue(task),
              style: TextStyle(color: AppPalette.of(context).ink, fontSize: 14),
            ),
          ),
          SizedBox(
            width: 48,
            child: Text(
              _daysLabel(task),
              textAlign: TextAlign.right,
              style: AppText.metric.copyWith(
                color: _daysColor(context, task),
                fontSize: 14,
                fontWeight: FontWeight.w700,
              ),
            ),
          ),
          if (completed && onReopen != null)
            TextButton(
              onPressed: () => unawaited(onReopen!(task)),
              child: const Text('撤销'),
            )
          else
            IconButton(
              tooltip: '调整时间',
              onPressed: completed ? null : () => unawaited(onPostpone(task)),
              icon: Icon(
                Icons.more_horiz_rounded,
                color: AppPalette.of(context).muted,
                size: 19,
              ),
              visualDensity: VisualDensity.compact,
            ),
        ],
      ),
    );
  }
}

class _RailProgress extends StatelessWidget {
  const _RailProgress({required this.snapshot, required this.onSelectProgress});

  final HomeSnapshot snapshot;
  final VoidCallback onSelectProgress;

  @override
  Widget build(BuildContext context) {
    final projects = snapshot.projects;
    final progress = projects.isEmpty
        ? 0.0
        : progressOf(projects.first).clamp(0, 1).toDouble();
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        _RailHeader(
          icon: Icons.trending_up_rounded,
          title: '科研进展',
          color: AppPalette.of(context).success,
          action: '进入科研进展',
          onTap: onSelectProgress,
        ),
        const SizedBox(height: 18),
        Text(
          '科研计划总体进度',
          style: TextStyle(color: AppPalette.of(context).muted, fontSize: 14),
        ),
        const SizedBox(height: 9),
        Row(
          children: [
            Expanded(
              child: ClipRRect(
                borderRadius: BorderRadius.circular(5),
                child: LinearProgressIndicator(
                  value: progress,
                  minHeight: 7,
                  backgroundColor: AppPalette.of(context).successSoft,
                  color: AppPalette.of(context).success,
                ),
              ),
            ),
            const SizedBox(width: 10),
            Text(
              '${(progress * 100).round()}%',
              style: AppText.metric.copyWith(
                color: AppPalette.of(context).success,
                fontSize: 14,
                fontWeight: FontWeight.w700,
              ),
            ),
          ],
        ),
        const SizedBox(height: 11),
        Text(
          projects.isEmpty ? '暂无科研项目' : '${projects.length} 个科研项目',
          style: TextStyle(color: AppPalette.of(context).ink, fontSize: 13),
        ),
        const SizedBox(height: 14),
        TextButton(
          onPressed: onSelectProgress,
          style: TextButton.styleFrom(
            foregroundColor: AppPalette.of(context).accent,
            padding: EdgeInsets.zero,
            alignment: Alignment.centerLeft,
          ),
          child: const Text('进入科研进展  ›'),
        ),
      ],
    );
  }
}

class _RailMaterials extends StatelessWidget {
  const _RailMaterials({required this.snapshot, required this.onSelectResults});

  final VoidCallback onSelectResults;

  final HomeSnapshot snapshot;

  @override
  Widget build(BuildContext context) {
    final papers = snapshot.papers;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        _RailHeader(
          icon: Icons.folder_open_outlined,
          title: '关键资料',
          color: AppPalette.of(context).accent,
          action: '查看全部',
          onTap: onSelectResults,
        ),
        const SizedBox(height: 8),
        if (papers.isEmpty)
          const _FlatEmpty(icon: Icons.folder_open_outlined, text: '暂无关键资料')
        else
          ...papers.take(3).map((paper) => _MaterialRow(paper: paper)),
      ],
    );
  }
}

class _MaterialRow extends StatelessWidget {
  const _MaterialRow({required this.paper});

  final JsonMap paper;

  @override
  Widget build(BuildContext context) => Container(
    padding: const EdgeInsets.symmetric(vertical: 12),
    decoration: BoxDecoration(
      border: Border(bottom: BorderSide(color: AppPalette.of(context).line)),
    ),
    child: Row(
      children: [
        Container(
          width: 29,
          height: 29,
          decoration: BoxDecoration(
            color: AppPalette.of(context).accentSoft,
            borderRadius: BorderRadius.circular(8),
          ),
          child: Icon(
            Icons.description_outlined,
            color: AppPalette.of(context).accent,
            size: 16,
          ),
        ),
        const SizedBox(width: 9),
        Expanded(
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Text(
                recordTitle(paper, fallback: '成果条目'),
                maxLines: 1,
                overflow: TextOverflow.ellipsis,
                style: TextStyle(
                  color: AppPalette.of(context).ink,
                  fontSize: 14,
                  fontWeight: FontWeight.w700,
                ),
              ),
              const SizedBox(height: 4),
              Text(
                jsonText(paper['updated_at'], '最近更新'),
                style: TextStyle(
                  color: AppPalette.of(context).muted,
                  fontSize: 13,
                ),
              ),
            ],
          ),
        ),
      ],
    ),
  );
}

class _LowerReminder extends StatelessWidget {
  const _LowerReminder({required this.snapshot});

  final HomeSnapshot snapshot;

  @override
  Widget build(BuildContext context) {
    int? days(JsonMap item) => int.tryParse(jsonText(item['days_left']));
    int urgency(int? days) => switch (days) {
      int value when value < 0 => 0,
      0 => 1,
      int value when value <= 7 => 2,
      int value when value <= 30 => 3,
      _ => 4,
    };
    final items = [...snapshot.countdowns]
      ..sort((a, b) {
        final first = days(a);
        final second = days(b);
        final group = urgency(first).compareTo(urgency(second));
        if (group != 0) return group;
        if (first == null) return second == null ? 0 : 1;
        return second == null ? -1 : first.compareTo(second);
      });
    const headers = [
      '存在已超期的待处理事项',
      '今天有到期的事项',
      '本周有需要推进的事项',
      '本周暂无紧迫事项（近期预告）',
      '本周暂无紧迫事项（已记录远期节点）',
    ];
    return _LowerPanel(
      icon: Icons.notifications_none_rounded,
      title: '关键提醒',
      color: AppPalette.of(context).danger,
      child: items.isEmpty
          ? const _FlatEmpty(
              icon: Icons.notifications_none_rounded,
              text: '本周暂无需要特别留意的事项',
            )
          : Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  headers[urgency(days(items.first))],
                  style: const TextStyle(fontWeight: FontWeight.w700),
                ),
                for (final item in items.take(3))
                  _reminderItem(context, item, days(item)),
              ],
            ),
    );
  }

  Widget _reminderItem(BuildContext context, JsonMap item, int? days) {
    final badge = switch (days) {
      null => '目标日期待确认',
      < 0 => '已超期 ${days.abs()} 天',
      0 => '今天到期',
      <= 7 => '$days 天内到期',
      <= 30 => '还有 $days 天到期',
      _ => '距离目标还有 $days 天',
    };
    final date = jsonText(item['due_date']);
    final category = jsonText(item['category']).trim();
    return Padding(
      padding: const EdgeInsets.only(top: 8),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            recordTitle(item, fallback: '截止事项'),
            maxLines: 1,
            overflow: TextOverflow.ellipsis,
          ),
          Text(
            [
              badge,
              if (category.isNotEmpty &&
                  category != '自定义' &&
                  category != '截止事项')
                category,
              if (date.isNotEmpty) date,
            ].join(' · '),
            style: AppText.metric.copyWith(
              fontSize: 14,
              fontWeight: FontWeight.normal,
              color: appUrgencyColor(AppPalette.of(context), days),
            ),
          ),
        ],
      ),
    );
  }
}

class _LowerThread extends StatelessWidget {
  const _LowerThread({required this.snapshot});

  final HomeSnapshot snapshot;

  @override
  Widget build(BuildContext context) {
    final values = <String, String>{
      '计划': '${snapshot.tasks.length}',
      '科研进展': '${snapshot.projects.length}',
      '成果条目': '${snapshot.papers.length}',
      '成长记录': '${snapshot.reviews.length}',
    };
    return _LowerPanel(
      icon: Icons.account_tree_outlined,
      title: '研究脉络',
      color: AppPalette.of(context).accent,
      child: Column(
        children: values.entries
            .map(
              (entry) => Padding(
                padding: const EdgeInsets.symmetric(vertical: 7),
                child: Row(
                  children: [
                    Icon(
                      _threadIcon(entry.key),
                      size: 16,
                      color: _threadColor(context, entry.key),
                    ),
                    const SizedBox(width: 9),
                    Expanded(
                      child: Text(
                        entry.key,
                        style: TextStyle(
                          color: AppPalette.of(context).ink,
                          fontSize: 14,
                        ),
                      ),
                    ),
                    Text(
                      entry.value,
                      style: TextStyle(
                        color: AppPalette.of(context).ink,
                        fontSize: 13,
                        fontWeight: FontWeight.w700,
                      ),
                    ),
                  ],
                ),
              ),
            )
            .toList(),
      ),
    );
  }
}

class _LowerGrowth extends StatelessWidget {
  const _LowerGrowth({required this.snapshot, required this.onSelectGrowth});

  final HomeSnapshot snapshot;
  final VoidCallback onSelectGrowth;

  @override
  Widget build(BuildContext context) {
    final latest = snapshot.reviews
        .where((r) => r['period_type'] == 'daily')
        .firstOrNull;
    JsonMap answers = {};
    if (latest != null) {
      try {
        answers = jsonMap(
          latest['answers_json'] is String
              ? jsonDecode(latest['answers_json'])
              : latest['answers_json'],
        );
      } catch (_) {
        /* Keep legacy malformed text out of the home card. */
      }
    }
    return _LowerPanel(
      icon: Icons.edit_note_rounded,
      title: '每日复盘',
      color: AppPalette.of(context).accent,
      action: '查看全部',
      onAction: onSelectGrowth,
      child: latest == null
          ? const _FlatEmpty(icon: Icons.edit_note_rounded, text: '今日每日复盘尚未记录')
          : Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  jsonText(latest['period_start'], '最近记录'),
                  style: TextStyle(
                    color: AppPalette.of(context).accent,
                    fontSize: 13,
                    fontWeight: FontWeight.w700,
                  ),
                ),
                const SizedBox(height: 9),
                Text(
                  recordTitle(latest, fallback: '每日复盘'),
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                  style: TextStyle(
                    color: AppPalette.of(context).ink,
                    fontSize: 13,
                    fontWeight: FontWeight.w700,
                  ),
                ),
                const SizedBox(height: 7),
                Text(
                  jsonText(
                    answers['summary_markdown'],
                    jsonText(
                      answers['summary'],
                      recordDescription(latest, fallback: '今天还没有补充内容。'),
                    ),
                  ),
                  maxLines: 3,
                  overflow: TextOverflow.ellipsis,
                  style: TextStyle(
                    color: AppPalette.of(context).muted,
                    fontSize: 13,
                    height: 1.5,
                  ),
                ),
                const SizedBox(height: 12),
                TextButton(
                  onPressed: onSelectGrowth,
                  style: TextButton.styleFrom(
                    foregroundColor: AppPalette.of(context).accent,
                    padding: EdgeInsets.zero,
                  ),
                  child: const Text('打开每日复盘  ›'),
                ),
              ],
            ),
    );
  }
}

class _LowerPanel extends StatelessWidget {
  const _LowerPanel({
    required this.icon,
    required this.title,
    required this.color,
    required this.child,
    this.action,
    this.onAction,
  });

  final IconData icon;
  final String title;
  final Color color;
  final Widget child;
  final String? action;
  final VoidCallback? onAction;

  @override
  Widget build(BuildContext context) => Container(
    padding: const EdgeInsets.fromLTRB(16, 15, 16, 15),
    decoration: BoxDecoration(
      color: AppPalette.of(context).surface,
      borderRadius: BorderRadius.circular(AppRadius.card),
      border: Border.all(color: AppPalette.of(context).line),
    ),
    child: Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Row(
          children: [
            Icon(icon, color: color, size: 19),
            const SizedBox(width: 8),
            Text(
              title,
              style: TextStyle(
                color: AppPalette.of(context).ink,
                fontSize: 15,
                fontWeight: FontWeight.w700,
              ),
            ),
            const Spacer(),
            if (action != null)
              TextButton(
                onPressed: onAction,
                style: TextButton.styleFrom(
                  foregroundColor: AppPalette.of(context).accent,
                  padding: EdgeInsets.zero,
                ),
                child: Text(action!),
              ),
          ],
        ),
        const SizedBox(height: 14),
        child,
      ],
    ),
  );
}

class _RailHeader extends StatelessWidget {
  const _RailHeader({
    required this.icon,
    required this.title,
    required this.color,
    this.action,
    this.onTap,
  });

  final IconData icon;
  final String title;
  final Color color;
  final String? action;
  final VoidCallback? onTap;

  @override
  Widget build(BuildContext context) => Row(
    children: [
      Icon(icon, color: color, size: 19),
      const SizedBox(width: 8),
      Text(
        title,
        style: TextStyle(
          color: AppPalette.of(context).ink,
          fontSize: 16,
          fontWeight: FontWeight.w700,
        ),
      ),
      const Spacer(),
      if (action != null)
        TextButton(
          onPressed: onTap,
          style: TextButton.styleFrom(
            foregroundColor: AppPalette.of(context).accent,
            padding: EdgeInsets.zero,
          ),
          child: Text(action!),
        ),
    ],
  );
}

class _DailyStateCard extends StatelessWidget {
  const _DailyStateCard({required this.snapshot, required this.onOpen});
  final HomeSnapshot snapshot;
  final VoidCallback onOpen;
  @override
  Widget build(BuildContext context) {
    final state = jsonMap(snapshot.dashboard['daily_state']);
    return _LowerPanel(
      icon: Icons.favorite_outline,
      title: '今日状态',
      color: AppPalette.of(context).success,
      action: '记录',
      onAction: onOpen,
      child: state.isEmpty
          ? const _FlatEmpty(icon: Icons.favorite_outline, text: '今日尚未记录')
          : Wrap(
              spacing: 24,
              runSpacing: 12,
              children: [
                for (final item in [
                  ('mental_score', '精神', Icons.psychology_outlined),
                  ('physical_score', '身体', Icons.favorite_outline),
                  ('sleep_score', '睡眠', Icons.bedtime_outlined),
                ])
                  Tooltip(
                    message: item.$2,
                    child: Semantics(
                      label: '${item.$2} ${jsonText(state[item.$1])}分',
                      child: Row(
                        mainAxisSize: MainAxisSize.min,
                        children: [
                          Icon(item.$3, color: AppPalette.of(context).success),
                          const SizedBox(width: 8),
                          Text(
                            '${jsonText(state[item.$1])}/5',
                            style: TextStyle(
                              fontSize: 16,
                              color: AppPalette.of(context).ink,
                            ),
                          ),
                        ],
                      ),
                    ),
                  ),
              ],
            ),
    );
  }
}

class _FlatEmpty extends StatelessWidget {
  const _FlatEmpty({required this.icon, required this.text});

  final IconData icon;
  final String text;

  @override
  Widget build(BuildContext context) => Row(
    mainAxisAlignment: MainAxisAlignment.center,
    children: [
      Icon(icon, color: AppPalette.of(context).muted, size: 19),
      const SizedBox(width: 8),
      Flexible(
        child: Text(
          text,
          textAlign: TextAlign.center,
          style: TextStyle(
            color: AppPalette.of(context).muted,
            fontSize: 13,
            height: 1.45,
          ),
        ),
      ),
    ],
  );
}

String _importanceLabel(JsonMap task) {
  final raw = jsonText(
    task['priority'],
    jsonText(task['importance'], jsonText(task['priority_name'], 'medium')),
  ).toLowerCase();
  if (raw == 'high' || raw == 'urgent' || raw == 'critical' || raw == '高') {
    return '高优先级';
  }
  if (raw == 'low' || raw == 'minor' || raw == '低') return '低优先级';
  return '普通优先级';
}

Color _importanceColor(BuildContext context, String label) => label == '高优先级'
    ? AppPalette.of(context).danger
    : AppPalette.of(context).muted;

String _queueDue(JsonMap task) {
  return localDateLabel(task['due_at'], fallback: '未设置截止时间');
}

String _daysLabel(JsonMap task) {
  final due = jsonText(task['due_at']);
  if (due.isEmpty) return '—';
  final parsed = localDateTime(due);
  if (parsed == null) return '—';
  final days = calendarDaysUntil(parsed);
  if (days < 0) return '逾期${-days}天';
  if (days == 0) return '今天';
  return '$days天后';
}

Color _daysColor(BuildContext context, JsonMap task) {
  final label = _daysLabel(task);
  if (label.startsWith('逾期')) return AppPalette.of(context).danger;
  if (label == '今天') return AppPalette.of(context).warning;
  if (label == '—') return AppPalette.of(context).muted;
  final value = int.tryParse(label.replaceAll('天后', '')) ?? 99;
  final palette = AppPalette.of(context);
  return appUrgencyColor(palette, value);
}

IconData _threadIcon(String key) {
  switch (key) {
    case '科研进展':
      return Icons.trending_up_rounded;
    case '成果条目':
      return Icons.description_outlined;
    case '成长记录':
      return Icons.edit_note_rounded;
    default:
      return Icons.assignment_outlined;
  }
}

Color _threadColor(BuildContext context, String key) {
  switch (key) {
    case '科研进展':
      return AppPalette.of(context).success;
    case '成果条目':
      return AppPalette.of(context).accent;
    case '成长记录':
      return AppPalette.of(context).warning;
    default:
      return AppPalette.of(context).accent;
  }
}
