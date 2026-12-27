import 'package:flutter/material.dart';

import 'design_tokens.dart';
import 'formatters.dart';
import 'full_bridge_client.dart';
import 'models.dart';

class FinanceAuditDialog extends StatefulWidget {
  const FinanceAuditDialog({super.key, required this.bridge});

  final FullBridgeClient bridge;

  @override
  State<FinanceAuditDialog> createState() => _FinanceAuditDialogState();
}

class _FinanceAuditDialogState extends State<FinanceAuditDialog> {
  late final _audit = widget.bridge.request('workbench/finance/quality_audit');

  @override
  Widget build(BuildContext context) => AlertDialog(
    title: const Text('数据质量检查与审计'),
    content: SizedBox(
      width: 580,
      child: FutureBuilder<JsonMap>(
        future: _audit,
        builder: (context, snapshot) {
          if (snapshot.hasError) return Text('${snapshot.error}');
          if (!snapshot.hasData) return const LinearProgressIndicator();
          final data = snapshot.data!;
          return SingleChildScrollView(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              mainAxisSize: MainAxisSize.min,
              children: [
                Text('${data['passed_count']}/${data['total_count']} 通过'),
                for (final check in jsonMaps(data['checks']))
                  ListTile(
                    leading: Icon(
                      check['passed'] == true
                          ? Icons.check_circle_outline
                          : Icons.error_outline,
                    ),
                    title: Text(jsonText(check['label'])),
                    subtitle: Text(
                      check['passed'] == true
                          ? jsonText(check['detail'])
                          : "${check['detail']}\n预期 ${check['expected']} · 实际 ${check['actual']}",
                    ),
                  ),
                const SizedBox(height: AppSpace.md),
                const Text('操作留痕'),
                if (jsonMaps(data['audit_logs']).isEmpty) const Text('暂无财务操作'),
                for (final log in jsonMaps(data['audit_logs']))
                  ListTile(
                    title: Text(
                      "${log['action_type']} · ${log['entity_type']}",
                    ),
                    subtitle: Text(
                      [
                        jsonText(log['occurred_at']),
                        jsonText(log['reason']),
                      ].where((value) => value.isNotEmpty).join(' · '),
                    ),
                  ),
              ],
            ),
          );
        },
      ),
    ),
    actions: [
      TextButton(
        onPressed: () => Navigator.pop(context),
        child: const Text('关闭'),
      ),
    ],
  );
}

Future<bool?> openAccountAllocations(
  BuildContext context,
  FullBridgeClient bridge,
  String accountId,
) async {
  try {
    final data = await bridge.request(
      'workbench/finance/platform_allocations/get',
      {'account_id': accountId},
    );
    if (!context.mounted) return null;
    return await showDialog<bool>(
      context: context,
      builder: (_) => AccountAllocationsDialog(bridge: bridge, account: data),
    );
  } catch (error) {
    if (context.mounted) {
      ScaffoldMessenger.maybeOf(
        context,
      )?.showSnackBar(SnackBar(content: Text('$error')));
    }
    return null;
  }
}

class AccountAllocationsDialog extends StatefulWidget {
  const AccountAllocationsDialog({
    super.key,
    required this.bridge,
    required this.account,
  });

  final FullBridgeClient bridge;
  final JsonMap account;

  @override
  State<AccountAllocationsDialog> createState() =>
      _AccountAllocationsDialogState();
}

class _AllocationRow {
  _AllocationRow(this.platform, this.amount);

  String platform;
  int? amount;
}

class _AccountAllocationsDialogState extends State<AccountAllocationsDialog> {
  static const _platforms = {
    'wechat': '微信',
    'alipay': '支付宝',
    'unionpay': '云闪付',
    'bank_app': '手机银行',
    'cash_channel': '现金渠道',
    'other': '其他',
  };
  late final _rows = [
    for (final row in jsonMaps(widget.account['items']))
      _AllocationRow(jsonText(row['platform']), row['amount_cents'] as int),
  ];
  bool _saving = false;
  String? _error;

  Future<void> _save() async {
    setState(() {
      _saving = true;
      _error = null;
    });
    try {
      await widget.bridge.request(
        'workbench/finance/platform_allocations/save',
        {
          'account_id': widget.account['account_id'],
          'allocations': [
            for (final row in _rows)
              {'platform': row.platform, 'amount_cents': row.amount},
          ],
        },
      );
      if (mounted) Navigator.pop(context, true);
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
    final balance = widget.account['balance_cents'] as int;
    final allocated = _rows.fold(0, (sum, row) => sum + (row.amount ?? 0));
    final available = _platforms.keys.where(
      (key) => !_rows.any((row) => row.platform == key),
    );
    final valid =
        allocated <= balance && _rows.every((row) => (row.amount ?? -1) >= 0);
    return AlertDialog(
      title: const Text('平台余额拆分'),
      content: SizedBox(
        width: 460,
        child: SingleChildScrollView(
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              Text(
                "${widget.account['account_name']} · 账户余额 ${financeMoney(balance)}",
              ),
              const SizedBox(height: AppSpace.md),
              for (final row in _rows)
                Padding(
                  key: ObjectKey(row),
                  padding: const EdgeInsets.only(bottom: AppSpace.md),
                  child: Row(
                    children: [
                      Expanded(
                        child: DropdownButton<String>(
                          value: row.platform,
                          isExpanded: true,
                          items: [
                            for (final entry in _platforms.entries)
                              if (entry.key == row.platform ||
                                  available.contains(entry.key))
                                DropdownMenuItem(
                                  value: entry.key,
                                  child: Text(entry.value),
                                ),
                          ],
                          onChanged: _saving
                              ? null
                              : (value) =>
                                    setState(() => row.platform = value!),
                        ),
                      ),
                      const SizedBox(width: AppSpace.md),
                      Expanded(
                        child: TextFormField(
                          enabled: !_saving,
                          initialValue: '${row.amount ?? 0}',
                          decoration: const InputDecoration(labelText: '金额（分）'),
                          keyboardType: TextInputType.number,
                          onChanged: (value) => setState(
                            () => row.amount = int.tryParse(value.trim()),
                          ),
                        ),
                      ),
                      IconButton(
                        tooltip: '移除平台',
                        onPressed: _saving
                            ? null
                            : () => setState(() => _rows.remove(row)),
                        icon: const Icon(Icons.remove_circle_outline),
                      ),
                    ],
                  ),
                ),
              TextButton(
                onPressed: _saving || available.isEmpty
                    ? null
                    : () => setState(
                        () => _rows.add(_AllocationRow(available.first, 0)),
                      ),
                child: const Text('添加平台'),
              ),
              Text(
                '已分配 ${financeMoney(allocated)} · 未分配 ${financeMoney(balance - allocated)}（分项 + 未分配 = 账户余额）',
              ),
              if (allocated > balance) const Text('平台拆分金额合计不能超过账户当前余额'),
              if (_error != null) Text(_error!),
            ],
          ),
        ),
      ),
      actions: [
        TextButton(
          onPressed: _saving ? null : () => Navigator.pop(context),
          child: const Text('取消'),
        ),
        FilledButton(
          onPressed: valid && !_saving ? _save : null,
          child: const Text('保存'),
        ),
      ],
    );
  }
}
