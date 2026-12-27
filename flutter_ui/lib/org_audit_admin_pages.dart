import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import 'auth_security_pages.dart';
import 'app.dart';

class RestrictedAccessView extends StatelessWidget {
  const RestrictedAccessView({super.key});

  @override
  Widget build(BuildContext context) =>
      const Center(child: Text(restrictedAccessMessage));
}

List<Map<String, dynamic>> securityRows(Map<String, dynamic> response) =>
    (response['value'] as List? ?? const [])
        .map((row) => Map<String, dynamic>.from(row as Map))
        .toList();

class OrgMembersPage extends StatefulWidget {
  const OrgMembersPage({
    super.key,
    required this.request,
    this.canManage = false,
    this.showProjectLiterature = false,
    this.isAdmin = false,
    this.mfa = false,
  });
  final SecurityRequest request;
  final bool canManage;
  final bool showProjectLiterature;
  final bool isAdmin;
  final bool mfa;

  @override
  State<OrgMembersPage> createState() => _OrgMembersPageState();
}

class _OrgMembersPageState extends State<OrgMembersPage> {
  String? _unit;
  String? _member;
  late Future<List<Map<String, dynamic>>> _units;
  Future<List<Map<String, dynamic>>>? _members;
  Future<Map<String, dynamic>>? _governance;
  String? _error;

  @override
  void initState() {
    super.initState();
    _units = widget.request('org/list_units', {}).then(securityRows);
  }

  Future<void> _edit(
    String label,
    String action,
    String route,
    List<String> fields, {
    Map<String, dynamic> fixed = const {},
  }) async {
    final values = <String, String>{};
    if (action == 'role_grant') values['scope_type'] = 'org';
    const labels = {
      'value': '组织层级（two_tier / three_tier）',
      'name': '组织名称',
      'tier_level': '层级',
      'parent_id': '上级组织 ID',
      'lead_user_id': '负责人 ID',
      'user_id': '成员 ID',
      'role_name': '角色',
      'scope_id': '授权范围 ID（组织默认为当前组织）',
      'valid_until': '到期时间（可选）',
      'mentor_id': '导师 ID',
      'relation_role': '指导角色',
      'project_id': '项目 ID',
      'reason': '变更原因',
    };
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        title: Text(label),
        content: SingleChildScrollView(
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              if (action == 'role_grant')
                DropdownButtonFormField<String>(
                  initialValue: 'org',
                  decoration: const InputDecoration(labelText: '授权范围'),
                  items: [
                    if (widget.isAdmin)
                      const DropdownMenuItem(
                        value: 'global',
                        child: Text('全局'),
                      ),
                    const DropdownMenuItem(value: 'org', child: Text('组织')),
                    const DropdownMenuItem(value: 'project', child: Text('项目')),
                  ],
                  onChanged: (value) => values['scope_type'] = value!,
                ),
              for (final field in fields)
                if (field == 'valid_until')
                  TextButton(
                    onPressed: () async {
                      final now = DateTime.now();
                      final date = await showDatePicker(
                        context: context,
                        firstDate: now,
                        initialDate: now,
                        lastDate: DateTime(now.year + 10),
                      );
                      if (date != null) {
                        values[field] = DateTime(
                          date.year,
                          date.month,
                          date.day,
                          23,
                          59,
                          59,
                        ).toUtc().toIso8601String();
                      }
                    },
                    child: Text(labels[field]!),
                  )
                else
                  TextField(
                    onChanged: (value) => values[field] = value.trim(),
                    decoration: InputDecoration(labelText: labels[field]),
                  ),
              const Text('历史署名将保留'),
            ],
          ),
        ),
        actions: [
          FilledButton(
            onPressed: () => Navigator.pop(context, true),
            child: const Text('继续'),
          ),
        ],
      ),
    );
    if (confirmed != true || !mounted) return;
    final reauth = await showDialog<String>(
      context: context,
      builder: (_) => ReauthDialog(
        request: widget.request,
        actionScope: action,
        mfa: widget.mfa,
      ),
    );
    if (reauth == null || !mounted) return;
    try {
      await widget.request(route, {
        for (final entry in values.entries)
          if (entry.value.isNotEmpty)
            entry.key: entry.key == 'tier_level'
                ? int.tryParse(entry.value)
                : entry.value,
        ...fixed,
        'reauth': reauth,
        if (action == 'role_grant') ...{
          if (_member != null) 'user_id': _member,
          'scope_id': switch (values['scope_type']) {
            'global' => null,
            'project' => values['scope_id'],
            _ =>
              values['scope_id']?.isNotEmpty == true
                  ? values['scope_id']
                  : _unit,
          },
        },
        if (action == 'guidance_assign') ...{
          'student_id': _member,
          'org_unit_id': _unit,
        },
      });
      if (mounted) {
        setState(() {
          _error = null;
          _units = widget.request('org/list_units', {}).then(securityRows);
          if (_unit != null) {
            _members = widget
                .request('org/list_members', {'unit_id': _unit})
                .then(securityRows);
          }
          _loadGovernance();
        });
      }
    } catch (error) {
      if (mounted) setState(() => _error = error.toString());
    }
  }

  void _loadGovernance() {
    _governance = widget.canManage && _member != null
        ? widget.request('org/member_governance', {
            'unit_id': _unit,
            'user_id': _member,
          })
        : null;
  }

  Future<void> _projectLiterature() async {
    try {
      final projects = securityRows(
        await widget.request('content/literature_projects', {}),
      );
      if (!mounted) return;
      final project = await _choose(
        '团队授权文献',
        projects,
        (row) => "${row['name']} · ${row['owner_name']}",
      );
      if (project == null || !mounted) return;
      final scope = {
        'project_id': project['project_id'],
        'owner_id': project['owner_id'],
      };
      final items = securityRows(
        await widget.request('content/literature_list', scope),
      );
      if (!mounted) return;
      final item = await _choose(
        '项目文献',
        items,
        (row) => row['title'] as String,
      );
      if (item == null || !mounted) return;
      final detail = await widget.request('content/literature_detail', {
        ...scope,
        'literature_id': item['id'],
      });
      if (!mounted) return;
      await showDialog<void>(
        context: context,
        builder: (context) => AlertDialog(
          title: Text(detail['title'] as String),
          content: SingleChildScrollView(
            child: SelectableText(
              [
                detail['authors'],
                detail['doi'],
                detail['abstract'],
              ].whereType<String>().join('\n'),
            ),
          ),
        ),
      );
    } catch (_) {
      if (mounted) {
        ScaffoldMessenger.of(
          context,
        ).showSnackBar(const SnackBar(content: Text(restrictedAccessMessage)));
      }
    }
  }

  Future<Map<String, dynamic>?> _choose(
    String title,
    List<Map<String, dynamic>> rows,
    String Function(Map<String, dynamic>) label,
  ) => showDialog<Map<String, dynamic>>(
    context: context,
    builder: (context) => SimpleDialog(
      title: Text(title),
      children: [
        if (rows.isEmpty) const SimpleDialogOption(child: Text('暂无授权内容')),
        for (final row in rows)
          SimpleDialogOption(
            onPressed: () => Navigator.pop(context, row),
            child: Text(label(row)),
          ),
      ],
    ),
  );

  @override
  Widget build(BuildContext context) => LayoutBuilder(
    builder: (context, constraints) {
      final panes = <Widget>[
        Expanded(
          child: Card(
            child: Column(
              children: [
                const ListTile(title: Text('组织树')),
                if (widget.showProjectLiterature)
                  TextButton(
                    onPressed: _projectLiterature,
                    child: const Text('团队授权文献'),
                  ),
                if (widget.canManage) ...[
                  TextButton(
                    onPressed: !widget.isAdmin
                        ? null
                        : () => _edit(
                            '组织层级',
                            'org_settings',
                            'org/update_setting',
                            ['value'],
                            fixed: {'key': 'tier_mode'},
                          ),
                    child: const Text('设置两级或三级'),
                  ),
                  TextButton(
                    onPressed: () => _edit(
                      '新增组织',
                      'org_create',
                      'org/create_unit',
                      ['name', 'tier_level', 'parent_id', 'lead_user_id'],
                    ),
                    child: const Text('新增组织'),
                  ),
                ],
                Expanded(
                  child: FutureBuilder<List<Map<String, dynamic>>>(
                    future: _units,
                    builder: (context, snapshot) {
                      if (snapshot.hasError) {
                        return const RestrictedAccessView();
                      }
                      if (!snapshot.hasData) {
                        return const Center(child: CircularProgressIndicator());
                      }
                      return ListView(
                        children: [
                          for (final row in snapshot.data!)
                            ListTile(
                              contentPadding: EdgeInsets.only(
                                left: 16.0 * ((row['tier_level'] as int)),
                              ),
                              title: Text(row['name'] as String),
                              selected: row['id'] == _unit,
                              onTap: () => setState(() {
                                _unit = row['id'] as String;
                                _member = null;
                                _governance = null;
                                _members = widget
                                    .request('org/list_members', {
                                      'unit_id': _unit,
                                    })
                                    .then(securityRows);
                              }),
                            ),
                        ],
                      );
                    },
                  ),
                ),
              ],
            ),
          ),
        ),
        Expanded(
          flex: 2,
          child: Card(
            child: Column(
              children: [
                const ListTile(title: Text('成员')),
                if (_members != null)
                  Expanded(
                    child: FutureBuilder<List<Map<String, dynamic>>>(
                      future: _members,
                      builder: (context, snapshot) {
                        if (snapshot.hasError) {
                          return const RestrictedAccessView();
                        }
                        if (!snapshot.hasData) {
                          return const Center(
                            child: CircularProgressIndicator(),
                          );
                        }
                        return ListView(
                          children: [
                            for (final row in snapshot.data!)
                              ListTile(
                                title: Text(row['display_name'] as String),
                                selected: row['id'] == _member,
                                onTap: () => setState(() {
                                  _member = row['id'] as String;
                                  _loadGovernance();
                                }),
                              ),
                          ],
                        );
                      },
                    ),
                  ),
              ],
            ),
          ),
        ),
        Expanded(
          flex: 2,
          child: Card(
            child: ListView(
              children: [
                const ListTile(
                  title: Text('角色授权与指导关系'),
                  subtitle: Text('历史署名将保留'),
                ),
                if (widget.canManage && _unit != null) ...[
                  TextButton(
                    onPressed: () =>
                        _edit('授予组织角色', 'role_grant', 'org/grant_role', [
                          if (_member == null) 'user_id',
                          'role_name',
                          'scope_id',
                          'valid_until',
                        ]),
                    child: const Text('授予角色'),
                  ),
                  if (_member != null)
                    TextButton(
                      onPressed: () => _edit(
                        '分配指导关系',
                        'guidance_assign',
                        'org/assign_guidance',
                        ['mentor_id', 'relation_role', 'project_id', 'reason'],
                      ),
                      child: const Text('分配指导关系'),
                    ),
                  if (_member != null && widget.isAdmin)
                    TextButton(
                      onPressed: () => _edit(
                        '毕业或离组',
                        'guidance_end',
                        'org/depart_student',
                        ['reason'],
                        fixed: {'student_id': _member, 'org_unit_id': _unit},
                      ),
                      child: const Text('毕业或离组'),
                    ),
                ],
                if (_governance != null)
                  FutureBuilder<Map<String, dynamic>>(
                    future: _governance,
                    builder: (context, snapshot) {
                      if (snapshot.hasError) {
                        return const RestrictedAccessView();
                      }
                      if (!snapshot.hasData) {
                        return const LinearProgressIndicator();
                      }
                      final data = snapshot.data!;
                      return Column(
                        children: [
                          for (final grant in data['grants'] as List)
                            ListTile(
                              title: Text(grant['role_name'] as String),
                              trailing: TextButton(
                                onPressed: () => _edit(
                                  '撤销角色',
                                  'role_revoke',
                                  'org/revoke_role',
                                  [],
                                  fixed: {'grant_id': grant['id']},
                                ),
                                child: const Text('撤销'),
                              ),
                            ),
                          for (final relation in data['guidance'] as List)
                            ListTile(
                              title: Text(relation['relation_role'] as String),
                              subtitle: Text(relation['mentor_id'] as String),
                              trailing: PopupMenuButton<String>(
                                onSelected: (action) => _edit(
                                  action == 'transfer' ? '转移指导关系' : '结束指导关系',
                                  'guidance_$action',
                                  'org/${action}_guidance',
                                  [
                                    'reason',
                                    if (action == 'transfer') ...[
                                      'mentor_id',
                                      'project_id',
                                    ],
                                  ],
                                  fixed: {'relation_id': relation['id']},
                                ),
                                itemBuilder: (_) => const [
                                  PopupMenuItem(
                                    value: 'transfer',
                                    child: Text('转移'),
                                  ),
                                  PopupMenuItem(
                                    value: 'end',
                                    child: Text('结束'),
                                  ),
                                ],
                              ),
                            ),
                        ],
                      );
                    },
                  ),
                if (_error != null) Text(_error!),
              ],
            ),
          ),
        ),
      ];
      if (constraints.maxWidth < 620) {
        return Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Expanded(
              child: Row(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: panes.take(2).toList(),
              ),
            ),
            panes.last,
          ],
        );
      }
      return Row(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: panes,
      );
    },
  );
}

class SecurityAuditPage extends StatefulWidget {
  const SecurityAuditPage({super.key, required this.request, this.mfa = false});
  final bool mfa;
  final SecurityRequest request;

  @override
  State<SecurityAuditPage> createState() => _SecurityAuditPageState();
}

class _SecurityAuditPageState extends State<SecurityAuditPage> {
  final _filters = <String, String>{};
  late Future<List<Map<String, dynamic>>> _rows;

  @override
  void initState() {
    super.initState();
    _load();
  }

  void _load() => _rows = widget
      .request('audit/list', {'filters': Map.of(_filters)})
      .then(securityRows);

  Future<void> _export({required bool save}) async {
    try {
      final reauth = await showDialog<String>(
        context: context,
        builder: (_) => ReauthDialog(
          request: widget.request,
          actionScope: 'audit/logs_export',
          mfa: widget.mfa,
        ),
      );
      if (!mounted || reauth == null) return;
      String? path;
      if (save) {
        final selection = await widget.request('choose_path', {
          'save': true,
          'name': 'security-audit.csv',
          'filter': 'CSV (*.csv)',
        });
        path = selection['path'] as String?;
        if (path == null || path.isEmpty) return;
      }
      final response = await widget.request('audit/logs_export', {
        'filters': Map.of(_filters),
        'reauth_token': reauth,
      });
      final csv = response['csv'] as String;
      if (path == null) {
        await Clipboard.setData(ClipboardData(text: csv));
      } else {
        await File(path).writeAsString(csv);
      }
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(content: Text(path == null ? 'CSV 已复制' : 'CSV 已保存')),
        );
      }
    } catch (error) {
      if (mounted) {
        ScaffoldMessenger.of(
          context,
        ).showSnackBar(SnackBar(content: Text(error.toString())));
      }
    }
  }

  @override
  Widget build(BuildContext context) => Column(
    children: [
      Wrap(
        spacing: 8,
        runSpacing: 8,
        children: [
          for (final filter in const {
            'from': '起始时间',
            'until': '截止时间',
            'action': '操作',
            'target_type': '目标类型',
            'result': '结果',
          }.entries)
            SizedBox(
              width: 130,
              child: TextField(
                decoration: InputDecoration(labelText: filter.value),
                onChanged: (value) {
                  if (value.trim().isEmpty) {
                    _filters.remove(filter.key);
                  } else {
                    _filters[filter.key] = value.trim();
                  }
                },
              ),
            ),
          TextButton(onPressed: () => setState(_load), child: const Text('筛选')),
          TextButton(
            onPressed: () => _export(save: true),
            child: const Text('保存 CSV'),
          ),
          TextButton(
            onPressed: () => _export(save: false),
            child: const Text('复制 CSV'),
          ),
        ],
      ),
      Expanded(
        child: FutureBuilder<List<Map<String, dynamic>>>(
          future: _rows,
          builder: (context, snapshot) {
            if (snapshot.hasError) return const RestrictedAccessView();
            if (!snapshot.hasData) {
              return const Center(child: CircularProgressIndicator());
            }
            const columns = {
              'created_at': '时间',
              'actor_id': '操作者 ID',
              'action': '操作',
              'target_type': '目标类型',
              'target_id': '目标 ID',
              'result': '结果',
            };
            return SingleChildScrollView(
              child: SingleChildScrollView(
                scrollDirection: Axis.horizontal,
                child: DataTable(
                  columns: [
                    for (final title in columns.values)
                      DataColumn(label: Text(title)),
                  ],
                  rows: [
                    for (final row in snapshot.data!)
                      DataRow(
                        cells: [
                          for (final key in columns.keys)
                            DataCell(
                              Text(
                                row[key]?.toString() ?? '',
                                style: const TextStyle(fontFamily: 'monospace'),
                              ),
                            ),
                        ],
                      ),
                  ],
                ),
              ),
            );
          },
        ),
      ),
    ],
  );
}

class AdminAccountsPage extends StatefulWidget {
  const AdminAccountsPage({super.key, required this.request});
  final SecurityRequest request;

  @override
  State<AdminAccountsPage> createState() => _AdminAccountsPageState();
}

class _AdminAccountsPageState extends State<AdminAccountsPage> {
  late Future<List<Map<String, dynamic>>> _accounts;
  static const actions = {
    'enable': '启用',
    'disable': '禁用',
    'lock': '锁定',
    'unlock': '解锁',
    'reset_password': '重置密码',
    'reset_mfa': '重置 MFA',
    'revoke_sessions': '撤销会话',
  };

  @override
  void initState() {
    super.initState();
    _load();
  }

  void _load() =>
      _accounts = widget.request('admin/list_accounts', {}).then(securityRows);

  Future<void> _recoveryOutbox() async {
    final proof = await showDialog<String>(
      context: context,
      builder: (_) => ReauthDialog(
        request: widget.request,
        actionScope: 'admin/recovery_outbox',
        mfa: true,
      ),
    );
    if (proof == null || !mounted) return;
    try {
      final response = await widget.request('admin/recovery_outbox', {
        'reauth_token': proof,
      });
      if (!mounted) return;
      final entries = (response['items'] as List).cast<Map>();
      await showDialog<void>(
        context: context,
        builder: (context) => AlertDialog(
          title: const Text('恢复令牌协助收件箱'),
          content: SingleChildScrollView(
            child: SelectableText(
              entries.isEmpty
                  ? '暂无待处理令牌'
                  : entries
                        .map(
                          (entry) =>
                              "${entry['username']} · ${entry['recovery_token'] ?? entry['activation_token']}",
                        )
                        .join('\n'),
            ),
          ),
        ),
      );
    } catch (error) {
      if (mounted) {
        ScaffoldMessenger.of(
          context,
        ).showSnackBar(SnackBar(content: Text(error.toString())));
      }
    }
  }

  Future<void> _action(String action, [String? userId]) async {
    final fields = <String, String>{};
    if (const {'invite', 'reset_password', 'reset_mfa'}.contains(action)) {
      final ok = await showDialog<bool>(
        context: context,
        builder: (context) => AlertDialog(
          title: Text(action == 'invite' ? '邀请账号' : actions[action]!),
          content: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              if (action == 'invite') ...[
                TextField(
                  decoration: const InputDecoration(labelText: '账号'),
                  onChanged: (text) => fields['username'] = text,
                ),
                TextField(
                  decoration: const InputDecoration(labelText: '显示名'),
                  onChanged: (text) => fields['display_name'] = text,
                ),
              ],
              if (action == 'reset_mfa')
                TextField(
                  decoration: const InputDecoration(labelText: '重置原因'),
                  onChanged: (text) => fields['reason'] = text.trim(),
                ),
              if (action == 'reset_password')
                TextField(
                  obscureText: true,
                  decoration: const InputDecoration(labelText: '临时密码'),
                  onChanged: (text) => fields['password'] = text,
                ),
            ],
          ),
          actions: [
            FilledButton(
              onPressed: () => Navigator.pop(context, true),
              child: const Text('继续'),
            ),
          ],
        ),
      );
      if (ok != true || !mounted) return;
    }
    if (action == 'reset_mfa' && (fields['reason'] ?? '').isEmpty) return;
    final route = action == 'reset_mfa'
        ? 'admin/account_reset_mfa'
        : 'admin/account_action';
    final reauth = await showDialog<String>(
      context: context,
      builder: (_) => ReauthDialog(
        request: widget.request,
        actionScope: action == 'reset_mfa' ? route : 'account_admin',
        mfa: true,
      ),
    );
    if (reauth == null || !mounted) return;
    try {
      final result = await widget.request(route, {
        ...fields,
        if (action != 'reset_mfa') 'action': action,
        'reauth': reauth,
        if (userId != null) 'user_id': userId,
      });
      if (!mounted) return;
      setState(_load);
      if (result['activation_token'] case final String token) {
        await showDialog<void>(
          context: context,
          builder: (context) => AlertDialog(
            title: const Text('一次性激活令牌'),
            content: SelectableText(token),
            actions: [
              TextButton(
                onPressed: () => Navigator.pop(context),
                child: const Text('完成'),
              ),
            ],
          ),
        );
      }
    } catch (error) {
      if (mounted) {
        ScaffoldMessenger.of(
          context,
        ).showSnackBar(SnackBar(content: Text(error.toString())));
      }
    }
  }

  @override
  Widget build(BuildContext context) => Column(
    children: [
      ListTile(
        title: const Text('账号管理'),
        trailing: FilledButton(
          onPressed: () => _action('invite'),
          child: const Text('邀请账号'),
        ),
      ),
      TextButton(onPressed: _recoveryOutbox, child: const Text('恢复令牌协助收件箱')),
      Expanded(
        child: FutureBuilder<List<Map<String, dynamic>>>(
          future: _accounts,
          builder: (context, snapshot) {
            if (snapshot.hasError) return const RestrictedAccessView();
            if (!snapshot.hasData) {
              return const Center(child: CircularProgressIndicator());
            }
            return ListView(
              children: [
                for (final account in snapshot.data!)
                  ListTile(
                    title: Text(account['display_name'] as String),
                    subtitle: Text(account['account_status'] as String),
                    trailing: PopupMenuButton<String>(
                      tooltip: '账号操作',
                      onSelected: (action) =>
                          _action(action, account['id'] as String),
                      itemBuilder: (_) => [
                        for (final action in actions.entries)
                          PopupMenuItem(
                            value: action.key,
                            child: Text(action.value),
                          ),
                      ],
                    ),
                  ),
              ],
            );
          },
        ),
      ),
    ],
  );
}
