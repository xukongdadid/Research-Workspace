import 'formatters.dart';
import 'finance_p2_dialogs.dart';
export 'finance_p2_dialogs.dart' show AccountAllocationsDialog, FinanceAuditDialog;
export 'research_finance_page.dart' show ResearchFinancePage;
export 'formatters.dart' show financeMoney, financeSignedMoney;
import 'app_feedback.dart';
import 'dart:async';
import 'dart:math' as math;

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import 'design_tokens.dart';
import 'full_bridge_client.dart';
import 'local_dates.dart';
import 'models.dart';
import 'personal_finance_page.dart';
import 'workbench_widgets.dart';
import 'workbench_jobs_page.dart';
import 'workflow_workbench.dart' show WorkflowForm;

const _types = <String, String>{
  'income': '收入',
  'cash_expense': '现金支出',
  'credit_expense': '信用消费',
  'transfer': '账户转账',
  'credit_repayment': '信用还款',
  'adjustment': '余额校准',
  'refund': '退款',
};
const _categoryTypes = <String, String>{
  'income': '收入',
  'expense': '支出',
  'transfer': '转账',
  'repayment': '还款',
};

int _cents(dynamic value) => value is int ? value : int.tryParse('$value') ?? 0;
bool _flag(dynamic value) => value == true || value == 1;
String _monthKey(DateTime value) =>
    '${value.year.toString().padLeft(4, '0')}-${value.month.toString().padLeft(2, '0')}';
String _dateKey(DateTime value) =>
    '${_monthKey(value)}-${value.day.toString().padLeft(2, '0')}';
String _rowDate(JsonMap row) => jsonText(
  row['local_date'],
  localDateTime(row['occurred_at'])?.toIso8601String().substring(0, 10) ?? '',
);
bool _isExpense(JsonMap row) =>
    row['transaction_type'] == 'cash_expense' ||
    row['transaction_type'] == 'credit_expense';

/// Transfer, repayment and adjustments are deliberately not income or expenses.
class FinanceTotals {
  const FinanceTotals(this.income, this.expense, this.budgetSpent, this.count);
  final int income;
  final int expense;
  final int budgetSpent;
  final int count;
  int get net => income - expense;

  factory FinanceTotals.fromRows(Iterable<JsonMap> rows) {
    var income = 0, expense = 0, budget = 0, count = 0;
    for (final row in rows) {
      count++;
      final amount = _cents(row['amount_cents']);
      if (row['transaction_type'] == 'income' && row['refund_of'] == null) {
        income += amount;
      }
      if (row['refund_of'] != null) {
        expense -= amount;
        if (_flag(row['affects_budget'])) budget -= amount;
      }
      if (_isExpense(row)) {
        expense += amount;
        if (_flag(row['affects_budget'])) budget += amount;
      }
    }
    return FinanceTotals(income, expense, budget, count);
  }
}

class FinanceLedgerFilter {
  const FinanceLedgerFilter({
    this.month,
    this.startDate,
    this.endDate,
    this.account = '',
    this.category = '',
    this.type = '',
    this.query = '',
    this.scope = '',
  });
  final String? month;
  final String? startDate;
  final String? endDate;
  final String account, category, type, query, scope;

  bool matches(JsonMap row) {
    final date = _rowDate(row);
    if (month != null && !date.startsWith('$month-')) return false;
    if (startDate != null && date.compareTo(startDate!) < 0) return false;
    if (endDate != null && date.compareTo(endDate!) > 0) return false;
    if (account.isNotEmpty &&
        row['account_id'] != account &&
        row['counterparty_account_id'] != account) {
      return false;
    }
    if (category == '__none__' && jsonText(row['category_id']).isNotEmpty) {
      return false;
    }
    if (category.isNotEmpty &&
        category != '__none__' &&
        row['category_id'] != category) {
      return false;
    }
    if (type == 'expense' && !_isExpense(row)) return false;
    if (type.isNotEmpty &&
        type != 'expense' &&
        row['transaction_type'] != type) {
      return false;
    }
    if (scope.isNotEmpty &&
        row['account_fund_scope'] != scope &&
        row['counterparty_fund_scope'] != scope) {
      return false;
    }
    final needle = query.trim().toLowerCase();
    return needle.isEmpty ||
        [
          row['description'],
          row['account_name'],
          row['counterparty_name'],
          row['category_name'],
          date,
          _types[row['transaction_type']],
          financeMoney(_cents(row['amount_cents'])),
        ].any((value) => jsonText(value).toLowerCase().contains(needle));
  }
}

/// Standalone finance workspace. It uses the existing workflow_snapshot and
/// workflow_execute bridge protocol; no new bridge dispatch method is required.
class FinancePage extends StatefulWidget {
  const FinancePage({
    super.key,
    required this.bridge,
    this.focusId,
    this.entryRequest = 0,
    this.onChanged,
    this.reviewPanel,
    this.onOpenJobs,
    this.onOpenTools,
  });
  final FullBridgeClient bridge;
  final String? focusId;
  final int entryRequest;
  final VoidCallback? onChanged;
  final Widget? reviewPanel;
  final VoidCallback? onOpenJobs;
  final ValueChanged<JsonMap>? onOpenTools;

  @override
  State<FinancePage> createState() => _FinancePageState();
}

class _FinancePageState extends State<FinancePage>
    with SingleTickerProviderStateMixin {
  late final TabController _tabsController;
  final _search = TextEditingController();
  JsonMap _snapshot = {};
  JsonMap _ledgerSummary = {};
  bool _compact = true;
  bool _showFilters = false;
  Timer? _filterTimer;
  bool _loading = true, _operating = false;
  String? _error;
  int _revision = 0, _page = 0;
  String? _appliedFocusId;
  String _tab = 'ledger';
  String? _month = _monthKey(DateTime.now());
  DateTimeRange? _range;
  String _account = '', _category = '', _type = '';
  static const _pageSize = 20;
  JsonMap get _data => jsonMap(_snapshot['data']);
  List<JsonMap> get _transactions => jsonMaps(_data['transactions']);
  List<JsonMap> get _accounts => jsonMaps(_data['accounts'])
      .where((row) => row['fund_scope'] != 'research_group').toList();
  List<JsonMap> get _actions =>
      jsonMaps(jsonMap(_snapshot['definition'])['actions']);
  bool get _busy => _loading || _operating;
  List<JsonMap> get _filtered => _transactions;
  String get _budgetMonth => _month ?? _monthKey(DateTime.now());
  String get _periodLabel => _range != null
      ? '${_dateKey(_range!.start)} 至 ${_dateKey(_range!.end)}'
      : _month == null
      ? '全部时间'
      : '${_month!.substring(0, 4)} 年 ${int.parse(_month!.substring(5))} 月';

  @override
  void initState() {
    super.initState();
    _tabsController = TabController(length: 4, vsync: this);
    unawaited(_load().then((_) => _openRequestedEntry()));
  }

  @override
  void didUpdateWidget(covariant FinancePage oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (oldWidget.entryRequest != widget.entryRequest) {
      WidgetsBinding.instance.addPostFrameCallback(
        (_) => _openRequestedEntry(),
      );
    }
    if (oldWidget.bridge != widget.bridge ||
        oldWidget.focusId != widget.focusId) {
      unawaited(_load());
    }
  }

  @override
  void dispose() {
    _filterTimer?.cancel();
    _search.dispose();
    _tabsController.dispose();
    super.dispose();
  }

  JsonMap? _migration;
  bool _migrationVisible = false;

  Future<void> _showMigration({required bool pending}) async {
    setState(() => _migrationVisible = true);
    try {
      final confirmed = await showDialog<bool>(
        context: context,
        barrierDismissible: !pending,
        builder: (_) => PopScope(
          canPop: !pending,
          child: MigrationNoticeDialog(status: _migration ?? const {}, pending: pending),
        ),
      );
      if (pending && confirmed == true && mounted) {
        await widget.bridge.request('workbench/finance/migration_ack');
        _migration = {...?_migration, 'has_pending_notice': false};
      }
    } finally {
      if (mounted) setState(() => _migrationVisible = false);
    }
  }

  Future<void> _load() async {
    if (_migrationVisible) return;
    final revision = ++_revision;
    setState(() {
      _loading = true;
      _error = null;
    });
    try {
      _migration ??= await widget.bridge.request('workbench/finance/migration_status');
      if (!mounted || revision != _revision) return;
      if (_migration?['has_pending_notice'] == true) {
        if (_migrationVisible) return;
        await _showMigration(pending: true);
        if (!mounted || revision != _revision) return;
        if (_migration?['has_pending_notice'] == true) {
          setState(() => _loading = false);
          return;
        }
      }
      final result = await widget.bridge.request('workflow_snapshot', {
        'section': 'finance',
      });
      if (!mounted || revision != _revision) return;
      final page = await widget.bridge.request('workbench/finance/ledger', {
        'offset': _page * _pageSize,
        'limit': _pageSize,
        'month_key': _range == null ? _month : null,
        'start_date': _range == null ? null : _dateKey(_range!.start),
        'end_date': _range == null ? null : _dateKey(_range!.end),
        'account_id': _account.isEmpty ? null : _account,
        'category_id': _category.isEmpty ? null : _category,
        'transaction_type': _type.isEmpty ? null : _type,
        'fund_scope': 'personal',
        'query': _search.text,
      });
      if (!mounted || revision != _revision) return;
      final data = jsonMap(result['data']);
      for (final key in ['accounts', 'cash', 'credit']) {
        data[key] = jsonMaps(data[key]).where((a) => a['fund_scope'] != 'research_group').toList();
      }
      data['transactions'] = page['items'];
      result['data'] = data;
      _ledgerSummary = jsonMap(page['summary']);
      result['category_totals'] = page['category_totals'];
      setState(() {
        _snapshot = result;
        _loading = false;
        if (_account.isNotEmpty && !_accounts.any((a) => a['id'] == _account)) {
          _account = '';
        }
        if (_category != '__none__' &&
            _category.isNotEmpty &&
            !jsonMaps(_data['categories']).any((c) => c['id'] == _category)) {
          _category = '';
        }
        if (widget.focusId != null && widget.focusId != _appliedFocusId) {
          _appliedFocusId = widget.focusId;
          final focused = _transactions
              .where((r) => r['id'] == widget.focusId)
              .firstOrNull;
          if (focused != null) {
            _tab = 'ledger';
            _tabsController.index = 0;
            _month = _rowDate(focused).substring(0, 7);
            _range = null;
            _account = '';
            _category = '';
            _type = '';
            _search.clear();
            _page =
                _filtered.indexWhere((r) => r['id'] == widget.focusId) ~/
                _pageSize;
          }
        }
      });
    } catch (error) {
      if (mounted && revision == _revision) {
        setState(() {
          _error = '$error';
          _loading = false;
        });
      }
    }
  }

  void _changeFilter(VoidCallback change) {
    setState(() {
      change();
      _page = 0;
    });
    _filterTimer?.cancel();
    _filterTimer = Timer(
      const Duration(milliseconds: 250),
      () => unawaited(_load()),
    );
  }

  void _stepMonth(int delta) {
    final anchor =
        DateTime.tryParse('${_month ?? _monthKey(DateTime.now())}-01') ??
        DateTime.now();
    final next = DateTime(anchor.year, anchor.month + delta);
    if (next.year < 1900 || next.year > 2100) return;
    _changeFilter(() {
      _month = _monthKey(next);
      _range = null;
    });
  }

  Future<void> _pickMonth() async {
    final date = await showDatePicker(
      context: context,
      helpText: '选择日期以查看所在月份',
      initialDate:
          DateTime.tryParse('${_month ?? _monthKey(DateTime.now())}-01') ??
          DateTime.now(),
      firstDate: DateTime(1900),
      lastDate: DateTime(2100, 12, 31),
    );
    if (date != null && mounted) {
      _changeFilter(() {
        _month = _monthKey(date);
        _range = null;
      });
    }
  }

  Future<void> _pickRange() async {
    final range = await showDateRangePicker(
      context: context,
      helpText: '按发生日期筛选（存档时区）',
      initialDateRange: _range,
      firstDate: DateTime(1900),
      lastDate: DateTime(2100, 12, 31),
    );
    if (range != null && mounted) _changeFilter(() => _range = range);
  }


  Future<void> _operate(
    String key, {
    JsonMap? record,
    JsonMap defaults = const {},
  }) async {
    if (_busy || _error != null) return;
    if (key == 'create_account' || key == 'update_account') {
      final result = await showDialog<String>(
        context: context,
        barrierDismissible: false,
        builder: (_) => _PersonalAccountDialog(bridge: widget.bridge, accounts: _accounts, account: record),
      );
      if (result != null && mounted) {
        await _load();
        widget.onChanged?.call();
        if (mounted) showAppToast(context, result);
      }
      return;
    }
    final source = _actions.where((a) => a['key'] == key).firstOrNull;
    if (source == null) {
      showAppToast(context, '此操作尚未被后端支持，请更新并重启应用。', isError: true);
      return;
    }
    final operation = <String, dynamic>{...source};
    final fields = jsonMaps(
      source['fields'],
    ).map((f) => <String, dynamic>{...f}).toList();
    for (final field in fields) {
      final name = jsonText(field['key']);
      if (defaults.containsKey(name)) field['default'] = defaults[name];
      if (record != null && name == fields.first['key']) {
        // A row action can only modify the row that the user actually selected.
        field['options'] = [
          {
            'value': record['id'],
            'label': jsonText(
              record['name'],
              jsonText(record['description'], '所选流水'),
            ),
          },
        ];
      }
      if (key == 'update_finance_transaction' && record != null) {
        final type = record['transaction_type'];
        if (name == 'account_id') {
          field['source'] = type == 'credit_expense' ? 'credit' : 'cash';
        }
        if (name == 'counterparty_account_id') {
          field['source'] = type == 'credit_repayment' ? 'credit' : 'cash';
          field['required'] = type == 'transfer' || type == 'credit_repayment';
        }
        if (name == 'category_id') {
          final categoryType = type == 'income'
              ? 'income'
              : type == 'transfer'
              ? 'transfer'
              : type == 'credit_repayment'
              ? 'repayment'
              : 'expense';
          field['options'] = jsonMaps(_data['categories'])
              .where((c) => c['transaction_type'] == categoryType)
              .map((c) => {'value': c['id'], 'label': c['name']})
              .toList();
          // Empty options must not fall back to the unfiltered source.
          field.remove('source');
        }
      }
    }
    if (key == 'update_finance_transaction' &&
        record != null &&
        ![
          'transfer',
          'credit_repayment',
        ].contains(record['transaction_type'])) {
      fields.removeWhere((f) => f['key'] == 'counterparty_account_id');
    }
    operation['fields'] = fields;
    setState(() => _operating = true);
    try {
      final saved = await showDialog<bool>(
        context: context,
        barrierDismissible: false,
        builder: (_) => WorkflowForm(
          bridge: widget.bridge,
          operation: operation,
          data: _data,
          record: record,
        ),
      );
      if (saved == true && mounted) {
        await _load();
        widget.onChanged?.call();
        if (mounted) {
          showAppToast(
            context,
            _error == null ? '已保存，账本与账户余额已同步更新。' : '保存成功，但刷新账本失败，请点击重试。',
            isError: _error != null,
          );
        }
      }
    } finally {
      if (mounted) setState(() => _operating = false);
    }
  }

  int _handledEntryRequest = 0;
  Future<void> _openRequestedEntry() async {
    if (!mounted ||
        _busy ||
        _error != null ||
        _handledEntryRequest == widget.entryRequest) {
      return;
    }
    _handledEntryRequest = widget.entryRequest;
    await _newEntry();
  }

  Future<void> _newEntry() async {
    if (_accounts.isEmpty) {
      await _operate('create_account');
      return;
    }
    final saved = await showQuickEntry(context, widget.bridge, _data);
    if (saved == true) {
      await _load();
      widget.onChanged?.call();
    }
  }

  Future<void> _financeTools({bool reconcile = false}) async {
    final data = {..._data, if (reconcile) 'open_reconciliation': true};
    final openTools = widget.onOpenTools;
    if (openTools != null) {
      openTools(data);
      return;
    }
    await Navigator.of(context).push(
      MaterialPageRoute(
        builder: (_) => PersonalFinancePage(bridge: widget.bridge, data: data),
      ),
    );
    if (mounted) {
      await _load();
      widget.onChanged?.call();
    }
  }

  Future<void> _rowAction(String action, JsonMap row) async {
    if (action == 'copy') {
      await showQuickEntry(context, widget.bridge, _data, copy: row);
      if (mounted) await _load();
    } else if (action == 'refund') {
      final values = await workbenchForm(context, '记录退款', [
        const InputSpec('amount', '退款金额（元）', number: true),
        InputSpec(
          'account_id',
          '实际退款到账账户',
          value: row['account_id'],
          options: recordOptions(_accounts),
        ),
        const InputSpec('occurred_at', '退款时间', dateTime: true),
        const InputSpec('description', '备注', required: false),
        if (jsonMaps(row['splits']).isNotEmpty)
          InputSpec(
            'category_id',
            '退回的原支出分类',
            options: {
              for (final split in jsonMaps(row['splits']))
                jsonText(split['category_id']): jsonText(
                  split['category_name'],
                ),
            },
          ),
      ]);
      if (values != null) {
        try {
          final amount = parseCents(values['amount']);
          await widget.bridge.request('workbench/finance/refund', {
            'transaction_id': row['id'],
            'amount_cents': amount,
            'account_id': values['account_id'],
            'occurred_at': DateTime.parse(
              values['occurred_at'],
            ).toUtc().toIso8601String(),
            'description': values['description'],
            if (values['category_id'] != null)
              'splits': [
                {'category_id': values['category_id'], 'amount_cents': amount},
              ],
          });
          await _load();
          widget.onChanged?.call();
        } catch (error) {
          if (mounted) {
            showAppToast(context, '$error', isError: true);
          }
        }
      }
    } else {
      await _operate(action, record: row);
    }
  }

  Future<void> _advancedEntry() async {
    if (_busy) return;
    final selected = await showModalBottomSheet<String>(
      context: context,
      showDragHandle: true,
      isScrollControlled: true,
      builder: (context) => SafeArea(
        child: SingleChildScrollView(
          child: Padding(
            padding: const EdgeInsets.fromLTRB(20, 0, 20, 24),
            child: Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                const Text(
                  '记下这一笔',
                  style: TextStyle(fontSize: 23, fontWeight: FontWeight.w700),
                ),
                const SizedBox(height: 6),
                Text(
                  '每一笔都进入真实账本，账户余额自动联动。',
                  style: TextStyle(color: AppPalette.of(context).muted),
                ),
                const SizedBox(height: 16),
                for (final item in [
                  (
                    'record_cash_expense',
                    '记支出',
                    '餐饮、交通、学习科研等日常支出',
                    Icons.north_east_rounded,
                    AppPalette.of(context).financeExpense,
                  ),
                  (
                    'record_income',
                    '记收入',
                    '奖学金、助研津贴、报销等收入',
                    Icons.south_west_rounded,
                    AppPalette.of(context).financeIncome,
                  ),
                  (
                    'record_transfer',
                    '账户转账',
                    '现金账户间流转，不计入收支',
                    Icons.swap_horiz_rounded,
                    AppPalette.of(context).accent,
                  ),
                  (
                    'record_credit_expense',
                    '信用消费',
                    '增加信用账户欠款，计入支出',
                    Icons.credit_card_rounded,
                    AppPalette.of(context).financeExpense,
                  ),
                  (
                    'record_repayment',
                    '信用还款',
                    '偿还信用欠款，不重复计算支出',
                    Icons.task_alt_rounded,
                    AppPalette.of(context).accent,
                  ),
                ])
                  ListTile(
                    contentPadding: const EdgeInsets.symmetric(vertical: 6),
                    leading: _iconBadge(item.$4, item.$5),
                    title: Text(item.$2),
                    subtitle: Text(item.$3),
                    trailing: const Icon(Icons.chevron_right_rounded, size: 18),
                    onTap: () => Navigator.pop(context, item.$1),
                  ),
              ],
            ),
          ),
        ),
      ),
    );
    if (selected != null && mounted) await _operate(selected);
  }

  @override
  Widget build(BuildContext context) {
    if (_snapshot.isEmpty && _loading) {
      return _migrationVisible ? const SizedBox.shrink() : const Center(child: CircularProgressIndicator());
    }
    if (_snapshot.isEmpty && _error != null) {
      return Center(
        child: Padding(
          padding: const EdgeInsets.all(24),
          child: _empty(
            context,
            Icons.error_outline_rounded,
            '暂时无法读取账本',
            '同步失败 · $_error',
            action: FilledButton.icon(
              onPressed: _load,
              icon: const Icon(Icons.refresh_rounded),
              label: const Text('重新加载'),
            ),
          ),
        ),
      );
    }
    final visible = _filtered;
    final totals = FinanceTotals(
      _cents(_ledgerSummary['income_cents']),
      _cents(_ledgerSummary['expense_cents']),
      _cents(_ledgerSummary['spent_cents']),
      _cents(_ledgerSummary['transaction_count']),
    );
    return ColoredBox(
      color: AppPalette.of(context).canvas,
      child: LayoutBuilder(
        builder: (context, constraints) {
          final narrow = constraints.maxWidth < 650;
          return Stack(
            children: [
              ListView(
                padding: EdgeInsets.all(narrow ? 16 : 28),
                children: [
                  _header(narrow),
                  const SizedBox(height: 22),
                  _metrics(constraints.maxWidth - (narrow ? 32 : 56)),
                  if (!_loading && _error == null && _accounts.isEmpty) ...[
                    const SizedBox(height: 18),
                    Card(
                      child: Padding(
                        padding: const EdgeInsets.all(20),
                        child: Wrap(
                          spacing: 12,
                          runSpacing: 8,
                          children: [
                            const Text('还没有个人账户。先创建一个账户开始记录'),
                            FilledButton(
                              onPressed: _busy ? null : () => _operate('create_account'),
                              child: const Text('新建个人账户'),
                            ),
                          ],
                        ),
                      ),
                    ),
                  ],
                  const SizedBox(height: 22),
                  if (_error != null) ...[
                    _panel(
                      child: Row(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Icon(
                            Icons.error_outline_rounded,
                            color: AppPalette.of(context).danger,
                          ),
                          const SizedBox(width: 10),
                          Expanded(
                            child: Text(
                              '同步失败，下方为上次成功读取的数据。\n$_error',
                              style: TextStyle(
                                color: AppPalette.of(context).danger,
                              ),
                            ),
                          ),
                          TextButton(
                            onPressed: _loading ? null : _load,
                            child: const Text('重试'),
                          ),
                        ],
                      ),
                    ),
                    const SizedBox(height: 16),
                  ],
                  if (_tab == 'ledger' && !_compact && _accounts.isNotEmpty)
                    _overviewPreview(visible),
                  const SizedBox(height: 24),
                  _tabs(),
                  const SizedBox(height: 18),
                  if (!_compact && widget.reviewPanel != null) ...[
                    KeyedSubtree(
                      key: ValueKey('finance-review-$_revision'),
                      child: widget.reviewPanel!,
                    ),
                    const SizedBox(height: 18),
                  ],
                  if (_tab == 'ledger') ...[
                    if (_compact)
                      Align(
                        alignment: Alignment.centerLeft,
                        child: TextButton.icon(
                          onPressed: () =>
                              setState(() => _showFilters = !_showFilters),
                          icon: Icon(
                            _showFilters
                                ? Icons.expand_less
                                : Icons.filter_list,
                          ),
                          label: Text(
                            '${_month ?? '全部时间'} · ${_showFilters ? '收起筛选' : '日期、账户与分类筛选'}',
                          ),
                        ),
                      ),
                    if (!_compact || _showFilters) ...[
                      _filters(),
                      const SizedBox(height: 18),
                    ],
                    if (constraints.maxWidth >= 1160)
                      Row(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Expanded(child: _ledger(visible, totals)),
                          const SizedBox(width: 20),
                          SizedBox(
                            width: 292,
                            child: Column(
                              children: [
                                _budgetCard(),
                                const SizedBox(height: 18),
                                const Text('分类消费与超支请查看分类预算'),
                              ],
                            ),
                          ),
                        ],
                      )
                    else ...[
                      _ledger(visible, totals),
                      const SizedBox(height: 18),
                      _responsiveCards([
                        _budgetCard(),
                        _categoryChart(visible),
                      ], minimumWidth: 280),
                    ],
                  ],
                  if (_tab == 'accounts') _accountSection(),
                  if (_tab == 'budgets') _budgetSection(),
                  if (_tab == 'categories') _categorySection(),
                  const SizedBox(height: 24),
                  Text(
                    '本地账本 · 金额精确到分 · 转账、还款与余额校准不计入收入或支出',
                    textAlign: TextAlign.center,
                    style: TextStyle(
                      fontSize: 14,
                      color: AppPalette.of(context).muted,
                    ),
                  ),
                ],
              ),
              if (_loading && !_migrationVisible)
                const Positioned(
                  top: 0,
                  left: 0,
                  right: 0,
                  child: LinearProgressIndicator(minHeight: 3),
                ),
            ],
          );
        },
      ),
    );
  }

  Widget _header(bool narrow) {
    final title = Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        const Text('财务 / 个人财务'),
        const SizedBox(height: AppSpace.xs),
        Text(
          '个人财务',
          style: TextStyle(
            fontSize: 30,
            color: AppPalette.of(context).ink,
            fontWeight: FontWeight.w700,
          ),
        ),
        const SizedBox(height: AppSpace.xs),
        const Text('只统计你本人的资金，不与课题组经费合并'),
        const SizedBox(height: AppSpace.sm),
        Chip(
          avatar: Icon(Icons.person_outline_rounded, color: AppPalette.of(context).personalAccent),
          backgroundColor: AppPalette.of(context).personalAccentSoft,
          label: Text('个人账本 · 全部平台 · 截至 ${DateTime.now().toString().substring(0, 16)}',
            style: TextStyle(color: AppPalette.of(context).personalAccent)),
        ),
      ],
    );
    final controls = Wrap(
      alignment: narrow ? WrapAlignment.start : WrapAlignment.end,
      spacing: AppSpace.sm,
      runSpacing: AppSpace.sm,
      crossAxisAlignment: WrapCrossAlignment.center,
      children: [
        OutlinedButton(
          onPressed: _migration == null || _loading ? null : () => _showMigration(pending: false),
          child: const Text('口径说明'),
        ),
        FilledButton.icon(
          onPressed: _busy || _error != null ? null : _newEntry,
          style: FilledButton.styleFrom(
            backgroundColor: AppPalette.of(context).accent,
            padding: const EdgeInsets.symmetric(horizontal: 22, vertical: 18),
          ),
          icon: const Icon(Icons.add_rounded, size: 20),
          label: const Text('记一笔'),
        ),
        OutlinedButton.icon(
          onPressed: _busy || _error != null
              ? null
              : () => _operate('create_account'),
          icon: const Icon(Icons.account_balance_wallet_outlined, size: 17),
          label: const Text('新增个人账户'),
        ),
        OutlinedButton(
          onPressed: () => showGeneralDialog<void>(
            context: context,
            barrierDismissible: true,
            barrierLabel: '关闭平台辅助视图',
            pageBuilder: (context, _, _) => LayoutBuilder(
              builder: (context, constraints) => Align(
                alignment: Alignment.centerRight,
                child: Container(
                  width: constraints.maxWidth < 960 ? constraints.maxWidth : 420,
                  height: constraints.maxHeight,
                  foregroundDecoration: BoxDecoration(
                    border: Border(
                      left: BorderSide(color: AppPalette.of(context).line),
                    ),
                  ),
                  decoration: const BoxDecoration(
                    boxShadow: [
                      BoxShadow(
                        color: Color(0x241B2528),
                        blurRadius: 32,
                        offset: Offset(-6, 0),
                      ),
                    ],
                  ),
                  child: PlatformSheet(bridge: widget.bridge),
                ),
              ),
            ),
          ),
          child: const Text('按平台查看（辅助）'),
        ),
        OutlinedButton(
          onPressed: () => showDialog<void>(context: context,
            builder: (_) => FinanceAuditDialog(bridge: widget.bridge)),
          child: const Text('质量校验'),
        ),
        OutlinedButton(
          onPressed: _busy ? null : _advancedEntry,
          child: const Text('转账 / 还款'),
        ),
        OutlinedButton(
          onPressed: _busy ? null : _financeTools,
          child: const Text('预算 / 导入 / 对账'),
        ),
        OutlinedButton(
          onPressed: _busy ? null : () => _financeTools(reconcile: true),
          child: const Text('对账'),
        ),
        Wrap(
          spacing: AppSpace.sm,
          runSpacing: AppSpace.sm,
          crossAxisAlignment: WrapCrossAlignment.center,
          children: [
            FilterChip(
              label: const Text('紧凑视图'),
              selected: _compact,
              onSelected: (value) => setState(() => _compact = value),
            ),
            IconButton.outlined(
              tooltip: '刷新账本',
              onPressed: _busy ? null : _load,
              icon: const Icon(Icons.refresh_rounded, size: 19),
            ),
            IconButton.outlined(
              tooltip: '备份与后台任务',
              onPressed:
                  widget.onOpenJobs ??
                  () => Navigator.of(context).push(
                    MaterialPageRoute(
                      builder: (_) => WorkbenchJobsPage(bridge: widget.bridge),
                    ),
                  ),
              icon: const Icon(Icons.backup_outlined),
            ),
          ],
        ),
      ],
    );
    if (narrow) {
      return Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [title, const SizedBox(height: 18), controls],
      );
    }
    return Row(
      children: [
        Expanded(child: title),
        const SizedBox(width: 14),
        Expanded(
          child: Align(alignment: Alignment.centerRight, child: controls),
        ),
      ],
    );
  }

  Widget _metrics(double width) {
    final summary = jsonMap(_snapshot['summary']);
    final palette = AppPalette.of(context);
    final cardWidth = width >= 750 ? (width - 28) / 3 : width;
    final debt = _cents(summary['personal_credit_debt_cents']);
    return Wrap(
      spacing: 14,
      runSpacing: 14,
      children: [
        for (final metric in [
          ('剩余总额 · 全部平台', 'personal_available_cash_cents', palette.ink, null,
            '有效现金账户 ${_cents(summary['personal_cash_account_count'])} 个'),
          ('累计收入', 'personal_income_cents', palette.financeIncome, true, ''),
          ('累计支出', 'personal_expense_cents', palette.financeExpense, false, '含现金与信用消费，已扣退款'),
        ])
          SizedBox(
            width: cardWidth,
            child: _panel(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Row(
                    mainAxisAlignment: MainAxisAlignment.spaceBetween,
                    children: [
                      Expanded(child: Text(metric.$1)),
                      if (metric.$4 == null)
                        IconButton(
                          visualDensity: VisualDensity.compact,
                          tooltip: '仅汇总有效且计入总额的个人现金账户，不受平台辅助视图影响',
                          onPressed: () => showDialog<void>(
                            context: context,
                            builder: (context) => const AlertDialog(
                              content: Text('仅汇总有效且计入总额的个人现金账户，不受平台辅助视图影响'),
                            ),
                          ),
                          icon: const Icon(Icons.info_outline),
                        ),
                    ],
                  ),
                  const SizedBox(height: AppSpace.sm),
                  _amount(_cents(summary[metric.$2]), color: metric.$3, size: 34, income: metric.$4),
                  const SizedBox(height: AppSpace.sm),
                  if (metric.$5.isNotEmpty) Text(metric.$5),
                  if (metric.$4 == null && debt > 0) ...[
                    const SizedBox(height: AppSpace.sm),
                    TextButton(
                      onPressed: () {
                        setState(() => _tab = 'accounts');
                        _tabsController.animateTo(1);
                        WidgetsBinding.instance.addPostFrameCallback((_) {
                          final target = _creditSection.currentContext;
                          if (target != null) Scrollable.ensureVisible(target);
                        });
                      },
                      child: Text('信用负债 ${financeMoney(debt)} · 另列 →'),
                    ),
                  ],
                ],
              ),
            ),
          ),
      ],
    );
  }

  Widget _tabs() {
    const tabs = [
      ('ledger', '收支明细', Icons.receipt_long_outlined),
      ('accounts', '我的账户', Icons.account_balance_wallet_outlined),
      ('budgets', '预算与储蓄', Icons.donut_large_rounded),
      ('categories', '分类管理', Icons.grid_view_rounded),
    ];
    return TabBar(
      controller: _tabsController,
      isScrollable: true,
      tabAlignment: TabAlignment.start,
      onTap: (index) => setState(() => _tab = tabs[index].$1),
      tabs: [
        for (final tab in tabs)
          Tab(
            child: Row(
              mainAxisSize: MainAxisSize.min,
              children: [
                Icon(tab.$3, size: 17),
                const SizedBox(width: AppSpace.sm),
                Text(tab.$2),
              ],
            ),
          ),
      ],
    );
  }

  final _creditSection = GlobalKey();

  Widget _overviewPreview(List<JsonMap> recent) {
    final active = _accounts.where((a) => a['status'] == 'active' &&
        _flag(a['is_cash_account']) && _flag(a['include_in_available']));
    final credit = _accounts.where((a) => _flag(a['is_credit_account']));
    return Padding(
      padding: const EdgeInsets.only(top: 16),
      child: _panel(
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            const Text('我的账户', style: AppText.emphasis),
            for (final row in active.take(3))
              ListTile(title: Text(jsonText(row['name'])),
                subtitle: _legacyPlatform(row),
                trailing: Text(financeMoney(_cents(row['balance_cents'])))),
            if (credit.isNotEmpty) ...[
              const Text('信用账户（不计入剩余总额）', style: AppText.emphasis),
              for (final row in credit.take(3))
                ListTile(
                  title: Text(jsonText(row['name'])),
                  subtitle: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                    if (_legacyPlatform(row) case final chip?) chip,
                    Text("当前欠款 ${financeMoney(_cents(row['current_debt_cents']))}"
                    "${row['credit_limit_cents'] == null ? '' : ' · 可用额度 ${financeMoney(_cents(row['credit_limit_cents']) - _cents(row['current_debt_cents']))}'}"),
                  ]),
                ),
            ],
            Row(
              mainAxisAlignment: MainAxisAlignment.spaceBetween,
              children: [
                const Text('近期流水', style: AppText.emphasis),
                TextButton(
                  onPressed: () {
                    final target = _ledgerSection.currentContext;
                    if (target != null) Scrollable.ensureVisible(target);
                  },
                  child: const Text('查看全部'),
                ),
              ],
            ),
            for (final row in recent.take(3))
              ListTile(title: Text(jsonText(row['name'], jsonText(row['description'])))),
          ],
        ),
      ),
    );
  }

  final _ledgerSection = GlobalKey();

  Widget _filters() => _panel(
    child: Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Wrap(
          spacing: 8,
          runSpacing: 8,
          crossAxisAlignment: WrapCrossAlignment.center,
          children: [
            IconButton(
              tooltip: '上个月',
              onPressed: () => _stepMonth(-1),
              icon: const Icon(Icons.chevron_left_rounded),
            ),
            OutlinedButton.icon(
              onPressed: _pickMonth,
              icon: const Icon(Icons.calendar_month_outlined, size: 17),
              label: Text(_range == null ? _periodLabel : '选择月份'),
            ),
            IconButton(
              tooltip: '下个月',
              onPressed: () => _stepMonth(1),
              icon: const Icon(Icons.chevron_right_rounded),
            ),
            TextButton(
              onPressed: () => _changeFilter(() {
                _month = _monthKey(DateTime.now());
                _range = null;
              }),
              child: const Text('本月'),
            ),
            TextButton(
              onPressed: () => _changeFilter(() {
                _month = null;
                _range = null;
              }),
              child: const Text('全部时间'),
            ),
            OutlinedButton.icon(
              onPressed: _pickRange,
              icon: const Icon(Icons.date_range_outlined, size: 17),
              label: Text(_range == null ? '自定义日期' : _periodLabel),
            ),
          ],
        ),
        const SizedBox(height: 14),
        LayoutBuilder(
          builder: (context, constraints) {
            final width = constraints.maxWidth;
            final columns = width >= 1000
                ? 5
                : width >= 550
                ? 3
                : width >= 330
                ? 2
                : 1;
            final itemWidth = (width - (columns - 1) * 10) / columns;
            return Wrap(
              spacing: 10,
              runSpacing: 10,
              children: [
                SizedBox(
                  width: itemWidth,
                  child: TextField(
                    controller: _search,
                    decoration: _inputDecoration(
                      context,
                      '搜索备注、分类或金额',
                      icon: Icons.search_rounded,
                    ),
                    onChanged: (_) => _changeFilter(() {}),
                  ),
                ),
                SizedBox(
                  width: itemWidth,
                  child: _dropdown(
                    context,
                    '账户',
                    _account,
                    {
                      '': '全部账户',
                      for (final a in _accounts)
                        jsonText(a['id']): jsonText(a['name']),
                    },
                    (value) => _changeFilter(() => _account = value),
                  ),
                ),
                SizedBox(
                  width: itemWidth,
                  child: _dropdown(
                    context,
                    '分类',
                    _category,
                    {
                      '': '全部分类',
                      '__none__': '未分类',
                      for (final c in jsonMaps(_data['categories']))
                        jsonText(
                          c['id'],
                        ): '${c['name']} · ${_categoryTypes[c['transaction_type']] ?? ''}',
                    },
                    (value) => _changeFilter(() => _category = value),
                  ),
                ),
                SizedBox(
                  width: itemWidth,
                  child: _dropdown(context, '类型', _type, {
                    '': '全部类型',
                    'expense': '所有支出',
                    ..._types,
                  }, (value) => _changeFilter(() => _type = value)),
                ),
              ],
            );
          },
        ),
        const SizedBox(height: 8),
        Row(
          children: [
            Expanded(
              child: Text(
                '按存档时区发生日期筛选 · 下方统计涵盖全部匹配流水',
                style: TextStyle(
                  fontSize: 13,
                  color: AppPalette.of(context).muted,
                ),
              ),
            ),
            TextButton(
              onPressed: () => _changeFilter(() {
                _search.clear();
                _account = '';
                _category = '';
                _type = '';
                    _range = null;
                _month = _monthKey(DateTime.now());
              }),
              child: const Text('重置'),
            ),
          ],
        ),
      ],
    ),
  );

  Widget _ledger(List<JsonMap> rows, FinanceTotals totals) {
    final pageCount = math.max(1, (totals.count / _pageSize).ceil());
    final page = _page.clamp(0, pageCount - 1);
    final shown = rows;
    return _panel(
      padding: EdgeInsets.zero,
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Padding(
            padding: const EdgeInsets.all(20),
            child: Wrap(
              spacing: 14,
              runSpacing: 8,
              crossAxisAlignment: WrapCrossAlignment.center,
              children: [
                Text(
                  '最近流水',
                  key: _ledgerSection,
                  style: TextStyle(
                    fontSize: 17,
                    fontWeight: FontWeight.w700,
                    color: AppPalette.of(context).ink,
                  ),
                ),
                _pill('${totals.count} 笔流水', AppPalette.of(context).accent),
              ],
            ),
          ),
          Divider(height: 1, color: AppPalette.of(context).line),
          if (rows.isEmpty)
            Padding(
              padding: const EdgeInsets.all(24),
              child: _empty(
                context,
                Icons.receipt_long_outlined,
                _transactions.isEmpty ? '账本从这里开始' : '没有匹配的流水',
                _transactions.isEmpty
                    ? '先添加账户与期初余额，再记下第一笔收入或支出。'
                    : '试试其他月份，或清除账户、分类和搜索条件。',
                action: _transactions.isEmpty
                    ? FilledButton.icon(
                        onPressed: _busy || _error != null
                            ? null
                            : _accounts.isEmpty
                            ? () => _operate('create_account')
                            : _newEntry,
                        icon: const Icon(Icons.add_rounded),
                        label: Text(_accounts.isEmpty ? '添加第一个账户' : '记第一笔'),
                      )
                    : null,
              ),
            ),
          for (var index = 0; index < shown.length; index++) ...[
            if (index == 0 ||
                _rowDate(shown[index]) != _rowDate(shown[index - 1]))
              Container(
                padding: const EdgeInsets.symmetric(
                  horizontal: 20,
                  vertical: 10,
                ),
                color: AppPalette.of(context).surfaceAlt,
                child: Text(
                  _rowDate(shown[index]),
                  style: TextStyle(
                    color: AppPalette.of(context).muted,
                    fontSize: 14,
                    fontWeight: FontWeight.w600,
                  ),
                ),
              ),
            _transactionRow(shown[index]),
          ],
          if (rows.isNotEmpty)
            Padding(
              padding: const EdgeInsets.fromLTRB(16, 12, 16, 12),
              child: Wrap(
                alignment: WrapAlignment.spaceBetween,
                crossAxisAlignment: WrapCrossAlignment.center,
                spacing: 10,
                runSpacing: 8,
                children: [
                  Text(
                    '显示 ${page * _pageSize + 1}–${page * _pageSize + rows.length} / ${totals.count} 笔',
                    style: TextStyle(
                      fontSize: 14,
                      color: AppPalette.of(context).muted,
                    ),
                  ),
                  Row(
                    mainAxisSize: MainAxisSize.min,
                    children: [
                      IconButton(
                        tooltip: '上一页',
                        onPressed: page == 0
                            ? null
                            : () {
                                setState(() => _page = page - 1);
                                _load();
                              },
                        icon: const Icon(Icons.chevron_left_rounded),
                      ),
                      Text(
                        '${page + 1} / $pageCount',
                        style: TextStyle(
                          fontSize: 14,
                          color: AppPalette.of(context).muted,
                        ),
                      ),
                      IconButton(
                        tooltip: '下一页',
                        onPressed: page + 1 == pageCount
                            ? null
                            : () {
                                setState(() => _page = page + 1);
                                _load();
                              },
                        icon: const Icon(Icons.chevron_right_rounded),
                      ),
                    ],
                  ),
                ],
              ),
            ),
        ],
      ),
    );
  }

  Widget _transactionRow(JsonMap row) {
    final type = row['refund_of'] != null
        ? 'refund'
        : jsonText(row['transaction_type']);
    final income = type == 'income',
        expense = type != 'refund' && _isExpense(row);
    final color = income
        ? AppPalette.of(context).financeIncome
        : expense
        ? AppPalette.of(context).financeExpense
        : AppPalette.of(context).ink;
    final icon = income
        ? Icons.south_west_rounded
        : expense
        ? Icons.north_east_rounded
        : type == 'adjustment'
        ? Icons.tune_rounded
        : Icons.swap_horiz_rounded;
    final title = jsonText(row['description']).trim().isNotEmpty
        ? jsonText(row['description'])
        : jsonText(row['category_name'], _types[type] ?? '流水');
    final account = jsonText(row['account_name'], '账户');
    final counterparty = jsonText(row['counterparty_name']);
    final time = localDateTime(row['occurred_at']);
    final clock = time == null
        ? ''
        : '${time.hour.toString().padLeft(2, '0')}:${time.minute.toString().padLeft(2, '0')}';
    return Container(
      key: ValueKey('finance-transaction-${row['id']}'),
      decoration: BoxDecoration(
        color: widget.focusId == row['id']
            ? AppPalette.of(context).accentSoft
            : null,
        border: Border(
          bottom: BorderSide(color: AppPalette.of(context).line, width: .6),
        ),
      ),
      padding: const EdgeInsets.fromLTRB(18, 14, 8, 14),
      child: Material(
        type: MaterialType.transparency,
        child: InkWell(
          mouseCursor: SystemMouseCursors.click,
          onDoubleTap: () => _showTransaction(row),
          child: LayoutBuilder(
            builder: (context, constraints) {
              final narrow = constraints.maxWidth < 460;
              final details = Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(
                    title,
                    maxLines: 2,
                    overflow: TextOverflow.ellipsis,
                    style: TextStyle(
                      color: AppPalette.of(context).ink,
                      fontSize: 14,
                      fontWeight: FontWeight.w600,
                    ),
                  ),
                  const SizedBox(height: 5),
                  Text(
                    '$account${counterparty.isNotEmpty ? ' → $counterparty' : ''} · $clock',
                    style: TextStyle(
                      fontSize: 13,
                      color: AppPalette.of(context).muted,
                    ),
                  ),
                  const SizedBox(height: 7),
                  Wrap(
                    spacing: 5,
                    runSpacing: 5,
                    children: [
                      _pill(_types[type] ?? type, color),
                      if (row['voucher_id'] != null) _pill('??', AppPalette.of(context).muted),
                      if (row['reconciled_at'] != null)
                        _pill('已核对', AppPalette.of(context).success),
                      if (jsonMaps(row['splits']).isNotEmpty)
                        _pill('多分类拆分', AppPalette.of(context).accent),
                      if (jsonText(row['category_name']).isNotEmpty)
                        _pill(
                          jsonText(row['category_name']),
                          AppPalette.of(context).muted,
                        ),
                      if (expense && !_flag(row['affects_budget']))
                        _pill('不计预算', AppPalette.of(context).muted),
                    ],
                  ),
                ],
              );
              final money = Text(
                income || expense
                    ? financeSignedMoney(
                        _cents(row['amount_cents']),
                        income: income,
                      )
                    : financeMoney(_cents(row['amount_cents'])),
                textAlign: TextAlign.right,
                style: AppText.metric.copyWith(color: color, fontSize: 16),
              );
              final menu = PopupMenuButton<String>(
                tooltip: '流水操作',
                enabled: !_busy && _error == null,
                onSelected: (key) => _rowAction(key, row),
                itemBuilder: (_) => [
                  if (_isExpense(row) || type == 'income')
                    const PopupMenuItem(value: 'copy', child: Text('复制为新流水')),
                  if (_isExpense(row))
                    const PopupMenuItem(value: 'refund', child: Text('记录退款')),
                  if (type != 'adjustment' &&
                      type != 'refund' &&
                      jsonMaps(row['splits']).isEmpty)
                    const PopupMenuItem(
                      value: 'update_finance_transaction',
                      child: Text('编辑流水'),
                    ),
                  const PopupMenuItem(
                    value: 'delete_finance_transaction',
                    child: Text('撤销流水并反向记账'),
                  ),
                ],
              );
              return Row(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  if (!narrow) ...[
                    _iconBadge(icon, color),
                    const SizedBox(width: 12),
                  ],
                  Expanded(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        details,
                        if (narrow) ...[const SizedBox(height: 10), money],
                      ],
                    ),
                  ),
                  if (!narrow) ...[
                    const SizedBox(width: 12),
                    Expanded(
                      child: Padding(
                        padding: const EdgeInsets.only(top: 8),
                        child: Align(
                          alignment: Alignment.centerRight,
                          child: money,
                        ),
                      ),
                    ),
                  ],
                  menu,
                ],
              );
            },
          ),
        ),
      ),
    );
  }

  void _showTransaction(JsonMap row) {
    showDialog<void>(
      context: context,
      builder: (context) => AlertDialog(
        title: Text(recordTitle(row, fallback: '流水详情')),
        content: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text(
              financeMoney(_cents(row['amount_cents'])),
              style: AppText.metric,
            ),
            Text(jsonText(row['account_name'])),
            Text(localDateTimeLabel(row['occurred_at'])),
            if (jsonText(row['description']).isNotEmpty)
              Text(jsonText(row['description'])),
          ],
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(context),
            child: const Text('关闭'),
          ),
        ],
      ),
    );
  }

  Widget _budgetCard() {
    final budget = jsonMaps(
      _data['budgets'],
    ).where((b) => b['month_key'] == _budgetMonth).firstOrNull;
    final total = _cents(budget?['total_budget_cents']);
    final spent = _cents(budget?['spent_cents']);
    final remaining = total - spent;
    final percentage = total > 0 ? spent / total : 0.0;
    return _panel(
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Row(
            children: [
              Icon(
                Icons.donut_large_rounded,
                color: AppPalette.of(context).accent,
                size: 18,
              ),
              const SizedBox(width: 8),
              Expanded(
                child: Text(
                  '月度预算',
                  style: TextStyle(
                    color: AppPalette.of(context).ink,
                    fontWeight: FontWeight.w700,
                    fontSize: 16,
                  ),
                ),
              ),
              IconButton(
                tooltip: '设置月度预算',
                onPressed: _busy || _error != null
                    ? null
                    : () => _editBudget(budget),
                icon: const Icon(Icons.edit_outlined, size: 18),
              ),
            ],
          ),
          Text(
            '$_budgetMonth · ${budget?['fund_scope'] == 'personal'
                ? '个人资金'
                : budget?['fund_scope'] == 'research_group'
                ? '课题组资金'
                : '全部资金（历史范围）'} · 不随明细筛选',
            style: TextStyle(color: AppPalette.of(context).muted, fontSize: 13),
          ),
          const SizedBox(height: 20),
          Text(
            budget == null
                ? '为这个月留一点余量'
                : remaining < 0
                ? '已超出预算'
                : '预算剩余',
            style: TextStyle(color: AppPalette.of(context).muted, fontSize: 14),
          ),
          const SizedBox(height: 7),
          if (budget != null)
            _amount(
              remaining.abs(),
              color: remaining < 0
                  ? AppPalette.of(context).warning
                  : AppPalette.of(context).accent,
              size: 26,
            )
          else
            Text(
              '尚未设置',
              style: TextStyle(
                fontSize: 25,
                color: AppPalette.of(context).accent,
                fontWeight: FontWeight.w700,
              ),
            ),
          const SizedBox(height: 18),
          ClipRRect(
            borderRadius: BorderRadius.circular(8),
            child: LinearProgressIndicator(
              value: percentage.clamp(0, 1).toDouble(),
              minHeight: 8,
              backgroundColor: AppPalette.of(context).accentSoft,
              valueColor: AlwaysStoppedAnimation(
                remaining < 0
                    ? AppPalette.of(context).warning
                    : AppPalette.of(context).accent,
              ),
            ),
          ),
          const SizedBox(height: 10),
          Wrap(
            alignment: WrapAlignment.spaceBetween,
            spacing: 8,
            runSpacing: 6,
            children: [
              Text(
                '已用 ${financeMoney(spent)}',
                style: AppText.numeric.copyWith(
                  color: AppPalette.of(context).muted,
                  fontSize: 14,
                ),
              ),
              Text(
                budget == null ? '未设上限' : '预算 ${financeMoney(total)}',
                style: AppText.numeric.copyWith(
                  color: AppPalette.of(context).muted,
                  fontSize: 14,
                ),
              ),
            ],
          ),
          if (budget != null && remaining < 0) _financeWarning(context, '超支'),
          if (budget != null && total > 0)
            Padding(
              padding: const EdgeInsets.only(top: 8),
              child: Text(
                '已使用 ${(percentage * 100).toStringAsFixed(1)}%',
                style: TextStyle(
                  color: remaining < 0
                      ? AppPalette.of(context).warning
                      : AppPalette.of(context).accent,
                  fontSize: 14,
                ),
              ),
            ),
          const SizedBox(height: 16),
          OutlinedButton(
            onPressed: _busy || _error != null
                ? null
                : () => _editBudget(budget),
            child: Text(budget == null ? '设置本月预算' : '调整月度预算'),
          ),
        ],
      ),
    );
  }

  void _editBudget(JsonMap? budget) => _operate(
    'create_or_update_budget',
    defaults: {
      'month_key': budget?['month_key'] ?? _budgetMonth,
      if (budget != null)
        'amount_cents': _decimal(_cents(budget['total_budget_cents'])),
      if (budget != null) 'notes': budget['notes'],
    },
  );

  Widget _categoryChart(List<JsonMap> rows) {
    final amounts = <String, int>{
      for (final row in jsonMaps(_snapshot['category_totals']))
        jsonText(row['name']): _cents(row['expense_cents']),
    };
    final entries = amounts.entries.toList()
      ..sort((a, b) => b.value.compareTo(a.value));
    final total = entries.fold<int>(0, (sum, entry) => sum + entry.value);
    final chart = entries.take(5).toList();
    if (entries.length > 5) {
      chart.add(
        MapEntry(
          '其余 ${entries.length - 5} 个分类',
          entries.skip(5).fold<int>(0, (sum, entry) => sum + entry.value),
        ),
      );
    }
    return _panel(
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Text(
            '支出花在哪里',
            style: TextStyle(
              fontSize: 16,
              fontWeight: FontWeight.w700,
              color: AppPalette.of(context).ink,
            ),
          ),
          const SizedBox(height: 6),
          Text(
            '当前筛选范围 · 现金与信用消费',
            style: TextStyle(fontSize: 13, color: AppPalette.of(context).muted),
          ),
          const SizedBox(height: 20),
          if (chart.isEmpty)
            Padding(
              padding: EdgeInsets.symmetric(vertical: 12),
              child: Text(
                '这里还没有支出。\n记账后，分类分布会自然呈现。',
                style: TextStyle(
                  color: AppPalette.of(context).muted,
                  height: 1.8,
                  fontSize: 13,
                ),
              ),
            ),
          for (var i = 0; i < chart.length; i++)
            Padding(
              padding: const EdgeInsets.only(bottom: 17),
              child: Column(
                children: [
                  Row(
                    children: [
                      Expanded(
                        child: Text(
                          chart[i].key,
                          style: TextStyle(
                            fontSize: 14,
                            color: AppPalette.of(context).ink,
                          ),
                          overflow: TextOverflow.ellipsis,
                        ),
                      ),
                      Text(
                        financeMoney(chart[i].value),
                        style: AppText.numeric.copyWith(
                          fontSize: 14,
                          fontWeight: FontWeight.w600,
                          color: AppPalette.of(context).muted,
                        ),
                      ),
                    ],
                  ),
                  const SizedBox(height: 8),
                  ClipRRect(
                    borderRadius: BorderRadius.circular(8),
                    child: LinearProgressIndicator(
                      minHeight: 6,
                      value: total <= 0
                          ? 0
                          : (chart[i].value / total).clamp(0, 1),
                      backgroundColor: AppPalette.of(context).surfaceAlt,
                      valueColor: AlwaysStoppedAnimation(
                        [
                          AppPalette.of(context).accent,
                          AppPalette.of(context).accent,
                          AppPalette.of(context).warning,
                          AppPalette.of(context).muted,
                          AppPalette.of(context).success,
                          AppPalette.of(context).muted,
                        ][i],
                      ),
                    ),
                  ),
                ],
              ),
            ),
        ],
      ),
    );
  }

  Widget _accountSection() {
    final summary = jsonMap(_snapshot['summary']);
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        _sectionHeading(
          context,
          '让资金各归其位',
          '现金账户与信用账户分开管理，期初余额不计作收入。',
          action: OutlinedButton.icon(
            onPressed: _busy || _error != null
                ? null
                : () => _operate('create_account'),
            icon: const Icon(Icons.add_rounded, size: 18),
            label: const Text('新增账户'),
          ),
        ),
        const SizedBox(height: 18),
        _panel(
          child: Wrap(
            spacing: 28,
            runSpacing: 12,
            children: [
              Text(
                '信用欠款  ${financeMoney(_cents(summary['personal_credit_debt_cents']))}',
                style: AppText.numeric.copyWith(
                  color: AppPalette.of(context).financeExpense,
                  fontWeight: FontWeight.w600,
                ),
              ),
              Text(
                '逾期账户  ${_cents(summary['personal_overdue_debt_count'])}',
                style: TextStyle(color: AppPalette.of(context).muted),
              ),
              Text(
                '全部账户  ${_accounts.length}',
                style: TextStyle(color: AppPalette.of(context).muted),
              ),
            ],
          ),
        ),
        const SizedBox(height: 18),
        if (_accounts.isEmpty)
          _panel(
            child: _empty(
              context,
              Icons.account_balance_wallet_outlined,
              '还没有账户',
              '新建个人账户后，即可记录余额与流水。',
            ),
          ),
        for (final group in [
          ('个人有效账户', _accounts.where((a) => !_flag(a['is_credit_account']) &&
              a['status'] == 'active' && _flag(a['include_in_available']))),
          ('未计入剩余总额账户', _accounts.where((a) => !_flag(a['is_credit_account']) &&
              (a['status'] != 'active' || !_flag(a['include_in_available'])))),
          ('信用账户（不计入剩余总额）', _accounts.where((a) => _flag(a['is_credit_account']))),
        ]) ...[
          const SizedBox(height: 14),
          Text(group.$1,
            key: group.$1 == '信用账户（不计入剩余总额）' ? _creditSection : null,
            style: AppText.emphasis),
          if (group.$1 == '未计入剩余总额账户') ...[
            const Text('仍保留账户与流水，不计入剩余总额'),
            const SizedBox(height: AppSpace.sm),
          ],
          const SizedBox(height: AppSpace.md),
          _responsiveCards(group.$2.map(_accountCard).toList(), minimumWidth: 280),
        ],
      ],
    );
  }

  Widget? _legacyPlatform(JsonMap account) {
    final pre = jsonText(account['pre_migration_platform']);
    if (pre.isEmpty) return null;
    return Align(alignment: Alignment.centerLeft,
      child: _pill('迁移前平台：${financePlatformLabels[pre] ?? pre}', AppPalette.of(context).muted));
  }

  Widget _accountCard(JsonMap account) {
    final credit = _flag(account['is_credit_account']);
    final disabled = account['status'] == 'disabled';
    final color = disabled
        ? AppPalette.of(context).muted
        : credit
        ? AppPalette.of(context).financeExpense
        : AppPalette.of(context).accent;
    final debt = _cents(account['current_debt_cents']);
    final due = jsonText(account['due_date']);
    final overdue =
        credit &&
        debt > 0 &&
        due.isNotEmpty &&
        due.compareTo(_dateKey(DateTime.now())) < 0;
    return _panel(
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Row(
            children: [
              _iconBadge(
                credit
                    ? Icons.credit_card_rounded
                    : Icons.account_balance_wallet_outlined,
                color,
              ),
              const SizedBox(width: 12),
              Expanded(
                child: Text(
                  jsonText(account['name']),
                  style: TextStyle(
                    fontSize: 16,
                    color: AppPalette.of(context).ink,
                    fontWeight: FontWeight.w700,
                  ),
                ),
              ),
              PopupMenuButton<String>(
                tooltip: '账户操作',
                enabled: !_busy && _error == null,
                onSelected: (key) async {
                  if (key == 'allocations') {
                    await openAccountAllocations(context, widget.bridge, jsonText(account['id']));
                    return;
                  }
                  if (key == 'view') {
                    _changeFilter(() {
                      _tab = 'ledger';
                      _tabsController.index = 0;
                      _account = jsonText(account['id']);
                      _month = null;
                      _range = null;
                      _type = '';
                      _category = '';
                                _search.clear();
                    });
                  } else if (key == 'adjust') {
                    _operate(
                      credit ? 'adjust_debt_balance' : 'adjust_account_balance',
                      defaults: {
                        credit ? 'credit_account_id' : 'account_id':
                            account['id'],
                        credit
                            ? 'target_debt_cents'
                            : 'target_balance_cents': _decimal(
                          credit ? debt : _cents(account['balance_cents']),
                        ),
                      },
                    );
                  } else if (key == 'due') {
                    _operate(
                      'set_debt_due_date',
                      defaults: {
                        'credit_account_id': account['id'],
                        if (due.isNotEmpty) 'due_date': due,
                      },
                    );
                  } else {
                    _operate(key, record: account);
                  }
                },
                itemBuilder: (_) => [
                  if (!disabled && _flag(account['is_cash_account']))
                    const PopupMenuItem(value: 'allocations', child: Text('平台余额拆分')),
                  const PopupMenuItem(value: 'view', child: Text('查看全部流水')),
                  const PopupMenuItem(
                    value: 'update_account',
                    child: Text('编辑账户'),
                  ),
                  const PopupMenuItem(
                    value: 'set_account_status',
                    child: Text('启用 / 停用'),
                  ),
                  PopupMenuItem(
                    value: 'adjust',
                    child: Text(credit ? '校准欠款' : '校准余额'),
                  ),
                  if (credit)
                    const PopupMenuItem(value: 'due', child: Text('设置还款日与提醒')),
                  const PopupMenuItem(
                    value: 'delete_account',
                    child: Text('删除零余额账户'),
                  ),
                ],
              ),
            ],
          ),
          const SizedBox(height: 18),
          Text(
            credit ? '当前欠款' : '账户余额',
            style: TextStyle(color: AppPalette.of(context).muted, fontSize: 14),
          ),
          const SizedBox(height: 8),
          _amount(
            credit ? debt : _cents(account['balance_cents']),
            color: color,
            size: 26,
          ),
          const SizedBox(height: 16),
          Wrap(
            spacing: 7,
            runSpacing: 7,
            children: [
              _pill(
                account['platform'] == null || account['platform'] == ''
                    ? '未关联平台'
                    : '关联平台：${financePlatformLabels[account['platform']]}',
                AppPalette.of(context).muted,
              ),
              if (_legacyPlatform(account) case final chip?) chip,
              _pill(
                disabled
                    ? '已停用'
                    : credit
                    ? '信用账户'
                    : '现金账户',
                color,
              ),
              if (!credit && _cents(account['balance_cents']) < 0)
                _financeWarning(context, '负余额'),
              if (!credit)
                _pill(
                  _flag(account['include_in_available']) ? '计入可用资金' : '不计可用资金',
                  AppPalette.of(context).muted,
                ),
            ],
          ),
          if (credit) ...[
            const SizedBox(height: 14),
            Text(
              due.isEmpty ? '未设置还款日' : '${overdue ? '已逾期 · ' : '还款日 · '}$due',
              style: TextStyle(
                color: overdue
                    ? AppPalette.of(context).warning
                    : AppPalette.of(context).muted,
                fontSize: 14,
              ),
            ),
            if (account['credit_limit_cents'] != null)
              Padding(
                padding: const EdgeInsets.only(top: 6),
                child: Text(
                  '可用额度 ${financeMoney(_cents(account['credit_limit_cents']) - debt)}',
                  style: AppText.numeric.copyWith(
                    color: AppPalette.of(context).muted,
                    fontSize: 14,
                  ),
                ),
              ),
          ],
          if (jsonText(account['notes']).isNotEmpty)
            Padding(
              padding: const EdgeInsets.only(top: 12),
              child: Text(
                jsonText(account['notes']),
                maxLines: 3,
                overflow: TextOverflow.ellipsis,
                style: TextStyle(
                  fontSize: 14,
                  color: AppPalette.of(context).muted,
                ),
              ),
            ),
        ],
      ),
    );
  }

  Widget _budgetSection() => Column(
    crossAxisAlignment: CrossAxisAlignment.stretch,
    children: [
      _sectionHeading(context, '为重要的事，留一份余量', '月度预算帮助控制支出；储蓄目标仅记录进度，不自动扣款或转账。'),
      const SizedBox(height: 18),
      _budgetCard(),
      const SizedBox(height: 18),
      _panel(
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            _sectionHeading(
              context,
              '预算记录',
              '所有已设置月份，无历史条数截断。',
              action: TextButton.icon(
                onPressed: _busy || _error != null
                    ? null
                    : () => _editBudget(null),
                icon: const Icon(Icons.add_rounded, size: 18),
                label: const Text('设置预算'),
              ),
            ),
            const SizedBox(height: 12),
            if (jsonMaps(_data['budgets']).isEmpty)
              Text(
                '还没有预算记录。',
                style: TextStyle(color: AppPalette.of(context).muted),
              ),
            for (final budget in jsonMaps(_data['budgets']))
              ListTile(
                contentPadding: EdgeInsets.zero,
                title: Text(jsonText(budget['month_key'])),
                subtitle: Text(
                  '预算 ${financeMoney(_cents(budget['total_budget_cents']))} · 已用 ${financeMoney(_cents(budget['spent_cents']))}',
                  style: AppText.numeric,
                ),
                trailing: IconButton(
                  tooltip: '编辑 ${budget['month_key']} 预算',
                  onPressed: _busy || _error != null
                      ? null
                      : () => _editBudget(budget),
                  icon: const Icon(Icons.edit_outlined, size: 18),
                ),
              ),
          ],
        ),
      ),
      const SizedBox(height: 24),
      _sectionHeading(
        context,
        '慢慢积累，也是一种进展',
        '会议差旅、新设备，或属于自己的小目标。',
        action: OutlinedButton.icon(
          onPressed: _busy || _error != null
              ? null
              : () => _operate('create_savings_goal'),
          icon: const Icon(Icons.add_rounded, size: 18),
          label: const Text('新增目标'),
        ),
      ),
      const SizedBox(height: 16),
      if (jsonMaps(_data['savings']).isEmpty)
        _panel(
          child: _empty(
            context,
            Icons.savings_outlined,
            '给期待一个具体的数字',
            '创建储蓄目标，手动记录真实进度。',
          ),
        ),
      _responsiveCards(
        jsonMaps(_data['savings']).map((goal) {
          final target = _cents(goal['target_cents']),
              current = _cents(goal['current_cents']);
          return _panel(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                Row(
                  children: [
                    Expanded(
                      child: Text(
                        jsonText(goal['name']),
                        style: TextStyle(
                          color: AppPalette.of(context).ink,
                          fontWeight: FontWeight.w700,
                          fontSize: 16,
                        ),
                      ),
                    ),
                    PopupMenuButton<String>(
                      tooltip: '储蓄目标操作',
                      enabled: !_busy && _error == null,
                      onSelected: (key) => _operate(key, record: goal),
                      itemBuilder: (_) => [
                        const PopupMenuItem(
                          value: 'update_savings_goal',
                          child: Text('编辑目标'),
                        ),
                        const PopupMenuItem(
                          value: 'set_savings_goal_status',
                          child: Text('暂停 / 恢复 / 完成'),
                        ),
                        const PopupMenuItem(
                          value: 'delete_savings_goal',
                          child: Text('删除目标'),
                        ),
                      ],
                    ),
                  ],
                ),
                const SizedBox(height: 12),
                _amount(
                  current,
                  color: AppPalette.of(context).accent,
                  size: 25,
                ),
                const SizedBox(height: 8),
                Text(
                  '目标 ${financeMoney(target)}',
                  style: AppText.numeric.copyWith(
                    color: AppPalette.of(context).muted,
                    fontSize: 14,
                  ),
                ),
                const SizedBox(height: 14),
                ClipRRect(
                  borderRadius: BorderRadius.circular(8),
                  child: LinearProgressIndicator(
                    value: target <= 0
                        ? 0
                        : (current / target).clamp(0, 1).toDouble(),
                    minHeight: 7,
                    backgroundColor: AppPalette.of(context).accentSoft,
                    color: AppPalette.of(context).accent,
                  ),
                ),
                const SizedBox(height: 14),
                Wrap(
                  spacing: 8,
                  runSpacing: 6,
                  children: [
                    _pill(
                      {
                            'active': '进行中',
                            'completed': '已完成',
                            'paused': '已暂停',
                            'cancelled': '已取消',
                          }[goal['status']] ??
                          '进行中',
                      AppPalette.of(context).accent,
                    ),
                    if (jsonText(goal['target_date']).isNotEmpty)
                      Text(
                        '目标日期 ${goal['target_date']}',
                        style: TextStyle(
                          color: AppPalette.of(context).muted,
                          fontSize: 14,
                        ),
                      ),
                  ],
                ),
                const SizedBox(height: 14),
                OutlinedButton(
                  onPressed: _busy || _error != null
                      ? null
                      : () => _operate(
                          'adjust_savings_goal',
                          defaults: {'goal_id': goal['id']},
                        ),
                  child: const Text('记录存入 / 取出'),
                ),
              ],
            ),
          );
        }).toList(),
        minimumWidth: 280,
      ),
    ],
  );

  Widget _categorySection() => Column(
    crossAxisAlignment: CrossAxisAlignment.stretch,
    children: [
      _sectionHeading(
        context,
        '用自己的方式，整理收支',
        '分类类型创建后不变；已有历史流水的分类可重命名，不能删除。',
        action: OutlinedButton.icon(
          onPressed: _busy || _error != null
              ? null
              : () => _operate('create_finance_category'),
          icon: const Icon(Icons.add_rounded, size: 18),
          label: const Text('新增分类'),
        ),
      ),
      const SizedBox(height: 18),
      _responsiveCards([
        for (final type in _categoryTypes.entries)
          _panel(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                Text(
                  '${type.value}分类',
                  style: TextStyle(
                    color: AppPalette.of(context).ink,
                    fontWeight: FontWeight.w700,
                    fontSize: 16,
                  ),
                ),
                const SizedBox(height: 12),
                if (!jsonMaps(
                  _data['categories'],
                ).any((c) => c['transaction_type'] == type.key))
                  Text(
                    '暂无分类',
                    style: TextStyle(color: AppPalette.of(context).muted),
                  ),
                for (final category in jsonMaps(
                  _data['categories'],
                ).where((c) => c['transaction_type'] == type.key))
                  ListTile(
                    dense: true,
                    contentPadding: EdgeInsets.zero,
                    title: Text(jsonText(category['name'])),
                    trailing: PopupMenuButton<String>(
                      tooltip: '分类操作',
                      enabled: !_busy && _error == null,
                      onSelected: (key) => _operate(key, record: category),
                      itemBuilder: (_) => [
                        const PopupMenuItem(
                          value: 'update_finance_category',
                          child: Text('重命名分类'),
                        ),
                        const PopupMenuItem(
                          value: 'delete_finance_category',
                          child: Text('删除未使用分类'),
                        ),
                      ],
                    ),
                  ),
              ],
            ),
          ),
      ], minimumWidth: 280),
    ],
  );

  Widget _responsiveCards(List<Widget> cards, {required double minimumWidth}) =>
      LayoutBuilder(
        builder: (context, constraints) {
          final count = math.max(
            1,
            ((constraints.maxWidth + 16) / (minimumWidth + 16)).floor(),
          );
          final width = (constraints.maxWidth - (count - 1) * 16) / count;
          return Wrap(
            spacing: 16,
            runSpacing: 16,
            children: cards
                .map((card) => SizedBox(width: width, child: card))
                .toList(),
          );
        },
      );
}

String _decimal(int cents) =>
    '${cents < 0 ? '-' : ''}${cents.abs() ~/ 100}.${(cents.abs() % 100).toString().padLeft(2, '0')}';
Widget _panel({
  required Widget child,
  EdgeInsets padding = const EdgeInsets.all(20),
}) => Builder(
  builder: (context) => Container(
    padding: padding,
    decoration: BoxDecoration(
      color: AppPalette.of(context).surface,
      border: Border.all(color: AppPalette.of(context).line),
      borderRadius: BorderRadius.circular(AppRadius.card),
    ),
    child: child,
  ),
);
Widget _amount(int cents, {Color? color, double size = 28, bool? income}) =>
    Align(
      alignment: Alignment.centerLeft,
      child: FittedBox(
        fit: BoxFit.scaleDown,
        alignment: Alignment.centerLeft,
        child: Text(
          income == null
              ? financeMoney(cents)
              : financeSignedMoney(cents, income: income),
          style: AppText.metric.copyWith(
            fontSize: size,
            color: color,
            fontWeight: FontWeight.w700,
            letterSpacing: -.6,
          ),
        ),
      ),
    );
Widget _iconBadge(IconData icon, Color color) => Container(
  width: 42,
  height: 42,
  decoration: BoxDecoration(
    color: color.withValues(alpha: .1),
    borderRadius: BorderRadius.circular(13),
  ),
  child: Icon(icon, size: 21, color: color),
);
Widget _pill(String text, Color color) => Container(
  padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 4),
  decoration: BoxDecoration(
    color: color.withValues(alpha: .08),
    borderRadius: BorderRadius.circular(7),
  ),
  child: Text(
    text,
    style: TextStyle(color: color, fontSize: 13, fontWeight: FontWeight.w500),
  ),
);
Widget _empty(
  BuildContext context,
  IconData icon,
  String title,
  String description, {
  Widget? action,
}) => Column(
  mainAxisSize: MainAxisSize.min,
  children: [
    const SizedBox(height: 16),
    Container(
      padding: const EdgeInsets.all(20),
      decoration: BoxDecoration(
        color: AppPalette.of(context).accentSoft,
        shape: BoxShape.circle,
      ),
      child: Icon(icon, size: 32, color: AppPalette.of(context).accent),
    ),
    const SizedBox(height: 18),
    Text(
      title,
      textAlign: TextAlign.center,
      style: TextStyle(
        fontSize: 18,
        fontWeight: FontWeight.w700,
        color: AppPalette.of(context).ink,
      ),
    ),
    const SizedBox(height: 8),
    Text(
      description,
      textAlign: TextAlign.center,
      style: TextStyle(
        color: AppPalette.of(context).muted,
        height: 1.7,
        fontSize: 13,
      ),
    ),
    if (action != null) ...[const SizedBox(height: 18), action],
    const SizedBox(height: 16),
  ],
);
Widget _sectionHeading(
  BuildContext context,
  String title,
  String caption, {
  Widget? action,
}) => Wrap(
  alignment: WrapAlignment.spaceBetween,
  spacing: 20,
  runSpacing: 12,
  crossAxisAlignment: WrapCrossAlignment.center,
  children: [
    Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Text(
          title,
          style: TextStyle(
            fontSize: 18,
            fontWeight: FontWeight.w700,
            color: AppPalette.of(context).ink,
          ),
        ),
        const SizedBox(height: 7),
        Text(
          caption,
          style: TextStyle(
            color: AppPalette.of(context).muted,
            fontSize: 14,
            height: 1.7,
          ),
        ),
      ],
    ),
    if (action != null) action,
  ],
);
InputDecoration _inputDecoration(
  BuildContext context,
  String label, {
  IconData? icon,
}) => InputDecoration(
  labelText: label,
  isDense: true,
  labelStyle: TextStyle(fontSize: 14, color: AppPalette.of(context).muted),
  filled: true,
  fillColor: AppPalette.of(context).surfaceAlt,
  prefixIcon: icon == null
      ? null
      : Icon(icon, size: 18, color: AppPalette.of(context).muted),
  contentPadding: const EdgeInsets.symmetric(horizontal: 12, vertical: 15),
);
Widget _dropdown(
  BuildContext context,
  String label,
  String value,
  Map<String, String> options,
  ValueChanged<String> onChanged,
) => DropdownButtonFormField<String>(
  key: ValueKey('$label-$value'),
  initialValue: options.containsKey(value) ? value : '',
  isExpanded: true,
  decoration: _inputDecoration(context, label),
  style: TextStyle(fontSize: 14, color: AppPalette.of(context).ink),
  items: options.entries
      .map(
        (entry) => DropdownMenuItem(
          value: entry.key,
          child: Text(entry.value, overflow: TextOverflow.ellipsis),
        ),
      )
      .toList(),
  onChanged: (next) => onChanged(next ?? ''),
);

Widget _financeWarning(BuildContext context, String label) {
  final palette = AppPalette.of(context);
  return Chip(
    avatar: Icon(Icons.warning_amber_rounded, color: palette.warning, size: 16),
    label: Text(label, style: TextStyle(color: palette.warning)),
    backgroundColor: palette.warningSoft,
    side: BorderSide(color: palette.line),
  );
}

class _PersonalAccountDialog extends StatefulWidget {
  const _PersonalAccountDialog({
    required this.bridge, required this.accounts, this.account,
  });

  final FullBridgeClient bridge;
  final List<JsonMap> accounts;
  final JsonMap? account;

  @override
  State<_PersonalAccountDialog> createState() => _PersonalAccountDialogState();
}

class _PersonalAccountDialogState extends State<_PersonalAccountDialog> {
  static const _types = {
    'bank': '银行卡 · 储蓄', 'wallet': '平台钱包', 'cash': '现金',
    'other_cash': '其他现金账户', 'credit_card': '信用卡', 'huabei': '花呗',
    'meituan_monthly': '美团月付', 'douyin_monthly': '抖音月付',
    'other_credit': '其他信用账户',
  };
  late final _name = TextEditingController(text: jsonText(widget.account?['name']));
  late final _institution = TextEditingController(text: jsonText(widget.account?['institution']));
  late final _notes = TextEditingController(text: jsonText(widget.account?['notes']));
  late final _opening = TextEditingController(text: '0.00');
  late final _limit = TextEditingController(text: widget.account?['credit_limit_cents'] == null
      ? '' : centsText(widget.account?['credit_limit_cents']));
  late String _type = jsonText(widget.account?['account_type'], 'bank');
  late String _platform = jsonText(widget.account?['platform']);
  late bool _included = widget.account == null || _flag(widget.account?['include_in_available']);
  late DateTime? _due = DateTime.tryParse(jsonText(widget.account?['due_date']));
  bool _saving = false;
  String? _error;
  bool get _credit => widget.account == null
      ? !const {'bank', 'wallet', 'cash', 'other_cash'}.contains(_type)
      : _flag(widget.account?['is_credit_account']);

  @override
  void dispose() {
    for (final controller in [_name, _institution, _notes, _opening, _limit]) {
      controller.dispose();
    }
    super.dispose();
  }

  Future<void> _save() async {
    final creating = widget.account == null;
    setState(() {
      _saving = true;
      _error = null;
    });
    try {
      final opening = creating ? parseCents(_opening.text) : 0;
      if (_name.text.trim().isEmpty || opening < 0) {
        throw const FormatException('请填写账户名称与非负金额');
      }
      await widget.bridge.request('workflow_execute', {
        'action': creating ? 'create_account' : 'update_account',
        'values': {
          if (!creating) 'account_id': widget.account!['id'],
          if (creating) 'account_type': _type,
          if (creating) 'opening_cents': _opening.text,
          'name': _name.text.trim(),
          'fund_scope': 'personal',
          'include_in_available': !_credit && _included,
          'platform': _platform,
          'institution': _institution.text.trim(),
          'notes': _notes.text.trim(),
          if (_credit && _limit.text.trim().isNotEmpty) 'credit_limit_cents': _limit.text,
          if (_credit && _due != null) 'due_date': _dateKey(_due!),
          if (widget.account?['masked_account_no'] != null)
            'masked_account_no': widget.account!['masked_account_no'],
        },
      });
      if (!mounted) return;
      Navigator.pop(context, creating
          ? _credit
              ? '信用账户已创建。'
              : '账户已创建。期初余额 ${financeMoney(opening)} 已计入余额，不计入收入。'
          : '账户已更新。');
    } catch (error) {
      if (mounted) {
        setState(() {
          _saving = false;
          _error = '$error';
        });
      }
    }
  }

  @override
  Widget build(BuildContext context) {
    final palette = AppPalette.of(context);
    final duplicate = widget.accounts.any((row) =>
        row['id'] != widget.account?['id'] && row['name'] == _name.text.trim());
    return AlertDialog(
      title: Text(widget.account == null ? '新建个人账户' : '编辑个人账户'),
      content: SizedBox(
        width: 460,
        child: SingleChildScrollView(
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              const Text('归属：个人账本'),
              const SizedBox(height: AppSpace.md),
              TextField(
                controller: _name,
                decoration: const InputDecoration(labelText: '账户名称'),
                onChanged: (_) => setState(() {}),
              ),
              if (duplicate) ...[
                const SizedBox(height: AppSpace.md),
                const Text('已有同名个人账户'),
              ],
              if (widget.account == null) ...[
                const SizedBox(height: AppSpace.md),
                DropdownButtonFormField<String>(
                  initialValue: _type,
                  decoration: const InputDecoration(labelText: '账户类型'),
                  items: [
                    for (final entry in _types.entries)
                      DropdownMenuItem(value: entry.key, child: Text(entry.value)),
                  ],
                  onChanged: _saving ? null : (value) => setState(() => _type = value!),
                ),
              ],
              if (widget.account == null) ...[
                const SizedBox(height: AppSpace.md),
                TextField(
                  key: ValueKey(_credit),
                  controller: _opening,
                  keyboardType: const TextInputType.numberWithOptions(decimal: true),
                  decoration: InputDecoration(
                    labelText: _credit ? '当前欠款' : '期初余额',
                    helperText: _credit ? null : '只作为余额结转，不计入累计收入',
                  ),
                ),
              ],
              const SizedBox(height: AppSpace.md),
              if (_credit) ...[
                if (widget.account != null) ...[
                  Text("当前欠款 ${financeMoney(_cents(widget.account?['current_debt_cents']))}"),
                  const SizedBox(height: AppSpace.md),
                ],
                TextField(
                  controller: _limit,
                  keyboardType: const TextInputType.numberWithOptions(decimal: true),
                  decoration: const InputDecoration(labelText: '信用额度（元）'),
                ),
                const SizedBox(height: AppSpace.md),
                OutlinedButton(
                  style: OutlinedButton.styleFrom(
                    padding: const EdgeInsets.all(AppSpace.sm),
                  ),
                  onPressed: _saving ? null : () async {
                    final picked = await showDatePicker(
                      context: context, initialDate: _due ?? DateTime.now(),
                      firstDate: DateTime(1900), lastDate: DateTime(2100, 12, 31),
                    );
                    if (mounted && picked != null) setState(() => _due = picked);
                  },
                  child: Text(_due == null ? '还款日' : '还款日 ${_dateKey(_due!)}'),
                ),
                const SizedBox(height: AppSpace.md),
                const Text('信用账户不计入剩余总额，单独计入信用负债'),
              ] else
                CheckboxListTile(
                  contentPadding: EdgeInsets.zero,
                  value: _included,
                  onChanged: _saving ? null : (value) => setState(() => _included = value ?? false),
                  title: const Text('计入个人剩余总额'),
                ),
              const SizedBox(height: AppSpace.md),
              ExpansionTile(
                tilePadding: EdgeInsets.zero,
                title: const Text('更多信息（可选）'),
                children: [
                  const SizedBox(height: AppSpace.md),
                  TextField(controller: _institution,
                    decoration: const InputDecoration(labelText: '开户机构（可选）')),
                  const SizedBox(height: AppSpace.md),
                  DropdownButtonFormField<String>(
                    initialValue: financePlatformLabels.containsKey(_platform) ? _platform : '',
                    decoration: const InputDecoration(labelText: '主关联平台（可选）'),
                    items: [
                      const DropdownMenuItem(value: '', child: Text('不关联平台')),
                      for (final entry in financePlatformLabels.entries)
                        DropdownMenuItem(value: entry.key, child: Text(entry.value)),
                    ],
                    onChanged: _saving ? null : (value) => setState(() => _platform = value ?? ''),
                  ),
                  const SizedBox(height: AppSpace.md),
                  const Text('平台只用于辅助查看，不影响个人总额。'),
                  const SizedBox(height: AppSpace.md),
                  TextField(controller: _notes,
                    decoration: const InputDecoration(labelText: '备注（可选）')),
                ],
              ),
              if (_error != null) ...[
                const SizedBox(height: AppSpace.md),
                Container(
                  padding: const EdgeInsets.all(AppSpace.md),
                  decoration: BoxDecoration(
                    color: palette.dangerSoft,
                    borderRadius: BorderRadius.circular(AppRadius.card),
                  ),
                  child: Text(_error!, style: TextStyle(color: palette.danger)),
                ),
              ],
            ],
          ),
        ),
      ),
      actions: [
        TextButton(onPressed: _saving ? null : () => Navigator.pop(context), child: const Text('取消')),
        FilledButton(onPressed: _saving ? null : _save, child: const Text('保存')),
      ],
    );
  }
}

class PlatformSheet extends StatefulWidget {
  const PlatformSheet({super.key, required this.bridge});

  final FullBridgeClient bridge;

  @override
  State<PlatformSheet> createState() => _PlatformSheetState();
}

class _PlatformSheetState extends State<PlatformSheet> {
  late var _data = widget.bridge.request('workbench/finance/platform_auxiliary');

  Future<void> _editAllocation(String id) async {
    if (await openAccountAllocations(context, widget.bridge, id) == true && mounted) {
      setState(() => _data = widget.bridge.request('workbench/finance/platform_auxiliary'));
    }
  }
  Future<JsonMap>? _transactions;
  int _tab = 0;
  String? _platform;

  void _switchTab(int tab) => setState(() {
    _tab = tab;
    _platform = null;
    _transactions = null;
  });

  @override
  Widget build(BuildContext context) {
    final palette = AppPalette.of(context);
    return CallbackShortcuts(
      bindings: {
        const SingleActivator(LogicalKeyboardKey.escape): () => Navigator.pop(context),
        const SingleActivator(LogicalKeyboardKey.arrowLeft): () => _switchTab(0),
        const SingleActivator(LogicalKeyboardKey.arrowRight): () => _switchTab(1),
      },
      child: Focus(
        autofocus: true,
        child: Material(
          color: palette.surface,
          child: SafeArea(
            child: Column(
              children: [
                ListTile(
                  contentPadding: const EdgeInsets.symmetric(horizontal: AppSpace.lg),
                  title: const Text('平台辅助视图'),
                  trailing: IconButton(
                    tooltip: '关闭平台辅助视图',
                    onPressed: () => Navigator.pop(context),
                    icon: const Icon(Icons.close),
                  ),
                ),
                Divider(height: 1, color: palette.line),
                Padding(
                  padding: const EdgeInsets.fromLTRB(
                    AppSpace.lg, AppSpace.sm, AppSpace.lg, AppSpace.md,
                  ),
                  child: SegmentedButton<int>(
                    expandedInsets: EdgeInsets.zero,
                    showSelectedIcon: false,
                    segments: const [
                      ButtonSegment(value: 0, label: Text('账户余额')),
                      ButtonSegment(value: 1, label: Text('流水明细')),
                    ],
                    selected: {_tab},
                    onSelectionChanged: (selection) => _switchTab(selection.first),
                  ),
                ),
                Expanded(
                  child: FutureBuilder<JsonMap>(
                    future: _data,
                    builder: (context, snapshot) {
                      if (snapshot.hasError) return const Center(child: Text('无法读取平台数据'));
                      if (!snapshot.hasData) return const Center(child: CircularProgressIndicator());
                      final data = snapshot.data!;
                      final groups = jsonMaps(data[_tab == 0 ? 'account_balances' : 'ledger_summary']);
                      final allocations = jsonMaps(jsonMap(data['allocations'])['account_allocations']);
                      final selected = groups.where((row) => row['platform'] == _platform).firstOrNull;
                      final unassigned = groups.where((row) => row['platform'] == '__unassigned__').firstOrNull;
                      return ListView(
                        children: [
                          ListTile(
                            contentPadding: const EdgeInsets.symmetric(horizontal: AppSpace.lg),
                            selected: _platform == null,
                            onTap: () => _switchTab(_tab),
                            title: Text(_tab == 0 ? '全部（= 个人剩余总额）' : '全部（= 个人累计收支）'),
                            subtitle: Text(_tab == 0
                                ? financeMoney(_cents(data['total_personal_cash_cents']))
                                : _flow(data['total_income_cents'], data['total_expense_cents'])),
                          ),
                          for (final group in groups)
                            ListTile(
                              contentPadding: const EdgeInsets.symmetric(horizontal: AppSpace.lg),
                              selected: _platform == group['platform'],
                              title: Text(jsonText(group['label'])),
                              subtitle: Text(_tab == 0
                                  ? "${group['account_count']} 个账户 · ${financeMoney(_cents(group['balance_cents']))}"
                                  : "${group['transaction_count']} 笔 · ${_flow(group['income_cents'], group['expense_cents'])}"),
                              onTap: () => setState(() {
                                _platform = jsonText(group['platform']);
                                if (_tab == 1) {
                                  _transactions = widget.bridge.request('workbench/finance/ledger', {
                                    'fund_scope': 'personal', 'platform': _platform,
                                  });
                                }
                              }),
                            ),
                          if (_tab == 0 && selected != null) ...[
                            for (final account in jsonMaps(selected['accounts']))
                              ListTile(
                                contentPadding: const EdgeInsets.symmetric(horizontal: AppSpace.lg),
                                title: Text(jsonText(account['name'])),
                                subtitle: Text(financeMoney(_cents(account['balance_cents']))),
                                trailing: TextButton(
                                  onPressed: () => _editAllocation(jsonText(account['id'])),
                                  child: const Text('平台余额拆分'),
                                ),
                              ),
                            if (_platform != '__unassigned__')
                              ListTile(
                                contentPadding: const EdgeInsets.symmetric(horizontal: AppSpace.lg),
                                title: Text("另有 ${_cents(unassigned?['account_count'])} 个未关联账户未显示"),
                              ),
                          ],
                          if (_tab == 0 && allocations.isNotEmpty) ...[
                            const ListTile(
                              title: Text('账户平台从属拆分'),
                              subtitle: Text('只作账户余额从属说明，不另外加总个人总额'),
                            ),
                            for (final account in allocations)
                              ListTile(
                                title: Text(jsonText(account['account_name'])),
                                subtitle: Text([
                                  for (final item in jsonMaps(account['items']))
                                    "${item['label']} ${financeMoney(_cents(item['amount_cents']))}",
                                  "未分配 ${financeMoney(_cents(account['unallocated_cents']))}",
                                ].join(' · ')),
                                onTap: () => _editAllocation(jsonText(account['account_id'])),
                              ),
                          ],
                          if (_transactions != null)
                            FutureBuilder<JsonMap>(
                              key: ValueKey(_platform),
                              future: _transactions,
                              builder: (context, ledger) {
                                if (ledger.hasError) return const ListTile(title: Text('无法读取流水'));
                                if (!ledger.hasData) return const LinearProgressIndicator();
                                return Column(
                                  children: [
                                    for (final row in jsonMaps(ledger.data?['items']))
                                      ListTile(
                                        contentPadding: const EdgeInsets.symmetric(horizontal: AppSpace.lg),
                                        title: Text(jsonText(row['name'])),
                                      ),
                                  ],
                                );
                              },
                            ),
                        ],
                      );
                    },
                  ),
                ),
                Divider(height: 1, color: palette.line),
                const Padding(
                  padding: EdgeInsets.all(16),
                  child: Text('“账户余额”按主关联平台；“流水明细”按交易发生时的平台，两者口径不同，不要求互相对应。'),
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }

  String _flow(dynamic income, dynamic expense) =>
      '${financeSignedMoney(_cents(income), income: true)} · ${financeSignedMoney(_cents(expense), income: false)}';
}

class MigrationNoticeDialog extends StatelessWidget {
  const MigrationNoticeDialog({super.key, required this.status, this.pending = false});

  final JsonMap status;
  final bool pending;

  @override
  Widget build(BuildContext context) {
    final snapshot = jsonMap(status['snapshot']);
    final moved = _cents(status['research_moved_cents']);
    final hasSnapshot = status['has_snapshot'] == true || pending;
    return AlertDialog(
      title: const Text('财务统计口径已更新'),
      content: SizedBox(width: 520, child: SingleChildScrollView(
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, mainAxisSize: MainAxisSize.min, children: [
          const Text('个人财务与课题组财务各自归集。平台分组用于辅助查看。'),
          if (hasSnapshot) ...[
            const SizedBox(height: 12),
            Container(
              padding: const EdgeInsets.all(AppSpace.md),
              decoration: BoxDecoration(
                color: AppPalette.of(context).surfaceAlt,
                border: Border.all(color: AppPalette.of(context).line),
                borderRadius: BorderRadius.circular(AppSpace.md),
              ),
              child: Column(
                spacing: AppSpace.md,
                children: [
                  for (final (label, value) in [
                    ('旧个人总额', financeMoney(_cents(status['old_personal_cash_cents']))),
                    ('移入课题组', '${moved < 0 ? '+' : '−'}${financeMoney(moved.abs())}（${_cents(status['moved_account_count'])} 个账户）'),
                    ('平台展示调整', '${financeMoney(_cents(status['platform_adjustment_cents']))}（辅助视图）'),
                    ('新个人总额', financeMoney(_cents(status['new_personal_cash_cents']))),
                  ])
                    Row(
                      mainAxisAlignment: MainAxisAlignment.spaceBetween,
                      children: [Text(label), const SizedBox(width: AppSpace.md),
                        Flexible(child: Text(value, textAlign: TextAlign.end))],
                    ),
                ],
              ),
            ),
            const SizedBox(height: AppSpace.md),
            Text('新增归集余额 ${financeMoney(moved)}（来自上述账户）'),
            const Text('历史流水的平台归属已按迁移前绑定保留；账户的“迁移前平台”可在账户详情中查看。'),
            ExpansionTile(title: const Text('查看变更明细'), initiallyExpanded: !pending,
              children: [
                for (final account in jsonMaps(status['moved_accounts']))
                  ListTile(title: Text(jsonText(account['name'])),
                    subtitle: const Text('个人账本 → 课题组本子'),
                    trailing: Text(financeMoney(_cents(account['balance_cents'])))),
                ListTile(title: const Text('旧口径 · 只读'),
                  subtitle: Text('收入 ${financeMoney(_cents(snapshot['old_income_cents']))} · '
                    '支出 ${financeMoney(_cents(snapshot['old_expense_cents']))}')),
              ]),
          ] else const ListTile(title: Text('旧口径 · 只读'), subtitle: Text('没有迁移快照')),
        ]),
      )),
      actions: [
        FilledButton(onPressed: () => Navigator.pop(context, true),
          child: Text(pending ? '我已了解' : '关闭')),
      ],
    );
  }
}
