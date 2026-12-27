import 'package:flutter/services.dart';
import 'dart:async';
import 'package:flutter/material.dart';
import 'app.dart';
import 'models.dart';
import 'local_dates.dart';
import 'full_bridge_client.dart';

const workspaceLabels = <String, String>{
  'finance': '个人财务',
  'research_finance': '课题组财务',
  'calendar': '日历事件',
  'literature': '文献库',
  'research': '科研关联',
  'papers': '论文流程',
  'advisor': '导师闭环',
  'growth': '日周月复盘',
  'tasks': '计划规则与周期',
  'data': '数据管理',
  'notifications': '提醒服务',
};

class WorkflowWorkbench extends StatefulWidget {
  const WorkflowWorkbench({
    super.key,
    required this.bridge,
    required this.section,
    required this.onSelect,
    required this.onOpenLiterature,
    this.focusId,
  });
  final FullBridgeClient bridge;
  final String section;
  final String? focusId;
  final ValueChanged<String> onSelect;
  final ValueChanged<String> onOpenLiterature;
  @override
  State<WorkflowWorkbench> createState() => _WorkflowWorkbenchState();
}

class _WorkflowWorkbenchState extends State<WorkflowWorkbench> {
  JsonMap _snapshot = {};
  String? _error;
  bool _loading = true;
  int _revision = 0;
  String _table = '';
  String _query = '';
  @override
  void initState() {
    super.initState();
    unawaited(_load());
  }

  @override
  void didUpdateWidget(covariant WorkflowWorkbench old) {
    super.didUpdateWidget(old);
    if (old.section != widget.section || old.focusId != widget.focusId) {
      _table = '';
      _query = '';
      unawaited(_load());
    }
  }

  Future<void> _load() async {
    final revision = ++_revision;
    setState(() {
      _loading = true;
      _error = null;
    });
    try {
      final result = await widget.bridge.request('workflow_snapshot', {
        'section': widget.section,
      });
      if (!mounted || revision != _revision) return;
      setState(() {
        _snapshot = result;
        if (widget.focusId != null && _table.isEmpty) {
          final resultData = jsonMap(result['data']);
          for (final tab in jsonMaps(jsonMap(result['definition'])['tables'])) {
            if (jsonMaps(
              resultData[tab['key']],
            ).any((r) => r['id'] == widget.focusId)) {
              _table = jsonText(tab['key']);
              break;
            }
          }
        }
        _loading = false;
      });
    } catch (e) {
      if (mounted && revision == _revision) {
        setState(() {
          _error = '$e';
          _loading = false;
        });
      }
    }
  }

  Future<void> _operate(JsonMap operation, [JsonMap? record]) async {
    final result = await showDialog<bool>(
      context: context,
      barrierDismissible: false,
      builder: (_) => WorkflowForm(
        bridge: widget.bridge,
        operation: operation,
        data: jsonMap(_snapshot['data']),
        record: record,
      ),
    );
    if (result == true && mounted) await _load();
  }

  @override
  Widget build(BuildContext context) {
    final definition = jsonMap(_snapshot['definition']);
    final tables = jsonMaps(definition['tables']);
    final activeTable =
        tables.where((t) => t['key'] == _table).firstOrNull ??
        tables.firstOrNull ??
        {};
    final data = jsonMap(_snapshot['data']);
    final records = jsonMaps(data[activeTable['key']]);
    final visible = records
        .where(
          (row) => row.values.any(
            (v) => '$v'.toLowerCase().contains(_query.toLowerCase()),
          ),
        )
        .toList();
    if (widget.focusId != null) {
      visible.sort(
        (a, b) => (a['id'] == widget.focusId ? 0 : 1).compareTo(
          b['id'] == widget.focusId ? 0 : 1,
        ),
      );
    }
    final actions = jsonMaps(definition['actions']);
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        if (_loading)
          const Expanded(child: Center(child: CircularProgressIndicator()))
        else if (_error != null)
          Expanded(
            child: Center(
              child: Column(
                mainAxisSize: MainAxisSize.min,
                children: [
                  Padding(
                    padding: const EdgeInsets.all(24),
                    child: Text(_error!),
                  ),
                  FilledButton(onPressed: _load, child: const Text('重新加载')),
                ],
              ),
            ),
          )
        else
          Expanded(
            child: ListView(
              padding: const EdgeInsets.fromLTRB(24, 16, 24, 28),
              children: [
                Row(
                  children: [
                    Expanded(
                      child: Text(
                        jsonText(definition['label']),
                        style: TextStyle(
                          fontSize: 24,
                          fontWeight: FontWeight.w700,
                          color: AppPalette.of(context).ink,
                        ),
                      ),
                    ),
                    IconButton(
                      onPressed: _load,
                      tooltip: '刷新数据',
                      icon: const Icon(Icons.refresh),
                    ),
                  ],
                ),
                const SizedBox(height: 6),
                Text(
                  jsonText(definition['description']),
                  style: TextStyle(color: AppPalette.of(context).muted),
                ),
                if (widget.section == 'finance') ...[
                  const SizedBox(height: 18),
                  Wrap(
                    spacing: 16,
                    runSpacing: 8,
                    children: [
                      for (final metric in const {
                        'available_cash_cents': '可用现金',
                        'total_credit_debt_cents': '信用欠款',
                        'month_budget_remaining_cents': '本月剩余预算',
                      }.entries)
                        Chip(
                          label: Text(
                            '${metric.value}  ${_display(jsonMap(_snapshot['summary'])[metric.key], metric.key)}',
                          ),
                        ),
                    ],
                  ),
                ],
                const SizedBox(height: 18),
                Wrap(
                  spacing: 8,
                  runSpacing: 8,
                  children: actions
                      .map(
                        (action) => OutlinedButton(
                          onPressed: () => _operate(action),
                          child: Text(jsonText(action['label'])),
                        ),
                      )
                      .toList(),
                ),
                const SizedBox(height: 24),
                Wrap(
                  spacing: 8,
                  runSpacing: 8,
                  children: tables
                      .map(
                        (tab) => ChoiceChip(
                          label: Text(
                            '${tab['label']} ${jsonMaps(data[tab['key']]).length}',
                          ),
                          selected: tab['key'] == activeTable['key'],
                          onSelected: (_) =>
                              setState(() => _table = jsonText(tab['key'])),
                        ),
                      )
                      .toList(),
                ),
                const SizedBox(height: 16),
                TextField(
                  key: ValueKey('filter-${widget.section}'),
                  decoration: const InputDecoration(
                    prefixIcon: Icon(Icons.search),
                    hintText: '筛选当前列表',
                  ),
                  onChanged: (v) => setState(() => _query = v),
                ),
                const SizedBox(height: 12),
                if (visible.isEmpty)
                  const Padding(
                    padding: EdgeInsets.all(36),
                    child: Center(child: Text('暂无记录，可通过上方操作新增。')),
                  )
                else
                  ...visible.map((record) {
                    final columns = jsonMaps(activeTable['columns']);
                    final title = recordTitle(
                      record,
                      fallback: columns.isEmpty
                          ? '记录'
                          : _display(
                              record[columns.first['key']],
                              jsonText(columns.first['key']),
                            ),
                    );
                    return Card(
                      color: record['id'] == widget.focusId
                          ? AppPalette.of(context).accentSoft
                          : AppPalette.of(context).surface,
                      margin: const EdgeInsets.only(bottom: 8),
                      child: Padding(
                        padding: const EdgeInsets.all(16),
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: [
                            Row(
                              children: [
                                Expanded(
                                  child: Text(
                                    title,
                                    style: const TextStyle(
                                      fontSize: 15,
                                      fontWeight: FontWeight.w600,
                                    ),
                                  ),
                                ),
                                Wrap(
                                  spacing: 8,
                                  crossAxisAlignment: WrapCrossAlignment.center,
                                  children: [
                                    if (activeTable['key'] == 'literature')
                                      FilledButton.tonal(
                                        onPressed: () =>
                                            widget.onOpenLiterature(
                                              jsonText(record['id']),
                                            ),
                                        child: const Text('打开阅读器'),
                                      ),
                                    for (final action in actions.where(
                                      (a) =>
                                          a['edit_source'] ==
                                          activeTable['key'],
                                    ))
                                      TextButton(
                                        onPressed: () =>
                                            _operate(action, record),
                                        child: const Text('编辑'),
                                      ),
                                  ],
                                ),
                              ],
                            ),
                            const SizedBox(height: 6),
                            Table(
                              columnWidths: const {
                                0: FlexColumnWidth(1),
                                1: FlexColumnWidth(3),
                              },
                              children: [
                                for (final column in columns)
                                  TableRow(
                                    children: [
                                      _recordCell(
                                        context,
                                        jsonText(column['label']),
                                      ),
                                      _recordCell(
                                        context,
                                        _display(
                                          record[column['key']],
                                          jsonText(column['key']),
                                        ),
                                      ),
                                    ],
                                  ),
                              ],
                            ),
                          ],
                        ),
                      ),
                    );
                  }),
              ],
            ),
          ),
      ],
    );
  }
}

String _display(dynamic value, String key) {
  if (value == null || value == '') return '—';
  if (key.endsWith('_cents') && value is num) {
    return '¥${(value / 100).toStringAsFixed(2)}';
  }
  if (key.endsWith('_at') || key == 'last_heartbeat_at') {
    final local = localDateTime(value);
    if (local != null) return local.toString().substring(0, 16);
  }
  if (key == 'is_completed') return value == 1 || value == true ? '是' : '否';
  const labels = {
    'completed': '已完成',
    'not_started': '未开始',
    'in_progress': '进行中',
    'draft': '草稿',
    'pending': '待处理',
    'active': '有效',
    'failed': '失败',
    'running': '运行中',
    'stopped': '已停止',
    'daily': '日复盘',
    'weekly': '周复盘',
    'monthly': '月复盘',
    'income': '收入',
    'expense': '支出',
    'credit_expense': '信用消费',
    'repayment': '还款',
    'transfer': '转账',
    'queued': '待读',
    'reading': '阅读中',
    'read': '已读',
    'open': '处理中',
    'sent': 'Windows 已接受',
    'manual': '手动备份',
    'pre_restore': '恢复前备份',
    'pre_upgrade': '升级前备份',
    'created': '已创建',
    'restored': '已恢复',
  };
  return labels[value.toString()] ?? value.toString();
}

class WorkflowForm extends StatefulWidget {
  const WorkflowForm({
    super.key,
    required this.bridge,
    required this.operation,
    required this.data,
    this.record,
  });
  final FullBridgeClient bridge;
  final JsonMap operation;
  final JsonMap data;
  final JsonMap? record;
  @override
  State<WorkflowForm> createState() => _WorkflowFormState();
}

class _WorkflowFormState extends State<WorkflowForm> {
  final _formKey = GlobalKey<FormState>();
  final Map<String, TextEditingController> _controllers = {};
  final JsonMap _values = {};
  bool _busy = false;
  String? _error;
  List<JsonMap> get _fields => jsonMaps(widget.operation['fields']);
  @override
  void initState() {
    super.initState();
    for (final f in _fields) {
      final key = jsonText(f['key']);
      _values[key] = f['default'] ?? (f['kind'] == 'bool' ? false : null);
      _controllers[key] = TextEditingController(text: jsonText(_values[key]));
    }
    if (widget.record != null && _fields.isNotEmpty) {
      _values[jsonText(_fields.first['key'])] = widget.record!['id'];
      _hydrate(widget.record!);
    }
  }

  void _hydrate(JsonMap row) {
    for (final f in _fields.skip(1)) {
      final key = jsonText(f['key']);
      if (!row.containsKey(key)) continue;
      dynamic value = row[key];
      if (f['kind'] == 'money' && value is num) {
        value = (value / 100).toStringAsFixed(2);
      }
      if (f['kind'] == 'bool') value = value == true || value == 1;
      _values[key] = value;
      _controllers[key]!.text = jsonText(value);
    }
  }

  @override
  void dispose() {
    for (final c in _controllers.values) {
      c.dispose();
    }
    super.dispose();
  }

  List<JsonMap> _options(JsonMap f) {
    if (f['options'] != null) return jsonMaps(f['options']);
    return jsonMaps(widget.data[f['source']])
        .map(
          (row) => <String, dynamic>{
            'value': row['id'],
            'label': recordTitle(
              row,
              fallback: jsonText(row['period_start'], '记录'),
            ),
          },
        )
        .toList();
  }

  Future<void> _pickDate(JsonMap f) async {
    final key = jsonText(f['key']);
    final current = localDateTime(_values[key]) ?? DateTime.now();
    final date = await showDatePicker(
      context: context,
      initialDate:
          current.isBefore(DateTime(1900)) ||
              current.isAfter(DateTime(2100, 12, 31))
          ? DateTime.now()
          : current,
      firstDate: DateTime(1900),
      lastDate: DateTime(2100, 12, 31),
    );
    if (date == null || !mounted) return;
    var chosen = date;
    if (f['kind'] == 'datetime') {
      final clock = await showTimePicker(
        context: context,
        initialTime: TimeOfDay.fromDateTime(current),
      );
      if (clock == null || !mounted) return;
      chosen = DateTime(
        date.year,
        date.month,
        date.day,
        clock.hour,
        clock.minute,
      );
    }
    setState(
      () => _values[key] = f['kind'] == 'datetime'
          ? chosen.toUtc().toIso8601String()
          : chosen.toIso8601String().substring(0, 10),
    );
  }

  Future<void> _pickFile(JsonMap f) async {
    setState(() => _busy = true);
    try {
      final result = await widget.bridge.request('choose_path', {
        'save': f['kind'] == 'save_file',
      });
      if (!mounted) return;
      if (jsonText(result['path']).isNotEmpty) {
        setState(
          () =>
              _controllers[jsonText(f['key'])]!.text = jsonText(result['path']),
        );
      }
    } catch (e) {
      if (mounted) setState(() => _error = '$e');
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _save() async {
    if (!_formKey.currentState!.validate()) return;
    final confirmation = jsonText(widget.operation['confirm']);
    if (confirmation.isNotEmpty) {
      final approved = await showDialog<bool>(
        context: context,
        builder: (context) => AlertDialog(
          title: const Text('确认操作'),
          content: Text(confirmation),
          actions: [
            TextButton(
              onPressed: () => Navigator.pop(context, false),
              child: const Text('取消'),
            ),
            FilledButton(
              onPressed: () => Navigator.pop(context, true),
              child: const Text('确认'),
            ),
          ],
        ),
      );
      if (approved != true || !mounted) return;
    }
    final values = <String, dynamic>{};
    for (final f in _fields) {
      final key = jsonText(f['key']);
      final kind = f['kind'];
      dynamic value =
          const [
            'bool',
            'select',
            'multi',
            'date',
            'datetime',
            'answers',
          ].contains(kind)
          ? _values[key]
          : _controllers[key]!.text.trim();
      if (kind == 'int' && value != null && value != '') {
        value = int.parse(value);
      }
      if (value != null && value != '') values[key] = value;
    }
    setState(() => _busy = true);
    try {
      final response = await widget.bridge.request('workflow_execute', {
        'action': widget.operation['key'],
        'values': values,
        'confirmed': confirmation.isNotEmpty,
      });
      if (response['valid'] == false) {
        throw StateError('备份校验未通过：${response['errors']}');
      }
      if (!mounted) return;
      if (const [
        'create_backup',
        'validate_backup',
        'export_module',
        'restore_backup',
        'notification_test',
        'verify_attachment',
      ].contains(widget.operation['key'])) {
        final message = response['valid'] == true
            ? '备份校验通过'
            : jsonText(
                response['message'],
                jsonText(response['value'], '操作完成'),
              );
        await showDialog<void>(
          context: context,
          builder: (context) => AlertDialog(
            title: const Text('操作结果'),
            content: SelectableText(message),
            actions: [
              TextButton(
                onPressed: () => Navigator.pop(context),
                child: const Text('确定'),
              ),
            ],
          ),
        );
      }
      if (mounted) Navigator.pop(context, true);
    } catch (e) {
      if (mounted) setState(() => _error = '$e');
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Widget _field(JsonMap f) {
    final key = jsonText(f['key']);
    final label = jsonText(f['label']) + (f['required'] == true ? ' *' : '');
    final kind = jsonText(f['kind']);
    if (kind == 'answers') {
      final template = jsonMaps(
        widget.data['templates'],
      ).where((t) => t['id'] == _values['template_id']).firstOrNull;
      if (template == null) return const SizedBox.shrink();
      final answers = jsonMap(_values[key]);
      return Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          for (final question in jsonMaps(template['fields']))
            Padding(
              padding: const EdgeInsets.only(bottom: 12),
              child: TextFormField(
                key: ValueKey(
                  '${template['id']}-${_values['review_id']}-${question['field_key']}',
                ),
                initialValue: jsonText(answers[question['field_key']]),
                enabled: !_busy,
                minLines: 2,
                maxLines: 5,
                decoration: InputDecoration(
                  labelText: jsonText(question['prompt']),
                ),
                onChanged: (value) {
                  _values[key] = {
                    ...jsonMap(_values[key]),
                    jsonText(question['field_key']): value,
                  };
                },
                validator: (value) =>
                    _values['complete'] == true &&
                        question['is_required'] == 1 &&
                        (value ?? '').trim().isEmpty
                    ? '请填写此问题'
                    : null,
              ),
            ),
        ],
      );
    }
    if (kind == 'bool') {
      return SwitchListTile(
        contentPadding: EdgeInsets.zero,
        title: Text(label),
        value: _values[key] == true,
        onChanged: _busy ? null : (v) => setState(() => _values[key] = v),
      );
    }
    if (kind == 'multi') {
      return Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(label),
          Wrap(
            spacing: 8,
            children: _options(f)
                .map(
                  (o) => FilterChip(
                    label: Text(jsonText(o['label'])),
                    selected: (_values[key] as List? ?? []).contains(
                      o['value'],
                    ),
                    onSelected: _busy
                        ? null
                        : (selected) => setState(() {
                            final selectedValues = List<dynamic>.from(
                              _values[key] as List? ?? [],
                            );
                            if (selected) {
                              selectedValues.add(o['value']);
                            } else {
                              selectedValues.remove(o['value']);
                            }
                            _values[key] = selectedValues;
                          }),
                  ),
                )
                .toList(),
          ),
        ],
      );
    }
    if (kind == 'select') {
      final options = _options(f);
      final value = options.any((o) => o['value'] == _values[key])
          ? _values[key]
          : null;
      return DropdownButtonFormField<dynamic>(
        key: ValueKey('$key-$value'),
        initialValue: value,
        isExpanded: true,
        decoration: InputDecoration(labelText: label),
        items: [
          if (f['required'] != true)
            const DropdownMenuItem(value: null, child: Text('不选择')),
          ...options.map(
            (o) => DropdownMenuItem(
              value: o['value'],
              child: Text(
                jsonText(o['label']),
                overflow: TextOverflow.ellipsis,
              ),
            ),
          ),
        ],
        validator: (v) => f['required'] == true && (v == null || v == '')
            ? '请选择${f['label']}'
            : null,
        onChanged: _busy
            ? null
            : (v) => setState(() {
                _values[key] = v;
                if (widget.operation['edit_source'] == f['source']) {
                  final row = jsonMaps(
                    widget.data[f['source']],
                  ).where((r) => r['id'] == v).firstOrNull;
                  if (row != null) _hydrate(row);
                }
              }),
      );
    }
    if (kind == 'date' || kind == 'datetime') {
      final value = jsonText(_values[key]);
      final local = localDateTime(value);
      final labelValue = value.isEmpty
          ? ''
          : kind == 'datetime'
          ? (local?.toString().substring(0, 16) ?? value)
          : value;
      return TextFormField(
        key: ValueKey('$key-$value'),
        initialValue: labelValue,
        readOnly: true,
        decoration: InputDecoration(
          labelText: label,

          suffixIcon: IconButton(
            onPressed: _busy ? null : () => _pickDate(f),
            icon: const Icon(Icons.calendar_today),
          ),
        ),
        onTap: _busy ? null : () => _pickDate(f),
        validator: (v) =>
            f['required'] == true && value.isEmpty ? '请选择${f['label']}' : null,
      );
    }
    return TextFormField(
      controller: _controllers[key],
      enabled: !_busy,
      minLines: kind == 'textarea' ? 3 : 1,
      maxLines: kind == 'textarea' ? 6 : 1,
      decoration: InputDecoration(
        labelText: label,

        suffixIcon: kind == 'file' || kind == 'save_file'
            ? IconButton(
                onPressed: _busy ? null : () => _pickFile(f),
                icon: const Icon(Icons.folder_open),
              )
            : null,
      ),
      validator: (value) {
        final v = (value ?? '').trim();
        if (f['required'] == true && v.isEmpty) return '请填写${f['label']}';
        if (v.isNotEmpty && kind == 'int' && int.tryParse(v) == null) {
          return '请输入整数';
        }
        if (v.isNotEmpty &&
            kind == 'money' &&
            !RegExp(r'^-?\d+(\.\d{1,2})?$').hasMatch(v)) {
          return '金额最多保留两位小数';
        }
        return null;
      },
    );
  }

  @override
  Widget build(BuildContext context) => PopScope(
    canPop: !_busy,
    child: CallbackShortcuts(
      bindings: {
        const SingleActivator(LogicalKeyboardKey.enter, control: true): () {
          if (!_busy) _save();
        },
        const SingleActivator(LogicalKeyboardKey.escape): () {
          if (!_busy) Navigator.pop(context, false);
        },
      },
      child: AlertDialog(
        title: Text(jsonText(widget.operation['label'])),
        content: SizedBox(
          width: 560,
          child: SingleChildScrollView(
            child: Form(
              key: _formKey,
              child: Column(
                mainAxisSize: MainAxisSize.min,
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  if (_fields.isEmpty) const Text('点击执行以完成此操作。'),
                  for (final f in _fields)
                    Padding(
                      padding: const EdgeInsets.only(bottom: 16),
                      child: _field(f),
                    ),
                  if (_error != null)
                    SelectableText(
                      _error!,
                      style: TextStyle(color: AppPalette.of(context).danger),
                    ),
                ],
              ),
            ),
          ),
        ),
        actions: [
          TextButton(
            onPressed: _busy ? null : () => Navigator.pop(context, false),
            child: const Text('取消'),
          ),
          FilledButton(
            onPressed: _busy ? null : _save,
            child: _busy
                ? const SizedBox(
                    width: 18,
                    height: 18,
                    child: CircularProgressIndicator(strokeWidth: 2),
                  )
                : const Text('执行并保存'),
          ),
        ],
      ),
    ),
  );
}

Widget _recordCell(BuildContext context, String value) => Padding(
  padding: const EdgeInsets.symmetric(vertical: 4, horizontal: 6),
  child: Tooltip(
    message: value,
    child: Text(
      value,
      maxLines: 1,
      overflow: TextOverflow.ellipsis,
      style: TextStyle(fontSize: 13, color: AppPalette.of(context).muted),
    ),
  ),
);
