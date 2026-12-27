import 'package:flutter/material.dart';

import 'design_tokens.dart';
import 'formatters.dart';
import 'finance_p2_dialogs.dart';
import 'full_bridge_client.dart';
import 'models.dart';

int _cents(dynamic value) => value is int ? value : 0;
String _money(dynamic value) => financeMoney(_cents(value));
String _id(JsonMap row) => jsonText(row['id']);
String _name(JsonMap row) => jsonText(row['name']);
bool _active(JsonMap row) => row['status'] == 'active';
bool _cash(JsonMap row) =>
    row['is_cash_account'] == 1 || row['is_cash_account'] == true;

int? _amount(String value) {
  final match = RegExp(r'^(\d+)(?:\.(\d{1,2}))?$').firstMatch(value.trim());
  if (match == null) return null;
  final units = int.tryParse(match[1]!);
  if (units == null || units > 90000000000000) return null;
  return units * 100 + int.parse((match[2] ?? '').padRight(2, '0'));
}

class ResearchFinancePage extends StatefulWidget {
  const ResearchFinancePage({super.key, required this.bridge});

  final FullBridgeClient bridge;

  @override
  State<ResearchFinancePage> createState() => _ResearchFinancePageState();
}

class _ResearchFinancePageState extends State<ResearchFinancePage> {
  static const _pagePadding = 24.0;

  JsonMap _workspace = {};
  String? _groupId, _bookId;
  String _filter = 'all';
  int _tab = 0;
  bool _loading = true, _saving = false;
  Future<JsonMap>? _report, _requests;
  String? _error;
  Future<JsonMap>? _activity;

  List<JsonMap> get _groups => jsonMaps(_workspace['groups']);
  List<JsonMap> get _books => jsonMaps(
    _workspace['books'],
  ).where((book) => book['group_id'] == _groupId).toList();
  List<JsonMap> get _accounts => jsonMaps(_workspace['accounts']);
  JsonMap? get _book => _books.where((row) => _id(row) == _bookId).firstOrNull;

  Future<JsonMap> _request(String route, [JsonMap params = const {}]) =>
      widget.bridge.request('workbench/finance/$route', params);

  @override
  void initState() {
    super.initState();
    _load();
  }

  Future<void> _load({String? selectedGroup, String? selectedBook}) async {
    try {
      final data = await _request('research_workspace');
      if (!mounted) return;
      setState(() {
        _workspace = data;
        if (selectedGroup != null) {
          _groupId = selectedGroup;
          _chooseBook(null);
        }
        if (selectedBook != null) {
          _chooseBook(selectedBook);
        }
        if (!_groups.any((row) => _id(row) == _groupId)) {
          _groupId = _groups.isEmpty ? null : _id(_groups.first);
        }
        if (_book == null) {
          _chooseBook(_books.isEmpty ? null : _id(_books.first));
        }
        _loading = false;
        _error = null;
        _refreshActivity();
      });
    } catch (error) {
      if (mounted) {
        setState(() {
          _error = '$error';
          _loading = false;
        });
      }
    }
  }

  void _chooseBook(String? id) {
    _bookId = id;
    _filter = 'all';
  }

  void _refreshActivity() {
    _report = _tab == 2
        ? _request('research_report', {
            if (_groupId != null) 'research_group_id': _groupId,
          })
        : null;
    _requests = _tab == 0 && _bookId != null
        ? _request('research_transfer_requests/list', {'book_id': _bookId})
        : null;
    _activity = _tab == 1
        ? _request('vouchers/list')
        : _bookId == null || _tab == 2
        ? null
        : _request('research_book/transactions', {
            'book_id': _bookId,
            'filter_kind': _filter,
          });
  }

  Future<void> _save(String route, JsonMap params) async {
    if (_saving) return;
    setState(() => _saving = true);
    try {
      final result = await _request(route, params);
      if (!mounted) return;
      final warning = jsonText(result['duplicate_warning']);
      if (warning.isNotEmpty) _message(warning);
      await _load(
        selectedGroup: route == 'research_group/save'
            ? result['research_group_id'] as String?
            : null,
        selectedBook: route == 'research_book/save'
            ? result['book_id'] as String?
            : null,
      );
    } catch (error) {
      if (mounted) _message('$error');
    } finally {
      if (mounted) setState(() => _saving = false);
    }
  }

  void _message(String text) =>
      ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(text)));

  @override
  Widget build(BuildContext context) {
    final palette = AppPalette.of(context);
    final group = _groups.where((row) => _id(row) == _groupId).firstOrNull;
    return ColoredBox(
      color: palette.canvas,
      child: ListView(
        padding: const EdgeInsets.all(_pagePadding),
        children: [
          Text('财务 / 课题组财务${group == null ? '' : ' / ${_name(group)}'}'),
          const SizedBox(height: 12),
          Container(
            padding: const EdgeInsets.only(left: 12),
            decoration: BoxDecoration(
              border: Border(
                left: BorderSide(color: palette.researchAccent, width: 3),
              ),
            ),
            child: Wrap(
              spacing: 12,
              runSpacing: 8,
              crossAxisAlignment: WrapCrossAlignment.center,
              children: [
                Icon(Icons.menu_book_outlined, color: palette.researchAccent),
                Text(
                  '课题组财务',
                  style: Theme.of(context).textTheme.headlineMedium,
                ),
                DropdownButton<String>(
                  hint: const Text('课题组'),
                  value: _groupId,
                  items: _items(_groups),
                  onChanged: (id) => setState(() {
                    _groupId = id;
                    _chooseBook(_books.isEmpty ? null : _id(_books.first));
                    _refreshActivity();
                  }),
                ),
                OutlinedButton(
                  onPressed: _saving ? null : _editGroup,
                  child: const Text('+ 新建课题组'),
                ),
                OutlinedButton(
                  onPressed: group == null || _saving
                      ? null
                      : () => _editBook(),
                  child: const Text('+ 新建本子'),
                ),
                OutlinedButton(
                  onPressed: () => showDialog<void>(
                    context: context,
                    builder: (_) => FinanceAuditDialog(bridge: widget.bridge),
                  ),
                  child: const Text('质量校验'),
                ),
                SegmentedButton<int>(
                  segments: const [
                    ButtonSegment(value: 0, label: Text('组本子视图')),
                    ButtonSegment(value: 1, label: Text('往来与报销')),
                    ButtonSegment(value: 2, label: Text('汇总报表')),
                  ],
                  selected: {_tab},
                  onSelectionChanged: (value) => setState(() {
                    _tab = value.single;
                    _refreshActivity();
                  }),
                ),
              ],
            ),
          ),
          const Align(
            alignment: Alignment.centerLeft,
            child: Chip(label: Text('个人本地独立管理 · 与个人账本隔离')),
          ),
          if (_loading) const LinearProgressIndicator(),
          if (_error != null)
            ListTile(
              title: Text(_error!),
              trailing: TextButton(onPressed: _load, child: const Text('重试')),
            ),
          const SizedBox(height: AppSpace.md),
          if (_tab == 2)
            _reportView()
          else if (_tab == 1)
            _voucherView()
          else if (group != null) ...[
            Wrap(
              spacing: 12,
              runSpacing: 8,
              children: [
                _metric(
                  '归集余额（仅展示）',
                  _money(group['collected_balance_cents']),
                  '${group['book_count']} 个本子 · ${group['account_count']} 个独立账户',
                ),
                _metric(
                  '累计到账',
                  '+${_money(group['external_income_cents'])}',
                  '仅外部到账',
                  palette.financeIncome,
                ),
                _metric(
                  '累计支出',
                  '−${_money(group['expense_cents'])}',
                  '已扣退款',
                  palette.financeExpense,
                ),
              ],
            ),
            const Card(
              child: Padding(
                padding: EdgeInsets.all(12),
                child: Text('各本子余额独立，不可互相抵补；内部划转已在组级汇总中抵消。'),
              ),
            ),
            if (_book case final book?)
              LayoutBuilder(
                builder: (context, constraints) {
                  if (constraints.maxWidth + 2 * _pagePadding < 960) {
                    return Column(
                      crossAxisAlignment: CrossAxisAlignment.stretch,
                      children: [
                        DropdownButton<String>(
                          key: const Key('research-book-selector'),
                          value: _bookId,
                          items: _items(_books),
                          onChanged: _selectBook,
                        ),
                        _bookCard(book),
                        _details(book),
                      ],
                    );
                  }
                  return Row(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      SizedBox(
                        width: 290,
                        child: Column(children: _books.map(_bookCard).toList()),
                      ),
                      const SizedBox(width: 16),
                      Expanded(child: _details(book)),
                    ],
                  );
                },
              )
            else
              const ListTile(title: Text('暂无本子')),
          ] else if (!_loading && _error == null)
            const ListTile(title: Text('暂无课题组')),
        ],
      ),
    );
  }

  Widget _metric(String title, String amount, String note, [Color? color]) =>
      Card(
        child: Padding(
          padding: const EdgeInsets.all(16),
          child: SizedBox(
            width: 210,
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(title),
                Text(amount, style: TextStyle(color: color, fontSize: 24)),
                Text(note),
              ],
            ),
          ),
        ),
      );

  void _selectBook(String? id) => setState(() {
    _chooseBook(id);
    _refreshActivity();
  });

  Widget _bookCard(JsonMap book) {
    final palette = AppPalette.of(context);
    final percent = book['budget_pct'];
    final negative = book['negative_balance'] == true;
    final over = _cents(book['over_budget_cents']);
    return Card(
      child: InkWell(
        onTap: () => _selectBook(_id(book)),
        child: Container(
          width: double.infinity,
          decoration: BoxDecoration(
            border: Border(
              left: BorderSide(
                color: _bookId == _id(book)
                    ? palette.researchAccent
                    : Colors.transparent,
                width: 3,
              ),
            ),
          ),
          padding: const EdgeInsets.all(12),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            spacing: AppSpace.md,
            children: [
              Text(_name(book), style: AppText.emphasis),
              Text(_money(book['balance_cents'])),
              if (!_active(book)) const Chip(label: Text('已归档')),
              Text(
                percent is num
                    ? '预算执行 ${percent.toStringAsFixed(0)}%'
                    : book['budget_cents'] == 0
                    ? '预算 ¥0.00'
                    : '未设预算',
              ),
              if (percent is num)
                LinearProgressIndicator(
                  value: (percent / 100).clamp(0.0, 1.0).toDouble(),
                ),
              if (over > 0) _warning('超出预算 ${_money(over)}'),
              if (negative)
                _warning('余额为负 ${_money(_cents(book['balance_cents']).abs())}'),
            ],
          ),
        ),
      ),
    );
  }

  Widget _warning(String label) {
    final color = AppPalette.of(context).financeExpense;
    return Row(
      children: [
        Icon(Icons.warning_amber_rounded, color: color, size: 18),
        const SizedBox(width: 6),
        Flexible(
          child: Text(label, style: TextStyle(color: color)),
        ),
      ],
    );
  }

  List<JsonMap> _bookAccounts(String id) =>
      _accounts.where((a) => a['book_id'] == id).toList();

  Widget _requestView() => FutureBuilder<JsonMap>(
    key: ValueKey(_bookId),
    future: _requests,
    builder: (context, snapshot) {
      if (snapshot.hasError) return Text('${snapshot.error}');
      if (!snapshot.hasData) return const LinearProgressIndicator();
      final rows = jsonMaps(snapshot.data!['value']);
      return Column(
        children: [
          for (final row in rows)
            Card(
              child: Padding(
                padding: const EdgeInsets.all(AppSpace.md),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(
                      "${row['source_book_name']} / ${row['source_account_name']} → "
                      "${row['target_book_name']} / ${row['target_account_name']} · ${_money(row['amount_cents'])}",
                    ),
                    Chip(
                      label: Text(
                        const {
                              'pending': '待确认',
                              'approved': '已生效',
                              'rejected': '已驳回',
                              'cancelled': '已撤回',
                            }[row['status']] ??
                            jsonText(row['status']),
                      ),
                    ),
                    if (row['status'] == 'pending')
                      Wrap(
                        spacing: AppSpace.md,
                        children: [
                          for (final (decision, label) in [
                            ('approved', '确认生效'),
                            ('rejected', '驳回'),
                            ('cancelled', '撤回'),
                          ])
                            TextButton(
                              onPressed: _saving
                                  ? null
                                  : () => _save(
                                      'research_transfer_requests/decide',
                                      {
                                        'request_id': row['id'],
                                        'decision': decision,
                                      },
                                    ),
                              child: Text(label),
                            ),
                        ],
                      ),
                  ],
                ),
              ),
            ),
        ],
      );
    },
  );

  Widget _reportView() => FutureBuilder<JsonMap>(
    key: ValueKey(_groupId),
    future: _report,
    builder: (context, snapshot) {
      if (snapshot.hasError) return Text('${snapshot.error}');
      if (!snapshot.hasData) return const LinearProgressIndicator();
      final data = snapshot.data!;
      final books = jsonMaps(data['books']);
      const columns = {
        'name': '本子',
        'project_code': '编号',
        'status': '状态',
        'budget_cents': '预算',
        'external_income_cents': '外部到账',
        'expense_cents': '支出',
        'internal_in_cents': '内部划入',
        'internal_out_cents': '内部划出',
        'balance_cents': '净结余/独立余额',
        'budget_pct': '预算执行%',
      };
      return Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        spacing: AppSpace.lg,
        children: [
          for (final group in jsonMaps(data['groups'])) ...[
            Text(_name(group), style: Theme.of(context).textTheme.titleLarge),
            SingleChildScrollView(
              scrollDirection: Axis.horizontal,
              child: DataTable(
                columns: [
                  for (final label in columns.values)
                    DataColumn(label: Text(label)),
                ],
                rows: [
                  for (final book in books.where(
                    (row) => row['group_id'] == group['id'],
                  ))
                    DataRow(
                      cells: [
                        for (final key in columns.keys)
                          DataCell(
                            Text(switch (key) {
                              'status' => _active(book) ? '启用' : '已归档',
                              'budget_pct' =>
                                book[key] is num
                                    ? "${(book[key] as num).toStringAsFixed(1)}%"
                                    : '—',
                              _ when key.endsWith('_cents') =>
                                book[key] == null ? '—' : _money(book[key]),
                              _ => jsonText(book[key]),
                            }),
                          ),
                      ],
                    ),
                ],
              ),
            ),
            Wrap(
              spacing: AppSpace.lg,
              runSpacing: AppSpace.md,
              children: [
                for (final (key, label) in [
                  ('budget_cents', '预算总额'),
                  ('external_income_cents', '外部到账'),
                  ('expense_cents', '实际支出'),
                  ('internal_in_cents', '内部划入'),
                  ('internal_out_cents', '内部划出'),
                  ('collected_balance_cents', '归集余额'),
                  ('internal_net_offset_cents', '组内内部划转净抵消'),
                ])
                  Text('$label ${_money(group[key])}'),
              ],
            ),
          ],
          if (jsonMaps(data['groups']).isEmpty) const Text('暂无课题组'),
        ],
      );
    },
  );

  Widget _details(JsonMap book) {
    final active = _active(book);
    final accounts = _bookAccounts(_id(book));
    final period = [
      jsonText(book['period_start']).trim(),
      jsonText(book['period_end']).trim(),
    ].where((value) => value.isNotEmpty).join(' – ');
    final metadata = [
      for (final (key, label) in [
        ('leader_name', '负责人'),
        ('funding_source', '经费来源'),
      ])
        if (jsonText(book[key]).trim().isNotEmpty)
          '$label ${jsonText(book[key]).trim()}',
      if (period.isNotEmpty) '执行期 $period',
    ].join(' · ');
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      spacing: AppSpace.md,
      children: [
        if (_requests != null) _requestView(),
        Wrap(
          spacing: 12,
          crossAxisAlignment: WrapCrossAlignment.center,
          children: [
            if (metadata.isNotEmpty) Text(metadata),
            PopupMenuButton<String>(
              enabled: !_saving,
              child: const Text('本子操作 ▾'),
              onSelected: (action) => _bookAction(action, book),
              itemBuilder: (_) => [
                PopupMenuItem(
                  value: 'arrival',
                  enabled: active,
                  child: const Text('登记到账'),
                ),
                PopupMenuItem(
                  value: 'expense',
                  enabled: active,
                  child: const Text('登记支出'),
                ),
                PopupMenuItem(
                  value: 'transfer',
                  enabled: active,
                  child: const Text('内部划转'),
                ),
                const PopupMenuItem(value: 'edit', child: Text('编辑本子')),
                PopupMenuItem(
                  value: 'status',
                  child: Text(active ? '归档本子' : '恢复启用'),
                ),
              ],
            ),
          ],
        ),
        Wrap(
          spacing: 12,
          crossAxisAlignment: WrapCrossAlignment.center,
          children: [
            const Text('本子账户', style: AppText.emphasis),
            Tooltip(
              message: active ? '创建本子的独立账户' : '已归档本子不能新建账户',
              child: OutlinedButton(
                onPressed: active && !_saving
                    ? () => _createAccount(book)
                    : null,
                child: const Text('+ 新建账户'),
              ),
            ),
          ],
        ),
        for (final account in accounts)
          Card(
            child: ListTile(
              title: Text(_name(account)),
              subtitle: Text(_active(account) ? '独立余额' : '独立余额 · 已停用'),
              trailing: Text(_money(account['balance_cents'])),
            ),
          ),
        const SizedBox(height: 12),
        const Text('近期流水', style: AppText.emphasis),
        Align(
          alignment: Alignment.centerLeft,
          child: SegmentedButton<String>(
            segments: const [
              ButtonSegment(value: 'all', label: Text('全部')),
              ButtonSegment(value: 'expense', label: Text('支出')),
              ButtonSegment(value: 'arrival', label: Text('到账')),
              ButtonSegment(value: 'transfer', label: Text('内部划转')),
            ],
            selected: {_filter},
            onSelectionChanged: (values) => setState(() {
              _filter = values.single;
              _refreshActivity();
            }),
          ),
        ),
        _activityRows(_transaction),
      ],
    );
  }

  Widget _activityRows(Widget Function(JsonMap) rowBuilder) =>
      FutureBuilder<JsonMap>(
        future: _activity,
        builder: (context, snapshot) {
          if (snapshot.connectionState == ConnectionState.waiting) {
            return const LinearProgressIndicator();
          }
          if (snapshot.hasError) return Text('${snapshot.error}');
          final rows = jsonMaps(
            snapshot.data?['value'] ?? snapshot.data?['items'],
          );
          return Column(
            children: rows.isEmpty
                ? [const ListTile(title: Text('暂无记录'))]
                : rows.map(rowBuilder).toList(),
          );
        },
      );

  Widget _transaction(JsonMap row) {
    final palette = AppPalette.of(context);
    final transfer = row['transaction_type'] == 'transfer';
    final incoming =
        row['transaction_type'] == 'income' || row['refund_of'] != null;
    final label = jsonText(row['direction_label']);
    final names =
        [row['book_name'], row['counterparty_book_name'], row['description']]
            .map((value) => jsonText(value))
            .where((value) => value.isNotEmpty)
            .join(' · ');
    return ListTile(
      leading: Icon(
        transfer ? Icons.swap_horiz_rounded : Icons.receipt_long_outlined,
        color: transfer
            ? palette.muted
            : incoming
            ? palette.financeIncome
            : palette.financeExpense,
      ),
      title: Text(
        transfer
            ? [
                '内部划转 · 不计收支',
                jsonText(row['transfer_ref']),
              ].where((s) => s.isNotEmpty).join(' · ')
            : label,
      ),
      subtitle: names.isEmpty ? null : Text(names),
      trailing: Text(
        '${transfer
            ? ''
            : incoming
            ? '+'
            : '−'}${_money(row['amount_cents'])}',
      ),
    );
  }

  Widget _voucherView() => Column(
    crossAxisAlignment: CrossAxisAlignment.start,
    spacing: AppSpace.md,
    children: [
      const ListTile(title: Text('往来本金不计收支；实际支出只在最终承担的本子计一次。')),
      OutlinedButton(
        onPressed: _saving ? null : _advance,
        child: const Text('发起个人代垫'),
      ),
      _activityRows((voucher) {
        const statuses = {
          'pending': '待报销',
          'settled': '已报销',
          'cancelled': '已取消',
        };
        return Card(
          child: Padding(
            padding: const EdgeInsets.all(12),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Wrap(
                  spacing: 12,
                  crossAxisAlignment: WrapCrossAlignment.center,
                  children: [
                    Text(
                      '${voucher['voucher_no']} · ${_money(voucher['amount_cents'])}',
                    ),
                    Chip(label: Text(statuses[voucher['status']] ?? '')),
                  ],
                ),
                Text('个人 · ${voucher['personal_account_name']} · 不计个人支出/收入'),
                Text('课题本子 · ${voucher['book_name']} · 报销确认后计支出'),
                if (voucher['status'] == 'pending')
                  Wrap(
                    spacing: 8,
                    children: [
                      TextButton(
                        onPressed: _saving ? null : () => _settle(voucher),
                        child: const Text('确认报销'),
                      ),
                      TextButton(
                        onPressed: _saving ? null : () => _cancel(voucher),
                        child: const Text('取消'),
                      ),
                    ],
                  ),
              ],
            ),
          ),
        );
      }),
    ],
  );

  Future<void> _editGroup() async {
    final data = await _form(
      '新建课题组',
      fields: const {'name': '名称', 'description': '说明'},
      requiredFields: const {'name'},
    );
    if (data != null && mounted) await _save('research_group/save', data);
  }

  Future<void> _editBook([JsonMap? book]) async {
    final group = _groupId;
    final data = await _form(
      book == null ? '新建本子' : '编辑本子',
      fields: const {
        'name': '名称',
        'project_code': '项目编号',
        'leader_name': '负责人',
        'funding_source': '经费来源',
        'period_start': '执行期开始',
        'period_end': '执行期结束',
        'budget_cents': '预算（元）',
        'notes': '备注',
      },
      requiredFields: const {'name'},
      money: const {'budget_cents'},
      initial: book ?? {},
    );
    if (data == null || !mounted) return;
    await _save('research_book/save', {
      ...data,
      'research_group_id': group,
      if (book != null) 'book_id': _id(book),
    });
  }

  Future<void> _createAccount(JsonMap book) async {
    final data = await _form(
      '新建账户',
      hint: '归属：课题组 / ${_name(book)}\n本子期初结转，不计入累计到账',
      fields: const {
        'name': '账户名称',
        'opening_cents': '期初金额（元）',
        'institution': '机构',
        'masked_account_no': '账号尾号',
        'notes': '备注',
      },
      choices: const {
        'account_type': {'bank': '银行账户', 'cash': '现金', 'other_cash': '其他现金账户'},
      },
      requiredFields: const {'name'},
      money: const {'opening_cents'},
    );
    if (data != null && mounted) {
      await _save('research_account/create', {
        ...data,
        'book_id': _id(book),
        'opening_cents': data['opening_cents'] ?? 0,
      });
    }
  }

  Future<void> _bookAction(String action, JsonMap book) async {
    if (action == 'edit') {
      await _editBook(book);
      return;
    }
    if (action == 'status') {
      await _save('research_book/status', {
        'book_id': _id(book),
        'status': _active(book) ? 'archived' : 'active',
      });
      return;
    }
    final accounts = _bookAccounts(
      _id(book),
    ).where((a) => _active(a) && _cash(a)).toList();
    if (accounts.isEmpty) {
      _message('请先新建现金账户');
      return;
    }
    if (action == 'transfer') {
      final books = _books.where(_active).toList();
      final eligible = {
        for (final b in books)
          for (final a in _bookAccounts(
            _id(b),
          ).where((a) => _active(a) && _cash(a)))
            _id(a): '${_name(b)} / ${_name(a)}',
      };
      final data = await showDialog<JsonMap>(
        context: context,
        builder: (_) => TransferDialog(
          sources: _choices(accounts),
          targets: eligible,
          accountBooks: {
            for (final account in _accounts)
              _id(account): jsonText(account['book_id']),
          },
        ),
      );
      if (data != null && mounted) {
        final params = Map<String, dynamic>.of(data);
        final request = params.remove('request_approval') == true;
        await _save(
          request ? 'research_transfer_requests/create' : 'research_transfer',
          params,
        );
      }
      return;
    }
    final data = await _form(
      action == 'arrival' ? '登记到账' : '登记支出',
      fields: const {'amount_cents': '金额（元）', 'description': '说明'},
      choices: {'account_id': _choices(accounts)},
      requiredFields: const {'amount_cents', 'account_id'},
      money: const {'amount_cents'},
    );
    if (data != null && mounted) {
      await _save('research_book/record', {...data, 'kind': action});
    }
  }

  Future<void> _advance() async {
    final books = jsonMaps(_workspace['books']).where(_active).toList();
    if (books.isEmpty) {
      _message('请先新建本子');
      return;
    }
    try {
      final snapshot = await widget.bridge.request('workflow_snapshot', {
        'section': 'finance',
      });
      if (!mounted) return;
      final accounts = jsonMaps(
        jsonMap(snapshot['data'])['accounts'],
      ).where((a) => a['fund_scope'] == 'personal' && _active(a) && _cash(a));
      if (accounts.isEmpty) {
        _message('请先在个人财务创建可用个人现金账户后再发起代垫');
        return;
      }
      final data = await _form(
        '发起个人代垫',
        fields: const {'amount_cents': '金额（元）', 'notes': '备注'},
        choices: {
          'personal_account_id': _choices(accounts),
          'book_id': _choices(books),
        },
        requiredFields: const {
          'amount_cents',
          'personal_account_id',
          'book_id',
        },
        money: const {'amount_cents'},
      );
      if (data != null && mounted) await _save('vouchers/create', data);
    } catch (error) {
      if (mounted) _message('$error');
    }
  }

  Future<void> _settle(JsonMap voucher) async {
    final accounts = _bookAccounts(
      jsonText(voucher['book_id']),
    ).where((a) => _active(a) && _cash(a));
    if (accounts.isEmpty) {
      _message('请先在该本子新建现金账户');
      return;
    }
    final data = await _form(
      '确认报销',
      hint: '${voucher['book_name']} · ${_money(voucher['amount_cents'])}',
      choices: {'research_account_id': _choices(accounts)},
      requiredFields: const {'research_account_id'},
    );
    if (data != null && mounted) {
      await _save('vouchers/settle', {...data, 'voucher_id': _id(voucher)});
    }
  }

  Future<void> _cancel(JsonMap voucher) async {
    final data = await _form('取消往来单', fields: const {'reason': '取消原因'});
    if (data != null && mounted) {
      await _save('vouchers/cancel', {...data, 'voucher_id': _id(voucher)});
    }
  }

  Future<JsonMap?> _form(
    String title, {
    String? hint,
    Map<String, String> fields = const {},
    Map<String, Map<String, String>> choices = const {},
    Set<String> requiredFields = const {},
    Set<String> money = const {},
    JsonMap initial = const {},
  }) => showDialog<JsonMap>(
    context: context,
    builder: (_) => _ResearchForm(
      title: title,
      hint: hint,
      fields: fields,
      choices: choices,
      requiredFields: requiredFields,
      money: money,
      initial: initial,
    ),
  );
}

Map<String, String> _choices(Iterable<JsonMap> rows) => {
  for (final row in rows) _id(row): _name(row),
};
List<DropdownMenuItem<String>> _items(Iterable<JsonMap> rows) => [
  for (final row in rows)
    DropdownMenuItem(value: _id(row), child: Text(_name(row))),
];

class _ResearchForm extends StatelessWidget {
  _ResearchForm({
    required this.title,
    required this.hint,
    required this.fields,
    required this.choices,
    required this.requiredFields,
    required this.money,
    required this.initial,
  });

  final String title;
  final String? hint;
  final Map<String, String> fields;
  final Map<String, Map<String, String>> choices;
  final Set<String> requiredFields, money;
  final JsonMap initial;
  final _key = GlobalKey<FormState>();
  final JsonMap _values = {};

  static const _labels = {
    'account_type': '账户类型',
    'account_id': '本子账户',
    'book_id': '课题本子',
    'personal_account_id': '个人账户',
    'research_account_id': '报销账户',
  };

  @override
  Widget build(BuildContext context) => AlertDialog(
    title: Text(title),
    content: SizedBox(
      width: 430,
      child: Form(
        key: _key,
        child: SingleChildScrollView(
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.stretch,
            spacing: AppSpace.md,
            children: [
              if (hint != null) Text(hint!),
              for (final choice in choices.entries)
                DropdownButtonFormField<String>(
                  initialValue: choice.value.keys.firstOrNull,
                  decoration: InputDecoration(labelText: _labels[choice.key]),
                  items: [
                    for (final entry in choice.value.entries)
                      DropdownMenuItem(
                        value: entry.key,
                        child: Text(entry.value),
                      ),
                  ],
                  onChanged: (_) {},
                  onSaved: (value) => _values[choice.key] = value,
                  validator: (value) =>
                      value == null ? '请选择${_labels[choice.key]}' : null,
                ),
              for (final field in fields.entries)
                TextFormField(
                  initialValue:
                      money.contains(field.key) && initial[field.key] is int
                      ? (_cents(initial[field.key]) / 100).toStringAsFixed(2)
                      : jsonText(initial[field.key]),
                  keyboardType: money.contains(field.key)
                      ? const TextInputType.numberWithOptions(decimal: true)
                      : null,
                  decoration: InputDecoration(labelText: field.value),
                  validator: (value) {
                    final input = value?.trim() ?? '';
                    if (input.isEmpty) {
                      return requiredFields.contains(field.key)
                          ? '请输入${field.value}'
                          : null;
                    }
                    if (money.contains(field.key)) {
                      final cents = _amount(input);
                      if (cents == null ||
                          (field.key == 'amount_cents' && cents == 0)) {
                        return '请输入有效金额';
                      }
                    }
                    return null;
                  },
                  onSaved: (value) {
                    final input = value?.trim() ?? '';
                    _values[field.key] = money.contains(field.key)
                        ? _amount(input)
                        : input;
                  },
                ),
            ],
          ),
        ),
      ),
    ),
    actions: [
      TextButton(
        onPressed: () => Navigator.pop(context),
        child: const Text('返回'),
      ),
      FilledButton(
        onPressed: () {
          if (!_key.currentState!.validate()) return;
          _key.currentState!.save();
          Navigator.pop(context, _values);
        },
        child: const Text('确认'),
      ),
    ],
  );
}

class TransferDialog extends StatefulWidget {
  const TransferDialog({
    super.key,
    required this.sources,
    required this.targets,
    this.accountBooks = const {},
  });

  final Map<String, String> sources, targets, accountBooks;

  @override
  State<TransferDialog> createState() => _TransferDialogState();
}

class _TransferDialogState extends State<TransferDialog> {
  late String? _from = widget.sources.keys.firstOrNull;
  late String? _to = widget.targets.keys.where((id) => id != _from).firstOrNull;
  int? _value;
  bool _approval = false;
  bool get _crossBook =>
      _from != null &&
      _to != null &&
      widget.accountBooks[_from] != widget.accountBooks[_to];
  final _notes = TextEditingController();

  @override
  void dispose() {
    _notes.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => AlertDialog(
    title: const Text('内部划转'),
    content: SizedBox(
      width: 460,
      child: SingleChildScrollView(
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.stretch,
          spacing: AppSpace.md,
          children: [
            _select(
              '转出账户',
              _from,
              widget.sources,
              (id) => setState(() {
                _from = id;
                if (_to == id) _to = null;
              }),
            ),
            _select(
              '转入账户',
              _to,
              Map.of(widget.targets)..remove(_from),
              (id) => setState(() => _to = id),
            ),
            TextField(
              decoration: const InputDecoration(labelText: '金额（元）'),
              keyboardType: const TextInputType.numberWithOptions(
                decimal: true,
              ),
              onChanged: (input) => setState(() => _value = _amount(input)),
            ),
            TextField(
              controller: _notes,
              decoration: const InputDecoration(labelText: '备注'),
            ),
            if (_crossBook)
              SwitchListTile(
                contentPadding: EdgeInsets.zero,
                title: const Text('提交跨本子调拨申请（需审批生效）'),
                subtitle: Text(_approval ? '审批通过后划转' : '直接划转'),
                value: _approval,
                onChanged: (value) => setState(() => _approval = value),
              ),
            Container(
              padding: const EdgeInsets.all(AppSpace.md),
              decoration: BoxDecoration(
                color: AppPalette.of(context).surfaceAlt,
                border: Border.all(color: AppPalette.of(context).line),
                borderRadius: BorderRadius.circular(AppSpace.md),
              ),
              child: Text(
                '转出账户 −${_money(_value)}；转入账户 +${_money(_value)}；不计入到账或支出；'
                '同本子内划转不改变本子余额；跨本子划转不改变组级归集余额。',
              ),
            ),
          ],
        ),
      ),
    ),
    actions: [
      TextButton(
        onPressed: () => Navigator.pop(context),
        child: const Text('取消'),
      ),
      FilledButton(
        onPressed:
            _from == null || _to == null || _from == _to || (_value ?? 0) <= 0
            ? null
            : () => Navigator.pop(context, {
                'from_account_id': _from,
                'to_account_id': _to,
                'amount_cents': _value,
                'notes': _notes.text.trim(),
                if (_crossBook && _approval) 'request_approval': true,
              }),
        child: Text(_crossBook && _approval ? '提交申请' : '确认划转'),
      ),
    ],
  );

  Widget _select(
    String label,
    String? value,
    Map<String, String> choices,
    ValueChanged<String?> change,
  ) => InputDecorator(
    decoration: InputDecoration(labelText: label),
    child: DropdownButtonHideUnderline(
      child: DropdownButton<String>(
        isExpanded: true,
        value: value,
        onChanged: change,
        items: [
          for (final entry in choices.entries)
            DropdownMenuItem(value: entry.key, child: Text(entry.value)),
        ],
      ),
    ),
  );
}
