import 'package:flutter/material.dart';

import 'models.dart';

class LifeBackupDrillPanel extends StatefulWidget {
  const LifeBackupDrillPanel({
    super.key,
    required this.request,
    this.domain = 'life_local',
  });

  final Future<JsonMap> Function(String, JsonMap) request;
  final String domain;

  @override
  State<LifeBackupDrillPanel> createState() => _LifeBackupDrillPanelState();
}

class _LifeBackupDrillPanelState extends State<LifeBackupDrillPanel> {
  final _passphrase = TextEditingController();
  String? _backupId;
  List<JsonMap> _reports = [];
  bool _busy = false;
  bool _failed = false;

  @override
  void dispose() {
    _passphrase.dispose();
    super.dispose();
  }

  Future<void> _run(String action) async {
    setState(() {
      _busy = true;
      _failed = false;
    });
    try {
      final result = await widget.request('ops/$action', {
        'domain': widget.domain,
        if (action != 'drill_reports') 'passphrase': _passphrase.text,
        if (action == 'recovery_drill') 'backup_id': _backupId,
      });
      if (!mounted) return;
      setState(() {
        switch (action) {
          case 'backup_create':
            _backupId = result['backup_id'] as String;
            break;
          case 'recovery_drill':
            _reports = [result, ..._reports];
            break;
          case 'drill_reports':
            _reports = (result['reports'] as List).cast<JsonMap>();
            break;
        }
      });
    } catch (_) {
      if (mounted) setState(() => _failed = true);
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(16),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text(switch (widget.domain) {
              'research_server' => '科研服务器加密备份',
              'research_local' => '本地科研加密备份',
              _ => '生活域独立备份',
            }, style: Theme.of(context).textTheme.titleMedium),
            TextField(
              controller: _passphrase,
              obscureText: true,
              enabled: !_busy,
              decoration: InputDecoration(
                labelText: widget.domain == 'life_local' ? '生活保险箱口令' : '科研备份口令',
              ),
            ),
            Wrap(
              spacing: 8,
              children: [
                FilledButton(
                  onPressed: _busy ? null : () => _run('backup_create'),
                  child: const Text('创建加密备份'),
                ),
                OutlinedButton(
                  onPressed: _busy || _backupId == null
                      ? null
                      : () => _run('recovery_drill'),
                  child: const Text('恢复演练'),
                ),
                TextButton(
                  onPressed: _busy ? null : () => _run('drill_reports'),
                  child: const Text('查看演练报告'),
                ),
              ],
            ),
            if (_failed) const Text('备份操作失败'),
            for (final report in _reports)
              ListTile(
                title: Text('${report['status']} · ${report['created_at']}'),
                subtitle: Text(
                  [
                    '数据库完整性 ${report['db_integrity_ok']}',
                    '外键完整性 ${report['foreign_key_ok']}',
                    '文件核验 ${report['files_checked']}',
                    '文件不匹配 ${report['files_mismatch']}',
                    '权限隔离 ${report['rbac_smoke_ok']}',
                    '架构版本 ${report['schema_version']}',
                  ].join('\n'),
                ),
              ),
          ],
        ),
      ),
    );
  }
}

class SelectiveMigrationPanel extends StatefulWidget {
  const SelectiveMigrationPanel({super.key, required this.request});

  final Future<JsonMap> Function(String, JsonMap) request;

  @override
  State<SelectiveMigrationPanel> createState() =>
      _SelectiveMigrationPanelState();
}

class _SelectiveMigrationPanelState extends State<SelectiveMigrationPanel> {
  final _target = TextEditingController();
  final _selected = <String>{};
  final _decisions = <String, String>{};
  JsonMap? _preview;
  JsonMap? _report;
  String? _operation;
  String? _previewTarget;
  bool _busy = false;
  bool _failed = false;

  List<JsonMap> _rows(JsonMap? data) =>
      (data?['items'] as List? ?? []).cast<JsonMap>();

  @override
  void dispose() {
    _target.dispose();
    super.dispose();
  }

  Future<void> _request(String action, JsonMap params) async {
    setState(() {
      _busy = true;
      _failed = false;
    });
    try {
      final result = await widget.request('migration/$action', params);
      if (!mounted) return;
      setState(() {
        if (action == 'preview') {
          _preview = result;
          _previewTarget = params['target_project_id'] as String;
          _selected.clear();
          _decisions.clear();
          _operation = null;
          _report = null;
        } else {
          _report = result;
        }
      });
    } catch (_) {
      if (mounted) setState(() => _failed = true);
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _confirm(String action) async {
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        title: const Text('确认所选内容可共享'),
        content: const Text('请确认这些条目可在目标科研项目中共享。'),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(context, false),
            child: const Text('取消'),
          ),
          FilledButton(
            onPressed: () => Navigator.pop(context, true),
            child: const Text('确认并验证身份'),
          ),
        ],
      ),
    );
    if (!mounted || confirmed != true) return;
    _operation ??= 'migration-${DateTime.now().microsecondsSinceEpoch}';
    await _request(action, {
      'operation_id': _operation,
      'confirm_shareable': true,
      if (action == 'execute') ...{
        'target_project_id': _previewTarget,
        'selected_items': _selected.toList(),
        'decisions': {
          for (final key in _selected)
            if (_decisions.containsKey(key)) key: _decisions[key],
        },
      },
    });
  }

  @override
  Widget build(BuildContext context) {
    final items = _rows(_preview);
    final ready =
        _preview != null &&
        _previewTarget == _target.text.trim() &&
        _selected.isNotEmpty &&
        items.every(
          (item) =>
              !_selected.contains(item['key']) ||
              item['conflict'] == null ||
              _decisions.containsKey(item['key']),
        );
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(16),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text('选择性迁移', style: Theme.of(context).textTheme.titleMedium),
            TextField(
              controller: _target,
              enabled: !_busy,
              decoration: const InputDecoration(labelText: '目标科研项目 ID'),
              onChanged: (_) => setState(() {
                _selected.clear();
                _decisions.clear();
                _operation = null;
                _previewTarget = null;
                _preview = null;
                _report = null;
              }),
            ),
            OutlinedButton(
              onPressed: _busy
                  ? null
                  : () => _request('preview', {
                      'target_project_id': _target.text.trim(),
                    }),
              child: const Text('预览可迁移条目'),
            ),
            if (_preview != null)
              Text(
                '已自动剔除生活隐私数据，绝不上传（${_preview!['excluded_life_count']} 条）',
                style: TextStyle(color: Theme.of(context).colorScheme.error),
              ),
            for (final item in items)
              CheckboxListTile(
                title: Text('${item['label']}'),
                subtitle: Text('${item['entity_type']}'),
                value: _selected.contains(item['key']),
                onChanged: _busy || _operation != null
                    ? null
                    : (selected) => setState(() {
                        final key = item['key'] as String;
                        if (selected == true) {
                          _selected.add(key);
                        } else {
                          _selected.remove(key);
                        }
                      }),
                secondary: item['conflict'] == null
                    ? null
                    : DropdownButton<String>(
                        hint: const Text('解决冲突'),
                        value: _decisions[item['key']],
                        onChanged: _busy || _operation != null
                            ? null
                            : (value) => setState(
                                () =>
                                    _decisions[item['key'] as String] = value!,
                              ),
                        items: [
                          for (final policy in [
                            'keep_local',
                            'use_server',
                            'create_copy',
                            'skip',
                          ])
                            DropdownMenuItem(
                              value: policy,
                              child: Text(policy),
                            ),
                        ],
                      ),
              ),
            FilledButton(
              onPressed: !_busy && ready && _report == null
                  ? () => _confirm('execute')
                  : null,
              child: const Text('执行迁移'),
            ),
            if (_failed) const Text('迁移操作失败'),
            if (_report != null) ...[
              TextButton(
                onPressed: _busy ? null : () => _confirm('report'),
                child: const Text('查看迁移对账报告'),
              ),
              SingleChildScrollView(
                scrollDirection: Axis.horizontal,
                child: DataTable(
                  columns: const [
                    DataColumn(label: Text('类型')),
                    DataColumn(label: Text('条目 ID')),
                    DataColumn(label: Text('处理结果')),
                  ],
                  rows: [
                    for (final item in _rows(_report))
                      DataRow(
                        cells: [
                          DataCell(Text('${item['entity_type']}')),
                          DataCell(Text('${item['entity_id']}')),
                          DataCell(Text('${item['action_taken']}')),
                        ],
                      ),
                  ],
                ),
              ),
            ],
          ],
        ),
      ),
    );
  }
}

class LifeSyncConsentPanel extends StatefulWidget {
  const LifeSyncConsentPanel({super.key, required this.request});

  final Future<JsonMap> Function(String, JsonMap) request;

  @override
  State<LifeSyncConsentPanel> createState() => _LifeSyncConsentPanelState();
}

class _LifeSyncConsentPanelState extends State<LifeSyncConsentPanel> {
  JsonMap? _status;
  bool _busy = false;
  String? _error;

  @override
  void initState() {
    super.initState();
    _request('life_sync/status', {});
  }

  Future<void> _request(String route, JsonMap params) async {
    setState(() {
      _busy = true;
      _error = null;
    });
    try {
      final status = await widget.request(route, params);
      if (mounted) setState(() => _status = status);
    } catch (_) {
      if (mounted) setState(() => _error = '无法读取或更新同步状态，请检查登录与保险箱锁定状态。');
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _change(bool enabled) async {
    if (!enabled) {
      await _request('life_sync/set_consent', {'consent_enabled': false});
      return;
    }
    var acknowledged = false;
    var fingerprint = '';
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (context) => StatefulBuilder(
        builder: (context, update) => AlertDialog(
          title: const Text('启用生活域端到端加密同步'),
          content: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              CheckboxListTile(
                value: acknowledged,
                onChanged: (value) =>
                    update(() => acknowledged = value == true),
                title: const Text('我理解遗失口令或恢复码后，管理员与服务器均无法恢复明文。'),
              ),
              TextField(
                decoration: const InputDecoration(
                  labelText: '客户端密钥 SHA-256 指纹',
                ),
                onChanged: (value) => update(() => fingerprint = value.trim()),
              ),
            ],
          ),
          actions: [
            TextButton(
              onPressed: () => Navigator.pop(context, false),
              child: const Text('取消'),
            ),
            FilledButton(
              onPressed:
                  acknowledged &&
                      RegExp(r'^[0-9a-fA-F]{64}$').hasMatch(fingerprint)
                  ? () => Navigator.pop(context, true)
                  : null,
              child: const Text('确认并验证身份'),
            ),
          ],
        ),
      ),
    );
    if (confirmed == true && mounted) {
      await _request('life_sync/set_consent', {
        'consent_enabled': true,
        'unrecoverable_ack': true,
        'e2ee_key_fingerprint': fingerprint,
      });
    }
  }

  @override
  Widget build(BuildContext context) => Card(
    child: Column(
      children: [
        SwitchListTile(
          title: const Text('生活域加密同步'),
          subtitle: const Text('默认关闭 · 仅本人可解密 · 管理员无法恢复密钥'),
          value: _status?['consent_enabled'] == true,
          onChanged: _busy || _status == null ? null : _change,
        ),
        if (_status?['consent_enabled'] == true)
          ListTile(
            title: Text('密文信封 ${_status?['envelope_count']}'),
            subtitle: SelectableText('${_status?['e2ee_key_fingerprint']}'),
          ),
        if (_error != null) ListTile(title: Text(_error!)),
      ],
    ),
  );
}
