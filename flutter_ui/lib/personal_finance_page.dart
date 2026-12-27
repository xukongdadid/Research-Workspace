import 'design_tokens.dart';
import 'formatters.dart';
import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'full_bridge_client.dart';
import 'models.dart';
import 'local_dates.dart' show localDateTimeLabel;
import 'workbench_widgets.dart';
import 'workbench_jobs_page.dart';

const financePlatformLabels = <String, String>{
  'wechat': '微信',
  'alipay': '支付宝',
  'unionpay': '云闪付',
  'bank_app': '手机银行',
  'cash_channel': '现金渠道',
  'other': '其他',
};

Future<bool?> showQuickEntry(
  BuildContext context,
  FullBridgeClient bridge,
  JsonMap data, {
  JsonMap? copy,
}) => showDialog<bool>(
  context: context,
  barrierDismissible: false,
  builder: (_) => _QuickEntry(bridge: bridge, data: data, copy: copy),
);

class _QuickEntry extends StatefulWidget {
  const _QuickEntry({required this.bridge, required this.data, this.copy});
  final FullBridgeClient bridge;
  final JsonMap data;
  final JsonMap? copy;
  @override
  State<_QuickEntry> createState() => _QuickEntryState();
}

class _QuickEntryState extends State<_QuickEntry> {
  final _amount = TextEditingController(),
      _description = TextEditingController();
  DateTime _date = DateTime.now();
  final _focus = FocusNode();
  String? _account, _category;
  String _type = 'expense', _platform = '';
  bool get _researchAccount => _accounts.any((a) =>
      a['id'] == _account && a['fund_scope'] == 'research_group');
  bool _continuous = false, _saving = false, _saved = false, _budget = true;
  String? _error;
  final List<JsonMap> _splits = [];
  late final _accounts = jsonMaps(
    widget.data['accounts'],
  ).where((account) => account['status'] == 'active').toList();
  List<JsonMap> get _categories => jsonMaps(
    widget.data['categories'],
  ).where((c) => c['transaction_type'] == _type).toList();
  @override
  void initState() {
    super.initState();
    _account = _accounts.firstOrNull?['id'] as String?;
    if (widget.copy != null) {
      final copy = widget.copy!;
      _account = copy['account_id'] as String?;
      _category = copy['category_id'] as String?;
      _type = copy['transaction_type'] == 'income' ? 'income' : 'expense';
      _amount.text = centsText(copy['amount_cents']);
      _description.text = jsonText(copy['description']);
    } else {
      widget.bridge
          .request('workbench/finance/overview')
          .then((result) {
            if (!mounted) return;
            final defaults = jsonMap(result['defaults']);
            setState(() {
              if (_accounts.any((a) => a['id'] == defaults['account_id'])) {
                _account = defaults['account_id'] as String;
              }
              _type = defaults['transaction_type'] == 'income'
                  ? 'income'
                  : 'expense';
              if (_categories.any((c) => c['id'] == defaults['category_id'])) {
                _category = defaults['category_id'] as String;
              }
            });
          })
          .catchError((Object e) {
            if (mounted) setState(() => _error = '$e');
          });
    }
  }

  @override
  void dispose() {
    _amount.dispose();
    _description.dispose();
    _focus.dispose();
    super.dispose();
  }

  Future<void> _save() async {
    if (_saving || _accounts.isEmpty) return;
    setState(() {
      _saving = true;
      _error = null;
    });
    try {
      final amount = parseCents(_amount.text);
      if (amount <= 0 || _account == null) {
        throw const FormatException('请选择账户并输入正金额');
      }
      await widget.bridge.request('workbench/finance/record', {
        'account_id': _account,
        'platform': _researchAccount || _platform.isEmpty ? null : _platform,
        'amount_cents': amount,
        'transaction_type': _type,
        'occurred_at': _date.toUtc().toIso8601String(),
        'category_id': _category,
        'description': _description.text,
        'affects_budget': _budget,
        'splits': _splits,
      });
      _saved = true;
      if (!mounted) return;
      if (!_continuous) {
        Navigator.pop(context, true);
      } else {
        setState(() {
          _amount.clear();
          _description.clear();
          _splits.clear();
          _date = DateTime.now();
        });
        _focus.requestFocus();
      }
    } catch (error) {
      if (mounted) setState(() => _error = '$error');
    } finally {
      if (mounted) setState(() => _saving = false);
    }
  }

  Future<void> _createAccount() async {
    final values = await workbenchForm(context, '新建账户', [
      const InputSpec('name', '账户名称'),
      const InputSpec(
        'account_type',
        '账户类型',
        value: 'bank',
        options: {'bank': '银行卡', 'cash': '现金', 'wechat': '微信', 'alipay': '支付宝'},
      ),
    ]);
    if (!mounted || values == null) return;
    setState(() {
      _saving = true;
      _error = null;
    });
    try {
      final result = await widget.bridge.request('workflow_execute', {
        'action': 'create_account',
        'values': {...values, 'fund_scope': 'personal'},
      });
      final id = jsonText(result['value']);
      if (!mounted) return;
      setState(() {
        _accounts.add({
          'id': id,
          'name': values['name'],
          'status': 'active',
          'is_cash_account': 1,
        });
        _account = id;
        _saved = true;
      });
    } catch (error) {
      if (mounted) setState(() => _error = '$error');
    } finally {
      if (mounted) setState(() => _saving = false);
    }
  }

  Future<void> _split() async {
    final values = await workbenchForm(context, '添加分类拆分', [
      InputSpec('category_id', '分类', options: recordOptions(_categories)),
      const InputSpec('amount', '拆分金额（元）', number: true),
    ]);
    if (values != null) {
      try {
        final amount = parseCents(values['amount']);
        if (amount <= 0) throw const FormatException('金额必须大于零');
        setState(
          () => _splits.add({
            'category_id': values['category_id'],
            'amount_cents': amount,
          }),
        );
      } catch (error) {
        if (mounted) setState(() => _error = '$error');
      }
    }
  }

  @override
  Widget build(BuildContext context) {
    final palette = AppPalette.of(context);
    final isIncome = _type == 'income';
    final tone = isIncome ? palette.financeIncome : palette.financeExpense;
    final toneSoft = isIncome
        ? palette.financeIncomeSoft
        : palette.financeExpenseSoft;
    final radius = BorderRadius.circular(AppRadius.control);

    OutlineInputBorder outline(Color color, {double width = 1}) =>
        OutlineInputBorder(
          borderRadius: radius,
          borderSide: BorderSide(color: color, width: width),
        );

    InputDecoration field(String label, {String? hint}) => InputDecoration(
      labelText: label,
      hintText: hint,
      contentPadding: const EdgeInsets.symmetric(
        horizontal: AppSpace.md,
        vertical: 14,
      ),
      border: outline(palette.border),
    );

    Widget banner(
      String message,
      IconData icon,
      Color color,
      Color background,
    ) => Container(
      padding: const EdgeInsets.all(AppSpace.md),
      decoration: BoxDecoration(
        color: background,
        borderRadius: radius,
        border: Border.all(color: color.withValues(alpha: 0.35)),
      ),
      child: Row(
        children: [
          Icon(icon, size: 18, color: color),
          const SizedBox(width: AppSpace.sm),
          Expanded(
            child: Text(message, style: TextStyle(color: color)),
          ),
        ],
      ),
    );

    Widget checkbox(
      String label,
      bool value,
      ValueChanged<bool>? onChanged,
      double gap,
    ) => InkWell(
      borderRadius: radius,
      onTap: onChanged == null ? null : () => onChanged(!value),
      child: Padding(
        padding: const EdgeInsets.symmetric(vertical: 6, horizontal: 2),
        child: Row(
          mainAxisSize: MainAxisSize.min,
          children: [
            Checkbox(
              value: value,
              visualDensity: VisualDensity.compact,
              onChanged: onChanged == null ? null : (v) => onChanged(v!),
            ),
            SizedBox(width: gap),
            Flexible(
              child: Text(
                label,
                style: AppText.body.copyWith(color: palette.ink),
              ),
            ),
          ],
        ),
      ),
    );

    void close() {
      if (!_saving) Navigator.pop(context, _saved);
    }

    return CallbackShortcuts(
      bindings: {
        const SingleActivator(LogicalKeyboardKey.enter, control: true): _save,
        const SingleActivator(LogicalKeyboardKey.escape): close,
      },
      child: AlertDialog(
        titlePadding: const EdgeInsets.fromLTRB(
          AppSpace.xl,
          AppSpace.lg,
          AppSpace.lg,
          AppSpace.sm,
        ),
        contentPadding: const EdgeInsets.fromLTRB(
          AppSpace.xl,
          AppSpace.sm,
          AppSpace.xl,
          AppSpace.md,
        ),
        actionsPadding: const EdgeInsets.fromLTRB(
          AppSpace.xl,
          AppSpace.sm,
          AppSpace.xl,
          AppSpace.lg,
        ),
        title: Row(
          children: [
            Expanded(
              child: Text(
                widget.copy == null ? '记一笔' : '复制为新流水',
                style: Theme.of(context).textTheme.titleLarge?.copyWith(
                  fontSize: 20,
                  fontWeight: FontWeight.w700,
                ),
              ),
            ),
            IconButton(
              tooltip: '关闭弹窗',
              onPressed: _saving ? null : close,
              icon: const Icon(Icons.close_rounded, size: 20),
            ),
          ],
        ),
        content: SizedBox(
          width: 520,
          child: SingleChildScrollView(
            child: Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                SegmentedButton<String>(
                  expandedInsets: EdgeInsets.zero,
                  showSelectedIcon: false,
                  style: SegmentedButton.styleFrom(
                    selectedBackgroundColor: toneSoft,
                    selectedForegroundColor: tone,
                    backgroundColor: palette.surfaceAlt,
                    foregroundColor: palette.muted,
                    side: BorderSide(color: palette.line),
                    shape: RoundedRectangleBorder(borderRadius: radius),
                    padding: const EdgeInsets.symmetric(vertical: 11),
                  ),
                  segments: const [
                    ButtonSegment(
                      value: 'expense',
                      icon: Icon(Icons.remove_rounded, size: 18),
                      label: Text('支出'),
                    ),
                    ButtonSegment(
                      value: 'income',
                      icon: Icon(Icons.add_rounded, size: 18),
                      label: Text('收入'),
                    ),
                  ],
                  selected: {_type},
                  onSelectionChanged: _saving
                      ? null
                      : (v) => setState(() {
                          _type = v.single;
                          _category = null;
                          _splits.clear();
                          if (_type == 'income' &&
                              !_accounts.any(
                                (a) =>
                                    a['id'] == _account &&
                                    a['is_cash_account'] == 1,
                              )) {
                            _account =
                                _accounts
                                        .where((a) => a['is_cash_account'] == 1)
                                        .firstOrNull?['id']
                                    as String?;
                          }
                        }),
                ),
                const SizedBox(height: AppSpace.lg),
                TextField(
                  controller: _amount,
                  style: AppText.metric.copyWith(fontSize: 28, color: tone),
                  focusNode: _focus,
                  autofocus: true,
                  keyboardType: const TextInputType.numberWithOptions(
                    decimal: true,
                  ),
                  decoration: InputDecoration(
                    labelText: '金额（元）',
                    labelStyle: TextStyle(
                      color: palette.muted,
                      fontWeight: FontWeight.w500,
                    ),
                    floatingLabelStyle: TextStyle(
                      color: tone,
                      fontWeight: FontWeight.w600,
                    ),
                    hintText: '0.00',
                    hintStyle: AppText.metric.copyWith(
                      fontSize: 26,
                      color: palette.muted.withValues(alpha: 0.45),
                    ),
                    prefixText: isIncome ? '+ ¥ ' : '− ¥ ',
                    prefixStyle: AppText.metric.copyWith(
                      fontSize: 22,
                      color: tone,
                    ),
                    filled: true,
                    fillColor: toneSoft.withValues(alpha: 0.35),
                    contentPadding: const EdgeInsets.symmetric(
                      horizontal: AppSpace.lg,
                      vertical: AppSpace.lg,
                    ),
                    border: outline(palette.border),
                    enabledBorder: outline(tone.withValues(alpha: 0.35)),
                    focusedBorder: outline(tone, width: 1.6),
                  ),
                ),
                const SizedBox(height: AppSpace.lg),
                if (_accounts.isEmpty) ...[
                  banner(
                    '创建账户后即可记账。',
                    Icons.info_outline_rounded,
                    palette.warning,
                    palette.warningSoft,
                  ),
                  const SizedBox(height: AppSpace.md),
                ],
                LayoutBuilder(
                  builder: (context, constraints) {
                    final accountDropdown = DropdownButtonFormField<String>(
                      initialValue:
                          _accounts.any((entry) => entry['id'] == _account)
                          ? _account
                          : null,
                      key: ValueKey('account$_account'),
                      isExpanded: true,
                      decoration: field('账户'),
                      items: _accounts
                          .where(
                            (a) =>
                                _type != 'income' || a['is_cash_account'] == 1,
                          )
                          .map(
                            (a) => DropdownMenuItem(
                              value: jsonText(a['id']),
                              child: Text(jsonText(a['name'])),
                            ),
                          )
                          .toList(),
                      onChanged: (v) => setState(() => _account = v),
                    );
                    final createAccount = OutlinedButton.icon(
                      onPressed: _saving ? null : _createAccount,
                      icon: const Icon(Icons.add_rounded, size: 17),
                      label: const Text('新建账户'),
                      style: OutlinedButton.styleFrom(
                        minimumSize: const Size(0, 48),
                        padding: const EdgeInsets.symmetric(
                          horizontal: AppSpace.md,
                        ),
                        foregroundColor: palette.ink,
                        side: BorderSide(color: palette.border),
                      ),
                    );
                    if (constraints.maxWidth >= 360) {
                      return Row(
                        children: [
                          Expanded(child: accountDropdown),
                          const SizedBox(width: AppSpace.sm),
                          createAccount,
                        ],
                      );
                    }
                    return Column(
                      crossAxisAlignment: CrossAxisAlignment.stretch,
                      children: [
                        accountDropdown,
                        const SizedBox(height: AppSpace.sm),
                        Align(
                          alignment: Alignment.centerLeft,
                          child: createAccount,
                        ),
                      ],
                    );
                  },
                ),
                const SizedBox(height: AppSpace.lg),
                DropdownButtonFormField<String>(
                  initialValue: _category,
                  key: ValueKey('category$_type$_category'),
                  isExpanded: true,
                  decoration: field('分类'),
                  items: _categories
                      .map(
                        (c) => DropdownMenuItem(
                          value: jsonText(c['id']),
                          child: Text(jsonText(c['name'])),
                        ),
                      )
                      .toList(),
                  onChanged: (v) => setState(() => _category = v),
                ),
                const SizedBox(height: AppSpace.lg),
                TextField(
                  controller: _description,
                  decoration: field('备注（可选）', hint: '填写消费场景或补充说明（可选）'),
                ),
                const SizedBox(height: AppSpace.lg),
                DecoratedBox(
                  decoration: BoxDecoration(
                    color: palette.surfaceAlt,
                    borderRadius: radius,
                    border: Border.all(color: palette.line),
                  ),
                  child: Material(
                    type: MaterialType.transparency,
                    child: Theme(
                      data: Theme.of(
                        context,
                      ).copyWith(dividerColor: Colors.transparent),
                      child: ExpansionTile(
                        title: const Text('时间与分类拆分', style: AppText.emphasis),
                        subtitle: Text(
                          '${localDateTimeLabel(_date, chinese: false)}${_splits.isEmpty ? '' : ' · 已拆分 ${_splits.length} 项'}',
                          style: AppText.caption.copyWith(color: palette.muted),
                        ),
                        tilePadding: const EdgeInsets.symmetric(
                          horizontal: AppSpace.md,
                          vertical: 2,
                        ),
                        childrenPadding: const EdgeInsets.fromLTRB(
                          AppSpace.md,
                          AppSpace.xs,
                          AppSpace.md,
                          AppSpace.md,
                        ),
                        expandedCrossAxisAlignment: CrossAxisAlignment.stretch,
                        children: [
                          if (!_researchAccount)
                            DropdownButtonFormField<String>(
                              initialValue: _platform,
                              decoration: const InputDecoration(labelText: '关联平台（可不选）'),
                              items: [
                                const DropdownMenuItem(value: '', child: Text('不关联平台')),
                                for (final item in financePlatformLabels.entries)
                                  DropdownMenuItem(value: item.key, child: Text(item.value)),
                              ],
                              onChanged: (value) => setState(() => _platform = value ?? ''),
                            ),
                          AppDateTimeField(
                            label: '发生时间',
                            value: _date,
                            onChanged: (date) => setState(() => _date = date),
                          ),
                          if (_type == 'expense') ...[
                            const SizedBox(height: AppSpace.md),
                            Wrap(
                              alignment: WrapAlignment.spaceBetween,
                              crossAxisAlignment: WrapCrossAlignment.center,
                              spacing: AppSpace.sm,
                              children: [
                                checkbox(
                                  '计入预算',
                                  _budget,
                                  (v) => setState(() => _budget = v),
                                  AppSpace.xs,
                                ),
                                OutlinedButton.icon(
                                  onPressed: _split,
                                  icon: const Icon(
                                    Icons.call_split_rounded,
                                    size: 16,
                                  ),
                                  label: const Text('添加分类拆分'),
                                ),
                              ],
                            ),
                          ],
                          for (var i = 0; i < _splits.length; i++)
                            Container(
                              margin: const EdgeInsets.only(top: AppSpace.sm),
                              decoration: BoxDecoration(
                                color: palette.surface,
                                borderRadius: radius,
                                border: Border.all(color: palette.line),
                              ),
                              child: Material(
                                type: MaterialType.transparency,
                                child: ListTile(
                                  dense: true,
                                  title: Text(
                                    '${_categories.where((c) => c['id'] == _splits[i]['category_id']).firstOrNull?['name'] ?? '未知分类'} · ${centsText(_splits[i]['amount_cents'])} 元',
                                  ),
                                  trailing: IconButton(
                                    tooltip: '移除此拆分',
                                    onPressed: () =>
                                        setState(() => _splits.removeAt(i)),
                                    icon: const Icon(Icons.close),
                                  ),
                                ),
                              ),
                            ),
                        ],
                      ),
                    ),
                  ),
                ),
                const SizedBox(height: AppSpace.md),
                Align(
                  alignment: Alignment.centerLeft,
                  child: checkbox(
                    '保存后继续记下一笔',
                    _continuous,
                    _saving ? null : (v) => setState(() => _continuous = v),
                    AppSpace.sm,
                  ),
                ),
                if (_error != null) ...[
                  const SizedBox(height: AppSpace.md),
                  banner(
                    _error!,
                    Icons.error_outline_rounded,
                    palette.danger,
                    palette.dangerSoft,
                  ),
                ],
                if (_saved && _continuous) ...[
                  const SizedBox(height: AppSpace.md),
                  banner(
                    '上一笔已保存',
                    Icons.check_circle_outline_rounded,
                    palette.success,
                    palette.successSoft,
                  ),
                ],
              ],
            ),
          ),
        ),
        actions: [
          TextButton(
            onPressed: _saving ? null : close,
            child: const Text('关闭'),
          ),
          FilledButton.icon(
            onPressed: _saving || _accounts.isEmpty ? null : _save,
            icon: _saving
                ? SizedBox(
                    width: 16,
                    height: 16,
                    child: CircularProgressIndicator(
                      strokeWidth: 2,
                      color: palette.onAccent,
                    ),
                  )
                : const Icon(Icons.check_rounded, size: 18),
            label: Text(_saving ? '保存中…' : '保存 · Ctrl+Enter'),
          ),
        ],
      ),
    );
  }
}

class PersonalFinancePage extends StatefulWidget {
  const PersonalFinancePage({
    super.key,
    this.onBack,
    this.backLabel = '返回',
    required this.bridge,
    required this.data,
  });
  final VoidCallback? onBack;
  final String backLabel;
  final FullBridgeClient bridge;
  final JsonMap data;
  @override
  State<PersonalFinancePage> createState() => _PersonalFinancePageState();
}

class _PersonalFinancePageState extends State<PersonalFinancePage> {
  JsonMap _overview = {};
  List<JsonMap> _preview = [];
  List<String> _headers = [];
  JsonMap _mapping = {};
  String? _csvPath, _importAccount, _error;
  String _source = 'CSV';
  int _previewOffset = 0;
  JsonMap? _reconciliation;
  String? _reconcileAccount;
  final Set<String> _checked = {};
  bool _busy = false;
  List<JsonMap> get _accounts => jsonMaps(widget.data['accounts']);
  List<JsonMap> get _categories => jsonMaps(widget.data['categories']);
  Future<JsonMap> _call(String action, [JsonMap values = const {}]) =>
      widget.bridge.request('workbench/finance/$action', values);
  @override
  void initState() {
    super.initState();
    _load();
  }

  Future<void> _run(Future<void> Function() action) async {
    if (_busy) return;
    setState(() {
      _busy = true;
      _error = null;
    });
    try {
      await action();
    } catch (error) {
      if (mounted) setState(() => _error = '$error');
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _load() async {
    try {
      final result = await _call('overview');
      if (mounted) setState(() => _overview = result);
    } catch (error) {
      if (mounted) setState(() => _error = '$error');
    }
  }

  Future<void> _budget() async {
    final values = await workbenchForm(context, '分类月预算', [
      InputSpec(
        'month_key',
        '月份（YYYY-MM）',
        value: DateTime.now().toIso8601String().substring(0, 7),
      ),
      InputSpec(
        'category_id',
        '支出分类',
        options: recordOptions(
          _categories.where((c) => c['transaction_type'] == 'expense').toList(),
        ),
      ),
      const InputSpec('amount', '预算额度（元）', number: true),
      const InputSpec(
        'fund_scope',
        '资金范围',
        value: 'personal',
        options: {'personal': '个人资金', 'research_group': '课题组资金', 'all': '全部资金'},
      ),
    ]);
    if (values != null) {
      await _run(() async {
        await _call('budget', {
          'month_key': values['month_key'],
          'category_id': values['category_id'],
          'amount_cents': parseCents(values['amount']),
          'fund_scope': values['fund_scope'],
        });
        await _load();
      });
    }
  }

  Future<void> _schedule([JsonMap? row]) async {
    final payload = row == null
        ? <String, dynamic>{}
        : jsonMap(jsonDecode(jsonText(row['payload_json'], '{}')));
    final values = await workbenchForm(context, '固定收支计划', [
      InputSpec('name', '计划名称', value: row?['name'] ?? ''),
      InputSpec(
        'type',
        '类型',
        value: payload['transaction_type'] ?? 'expense',
        options: const {'expense': '支出', 'income': '收入'},
      ),
      InputSpec(
        'account_id',
        '账户',
        value: payload['account_id'],
        options: recordOptions(_accounts),
      ),
      InputSpec(
        'amount',
        '金额（元）',
        value: row == null ? '' : centsText(payload['amount_cents']),
        number: true,
      ),
      InputSpec(
        'category_id',
        '分类（须与收支类型一致）',
        value: payload['category_id'],
        options: recordOptions(_categories),
        required: false,
      ),
      InputSpec(
        'frequency',
        '重复频率',
        value: row?['frequency'] ?? 'monthly',
        options: const {
          'daily': '每天',
          'weekly': '每周',
          'monthly': '每月',
          'yearly': '每年',
        },
      ),
      InputSpec(
        'next_date',
        '下次日期（YYYY-MM-DD）',
        value:
            row?['next_date'] ??
            DateTime.now().toIso8601String().substring(0, 10),
      ),
      InputSpec(
        'active',
        '状态',
        value: row?['active'] == 0 ? 'no' : 'yes',
        options: const {'yes': '启用', 'no': '暂停'},
      ),
    ]);
    if (values != null) {
      await _run(() async {
        await _call('schedule', {
          'schedule_id': row?['id'],
          'name': values['name'],
          'frequency': values['frequency'],
          'next_date': values['next_date'],
          'active': values['active'] == 'yes',
          'payload': {
            'account_id': values['account_id'],
            'transaction_type': values['type'],
            'category_id': values['category_id'],
            'amount_cents': parseCents(values['amount']),
          },
        });
        await _load();
      });
    }
  }

  Future<void> _chooseCsv() async {
    final files = await chooseFiles(widget.bridge, filter: '账单 CSV (*.csv)');
    if (files.length != 1) return;
    await _run(() async {
      final preview = await _call('import_preview', {'path': files.single});
      if (!mounted) return;
      setState(() {
        _csvPath = files.single;
        _headers = (preview['headers'] as List).cast<String>();
        _preview = [];
      });
      final options = {for (final header in _headers) header: header};
      final values = await workbenchForm(context, '映射账单字段', [
        InputSpec('account', '入账账户', options: recordOptions(_accounts)),
        const InputSpec('source', '账单来源', value: 'CSV'),
        InputSpec('date', '发生日期列', options: options),
        InputSpec('amount', '金额列', options: options),
        InputSpec('type', '收支类型列', options: options, required: false),
        InputSpec('description', '备注列', options: options, required: false),
        InputSpec('category', '分类列（可选）', options: options, required: false),
        InputSpec('external_id', '来源流水编号列', options: options, required: false),
        const InputSpec(
          'signed',
          '无类型列时金额含义',
          value: 'expense',
          options: {'expense': '金额均为支出', 'signed': '正数收入、负数支出'},
        ),
      ], submit: '预览');
      if (values == null) return;
      _importAccount = values.remove('account') as String;
      _source = values.remove('source') as String;
      _mapping = {...values, 'signed': values['signed'] == 'signed'};
      if (!mounted) return;
      final result = await runWorkbenchJob(
        context,
        widget.bridge,
        'finance/import_preview',
        {
          'path': _csvPath,
          'mapping': _mapping,
          'account_id': _importAccount,
          'source': _source,
        },
      );
      if (mounted && result != null) {
        setState(() {
          _preview = jsonMaps(result['rows']);
          _previewOffset = 0;
        });
      }
    });
  }

  Future<void> _confirmImport() => _run(() async {
    final result = await _call('import_confirm', {
      'rows': _preview,
      'source': _source,
    });
    if (!mounted) return;
    await showWorkbenchResult(
      context,
      '新增 ${result['created']} 笔，匹配已有 ${result['matched']} 笔，跳过 ${result['skipped']} 行。',
    );
    setState(() => _preview = []);
    await _load();
  });
  Future<void> _reconcile() async {
    final values = await workbenchForm(context, '月度对账', [
      InputSpec(
        'account_id',
        '账户',
        value: _reconcileAccount,
        options: recordOptions(_accounts),
      ),
      const InputSpec('actual', '实际余额 / 实际信用欠款（元）', number: true),
    ]);
    if (values == null) return;
    await _run(() async {
      final result = await _call('reconcile', {
        'account_id': values['account_id'],
        'actual_cents': parseCents(values['actual']),
      });
      if (mounted) {
        setState(() {
          _reconcileAccount = values['account_id'];
          _reconciliation = result;
          _checked.clear();
        });
      }
    });
  }

  static const _tabs = TabBar(
    isScrollable: true,
    tabs: [
      Tab(text: '分类预算'),
      Tab(text: '固定收支'),
      Tab(text: '账单导入'),
      Tab(text: '月度对账'),
    ],
  );

  @override
  Widget build(BuildContext context) => DefaultTabController(
    length: 4,
    initialIndex: widget.data['open_reconciliation'] == true ? 3 : 0,
    child: Scaffold(
      appBar: widget.onBack == null
          ? AppBar(title: const Text('日常财务工具'), bottom: _tabs)
          : null,
      body: Column(
        children: [
          if (widget.onBack != null) ...[
            WorkspaceHeader(
              title: '日常财务工具',
              onBack: widget.onBack,
              backLabel: widget.backLabel,
            ),
            _tabs,
          ],
          if (_busy) const LinearProgressIndicator(),
          if (_error != null)
            Padding(
              padding: const EdgeInsets.all(8),
              child: SelectableText(
                _error!,
                style: TextStyle(color: AppPalette.of(context).danger),
              ),
            ),
          Expanded(
            child: TabBarView(
              children: [
                ListView(
                  padding: const EdgeInsets.all(20),
                  children: [
                    Align(
                      alignment: Alignment.centerLeft,
                      child: FilledButton(
                        onPressed: _busy ? null : _budget,
                        child: const Text('设置分类预算'),
                      ),
                    ),
                    for (final budget in jsonMaps(
                      _overview['category_budgets'],
                    ))
                      Card(
                        child: ListTile(
                          title: Text(
                            '${budget['month_key']} · ${budget['category_name']}',
                          ),
                          subtitle: Text(
                            '${const {'personal': '个人资金', 'research_group': '课题组资金', 'all': '全部资金'}[budget['fund_scope']]} · 额度 ${centsText(budget['amount_cents'])} · 已用 ${centsText(budget['spent_cents'])}',
                          ),
                          trailing: (budget['remaining_cents'] as int) < 0
                              ? Chip(
                                  avatar: Icon(
                                    Icons.warning_amber_rounded,
                                    color: AppPalette.of(context).warning,
                                  ),
                                  label: Text(
                                    '超支 ${centsText(budget['remaining_cents'])}',
                                    style: TextStyle(
                                      color: AppPalette.of(context).warning,
                                    ),
                                  ),
                                  backgroundColor: AppPalette.of(
                                    context,
                                  ).warningSoft,
                                )
                              : Text(
                                  '剩余 ${centsText(budget['remaining_cents'])}',
                                  style: TextStyle(
                                    color:
                                        (budget['remaining_cents'] as int) < 0
                                        ? AppPalette.of(context).warning
                                        : AppPalette.of(context).ink,
                                  ),
                                ),
                        ),
                      ),
                  ],
                ),
                ListView(
                  padding: const EdgeInsets.all(20),
                  children: [
                    Align(
                      alignment: Alignment.centerLeft,
                      child: FilledButton(
                        onPressed: _busy ? null : () => _schedule(),
                        child: const Text('新增周期模板'),
                      ),
                    ),
                    const Padding(
                      padding: EdgeInsets.symmetric(vertical: 12),
                      child: Text('到期仅生成待确认记录，确认后才影响账户和预算。'),
                    ),
                    for (final pending in jsonMaps(_overview['pending']))
                      Card(
                        child: ListTile(
                          title: Text(
                            '${pending['name']} · ${pending['due_date']}',
                          ),
                          trailing: Wrap(
                            children: [
                              TextButton(
                                onPressed: _busy
                                    ? null
                                    : () => _run(() async {
                                        await _call('confirm_occurrence', {
                                          'occurrence_id': pending['id'],
                                          'skip': true,
                                        });
                                        await _load();
                                      }),
                                child: const Text('跳过'),
                              ),
                              FilledButton(
                                onPressed: _busy
                                    ? null
                                    : () => _run(() async {
                                        await _call('confirm_occurrence', {
                                          'occurrence_id': pending['id'],
                                        });
                                        await _load();
                                      }),
                                child: const Text('确认已发生'),
                              ),
                            ],
                          ),
                        ),
                      ),
                    const Divider(),
                    for (final row in jsonMaps(_overview['schedules']))
                      ListTile(
                        title: Text(jsonText(row['name'])),
                        subtitle: Text(
                          '${row['active'] == 1 ? '启用' : '暂停'} · 下次 ${row['next_date']}',
                        ),
                        trailing: TextButton(
                          onPressed: _busy ? null : () => _schedule(row),
                          child: const Text('编辑'),
                        ),
                      ),
                  ],
                ),
                ListView(
                  padding: const EdgeInsets.all(20),
                  children: [
                    Align(
                      alignment: Alignment.centerLeft,
                      child: FilledButton(
                        onPressed: _busy ? null : _chooseCsv,
                        child: const Text('选择 CSV 并映射字段'),
                      ),
                    ),
                    if (_csvPath != null) Text(_csvPath!),
                    if (_preview.isNotEmpty) ...[
                      Text('预览 ${_preview.length} 行；错误行不会入账。匹配候选可逐行选择。'),
                      for (final row in _preview.skip(_previewOffset).take(100))
                        ListTile(
                          title: Text(
                            '第 ${row['line']} 行 · ${const {'ready': '待导入', 'duplicate': '已导入', 'match_candidate': '手工流水匹配候选', 'error': '无法导入'}[row['status']]}',
                          ),
                          subtitle: Text(
                            row['error']?.toString() ??
                                '${jsonMap(row['payload'])['occurred_at']} · ${centsText(jsonMap(row['payload'])['amount_cents'])} 元',
                          ),
                          trailing:
                              row['status'] == 'error' ||
                                  row['status'] == 'duplicate'
                              ? null
                              : DropdownButton<String>(
                                  value: jsonText(
                                    row['decision'],
                                    row['status'] == 'match_candidate'
                                        ? 'match'
                                        : 'new',
                                  ),
                                  items: const [
                                    DropdownMenuItem(
                                      value: 'match',
                                      child: Text('匹配已有'),
                                    ),
                                    DropdownMenuItem(
                                      value: 'new',
                                      child: Text('作为新流水'),
                                    ),
                                    DropdownMenuItem(
                                      value: 'skip',
                                      child: Text('跳过'),
                                    ),
                                  ],
                                  onChanged: (v) =>
                                      setState(() => row['decision'] = v),
                                ),
                        ),
                      Row(
                        children: [
                          TextButton(
                            onPressed: _previewOffset == 0
                                ? null
                                : () => setState(() => _previewOffset -= 100),
                            child: const Text('上 100 行'),
                          ),
                          Text('第 ${_previewOffset ~/ 100 + 1} 页'),
                          TextButton(
                            onPressed: _previewOffset + 100 >= _preview.length
                                ? null
                                : () => setState(() => _previewOffset += 100),
                            child: const Text('下 100 行'),
                          ),
                        ],
                      ),
                      FilledButton(
                        onPressed: _busy ? null : _confirmImport,
                        child: const Text('确认导入预览记录'),
                      ),
                    ],
                    const Divider(),
                    const Text('导入历史'),
                    for (final batch in jsonMaps(_overview['imports']))
                      ListTile(
                        title: Text(
                          '${batch['source']} · ${batch['created_at']}',
                        ),
                        subtitle: Text(
                          '${batch['transaction_count']} 笔 · ${batch['undone_at'] == null ? '可撤销' : '已撤销'}',
                        ),
                        trailing: TextButton(
                          onPressed: _busy || batch['undone_at'] != null
                              ? null
                              : () => _run(() async {
                                  await _call('import_undo', {
                                    'batch_id': batch['id'],
                                  });
                                  await _load();
                                }),
                          child: const Text('撤销此批次'),
                        ),
                      ),
                  ],
                ),
                ListView(
                  padding: const EdgeInsets.all(20),
                  children: [
                    Align(
                      alignment: Alignment.centerLeft,
                      child: FilledButton(
                        onPressed: _busy ? null : _reconcile,
                        child: const Text('输入账户实际余额'),
                      ),
                    ),
                    const SizedBox(height: 12),
                    const Text('先检查漏记、重复和未核对流水；此页不会自动校准账户余额。'),
                    if (_reconciliation != null) ...[
                      Text(
                        '账面 ${centsText(_reconciliation!['ledger_cents'])} · 实际 ${centsText(_reconciliation!['actual_cents'])} · 差额 ${centsText(_reconciliation!['difference_cents'])}',
                      ),
                      for (final row in jsonMaps(_reconciliation!['unchecked']))
                        CheckboxListTile(
                          value: _checked.contains(row['id']),
                          onChanged: (v) => setState(() {
                            if (v == true) {
                              _checked.add(row['id']);
                            } else {
                              _checked.remove(row['id']);
                            }
                          }),
                          title: _reconciliationTitle(context, row),
                          subtitle: Text(jsonText(row['description'])),
                        ),
                      FilledButton(
                        onPressed: _busy
                            ? null
                            : () => _run(() async {
                                final result = await _call('reconcile', {
                                  'account_id': _reconcileAccount,
                                  'checked_ids': _checked.toList(),
                                });
                                if (mounted) {
                                  setState(
                                    () => _reconciliation = {
                                      ..._reconciliation!,
                                      'unchecked': result['unchecked'],
                                    },
                                  );
                                }
                                _checked.clear();
                              }),
                        child: const Text('标记所选已核对'),
                      ),
                    ],
                  ],
                ),
              ],
            ),
          ),
        ],
      ),
    ),
  );
}

Widget _reconciliationTitle(BuildContext context, JsonMap row) {
  final palette = AppPalette.of(context);
  final type = row['transaction_type'];
  final income = type == 'income' && row['refund_of'] == null;
  final expense =
      type == 'cash_expense' || type == 'credit_expense' || type == 'expense';
  final cents = int.tryParse('${row['amount_cents']}') ?? 0;
  return Text.rich(
    TextSpan(
      text: '${row['occurred_at']} · ',
      children: [
        TextSpan(
          text: income || expense
              ? financeSignedMoney(cents, income: income)
              : financeMoney(cents),
          style: AppText.metric.copyWith(
            fontSize: 14,
            color: income
                ? palette.financeIncome
                : expense
                ? palette.financeExpense
                : palette.accent,
          ),
        ),
      ],
    ),
  );
}
