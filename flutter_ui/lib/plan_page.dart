import 'dart:ui' show PointerDeviceKind;

import 'package:flutter/material.dart';
import 'app.dart';
import 'models.dart';
import 'local_dates.dart';

enum PlanCalendarView { month, week, list }

DateTime planDay(DateTime d) => DateTime(d.year, d.month, d.day);
DateTime planWeekStart(DateTime d) =>
    DateTime(d.year, d.month, d.day - d.weekday + 1);
bool samePlanDay(DateTime a, DateTime b) => planDay(a) == planDay(b);
List<DateTime> planMonthDays(DateTime month) {
  final first = DateTime(month.year, month.month);
  final start = planWeekStart(first);
  final count = DateTime(month.year, month.month + 1, 0).day;
  return List.generate(
    ((first.weekday - 1 + count) / 7).ceil() * 7,
    (i) => DateTime(start.year, start.month, start.day + i),
  );
}

DateTime? planTaskDate(JsonMap t) =>
    localDateTime(t['due_at']) ?? localDateTime(t['planned_start_at']);
String planPriority(JsonMap t) {
  final value = jsonText(t['priority'], jsonText(t['importance'], 'medium'));
  if (['high', 'urgent', 'critical', '高'].contains(value)) return 'high';
  if (['low', 'minor', '低'].contains(value)) return 'low';
  return 'medium';
}

bool _recurring(JsonMap t) =>
    jsonText(t['recurrence_rule_id']).isNotEmpty ||
    jsonText(t['recurrence_frequency']).isNotEmpty;
bool _ended(JsonMap t) =>
    ['completed', 'cancelled', 'failed'].contains(jsonText(t['status_code']));
String _dayKey(DateTime d) => '${d.year}-${d.month}-${d.day}';
String _time(DateTime d) =>
    '${d.hour.toString().padLeft(2, '0')}:${d.minute.toString().padLeft(2, '0')}';
Color _priorityColor(BuildContext context, String p) =>
    p == 'high' ? AppPalette.of(context).danger : AppPalette.of(context).muted;
String _priorityName(String p) => p == 'high'
    ? '高优先级'
    : p == 'low'
    ? '低优先级'
    : '普通优先级';
IconData _priorityIcon(String p) => p == 'high'
    ? Icons.flag_rounded
    : p == 'low'
    ? Icons.keyboard_arrow_down_rounded
    : Icons.remove_rounded;
const _weekdays = ['周一', '周二', '周三', '周四', '周五', '周六', '周日'];

class ResearchPlanPage extends StatefulWidget {
  const ResearchPlanPage({
    super.key,
    required this.tasks,
    required this.onCreateTask,
    required this.onCreateRecurring,
    required this.onEdit,
    required this.onComplete,
    this.onReopen,
    required this.onPostpone,
    required this.onFail,
    required this.onDelete,
    this.onCreateOnDay,
    this.onBatch,
    this.onRescheduleToDay,
    this.initialDate,
    this.reviewPanel,
  });
  final List<JsonMap> tasks;
  final VoidCallback onCreateTask, onCreateRecurring;
  final ValueChanged<JsonMap>? onReopen;
  final ValueChanged<JsonMap> onEdit, onComplete, onPostpone, onFail, onDelete;
  final ValueChanged<DateTime>? onCreateOnDay;
  final Future<void> Function(String, List<JsonMap>)? onBatch;
  final void Function(JsonMap, DateTime)? onRescheduleToDay;
  final DateTime? initialDate;
  final Widget? reviewPanel;
  @override
  State<ResearchPlanPage> createState() => _ResearchPlanPageState();
}

class _ResearchPlanPageState extends State<ResearchPlanPage> {
  bool _batchMode = false;
  bool _batchBusy = false;
  final Set<String> _checked = {};

  Widget _batchCheckbox(JsonMap task) {
    final id = jsonText(task['id']);
    return Checkbox(
      key: ValueKey('plan-select-$id'),
      value: _checked.contains(id),
      onChanged: _batchBusy
          ? null
          : (checked) => setState(() {
              if (checked == true) {
                _checked.add(id);
              } else {
                _checked.remove(id);
              }
            }),
    );
  }

  Future<void> _applyBatch(String action) async {
    final selected = widget.tasks
        .where((task) => _checked.contains(jsonText(task['id'])))
        .toList();
    if (action == 'delete') {
      final confirmed = await showDialog<bool>(
        context: context,
        builder: (context) => AlertDialog(
          title: const Text('确认批量删除'),
          content: Text(
            '确定要删除已选的 ${selected.length} 条计划吗？删除后可通过提示条撤销或前往回收记录恢复。',
          ),
          actions: [
            TextButton(
              onPressed: () => Navigator.pop(context, false),
              child: const Text('取消'),
            ),
            FilledButton(
              style: FilledButton.styleFrom(
                backgroundColor: AppPalette.of(context).danger,
                foregroundColor: AppPalette.of(context).onAccent,
              ),
              onPressed: () => Navigator.pop(context, true),
              child: const Text('确认删除'),
            ),
          ],
        ),
      );
      if (!mounted || confirmed != true) return;
    }
    setState(() => _batchBusy = true);
    try {
      await widget.onBatch!(action, selected);
      if (mounted) setState(_checked.clear);
    } finally {
      if (mounted) setState(() => _batchBusy = false);
    }
  }

  Widget _dropDay(DateTime day, Widget child) => DragTarget<JsonMap>(
    onWillAcceptWithDetails: (details) =>
        widget.onRescheduleToDay != null &&
        !_ended(details.data) &&
        (planTaskDate(details.data) == null ||
            !samePlanDay(planTaskDate(details.data)!, day)),
    onAcceptWithDetails: (details) =>
        widget.onRescheduleToDay?.call(details.data, day),
    builder: (context, candidates, _) => DecoratedBox(
      position: DecorationPosition.foreground,
      decoration: BoxDecoration(
        border: candidates.isEmpty
            ? null
            : Border.all(
                color: Theme.of(context).colorScheme.primary,
                width: 2,
              ),
      ),
      child: child,
    ),
  );
  late DateTime _selected;
  bool _showDragTip = true;
  PlanCalendarView _view = PlanCalendarView.month;
  String _query = '', _type = 'all', _priority = 'all';
  bool _showCompleted = false, _filtersOpen = false;
  final _search = TextEditingController();
  @override
  void initState() {
    super.initState();
    _selected = planDay(widget.initialDate ?? DateTime.now());
  }

  @override
  void dispose() {
    _search.dispose();
    super.dispose();
  }

  List<JsonMap> get _filtered {
    final items = widget.tasks
        .where(
          (t) =>
              (_showCompleted || !_ended(t)) &&
              (_type == 'all' || _recurring(t) == (_type == 'recurring')) &&
              (_priority == 'all' || planPriority(t) == _priority) &&
              ('${taskTitle(t)} ${recordDescription(t)}'.toLowerCase().contains(
                _query.trim().toLowerCase(),
              )),
        )
        .toList();
    items.sort((a, b) {
      final ad = planTaskDate(a), bd = planTaskDate(b);
      if (ad == null) {
        return bd == null ? taskTitle(a).compareTo(taskTitle(b)) : 1;
      }
      if (bd == null) return -1;
      final time = ad.compareTo(bd);
      return time != 0 ? time : taskTitle(a).compareTo(taskTitle(b));
    });
    return items;
  }

  // Only show persisted occurrences. Completing a recurring task creates its
  // next instance in the backend; never repeat the same mutable ID on all days.
  List<JsonMap> _onDay(DateTime day) => _filtered.where((t) {
    final date = planTaskDate(t);
    return date != null && samePlanDay(date, day);
  }).toList();
  void _shift(int direction) => setState(() {
    if (_view == PlanCalendarView.week) {
      _selected = DateTime(
        _selected.year,
        _selected.month,
        _selected.day + direction * 7,
      );
    } else {
      final month = DateTime(_selected.year, _selected.month + direction);
      final last = DateTime(month.year, month.month + 1, 0).day;
      _selected = DateTime(
        month.year,
        month.month,
        _selected.day.clamp(1, last),
      );
    }
  });
  void _create(DateTime day) {
    if (widget.onCreateOnDay != null) {
      widget.onCreateOnDay!(day);
    } else {
      widget.onCreateTask();
    }
  }

  String get _period {
    if (_view != PlanCalendarView.week) {
      return '${_selected.year} 年 ${_selected.month} 月';
    }
    final first = planWeekStart(_selected);
    final last = DateTime(first.year, first.month, first.day + 6);
    return '${first.year}.${first.month}.${first.day} — ${last.year != first.year ? '${last.year}.' : ''}${last.month}.${last.day}';
  }

  @override
  Widget build(BuildContext context) => LayoutBuilder(
    builder: (context, box) {
      final narrow = box.maxWidth < 720;
      return SingleChildScrollView(
        key: const Key('plan-page-scroll'),
        padding: EdgeInsets.fromLTRB(
          narrow ? 16 : 28,
          24,
          narrow ? 16 : 28,
          32,
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Row(
              children: [
                Expanded(
                  child: Text(
                    '计划',
                    style: TextStyle(
                      fontSize: 28,
                      fontWeight: FontWeight.w700,
                      color: AppPalette.of(context).ink,
                    ),
                  ),
                ),
                if (widget.onBatch != null)
                  TextButton(
                    onPressed: _batchBusy
                        ? null
                        : () => setState(() {
                            _batchMode = !_batchMode;
                            _checked.clear();
                          }),
                    child: Text(_batchMode ? '退出批量管理' : '批量管理'),
                  ),
                AppMenuButton<String>(
                  label: '新建计划',
                  icon: Icons.add,
                  filled: true,
                  onSelected: (v) {
                    if (v == 'recurring') {
                      widget.onCreateRecurring();
                    } else {
                      _create(_selected);
                    }
                  },
                  itemBuilder: (_) => const [
                    PopupMenuItem(value: 'task', child: Text('任务型计划')),
                    PopupMenuItem(value: 'recurring', child: Text('周期计划')),
                  ],
                ),
              ],
            ),
            if (_batchMode) ...[
              Wrap(
                spacing: 8,
                children: [
                  for (final (action, label) in [
                    ('complete', '批量完成'),
                    ('postpone', '批量顺延1天'),
                    ('delete', '批量删除'),
                  ])
                    TextButton(
                      style: action == 'delete'
                          ? TextButton.styleFrom(
                              foregroundColor: AppPalette.of(context).danger,
                            )
                          : null,
                      onPressed: _checked.isEmpty || _batchBusy
                          ? null
                          : () => _applyBatch(action),
                      child: Text(label),
                    ),
                ],
              ),
              _taskList(_filtered),
            ],
            const SizedBox(height: 20),
            if (widget.reviewPanel != null) ...[
              widget.reviewPanel!,
              const SizedBox(height: 16),
            ],
            Wrap(
              alignment: WrapAlignment.spaceBetween,
              crossAxisAlignment: WrapCrossAlignment.center,
              spacing: 12,
              runSpacing: 12,
              children: [
                Row(
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    IconButton(
                      tooltip:
                          '上一${_view == PlanCalendarView.week ? '周' : '月'}',
                      onPressed: () => _shift(-1),
                      icon: const Icon(Icons.chevron_left),
                    ),
                    Text(
                      _period,
                      key: const Key('plan-period'),
                      style: TextStyle(
                        fontSize: narrow ? 17 : 20,
                        fontWeight: FontWeight.w700,
                        color: AppPalette.of(context).ink,
                      ),
                    ),
                    IconButton(
                      tooltip:
                          '下一${_view == PlanCalendarView.week ? '周' : '月'}',
                      onPressed: () => _shift(1),
                      icon: const Icon(Icons.chevron_right),
                    ),
                    if (!narrow)
                      TextButton(
                        onPressed: () =>
                            setState(() => _selected = planDay(DateTime.now())),
                        child: const Text('今天'),
                      ),
                  ],
                ),
                SegmentedButton<PlanCalendarView>(
                  showSelectedIcon: false,
                  selected: {_view},
                  onSelectionChanged: (v) => setState(() => _view = v.first),
                  segments: const [
                    ButtonSegment(
                      value: PlanCalendarView.month,
                      label: Text('月视图'),
                    ),
                    ButtonSegment(
                      value: PlanCalendarView.week,
                      label: Text('周视图'),
                    ),
                    ButtonSegment(
                      value: PlanCalendarView.list,
                      label: Text('清单'),
                    ),
                  ],
                ),
              ],
            ),
            const SizedBox(height: 16),
            Row(
              children: [
                Expanded(
                  child: TextField(
                    controller: _search,
                    onChanged: (v) => setState(() => _query = v),
                    style: const TextStyle(fontSize: 14),
                    decoration: InputDecoration(
                      hintText: '搜索计划',
                      prefixIcon: const Icon(Icons.search, size: 20),
                      filled: true,
                      fillColor: AppPalette.of(context).surface,
                      isDense: true,
                      border: OutlineInputBorder(
                        borderRadius: BorderRadius.circular(10),
                        borderSide: BorderSide(
                          color: AppPalette.of(context).border,
                        ),
                      ),
                      enabledBorder: OutlineInputBorder(
                        borderRadius: BorderRadius.circular(10),
                        borderSide: BorderSide(
                          color: AppPalette.of(context).border,
                        ),
                      ),
                    ),
                  ),
                ),
                const SizedBox(width: 12),
                OutlinedButton.icon(
                  onPressed: () => setState(() => _filtersOpen = !_filtersOpen),
                  icon: const Icon(Icons.tune, size: 18),
                  label: Text(
                    _type != 'all' || _priority != 'all' || _showCompleted
                        ? '筛选 · 已启用'
                        : '筛选',
                  ),
                ),
                if (narrow)
                  IconButton(
                    tooltip: '今天',
                    onPressed: () =>
                        setState(() => _selected = planDay(DateTime.now())),
                    icon: const Icon(Icons.today),
                  ),
              ],
            ),
            if (_filtersOpen)
              Padding(
                padding: const EdgeInsets.only(top: 12),
                child: Material(
                  color: AppPalette.of(context).surface,
                  borderRadius: BorderRadius.circular(AppRadius.card),
                  child: Padding(
                    padding: const EdgeInsets.all(12),
                    child: Wrap(
                      spacing: 14,
                      runSpacing: 8,
                      crossAxisAlignment: WrapCrossAlignment.center,
                      children: [
                        DropdownButton<String>(
                          value: _type,
                          underline: const SizedBox.shrink(),
                          items: const [
                            DropdownMenuItem(value: 'all', child: Text('全部类型')),
                            DropdownMenuItem(
                              value: 'task',
                              child: Text('任务型计划'),
                            ),
                            DropdownMenuItem(
                              value: 'recurring',
                              child: Text('周期计划'),
                            ),
                          ],
                          onChanged: (v) => setState(() => _type = v!),
                        ),
                        DropdownButton<String>(
                          value: _priority,
                          underline: const SizedBox.shrink(),
                          items: const [
                            DropdownMenuItem(
                              value: 'all',
                              child: Text('全部优先级'),
                            ),
                            DropdownMenuItem(
                              value: 'high',
                              child: Text('高优先级'),
                            ),
                            DropdownMenuItem(
                              value: 'medium',
                              child: Text('普通优先级'),
                            ),
                            DropdownMenuItem(value: 'low', child: Text('低优先级')),
                          ],
                          onChanged: (v) => setState(() => _priority = v!),
                        ),
                        FilterChip(
                          label: const Text('显示已结束'),
                          selected: _showCompleted,
                          onSelected: (v) => setState(() => _showCompleted = v),
                        ),
                        TextButton(
                          onPressed: () => setState(() {
                            _type = 'all';
                            _priority = 'all';
                            _showCompleted = false;
                            _query = '';
                            _search.clear();
                          }),
                          child: const Text('重置'),
                        ),
                      ],
                    ),
                  ),
                ),
              ),
            const SizedBox(height: 16),
            if (_view != PlanCalendarView.list && _showDragTip)
              ListTile(
                dense: true,
                leading: const Icon(Icons.info_outline),
                title: const Text('提示：可直接拖拽未结束的计划到其他日期改期'),
                trailing: IconButton(
                  tooltip: '关闭改期提示',
                  icon: const Icon(Icons.close),
                  onPressed: () => setState(() => _showDragTip = false),
                ),
              ),
            if (_view == PlanCalendarView.month)
              _month(box)
            else if (_view == PlanCalendarView.week)
              _week(box)
            else
              _taskList(_filtered),
            const SizedBox(height: 12),
            Wrap(
              spacing: 18,
              runSpacing: 6,
              crossAxisAlignment: WrapCrossAlignment.center,
              children: [
                for (final p in ['high', 'medium', 'low'])
                  Row(
                    mainAxisSize: MainAxisSize.min,
                    children: [
                      Icon(
                        _priorityIcon(p),
                        color: _priorityColor(context, p),
                        size: 18,
                      ),
                      const SizedBox(width: 4),
                      Text(
                        _priorityName(p),
                        style: TextStyle(
                          fontSize: 13,
                          color: AppPalette.of(context).muted,
                        ),
                      ),
                    ],
                  ),
                Text(
                  '循环图标表示周期计划',
                  style: TextStyle(
                    fontSize: 13,
                    color: AppPalette.of(context).muted,
                  ),
                ),
              ],
            ),
            if (_view != PlanCalendarView.list &&
                _filtered.any((t) => planTaskDate(t) == null))
              Padding(
                padding: const EdgeInsets.only(top: 16),
                child: ExpansionTile(
                  key: const Key('plan-unscheduled'),
                  title: Text(
                    '待安排 · ${_filtered.where((t) => planTaskDate(t) == null).length}',
                  ),
                  subtitle: const Text('尚未设置日期的计划'),
                  children: [
                    _taskList(
                      _filtered.where((t) => planTaskDate(t) == null).toList(),
                    ),
                  ],
                ),
              ),
          ],
        ),
      );
    },
  );
  Widget _month(BoxConstraints box) {
    final days = planMonthDays(_selected);
    final scale = MediaQuery.textScalerOf(context).scale(14) / 14;
    final rowHeight = ((box.maxHeight - 225) / (days.length / 7)).clamp(
      116.0 * scale,
      178.0 * scale,
    );
    return LayoutBuilder(
      builder: (context, c) => _horizontalCalendar(
        c.maxWidth,
        700,
        (width) => Material(
          color: AppPalette.of(context).surface,
          borderRadius: BorderRadius.circular(AppRadius.card),
          clipBehavior: Clip.antiAlias,
          child: Column(
            children: [
              Row(
                children: [
                  for (final label in _weekdays)
                    Expanded(
                      child: Padding(
                        padding: const EdgeInsets.symmetric(vertical: 14),
                        child: Text(
                          label,
                          textAlign: TextAlign.center,
                          style: TextStyle(
                            fontSize: 14,
                            color: AppPalette.of(context).muted,
                            fontWeight: FontWeight.w600,
                          ),
                        ),
                      ),
                    ),
                ],
              ),
              GridView.builder(
                key: const Key('plan-month-grid'),
                shrinkWrap: true,
                physics: const NeverScrollableScrollPhysics(),
                itemCount: days.length,
                gridDelegate: SliverGridDelegateWithFixedCrossAxisCount(
                  crossAxisCount: 7,
                  mainAxisExtent: rowHeight,
                ),
                itemBuilder: (_, i) {
                  final day = days[i], items = _onDay(days[i]);
                  final today = samePlanDay(day, DateTime.now());
                  final maxItems = ((rowHeight - 56 * scale) / (27 * scale))
                      .floor()
                      .clamp(1, 4);
                  return _dropDay(
                    day,
                    InkWell(
                      key: ValueKey('plan-day-${_dayKey(day)}'),
                      onTap: () => _openDay(day),
                      child: Container(
                        padding: const EdgeInsets.all(8),
                        decoration: BoxDecoration(
                          color: samePlanDay(day, _selected)
                              ? AppPalette.of(context).accentSoft.withAlpha(120)
                              : day.month != _selected.month
                              ? AppPalette.of(context).canvas
                              : AppPalette.of(context).surface,
                          border: Border(
                            top: BorderSide(color: AppPalette.of(context).line),
                            right: BorderSide(
                              color: AppPalette.of(context).line,
                            ),
                          ),
                        ),
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.stretch,
                          children: [
                            Row(
                              children: [
                                Semantics(
                                  label:
                                      '${day.month}月${day.day}日${today ? '，今天' : ''}',
                                  child: Container(
                                    width: 28,
                                    height: 28,
                                    alignment: Alignment.center,
                                    decoration: BoxDecoration(
                                      color: today
                                          ? AppPalette.of(context).accent
                                          : Colors.transparent,
                                      shape: BoxShape.circle,
                                    ),
                                    child: Text(
                                      '${day.day}',
                                      style: TextStyle(
                                        fontSize: 15,
                                        color: today
                                            ? AppPalette.of(context).surface
                                            : day.month == _selected.month
                                            ? AppPalette.of(context).ink
                                            : AppPalette.of(context).muted,
                                        fontWeight: FontWeight.w700,
                                      ),
                                    ),
                                  ),
                                ),
                                const Spacer(),
                                if (items.isNotEmpty)
                                  Tooltip(
                                    message: '${items.length} 项计划',
                                    child: Text(
                                      '${items.length}',
                                      style: TextStyle(
                                        fontSize: 13,
                                        color: AppPalette.of(context).muted,
                                      ),
                                    ),
                                  ),
                              ],
                            ),
                            const SizedBox(height: 4),
                            for (final task in items.take(maxItems))
                              _eventChip(task),
                            if (items.length > maxItems)
                              Align(
                                alignment: Alignment.centerLeft,
                                child: Text(
                                  '+${items.length - maxItems} 项',
                                  style: TextStyle(
                                    fontSize: 13,
                                    color: AppPalette.of(context).accent,
                                  ),
                                ),
                              ),
                          ],
                        ),
                      ),
                    ),
                  );
                },
              ),
            ],
          ),
        ),
      ),
    );
  }

  Widget _horizontalCalendar(
    double available,
    double minWidth,
    Widget Function(double) child,
  ) {
    final width = available < minWidth ? minWidth : available;
    if (available >= minWidth) return child(width);
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Padding(
          padding: EdgeInsets.only(bottom: 8),
          child: Text(
            '左右滚动查看完整一周',
            style: TextStyle(fontSize: 13, color: AppPalette.of(context).muted),
          ),
        ),
        SingleChildScrollView(
          scrollDirection: Axis.horizontal,
          child: SizedBox(width: width, child: child(width)),
        ),
      ],
    );
  }

  Widget _week(BoxConstraints box) => LayoutBuilder(
    builder: (context, c) {
      final start = planWeekStart(_selected);
      return _horizontalCalendar(
        c.maxWidth,
        910 * (MediaQuery.textScalerOf(context).scale(14) / 14).clamp(1.0, 2.0),
        (width) => Material(
          color: AppPalette.of(context).surface,
          borderRadius: BorderRadius.circular(AppRadius.card),
          clipBehavior: Clip.antiAlias,
          child: IntrinsicHeight(
            child: Row(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                for (var i = 0; i < 7; i++)
                  Expanded(
                    child: _weekColumn(
                      DateTime(start.year, start.month, start.day + i),
                      box.maxHeight,
                    ),
                  ),
              ],
            ),
          ),
        ),
      );
    },
  );
  Widget _weekColumn(DateTime day, double height) {
    final items = _onDay(day), today = samePlanDay(day, DateTime.now());
    return _dropDay(
      day,
      Container(
        key: ValueKey('plan-week-${_dayKey(day)}'),
        constraints: BoxConstraints(
          minHeight: (height - 235).clamp(350.0, 800.0),
        ),
        decoration: BoxDecoration(
          color: today
              ? AppPalette.of(context).accentSoft.withAlpha(95)
              : AppPalette.of(context).surface,
          border: Border(right: BorderSide(color: AppPalette.of(context).line)),
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            InkWell(
              onTap: () => _openDay(day),
              child: Padding(
                padding: const EdgeInsets.all(14),
                child: Column(
                  children: [
                    Text(
                      _weekdays[day.weekday - 1],
                      style: TextStyle(
                        fontSize: 14,
                        color: today
                            ? AppPalette.of(context).accent
                            : AppPalette.of(context).muted,
                      ),
                    ),
                    const SizedBox(height: 6),
                    Text(
                      '${day.month}/${day.day}',
                      style: TextStyle(
                        fontSize: 21,
                        color: today
                            ? AppPalette.of(context).accent
                            : AppPalette.of(context).ink,
                        fontWeight: FontWeight.w700,
                      ),
                    ),
                  ],
                ),
              ),
            ),
            Divider(height: 1, color: AppPalette.of(context).line),
            if (items.isEmpty)
              Padding(
                padding: EdgeInsets.symmetric(vertical: 30),
                child: Icon(
                  Icons.event_available_outlined,
                  color: AppPalette.of(context).line,
                  size: 24,
                ),
              ),
            for (final task in items)
              Padding(
                padding: const EdgeInsets.fromLTRB(8, 8, 8, 0),
                child: _PlanDetailTarget(
                  onTap: () => _openTask(task),
                  borderRadius: BorderRadius.circular(8),
                  child: Container(
                    padding: const EdgeInsets.all(10),
                    decoration: BoxDecoration(
                      color: appPriorityBackground(
                        AppPalette.of(context),
                        planPriority(task),
                      ),
                      border: planPriority(task) == 'low'
                          ? Border.all(color: AppPalette.of(context).line)
                          : Border(
                              left: BorderSide(
                                color: _priorityColor(
                                  context,
                                  planPriority(task),
                                ),
                                width: 3,
                              ),
                            ),

                      borderRadius: BorderRadius.circular(8),
                    ),
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Row(
                          children: [
                            Text(
                              _time(planTaskDate(task)!),
                              style: TextStyle(
                                fontSize: 13,
                                color: AppPalette.of(context).muted,
                              ),
                            ),
                            const Spacer(),
                            _statusIcon(task),
                          ],
                        ),
                        const SizedBox(height: 6),
                        Text(
                          taskTitle(task),
                          style: TextStyle(
                            fontSize: 14,
                            height: 1.45,
                            color: AppPalette.of(context).ink,
                            fontWeight: FontWeight.w600,
                            decoration: taskCompleted(task)
                                ? TextDecoration.lineThrough
                                : null,
                          ),
                        ),
                        if (_recurring(task))
                          Padding(
                            padding: EdgeInsets.only(top: 6),
                            child: Tooltip(
                              message: '周期计划',
                              child: Icon(
                                Icons.repeat_rounded,
                                size: 16,
                                color: AppPalette.of(context).accent,
                              ),
                            ),
                          ),
                      ],
                    ),
                  ),
                ),
              ),
            Padding(
              padding: const EdgeInsets.all(8),
              child: IconButton(
                tooltip: '${day.month}月${day.day}日新建计划',
                onPressed: () => _create(day),
                icon: const Icon(Icons.add, size: 20),
                color: AppPalette.of(context).muted,
              ),
            ),
          ],
        ),
      ),
    );
  }

  Widget _statusIcon(JsonMap task) => Tooltip(
    message: taskStatus(task),
    child: Semantics(
      label: taskStatus(task),
      child: Icon(
        taskCompleted(task)
            ? Icons.check_circle
            : _ended(task)
            ? Icons.cancel_outlined
            : Icons.radio_button_unchecked,
        size: 16,
        color: taskCompleted(task)
            ? AppPalette.of(context).success
            : _ended(task)
            ? AppPalette.of(context).danger
            : AppPalette.of(context).muted,
      ),
    ),
  );
  Widget _eventChip(JsonMap task) {
    final priority = planPriority(task);
    final chip = Padding(
      padding: const EdgeInsets.only(bottom: 3),
      child: Tooltip(
        message:
            '${taskTitle(task)} · ${taskDue(task)} · ${_priorityName(priority)} · ${taskStatus(task)}',
        child: _PlanDetailTarget(
          onTap: () => _openTask(task),
          borderRadius: BorderRadius.circular(5),
          child: Container(
            padding: const EdgeInsets.symmetric(horizontal: 4, vertical: 3),
            decoration: BoxDecoration(
              color: appPriorityBackground(AppPalette.of(context), priority),
              borderRadius: BorderRadius.circular(AppRadius.tag),
              border: priority == 'low'
                  ? Border.all(color: AppPalette.of(context).line)
                  : null,
            ),
            child: Row(
              children: [
                Icon(
                  taskCompleted(task) ? Icons.check : _priorityIcon(priority),
                  color: _priorityColor(context, priority),
                  size: 14,
                ),
                const SizedBox(width: 3),
                Expanded(
                  child: Text(
                    taskTitle(task),
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                    style: TextStyle(
                      fontSize: 13,
                      height: 1.15,
                      color: AppPalette.of(context).ink,
                      decoration: taskCompleted(task)
                          ? TextDecoration.lineThrough
                          : null,
                    ),
                  ),
                ),
                if (_recurring(task))
                  Icon(
                    Icons.repeat_rounded,
                    size: 13,
                    color: AppPalette.of(context).accent,
                  ),
              ],
            ),
          ),
        ),
      ),
    );
    if (_ended(task) || widget.onRescheduleToDay == null) return chip;
    return Draggable<JsonMap>(
      data: task,
      feedback: Material(
        elevation: 4,
        child: Padding(
          padding: const EdgeInsets.all(8),
          child: Text(taskTitle(task)),
        ),
      ),
      child: chip,
    );
  }

  List<PopupMenuEntry<String>> _taskActions(JsonMap task) => [
    const PopupMenuItem(value: 'edit', child: Text('编辑')),
    const PopupMenuItem(value: 'postpone', child: Text('调整时间')),
    PopupMenuItem(
      value: 'reopen',
      enabled: taskCompleted(task) && widget.onReopen != null,
      child: const Text('标记未完成'),
    ),
    const PopupMenuItem(value: 'delete', child: Text('删除计划')),
  ];

  void _runTaskAction(JsonMap task, String action) {
    switch (action) {
      case 'edit':
        widget.onEdit(task);
      case 'postpone':
        widget.onPostpone(task);
      case 'reopen':
        widget.onReopen?.call(task);
      case 'delete':
        widget.onDelete(task);
    }
  }

  Future<void> _showTaskActions(JsonMap task, Offset position) async {
    final overlay =
        Overlay.of(context).context.findRenderObject()! as RenderBox;
    final point = overlay.globalToLocal(position);
    final action = await showMenu<String>(
      context: context,
      position: RelativeRect.fromSize(point & Size.zero, overlay.size),
      items: _taskActions(task),
    );
    if (mounted && action != null) _runTaskAction(task, action);
  }

  Widget _taskList(List<JsonMap> tasks, {bool dialog = false}) {
    if (tasks.isEmpty) {
      return Padding(
        padding: EdgeInsets.all(28),
        child: Text(
          '暂无匹配的计划',
          textAlign: TextAlign.center,
          style: TextStyle(fontSize: 15, color: AppPalette.of(context).muted),
        ),
      );
    }
    final quickActions = !_batchMode && !dialog;
    return Column(
      children: tasks
          .map(
            (task) => GestureDetector(
              onSecondaryTapDown: quickActions
                  ? (details) => _showTaskActions(task, details.globalPosition)
                  : null,
              child: Material(
                color: AppPalette.of(context).surface,
                child: ListTile(
                  hoverColor: AppPalette.of(context).surfaceAlt,
                  contentPadding: const EdgeInsets.symmetric(
                    horizontal: 14,
                    vertical: 6,
                  ),
                  leading: _batchMode && !dialog
                      ? _batchCheckbox(task)
                      : Row(
                          mainAxisSize: MainAxisSize.min,
                          children: [
                            if (quickActions)
                              Checkbox(
                                value: taskCompleted(task),
                                onChanged:
                                    taskCompleted(task) &&
                                        widget.onReopen == null
                                    ? null
                                    : (checked) {
                                        if (checked == true) {
                                          widget.onComplete(task);
                                        } else {
                                          widget.onReopen?.call(task);
                                        }
                                      },
                              ),
                            Tooltip(
                              message: _priorityName(planPriority(task)),
                              child: Icon(
                                _priorityIcon(planPriority(task)),
                                color: _priorityColor(
                                  context,
                                  planPriority(task),
                                ),
                              ),
                            ),
                          ],
                        ),
                  title: Text(
                    taskTitle(task),
                    style: TextStyle(
                      fontSize: 15,
                      color: AppPalette.of(context).ink,
                      fontWeight: FontWeight.w600,
                    ),
                  ),
                  subtitle: Padding(
                    padding: const EdgeInsets.only(top: 4),
                    child: Text(
                      taskDue(task),
                      style: TextStyle(
                        fontSize: 13,
                        color: AppPalette.of(context).muted,
                      ),
                    ),
                  ),
                  trailing: Row(
                    mainAxisSize: MainAxisSize.min,
                    children: [
                      if (quickActions) ...[
                        IconButton(
                          tooltip: '编辑',
                          onPressed: () => widget.onEdit(task),
                          icon: const Icon(Icons.edit_outlined),
                        ),
                        IconButton(
                          tooltip: '调整时间',
                          onPressed: () => widget.onPostpone(task),
                          icon: const Icon(Icons.schedule),
                        ),
                        PopupMenuButton<String>(
                          tooltip: '更多',
                          itemBuilder: (_) => _taskActions(task),
                          onSelected: (action) => _runTaskAction(task, action),
                        ),
                      ],
                      _statusIcon(task),
                      const SizedBox(width: 8),
                      Icon(
                        Icons.chevron_right,
                        size: 20,
                        color: AppPalette.of(context).muted,
                      ),
                    ],
                  ),
                  onTap: () {
                    if (dialog) Navigator.of(context).pop();
                    _openTask(task);
                  },
                ),
              ),
            ),
          )
          .toList(),
    );
  }

  Future<void> _openDay(DateTime day) async {
    setState(() => _selected = day);
    await showDialog<void>(
      context: context,
      builder: (c) => AlertDialog(
        title: Text(
          '${day.month} 月 ${day.day} 日 · ${_weekdays[day.weekday - 1]}',
        ),
        content: SizedBox(
          width: 560,
          child: SingleChildScrollView(
            child: _taskList(_onDay(day), dialog: true),
          ),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(c),
            child: const Text('关闭'),
          ),
          FilledButton.icon(
            onPressed: () {
              Navigator.pop(c);
              _create(day);
            },
            icon: const Icon(Icons.add),
            label: const Text('新建计划'),
          ),
        ],
      ),
    );
  }

  Future<void> _openTask(JsonMap task) async {
    void action(BuildContext c, ValueChanged<JsonMap> callback) {
      Navigator.pop(c);
      callback(task);
    }

    await showDialog<void>(
      context: context,
      builder: (c) => AlertDialog(
        title: Text(
          taskTitle(task),
          style: const TextStyle(fontSize: 20, fontWeight: FontWeight.w700),
        ),
        content: SizedBox(
          width: 540,
          child: SingleChildScrollView(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Wrap(
                  spacing: 14,
                  runSpacing: 8,
                  children: [
                    Text(taskDue(task), style: const TextStyle(fontSize: 15)),
                    Text(
                      taskStatus(task),
                      style: TextStyle(
                        fontSize: 14,
                        color: AppPalette.of(context).muted,
                      ),
                    ),
                    Text(
                      _priorityName(planPriority(task)),
                      style: const TextStyle(fontSize: 14),
                    ),
                  ],
                ),
                const SizedBox(height: 18),
                SelectableText(
                  recordDescription(task, fallback: '暂无补充说明'),
                  style: const TextStyle(fontSize: 15, height: 1.6),
                ),
                if (_recurring(task))
                  Padding(
                    padding: EdgeInsets.only(top: 16),
                    child: Text(
                      '这是当前已生成的周期计划；完成后由系统生成下一次。',
                      style: TextStyle(
                        fontSize: 13,
                        color: AppPalette.of(context).muted,
                      ),
                    ),
                  ),
                const SizedBox(height: 18),
                Wrap(
                  spacing: 8,
                  runSpacing: 8,
                  children: [
                    OutlinedButton(
                      onPressed: () => action(c, widget.onEdit),
                      child: const Text('编辑'),
                    ),
                    if (!_ended(task))
                      OutlinedButton(
                        onPressed: () => action(c, widget.onPostpone),
                        child: const Text('调整时间'),
                      ),
                    if (!_ended(task))
                      TextButton(
                        onPressed: () => action(c, widget.onFail),
                        child: const Text('记录未完成'),
                      ),
                    TextButton(
                      onPressed: () => action(c, widget.onDelete),
                      child: const Text('删除计划'),
                    ),
                  ],
                ),
              ],
            ),
          ),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(c),
            child: const Text('取消'),
          ),
          if (taskCompleted(task) && widget.onReopen != null)
            FilledButton(
              onPressed: () => action(c, widget.onReopen!),
              child: const Text('撤销完成'),
            ),
          if (!_ended(task))
            FilledButton.icon(
              onPressed: () => action(c, widget.onComplete),
              icon: const Icon(Icons.check),
              label: const Text('标记完成'),
            ),
        ],
      ),
    );
  }
}

class _PlanDetailTarget extends StatelessWidget {
  const _PlanDetailTarget({
    required this.onTap,
    required this.borderRadius,
    required this.child,
  });

  final VoidCallback onTap;
  final BorderRadius borderRadius;
  final Widget child;

  @override
  Widget build(BuildContext context) => GestureDetector(
    supportedDevices: const {PointerDeviceKind.mouse},
    onDoubleTap: onTap,
    child: InkWell(
      mouseCursor: SystemMouseCursors.click,
      onTap: onTap,
      borderRadius: borderRadius,
      child: child,
    ),
  );
}
