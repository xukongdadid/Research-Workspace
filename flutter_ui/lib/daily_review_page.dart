import 'dart:async';

import 'package:flutter/material.dart';

import 'app.dart';
import 'finance_page.dart' show financeMoney, financeSignedMoney;
import 'full_bridge_client.dart';
import 'local_dates.dart';
import 'models.dart';
import 'workflow_workbench.dart' show WorkflowForm;

String reviewDateKey(DateTime day) =>
    '${day.year}-${day.month.toString().padLeft(2, '0')}-${day.day.toString().padLeft(2, '0')}';

String localDateTimeLabel(Object? value) {
  final date = localDateTime(value);
  return date == null
      ? '未设置时间'
      : '${reviewDateKey(date)} ${date.hour.toString().padLeft(2, '0')}:${date.minute.toString().padLeft(2, '0')}';
}

String reviewStatusLabel(dynamic status) =>
    const {
      'not_started': '未开始',
      'draft': '草稿',
      'partial_completed': '待补充',
      'completed': '已完成',
      'locked': '已锁定',
      'abandoned': '已归档',
    }[status] ??
    '草稿';

class DailyReviewPage extends StatefulWidget {
  const DailyReviewPage({
    super.key,
    required this.bridge,
    this.initialDate,
    this.onChanged,
    this.onCheckIn,
    this.onGrowthGoals,
    this.onLegacyReviews,
  });
  final FullBridgeClient bridge;
  final String? initialDate;
  final VoidCallback? onChanged;
  final Future<void> Function()? onCheckIn;
  final Future<void> Function()? onGrowthGoals;
  final VoidCallback? onLegacyReviews;

  @override
  State<DailyReviewPage> createState() => DailyReviewPageState();
}

class DailyReviewPageState extends State<DailyReviewPage> {
  final _research = TextEditingController();
  final _finance = TextEditingController();
  final _summary = TextEditingController();
  final _scroll = ScrollController();
  late String _date;
  JsonMap _workspace = {};
  Map<String, _TaskReviewDraft> _tasks = {};
  Set<String> _projectIds = {};
  bool _loading = true, _saving = false, _dirty = false;
  bool _financeConfirmed = false;
  int _tab = 0, _epoch = 0, _requestRevision = 0;
  String? _error, _notice;
  JsonMap get _session => jsonMap(_workspace['session']);
  bool get _readOnly =>
      ['locked', 'abandoned'].contains(_session['main_status']);
  bool get _busy => _loading || _saving;
  bool get _editable => !_busy && !_readOnly;

  @override
  void initState() {
    super.initState();
    _date = widget.initialDate ?? reviewDateKey(DateTime.now());
    unawaited(_load());
  }

  @override
  void didUpdateWidget(covariant DailyReviewPage oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (widget.initialDate != oldWidget.initialDate &&
        widget.initialDate != null &&
        widget.initialDate != _date) {
      // The shell calls confirmLeave before changing the requested date.
      _date = widget.initialDate!;
      unawaited(_load());
    }
  }

  @override
  void dispose() {
    _research.dispose();
    _finance.dispose();
    _summary.dispose();
    _scroll.dispose();
    super.dispose();
  }

  void _changed() {
    setState(() {
      _dirty = true;
      _notice = null;
    });
  }

  void _apply(JsonMap value) {
    if (jsonText(value['review_id']).isEmpty || value['session'] is! Map) {
      throw StateError('后端未返回完整每日复盘，请重启应用后重试。');
    }
    _workspace = value;
    _research.text = jsonText(value['research_note']);
    _finance.text = jsonText(value['finance_note']);
    _summary.text = jsonText(_session['summary_markdown']);
    _projectIds = (value['research_project_ids'] as List? ?? [])
        .map((id) => '$id')
        .toSet();
    _financeConfirmed = _session['finance_section_status'] == 'completed';
    _tasks = {
      for (final item in jsonMaps(value['task_items']))
        jsonText(item['id']): _TaskReviewDraft(item),
    };
    _dirty = false;
    _epoch++;
  }

  Future<void> refresh() async {
    if (await confirmLeave() && mounted) await _load();
  }

  Future<void> _load() async {
    final revision = ++_requestRevision;
    setState(() {
      _loading = true;
      _error = null;
      _notice = null;
    });
    try {
      final value = await widget.bridge.request('daily_review_snapshot', {
        'review_date': _date,
      });
      if (!mounted || revision != _requestRevision) return;
      setState(() => _apply(value));
    } catch (error) {
      if (mounted && revision == _requestRevision) {
        setState(() => _error = '$error');
      }
    } finally {
      if (mounted && revision == _requestRevision) {
        setState(() => _loading = false);
      }
    }
  }

  Future<bool> saveCurrent() => _save();

  Future<bool> _save({bool complete = false}) async {
    if (!_editable || _workspace.isEmpty) return false;
    setState(() {
      _saving = true;
      _error = null;
      _notice = null;
    });
    try {
      final value = await widget.bridge.request('daily_review_save', {
        'review_date': _date,
        'expected_version': _session['version'],
        'task_decisions': [
          for (final draft in _tasks.values)
            if (!draft.deleted) draft.values(),
        ],
        'research_note': _research.text,
        'research_project_ids': _projectIds.toList(),
        'finance_note': _finance.text,
        'finance_confirmed': _financeConfirmed,
        'summary': _summary.text,
        'complete': complete,
      });
      if (!mounted) return false;
      setState(() {
        _apply(value);
        _notice = complete && _session['main_status'] != 'completed'
            ? '内容已保存并同步，尚有待补充项目，请根据下方提示完成复盘。'
            : complete
            ? '每日复盘已完成，内容与各模块保持同步。'
            : '已保存并同步，可继续补充本日复盘。';
      });
      widget.onChanged?.call();
      return true;
    } catch (error) {
      if (mounted) setState(() => _error = '保存未成功，已保留本次编辑。\n$error');
      return false;
    } finally {
      if (mounted) setState(() => _saving = false);
    }
  }

  /// Used by the shell as well as date/history/source navigation.
  Future<bool> confirmLeave() async {
    if (_saving) return false;
    if (!_dirty) return true;
    final choice = await showDialog<String>(
      context: context,
      builder: (c) => AlertDialog(
        title: const Text('还有未保存的复盘'),
        content: const Text('保存并同步后再离开，或放弃本次未保存的编辑。'),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(c),
            child: const Text('继续编辑'),
          ),
          TextButton(
            onPressed: () => Navigator.pop(c, 'discard'),
            child: const Text('不保存离开'),
          ),
          FilledButton(
            onPressed: () => Navigator.pop(c, 'save'),
            child: const Text('保存并同步'),
          ),
        ],
      ),
    );
    if (!mounted) return false;
    if (choice == 'save') return _save();
    if (choice == 'discard') {
      setState(() => _apply(_workspace));
      return true;
    }
    return false;
  }

  Future<void> _changeDate(String date) async {
    if (_busy || date == _date || !await confirmLeave() || !mounted) return;
    setState(() {
      _date = date;
      _workspace = {};
    });
    await _load();
    if (_scroll.hasClients) _scroll.jumpTo(0);
  }

  Future<void> _pickDate() async {
    final picked = await showDatePicker(
      context: context,
      initialDate: DateTime.parse(_date),
      firstDate: DateTime(2000),
      lastDate: DateTime.now(),
    );
    if (picked != null) await _changeDate(reviewDateKey(picked));
  }

  Future<void> _history() async {
    final rows = jsonMaps(_workspace['history']);
    final selected = await showDialog<String>(
      context: context,
      builder: (c) => AlertDialog(
        title: const Text('历史每日复盘'),
        content: SizedBox(
          width: 560,
          height: 420,
          child: rows.isEmpty
              ? const Center(child: Text('还没有历史复盘'))
              : ListView.builder(
                  itemCount: rows.length,
                  itemBuilder: (_, i) => ListTile(
                    leading: Icon(
                      Icons.event_note_rounded,
                      color: AppPalette.of(context).accent,
                    ),
                    title: Text(jsonText(rows[i]['review_date'])),
                    subtitle: Text(reviewStatusLabel(rows[i]['main_status'])),
                    trailing: const Icon(Icons.chevron_right),
                    onTap: () =>
                        Navigator.pop(c, jsonText(rows[i]['review_date'])),
                  ),
                ),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(c),
            child: const Text('关闭'),
          ),
        ],
      ),
    );
    if (selected != null && mounted) await _changeDate(selected);
  }

  Future<void> _unlock() async {
    final reason = TextEditingController();
    final value = await showDialog<String>(
      context: context,
      builder: (c) => AlertDialog(
        title: const Text('恢复编辑每日复盘'),
        content: TextField(
          controller: reason,
          autofocus: true,
          decoration: const InputDecoration(labelText: '恢复编辑的原因'),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(c),
            child: const Text('取消'),
          ),
          FilledButton(
            onPressed: () {
              if (reason.text.trim().isNotEmpty) {
                Navigator.pop(c, reason.text.trim());
              }
            },
            child: const Text('恢复编辑'),
          ),
        ],
      ),
    );
    // The dialog's text field may still be leaving the tree this frame.
    WidgetsBinding.instance.addPostFrameCallback((_) => reason.dispose());
    if (value == null || !mounted) return;
    setState(() {
      _saving = true;
      _error = null;
    });
    try {
      final result = await widget.bridge.request('daily_review_unlock', {
        'review_date': _date,
        'reason': value,
      });
      if (mounted) setState(() => _apply(result));
    } catch (error) {
      if (mounted) setState(() => _error = '$error');
    } finally {
      if (mounted) setState(() => _saving = false);
    }
  }

  Future<void> _recordTransaction() async {
    if (!await confirmLeave() || !mounted) return;
    setState(() {
      _saving = true;
      _error = null;
    });
    try {
      final snapshot = await widget.bridge.request('workflow_snapshot', {
        'section': 'finance',
      });
      if (!mounted) return;
      final operations = jsonMaps(jsonMap(snapshot['definition'])['actions'])
          .where(
            (a) => [
              'record_income',
              'record_cash_expense',
              'record_credit_expense',
            ].contains(a['key']),
          )
          .toList();
      if (operations.isEmpty) throw StateError('未找到记账表单，请重启应用后重试。');
      final operation = await showDialog<JsonMap>(
        context: context,
        builder: (c) => SimpleDialog(
          title: const Text('新增正式流水'),
          children: [
            for (final action in operations)
              SimpleDialogOption(
                onPressed: () => Navigator.pop(c, action),
                child: Padding(
                  padding: const EdgeInsets.all(10),
                  child: Text(
                    jsonText(action['label'], jsonText(action['title'])),
                  ),
                ),
              ),
          ],
        ),
      );
      if (!mounted || operation == null) return;
      final saved = await showDialog<bool>(
        context: context,
        barrierDismissible: false,
        builder: (_) => WorkflowForm(
          bridge: widget.bridge,
          operation: operation,
          data: jsonMap(snapshot['data']),
          record: {
            'occurred_at': DateTime.parse(
              '${_date}T12:00:00',
            ).toUtc().toIso8601String(),
          },
        ),
      );
      if (saved == true && mounted) {
        widget.onChanged?.call();
        await _load();
      }
    } catch (error) {
      if (mounted) setState(() => _error = '$error');
    } finally {
      if (mounted) setState(() => _saving = false);
    }
  }

  @override
  Widget build(BuildContext context) => LayoutBuilder(
    builder: (context, constraints) {
      final compact = constraints.maxWidth < 840;
      return Padding(
        padding: EdgeInsets.fromLTRB(
          compact ? 18 : 28,
          24,
          compact ? 18 : 28,
          14,
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Wrap(
              alignment: WrapAlignment.spaceBetween,
              runSpacing: 12,
              crossAxisAlignment: WrapCrossAlignment.center,
              children: [
                Text(
                  '每日复盘',
                  style: TextStyle(
                    fontSize: 28,
                    fontWeight: FontWeight.w700,
                    color: AppPalette.of(context).ink,
                  ),
                ),
                Wrap(
                  spacing: 6,
                  crossAxisAlignment: WrapCrossAlignment.center,
                  children: [
                    IconButton(
                      tooltip: '前一天',
                      onPressed: _busy
                          ? null
                          : () => _changeDate(
                              reviewDateKey(
                                DateTime.parse(
                                  _date,
                                ).subtract(const Duration(days: 1)),
                              ),
                            ),
                      icon: const Icon(Icons.chevron_left),
                    ),
                    TextButton.icon(
                      onPressed: _busy ? null : _pickDate,
                      icon: const Icon(Icons.calendar_today_outlined, size: 19),
                      label: Text(
                        _date,
                        style: const TextStyle(
                          fontSize: 17,
                          fontWeight: FontWeight.w700,
                        ),
                      ),
                    ),
                    IconButton(
                      tooltip: '后一天',
                      onPressed: _busy || _date == reviewDateKey(DateTime.now())
                          ? null
                          : () => _changeDate(
                              reviewDateKey(
                                DateTime.parse(
                                  _date,
                                ).add(const Duration(days: 1)),
                              ),
                            ),
                      icon: const Icon(Icons.chevron_right),
                    ),
                    OutlinedButton(
                      onPressed: _busy
                          ? null
                          : () => _changeDate(reviewDateKey(DateTime.now())),
                      child: const Text('今天'),
                    ),
                    IconButton(
                      tooltip: '历史复盘',
                      onPressed: _busy ? null : _history,
                      icon: const Icon(Icons.history),
                    ),
                    IconButton(
                      tooltip: '刷新复盘与源数据',
                      onPressed: _busy
                          ? null
                          : () async {
                              if (await confirmLeave() && mounted) {
                                await _load();
                              }
                            },
                      icon: const Icon(Icons.refresh),
                    ),
                    PopupMenuButton<String>(
                      enabled: !_busy,
                      tooltip: '更多',
                      onSelected: (value) async {
                        if (value == 'state') {
                          await widget.onCheckIn?.call();
                          if (mounted && !_dirty) await _load();
                        } else if (value == 'goals') {
                          await widget.onGrowthGoals?.call();
                        } else if (await confirmLeave() && mounted) {
                          widget.onLegacyReviews?.call();
                        }
                      },
                      itemBuilder: (_) => const [
                        PopupMenuItem(value: 'state', child: Text('今日状态')),
                        PopupMenuItem(value: 'goals', child: Text('成长目标')),
                        PopupMenuItem(value: 'legacy', child: Text('周/月复盘归档')),
                      ],
                    ),
                  ],
                ),
              ],
            ),
            const SizedBox(height: 10),
            Wrap(
              spacing: 12,
              runSpacing: 8,
              crossAxisAlignment: WrapCrossAlignment.center,
              children: [
                _badge(
                  reviewStatusLabel(_session['main_status']),
                  _session['main_status'] == 'completed'
                      ? AppPalette.of(context).success
                      : AppPalette.of(context).accent,
                ),
                Text(
                  _dirty ? '有未保存的编辑' : '科研、账目与计划使用同一份复盘记录',
                  style: TextStyle(
                    fontSize: 14,
                    color: _dirty
                        ? AppPalette.of(context).warning
                        : AppPalette.of(context).muted,
                  ),
                ),
                if (_readOnly)
                  TextButton(
                    onPressed: _busy ? null : _unlock,
                    child: const Text('恢复编辑'),
                  ),
              ],
            ),
            const SizedBox(height: 18),
            SingleChildScrollView(
              scrollDirection: Axis.horizontal,
              child: SegmentedButton<int>(
                showSelectedIcon: false,
                segments: const [
                  ButtonSegment(
                    value: 0,
                    icon: Icon(Icons.science_outlined),
                    label: Text('科研复盘'),
                  ),
                  ButtonSegment(
                    value: 1,
                    icon: Icon(Icons.account_balance_wallet_outlined),
                    label: Text('记账复盘'),
                  ),
                  ButtonSegment(
                    value: 2,
                    icon: Icon(Icons.edit_note_rounded),
                    label: Text('自己总结'),
                  ),
                  ButtonSegment(
                    value: 3,
                    icon: Icon(Icons.repeat_rounded),
                    label: Text('周期计划复盘'),
                  ),
                ],
                selected: {_tab},
                onSelectionChanged: (values) {
                  setState(() => _tab = values.first);
                  if (_scroll.hasClients) _scroll.jumpTo(0);
                },
              ),
            ),
            const SizedBox(height: 16),
            Expanded(
              child: _loading
                  ? const Center(child: CircularProgressIndicator())
                  : SingleChildScrollView(
                      controller: _scroll,
                      key: const Key('daily-review-scroll'),
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.stretch,
                        children: [
                          if (_error != null) _message(_error!, error: true),
                          if (_notice != null) _message(_notice!),
                          if (_workspace.isNotEmpty) ...[
                            if (_tab == 0) _researchSection(),
                            if (_tab == 1) _financeSection(),
                            if (_tab == 2) _summarySection(),
                            if (_tab == 3) _taskSection(recurring: true),
                          ] else if (_error != null)
                            TextButton(
                              onPressed: _load,
                              child: const Text('重试加载'),
                            ),
                          const SizedBox(height: 18),
                        ],
                      ),
                    ),
            ),
            if (_workspace.isNotEmpty) ...[
              const Divider(height: 20),
              Wrap(
                alignment: WrapAlignment.spaceBetween,
                runSpacing: 10,
                spacing: 12,
                crossAxisAlignment: WrapCrossAlignment.center,
                children: [
                  Text(
                    _saving
                        ? '正在保存并同步…'
                        : _readOnly
                        ? '历史记录只读，恢复编辑需要填写原因'
                        : _missingLabel(),
                    style: TextStyle(
                      fontSize: 13,
                      color: AppPalette.of(context).muted,
                    ),
                  ),
                  Wrap(
                    spacing: 10,
                    runSpacing: 8,
                    children: [
                      OutlinedButton.icon(
                        key: const Key('daily-review-save'),
                        onPressed: _editable ? () => _save() : null,
                        icon: const Icon(Icons.save_outlined),
                        label: const Text('保存并同步'),
                      ),
                      FilledButton.icon(
                        key: const Key('daily-review-complete'),
                        onPressed: _editable
                            ? () => _save(complete: true)
                            : null,
                        icon: const Icon(Icons.done_all),
                        label: const Text('完成复盘'),
                      ),
                    ],
                  ),
                ],
              ),
            ],
          ],
        ),
      );
    },
  );

  String _missingLabel() {
    final required = _tasks.values
        .where((t) => t.item['group_type'] == 'due_today' && !t.deleted)
        .toList();
    final unreviewed = required.where((t) => t.result == null).length;
    final parts = <String>[
      if (unreviewed > 0) '$unreviewed 项到期计划待复盘',
      if (!_financeConfirmed) '账目待核对',
      if (_summary.text.trim().isEmpty) '总结待填写',
    ];
    return parts.isEmpty ? '必填项目已填写，可完成复盘' : parts.join(' · ');
  }

  Widget _researchSection() => Column(
    crossAxisAlignment: CrossAxisAlignment.stretch,
    children: [
      _card('科研进展与问题', Icons.science_outlined, [
        Text(
          '记录今天的推进、证据与阻碍；保存后可在科研进展中查看。',
          style: TextStyle(fontSize: 14, color: AppPalette.of(context).muted),
        ),
        const SizedBox(height: 14),
        TextField(
          key: const Key('review-research-note'),
          controller: _research,
          enabled: _editable,
          minLines: 4,
          maxLines: 12,
          onChanged: (_) => _changed(),
          style: const TextStyle(fontSize: 16, height: 1.55),
          decoration: const InputDecoration(
            hintText: '今天推进了什么？有什么证据、问题和下一步？',
            border: OutlineInputBorder(),
          ),
        ),
        const SizedBox(height: 14),
        Text(
          '关联科研项目（可多选；不选则作为通用科研复盘）',
          style: TextStyle(fontSize: 14, color: AppPalette.of(context).muted),
        ),
        const SizedBox(height: 8),
        Wrap(
          spacing: 8,
          runSpacing: 8,
          children: [
            for (final project in jsonMaps(_workspace['projects']))
              FilterChip(
                label: Text(
                  jsonText(project['title'], jsonText(project['name'])),
                ),
                selected: _projectIds.contains(jsonText(project['id'])),
                onSelected: !_editable
                    ? null
                    : (selected) {
                        setState(() {
                          final id = jsonText(project['id']);
                          selected
                              ? _projectIds.add(id)
                              : _projectIds.remove(id);
                        });
                        _changed();
                      },
              ),
          ],
        ),
      ]),
      const SizedBox(height: 18),
      _taskSection(recurring: false),
    ],
  );

  Widget _taskSection({required bool recurring}) {
    final items = _tasks.values.where((t) => t.recurring == recurring).toList();
    final current = items
        .where((t) => t.item['group_type'] != 'other_in_progress')
        .toList();
    final other = items
        .where((t) => t.item['group_type'] == 'other_in_progress')
        .toList();
    final complete = current
        .where((t) => t.result == 'completed' && !t.deleted)
        .length;
    return _card(
      recurring ? '周期计划完成情况' : '当日任务复盘',
      recurring ? Icons.repeat_rounded : Icons.checklist_rounded,
      [
        Text(
          recurring
              ? '只复盘真实生成的周期实例；完成后同步计划状态，并按原规则生成下一次任务。'
              : '到期任务需确认结果；选择结果后点击“保存并同步”写回计划。',
          style: TextStyle(fontSize: 14, color: AppPalette.of(context).muted),
        ),
        const SizedBox(height: 12),
        Wrap(
          spacing: 10,
          runSpacing: 8,
          children: [
            _badge(
              '当日 ${current.where((t) => !t.deleted).length} 项',
              AppPalette.of(context).accent,
            ),
            _badge('完成 $complete 项', AppPalette.of(context).success),
          ],
        ),
        const SizedBox(height: 14),
        if (current.isEmpty)
          Padding(
            padding: const EdgeInsets.all(18),
            child: Text(
              recurring ? '本日没有到期或完成的周期计划' : '本日没有到期或完成的普通任务',
              style: TextStyle(
                fontSize: 15,
                color: AppPalette.of(context).muted,
              ),
            ),
          ),
        for (final item in current) _taskCard(item),
        if (other.isNotEmpty)
          ExpansionTile(
            tilePadding: EdgeInsets.zero,
            title: Text(
              '其他进行中计划 · ${other.length}',
              style: const TextStyle(fontSize: 15),
            ),
            subtitle: const Text('按需补充，不作为本日必填项'),
            children: [for (final item in other) _taskCard(item)],
          ),
      ],
    );
  }

  Widget _taskCard(_TaskReviewDraft draft) => Container(
    key: ValueKey('review-task-${draft.id}'),
    margin: const EdgeInsets.only(bottom: 12),
    padding: const EdgeInsets.all(16),
    decoration: BoxDecoration(
      color: AppPalette.of(context).canvas,
      borderRadius: BorderRadius.circular(12),
      border: Border.all(color: AppPalette.of(context).line),
    ),
    child: Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Text(
          jsonText(draft.item['source_title']),
          style: TextStyle(
            fontSize: 16,
            fontWeight: FontWeight.w700,
            color: AppPalette.of(context).ink,
          ),
        ),
        const SizedBox(height: 6),
        Text(
          draft.deleted
              ? '源任务已删除，保留复盘历史，不再同步'
              : '截止 ${localDateTimeLabel(draft.item['source_due_at'])}${draft.item['sync_applied'] == 1 ? ' · 已同步' : ''}',
          style: TextStyle(fontSize: 13, color: AppPalette.of(context).muted),
        ),
        const SizedBox(height: 12),
        Wrap(
          spacing: 12,
          runSpacing: 12,
          children: [
            SizedBox(
              width: 200,
              child: DropdownButtonFormField<String>(
                key: ValueKey('review-result-${draft.id}-$_epoch'),
                initialValue: draft.result ?? '',
                decoration: const InputDecoration(
                  labelText: '完成情况',
                  border: OutlineInputBorder(),
                ),
                items: const [
                  DropdownMenuItem(value: '', child: Text('未复盘')),
                  DropdownMenuItem(value: 'completed', child: Text('已完成')),
                  DropdownMenuItem(value: 'incomplete', child: Text('未完成')),
                ],
                onChanged: !_editable || draft.deleted
                    ? null
                    : (value) {
                        setState(() {
                          draft.result = value == '' ? null : value;
                          if (draft.result != 'incomplete') {
                            draft.followup = null;
                            draft.due = null;
                          } else {
                            draft.followup ??= 'keep_plan';
                          }
                        });
                        _changed();
                      },
              ),
            ),
            if (draft.result == 'incomplete')
              SizedBox(
                width: 220,
                child: DropdownButtonFormField<String>(
                  key: ValueKey('review-followup-${draft.id}-$_epoch'),
                  initialValue: draft.followup ?? 'keep_plan',
                  decoration: const InputDecoration(
                    labelText: '后续处理',
                    border: OutlineInputBorder(),
                  ),
                  items: [
                    const DropdownMenuItem(
                      value: 'keep_plan',
                      child: Text('保留原计划'),
                    ),
                    const DropdownMenuItem(
                      value: 'postpone',
                      child: Text('调整截止时间'),
                    ),
                    // Old desktop reviews may contain a cancelled decision.
                    // Display it faithfully without offering new cancellations.
                    if (draft.followup == 'cancel')
                      const DropdownMenuItem(
                        value: 'cancel',
                        enabled: false,
                        child: Text('已取消（历史记录）'),
                      ),
                  ],
                  onChanged: !_editable || draft.deleted
                      ? null
                      : (value) {
                          setState(() => draft.followup = value);
                          _changed();
                        },
                ),
              ),
            if (draft.result == 'incomplete' && draft.followup == 'postpone')
              OutlinedButton.icon(
                onPressed: !_editable || draft.deleted
                    ? null
                    : () async {
                        final date = await showDatePicker(
                          context: context,
                          initialDate: DateTime.now(),
                          firstDate: DateTime(2000),
                          lastDate: DateTime(2100),
                        );
                        if (date == null || !mounted) return;
                        final time = await showTimePicker(
                          context: context,
                          initialTime: const TimeOfDay(hour: 18, minute: 0),
                        );
                        if (time == null || !mounted) return;
                        setState(
                          () => draft.due = DateTime(
                            date.year,
                            date.month,
                            date.day,
                            time.hour,
                            time.minute,
                          ).toUtc().toIso8601String(),
                        );
                        _changed();
                      },
                icon: const Icon(Icons.event_outlined),
                label: Text(
                  draft.due == null
                      ? '选择新的截止时间'
                      : localDateTimeLabel(draft.due),
                ),
              ),
          ],
        ),
        const SizedBox(height: 12),
        TextFormField(
          key: ValueKey('review-task-note-${draft.id}-$_epoch'),
          initialValue: draft.note,
          enabled: _editable && !draft.deleted,
          minLines: 2,
          maxLines: 6,
          style: const TextStyle(fontSize: 15, height: 1.5),
          decoration: InputDecoration(
            labelText: draft.result == 'incomplete'
                ? '未完成原因与下一步（必填）'
                : '完成证据、收获或备注',
            border: const OutlineInputBorder(),
          ),
          onChanged: (value) {
            draft.note = value;
            _changed();
          },
        ),
      ],
    ),
  );

  Widget _financeSection() {
    final rows = jsonMaps(_workspace['finance_items']);
    // Integer cents throughout. Internal transfers/repayments are not expenses.
    int income = 0, expense = 0;
    for (final row in rows) {
      if (row['source_deleted'] == 1) continue;
      final cents = int.tryParse('${row['amount_cents']}') ?? 0;
      if (row['transaction_type'] == 'income') income += cents;
      if ([
        'cash_expense',
        'credit_expense',
      ].contains(row['transaction_type'])) {
        expense += cents;
      }
    }
    return _card('当日账目核对', Icons.account_balance_wallet_outlined, [
      Wrap(
        spacing: 16,
        runSpacing: 10,
        children: [
          _badge('收入 ${financeSignedMoney(income, income: true)}', AppPalette.of(context).financeIncome),
          _badge('支出 ${financeSignedMoney(expense, income: false)}', AppPalette.of(context).financeExpense),
          _badge(
            '结余 ${financeMoney(income - expense)}',
            AppPalette.of(context).accent,
          ),
          OutlinedButton.icon(
            onPressed: _editable ? _recordTransaction : null,
            icon: const Icon(Icons.add),
            label: const Text('记一笔'),
          ),
        ],
      ),
      const SizedBox(height: 12),
      Text(
        '直接读取正式账本，转账、还款不算支出；复盘不会重复记账。',
        style: TextStyle(fontSize: 14, color: AppPalette.of(context).muted),
      ),
      const SizedBox(height: 14),
      if (rows.isEmpty)
        const Padding(
          padding: EdgeInsets.all(20),
          child: Text('本日暂无正式流水，也可以确认核对完成。'),
        ),
      for (final row in rows)
        ListTile(
          contentPadding: EdgeInsets.zero,
          leading: Icon(
            row['transaction_type'] == 'income'
                ? Icons.south_west
                : Icons.north_east,
            color: row['transaction_type'] == 'income'
                ? AppPalette.of(context).success
                : AppPalette.of(context).muted,
          ),
          title: Text(
            jsonText(
              jsonMap(row['source_snapshot'])['description'],
              jsonText(row['category_name'], '未分类'),
            ),
            style: const TextStyle(fontSize: 15),
          ),
          subtitle: Text(
            '${localDateTimeLabel(row['occurred_at'])} · ${jsonText(jsonMap(row['source_snapshot'])['account_name'], '账户')}${row['source_deleted'] == 1 ? ' · 已删除，不计入合计' : ''}',
          ),
          trailing: Text(
            financeMoney(int.tryParse('${row['amount_cents']}') ?? 0),
            style: const TextStyle(fontSize: 15, fontWeight: FontWeight.w600),
          ),
        ),
      const SizedBox(height: 12),
      CheckboxListTile(
        key: const Key('review-finance-confirmed'),
        contentPadding: EdgeInsets.zero,
        title: const Text('已核对当日账目', style: TextStyle(fontSize: 16)),
        subtitle: const Text('账目新增或修改后需要重新核对'),
        value: _financeConfirmed,
        onChanged: !_editable
            ? null
            : (value) {
                setState(() => _financeConfirmed = value ?? false);
                _changed();
              },
      ),
      const SizedBox(height: 14),
      TextField(
        key: const Key('review-finance-note'),
        controller: _finance,
        enabled: _editable,
        minLines: 4,
        maxLines: 10,
        style: const TextStyle(fontSize: 16, height: 1.55),
        onChanged: (_) => _changed(),
        decoration: const InputDecoration(
          labelText: '记账复盘',
          hintText: '今天的支出是否符合预期？有哪些需调整或跟进的事项？',
          border: OutlineInputBorder(),
        ),
      ),
    ]);
  }

  Widget _summarySection() => _card('自己总结', Icons.edit_note_rounded, [
    Text(
      '保留自己的判断：今天的收获、情绪、问题，以及明天最重要的一件事。支持 Markdown，保存后同步到首页每日复盘卡片。',
      style: TextStyle(fontSize: 14, color: AppPalette.of(context).muted),
    ),
    const SizedBox(height: 16),
    TextField(
      key: const Key('review-summary'),
      controller: _summary,
      enabled: _editable,
      minLines: 10,
      maxLines: 24,
      style: const TextStyle(fontSize: 16, height: 1.65),
      decoration: const InputDecoration(
        hintText: '写下今天对你有价值的内容…',
        border: OutlineInputBorder(),
      ),
      onChanged: (_) => _changed(),
    ),
  ]);

  Widget _card(String title, IconData icon, List<Widget> children) => Material(
    color: AppPalette.of(context).surface,
    shape: RoundedRectangleBorder(
      borderRadius: BorderRadius.circular(16),
      side: BorderSide(color: AppPalette.of(context).line),
    ),
    child: Padding(
      padding: const EdgeInsets.all(20),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Row(
            children: [
              Icon(icon, color: AppPalette.of(context).accent),
              const SizedBox(width: 10),
              Expanded(
                child: Text(
                  title,
                  style: TextStyle(
                    fontSize: 19,
                    fontWeight: FontWeight.w700,
                    color: AppPalette.of(context).ink,
                  ),
                ),
              ),
            ],
          ),
          const SizedBox(height: 18),
          ...children,
        ],
      ),
    ),
  );

  Widget _badge(String label, Color color) => Container(
    padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 7),
    decoration: BoxDecoration(
      color: color.withValues(alpha: .09),
      borderRadius: BorderRadius.circular(9),
    ),
    child: Text(
      label,
      style: TextStyle(color: color, fontSize: 14, fontWeight: FontWeight.w600),
    ),
  );

  Widget _message(String text, {bool error = false}) => Padding(
    padding: const EdgeInsets.only(bottom: 16),
    child: Semantics(
      liveRegion: true,
      child: Container(
        padding: const EdgeInsets.all(14),
        decoration: BoxDecoration(
          color: error
              ? AppPalette.of(context).dangerSoft
              : AppPalette.of(context).accentSoft,
          borderRadius: BorderRadius.circular(12),
        ),
        child: Text(
          text,
          style: TextStyle(
            fontSize: 14,
            color: error
                ? AppPalette.of(context).danger
                : AppPalette.of(context).accent,
            height: 1.5,
          ),
        ),
      ),
    ),
  );
}

class _TaskReviewDraft {
  _TaskReviewDraft(this.item)
    : result = ['completed', 'incomplete'].contains(item['review_result'])
          ? item['review_result'] as String
          : null,
      note = jsonText(item['note']),
      followup = item['followup_action'] as String?,
      due = item['followup_due_at'] as String?;
  final JsonMap item;
  String? result, followup, due;
  String note;
  String get id => jsonText(item['id']);
  bool get deleted => item['source_deleted'] == 1;
  bool get recurring =>
      item['is_recurring'] == true ||
      jsonMap(item['source_snapshot'])['recurrence_rule_id'] != null;
  JsonMap values() => {
    'id': id,
    'source_version': item['source_version'],
    'review_result': result,
    'note': note,
    'followup_action': result == 'incomplete'
        ? (followup ?? 'keep_plan')
        : null,
    'followup_due_at': result == 'incomplete' && followup == 'postpone'
        ? due
        : null,
  };
}
