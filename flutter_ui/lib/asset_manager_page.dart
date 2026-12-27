import 'asset_traceability_widgets.dart';
import 'workbench_components.dart';
import 'design_tokens.dart';
import 'formatters.dart';
import 'local_dates.dart';
import 'package:flutter/services.dart';
import 'dart:convert';
import 'dart:io';
import 'package:flutter/material.dart';
import 'full_bridge_client.dart';
import 'models.dart';
import 'workbench_widgets.dart';
import 'workbench_jobs_page.dart';

const legacyAssetTypes = {
  'data': '数据',
  'code': '代码',
  'config': '配置',
  'figure': '图表',
  'document': '文档',
  'result': '结果',
  'model': '模型',
  'experiment': '实验材料',
  'achievement': '成果',
  'other': '其他',
};
const canonicalAssetLabels = {
  'experiment_record': '实验/仿真记录',
  'text_data': '文本数据',
  'structured_table': '表格/结构化数据',
  'simulation_code': '仿真源代码',
  'analysis_code': '分析代码',
  'config_params': '配置与参数',
  'environment_def': '环境定义',
  'model': '模型',
  'result_output': '结果与输出',
  'figure': '图表',
  'document': '文档',
  'achievement': '成果',
  'external_resource': '外部资源登记',
  'other': '其他',
};
const assetStatuses = {
  'normal': '正常',
  'changed': '内容变化',
  'missing': '文件缺失',
  'inaccessible': '不可访问',
  'not_checked': '未校验',
};

class AssetManagerPage extends StatefulWidget {
  const AssetManagerPage({
    super.key,
    this.onBack,
    this.backLabel = '返回',
    this.onOpenJobs,
    required this.bridge,
    required this.projects,
    this.projectId,
    this.initialFix,
  });
  final JsonMap? initialFix;
  final VoidCallback? onBack;
  final String backLabel;
  final VoidCallback? onOpenJobs;
  final FullBridgeClient bridge;
  final List<JsonMap> projects;
  final String? projectId;
  @override
  State<AssetManagerPage> createState() => _AssetManagerPageState();
}

class _AssetManagerPageState extends State<AssetManagerPage> {
  final _search = TextEditingController(), _tag = TextEditingController();
  String? _project, _type, _status;
  List<JsonMap> _items = [];
  Map<String, String> _typeLabels = {...canonicalAssetLabels};

  String _typeLabel(JsonMap asset) =>
      _typeLabels[asset['canonical_asset_type']] ??
      _typeLabels[asset['asset_type']] ??
      legacyAssetTypes[asset['asset_type']] ??
      '其他';

  Future<void> _loadTypeLabels() async {
    try {
      final result = await _call('assets/schemas');
      final schemas = jsonMap(result['schemas']);
      if (!mounted) return;
      setState(() {
        _typeLabels = {
          ...canonicalAssetLabels,
          for (final entry in schemas.entries)
            if (jsonText(jsonMap(entry.value)['label']).isNotEmpty)
              entry.key: jsonText(jsonMap(entry.value)['label']),
        };
      });
    } catch (_) {
      // The static taxonomy also supports older or unavailable bridges.
    }
  }

  JsonMap? _detail;
  final Set<String> _selected = {};
  int _offset = 0, _total = 0;
  bool _busy = false;
  String? _error;
  Future<JsonMap> _call(String action, [JsonMap params = const {}]) =>
      widget.bridge.request('workbench/$action', params);
  @override
  void initState() {
    super.initState();
    _project = widget.projectId;
    final loading = _load();
    _loadTypeLabels();
    final fix = widget.initialFix;
    if (fix != null) {
      WidgetsBinding.instance.addPostFrameCallback((_) async {
        await loading;
        if (mounted) _fixSubmissionTarget(fix);
      });
    }
  }

  @override
  void dispose() {
    _search.dispose();
    _tag.dispose();
    super.dispose();
  }

  Future<void> _perform(Future<void> Function() action) async {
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

  Future<void> _load() => _perform(() async {
    final result = await _call('assets/list', {
      'project_id': _project,
      'asset_type': _type,
      'status': _status,
      'query': _search.text,
      'tag': _tag.text,
      'offset': _offset,
    });
    if (mounted) {
      setState(() {
        _items = jsonMaps(result['items']);
        _total = result['total'] as int;
      });
    }
  });
  Future<void> _open(String id) => _perform(() async {
    final result = await _call('assets/detail', {'asset_id': id});
    if (mounted) setState(() => _detail = result);
  });
  Future<void> _import([List<String>? dropped]) async {
    final paths = dropped ?? await chooseFiles(widget.bridge);
    if (paths.isEmpty || !mounted) return;
    final values = await workbenchForm(context, '导入 ${paths.length} 个科研文件', [
      InputSpec(
        'project_id',
        '所属项目',
        value: _project,
        options: recordOptions(widget.projects),
      ),
      const InputSpec(
        'storage',
        '存储方式',
        value: 'managed',
        options: {'managed': '托管副本：随备份保存', 'reference': '引用原文件：原位置变化需重定位'},
      ),
    ], submit: '导入');
    if (values == null) return;
    await _perform(() async {
      final schemas = await _call('assets/schemas');
      if (!mounted) return;
      final controls = await editAssetControls(
        context,
        jsonMap(schemas['schemas']),
      );
      if (controls == null) return;
      await _call('jobs/start', {
        'kind': 'assets/import',
        'params': {
          'project_id': values['project_id'],
          'paths': paths,
          ...controls,
          'managed_copy': values['storage'] == 'managed',
        },
      });
    });
    await _load();
  }

  Future<void> _traceability(String id) async {
    JsonMap? result;
    await _perform(() async {
      result = await _call('research/experiment_detail', {'experiment_id': id});
    });
    final detail = result;
    if (!mounted || detail == null) return;
    final bind = await showDialog<bool>(
      context: context,
      builder: (dialog) => AlertDialog(
        title: Text(jsonText(jsonMap(detail['experiment'])['name'])),
        content: SingleChildScrollView(
          child: ExperimentTraceability(
            detail: detail,
            onBind: () => Navigator.pop(dialog, true),
          ),
        ),
      ),
    );
    if (bind == true && mounted) {
      WidgetsBinding.instance.addPostFrameCallback((_) {
        if (mounted) _bindExperiment(id);
      });
    }
  }

  Future<void> _submissionCheck() async {
    final project = _project ?? widget.projectId;
    if (project == null) return;
    await showSubmissionCheck(
      context,
      widget.bridge,
      project,
      assetIds: _selected.isEmpty ? null : _selected.toList(),
      onFix: _fixSubmissionTarget,
    );
  }

  void _fixSubmissionTarget(JsonMap item) {
    final id = jsonText(item['target_entity_id']);
    if (id.isEmpty) return;
    final type = item['target_entity_type'];
    if (type == 'experiment') {
      _traceability(id);
    } else if (type == 'research_asset' || type == 'asset') {
      _open(id);
    }
  }

  Future<void> _jobs() async {
    final openJobs = widget.onOpenJobs;
    if (openJobs != null) {
      openJobs();
      return;
    }
    await Navigator.of(context).push(
      MaterialPageRoute(
        builder: (_) => WorkbenchJobsPage(bridge: widget.bridge),
      ),
    );
  }

  Future<void> _verify() async {
    if (_selected.isEmpty) return;
    await _perform(() async {
      await _call('jobs/start', {
        'kind': 'assets/verify',
        'params': {'asset_ids': _selected.toList()},
      });
    });
    await _load();
  }

  Future<void> _assetAction(String action) async {
    final asset = jsonMap(_detail?['asset']);
    final id = jsonText(asset['id']);
    if (id.isEmpty) return;
    await _perform(() async {
      if (action == 'preview') {
        final preview = await _call('assets/preview', {'asset_id': id});
        if (!mounted) return;
        await showDialog<void>(
          context: context,
          builder: (context) => AlertDialog(
            title: Text(
              '${asset['name']}${preview['truncated'] == true ? '（前 64 KB）' : ''}',
            ),
            content: SizedBox(
              width: 760,
              height: 440,
              child: preview['kind'] == 'image'
                  ? InteractiveViewer(
                      child: Image.file(
                        File(jsonText(preview['path'])),
                        errorBuilder: (_, error, stack) => Text('无法预览：$error'),
                      ),
                    )
                  : SingleChildScrollView(
                      child: SelectableText(jsonText(preview['text'])),
                    ),
            ),
            actions: [
              TextButton(
                onPressed: () => Navigator.pop(context),
                child: const Text('关闭'),
              ),
            ],
          ),
        );
      } else if (action == 'version') {
        final values = await workbenchForm(context, '保存真实文件快照', [
          InputSpec(
            'version_label',
            '版本名称',
            value: 'v${jsonMaps(_detail!['versions']).length + 1}',
          ),
          const InputSpec('change_notes', '变更说明', lines: 3),
        ]);
        if (values != null) {
          if (!mounted) return;
          await runWorkbenchJob(context, widget.bridge, 'assets/version', {
            'asset_id': id,
            ...values,
          });
        }
      } else if (action == 'relocate') {
        final paths = await chooseFiles(widget.bridge);
        if (paths.length != 1 || !mounted) return;
        final values = await workbenchForm(context, '重定位文件', [
          const InputSpec(
            'accept',
            '内容处理',
            value: 'same',
            options: {'same': '仅接受校验值相同的文件', 'changed': '确认新内容，并保存为新版本'},
          ),
        ]);
        if (values != null) {
          if (!mounted) return;
          await runWorkbenchJob(context, widget.bridge, 'assets/relocate', {
            'asset_id': id,
            'path': paths.single,
            'accept_changed': values['accept'] == 'changed',
          });
        }
      } else if (action == 'edit') {
        final tags = (jsonDecode(jsonText(asset['tags_json'], '[]')) as List)
            .join(', ');
        final values = await workbenchForm(context, '整理资产', [
          InputSpec('name', '名称', value: asset['name']),
          InputSpec('tags', '标签（逗号分隔）', value: tags, required: false),
          InputSpec(
            'description',
            '说明',
            value: asset['description'] ?? '',
            lines: 3,
            required: false,
          ),
        ]);
        if (values != null) {
          final schemas = await _call('assets/schemas');
          if (!mounted) return;
          final controls = await editAssetControls(
            context,
            jsonMap(schemas['schemas']),
            asset: asset,
          );
          if (controls == null) return;
          await _call('assets/update', {
            ...controls,
            'asset_id': id,
            ...values,
            'tags': jsonText(values['tags'])
                .split(RegExp('[,，]'))
                .map((e) => e.trim())
                .where((e) => e.isNotEmpty)
                .toList(),
          });
        }
      } else if (action == 'dependency') {
        final others = await _call('assets/list', {
          'project_id': asset['project_id'],
          'limit': 200,
        });
        if (!mounted) return;
        final values = await workbenchForm(context, '关联上游材料', [
          InputSpec(
            'target',
            '依赖的资产',
            options: recordOptions(
              jsonMaps(others['items']).where((e) => e['id'] != id).toList(),
            ),
          ),
        ]);
        if (values != null) {
          await widget.bridge.request('workflow_execute', {
            'action': 'add_asset_dependency',
            'confirmed': true,
            'values': {
              'source_asset_id': id,
              'target_asset_id': values['target'],
              'relation_type': 'depends_on',
            },
          });
        }
      } else if (action == 'paper') {
        final papers = await widget.bridge.request('list_papers');
        if (!mounted) return;
        final values = await workbenchForm(context, '记录论文使用位置', [
          InputSpec(
            'paper_id',
            '论文',
            options: recordOptions(jsonMaps(papers['value']), 'title'),
          ),
          InputSpec(
            'version_id',
            '使用的文件版本',
            options: {
              for (final v in jsonMaps(_detail!['versions']))
                jsonText(v['id']): jsonText(v['version_label']),
            },
          ),
          const InputSpec('location', '图号、表号或章节，例如 Figure 2a'),
        ]);
        if (values != null) {
          await _call('research/paper_use', {'asset_id': id, ...values});
        }
      }
      final result = await _call('assets/detail', {'asset_id': id});
      if (mounted) setState(() => _detail = result);
    });
    await _load();
  }

  Future<void> _restore(JsonMap version) async {
    final approved = await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        title: Text('恢复 ${version['version_label']}'),
        content: const Text('将校验历史快照，并生成新的当前版本。现有历史快照保留。'),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(context, false),
            child: const Text('取消'),
          ),
          FilledButton(
            onPressed: () => Navigator.pop(context, true),
            child: const Text('恢复'),
          ),
        ],
      ),
    );
    if (approved != true) return;
    final id = jsonText(jsonMap(_detail!['asset'])['id']);
    await _perform(() async {
      if (!mounted) return;
      await runWorkbenchJob(context, widget.bridge, 'assets/restore', {
        'asset_id': id,
        'version_id': version['id'],
      });
    });
    await _open(id);
  }

  Future<void> _stages() async {
    if (_project == null) return;
    await _perform(() async {
      final result = await _call('research/stages', {'project_id': _project});
      if (!mounted) return;
      final values = await workbenchForm(context, '独立维护项目阶段', [
        for (final row in jsonMaps(result['items']))
          InputSpec(
            jsonText(row['stage']),
            jsonText(row['stage']),
            value: row['status'],
            options: {
              'not_started': '未开始',
              'in_progress': '进行中',
              'completed': '已完成',
              'needs_review': '需要重新验证',
            },
          ),
      ]);
      if (values != null) {
        for (final entry in values.entries) {
          await _call('research/stages', {
            'project_id': _project,
            'stage': entry.key,
            'status': entry.value,
          });
        }
      }
    });
  }

  Future<void> _bindExperiment([String? experimentId]) async {
    final projectId = _project ?? jsonMap(_detail?['asset'])['project_id'];
    if (projectId == null) return;
    await _perform(() async {
      final project = experimentId == null
          ? await widget.bridge.request('project_detail', {
              'project_id': projectId,
            })
          : const <String, dynamic>{};
      if (!mounted) return;
      final selected = experimentId != null
          ? {'experiment_id': experimentId}
          : await workbenchForm(context, '选择实验记录', [
              InputSpec(
                'experiment_id',
                '实验记录',
                options: recordOptions(jsonMaps(project['experiments'])),
              ),
            ]);
      if (selected == null) return;
      final saved = await _call('research/experiment_detail', selected);
      final experiment = jsonMap(saved['experiment']);
      final previous = jsonMaps(saved['bindings']);
      JsonMap readObject(dynamic value) {
        try {
          return jsonMap(value is String ? jsonDecode(value) : value);
        } on FormatException {
          return {};
        }
      }

      String pairText(JsonMap value, {bool typed = true}) => value.entries
          .map((e) => '${e.key}=${typed ? jsonEncode(e.value) : e.value}')
          .join('\n');

      final originalParams = readObject(experiment['parameters_json']);
      final originalEnv = readObject(experiment['environment_json']);
      final initialParamText = pairText(originalParams);
      final initialEnvText = pairText(originalEnv);
      final initialNaText = pairText(
        readObject(experiment['na_reasons_json']),
        typed: false,
      );

      final assets = await _call('assets/list', {
        'project_id': projectId,
        'limit': 200,
      });
      final versions = <String, String>{};
      for (final asset in jsonMaps(assets['items'])) {
        final detail = await _call('assets/detail', {'asset_id': asset['id']});
        for (final version in jsonMaps(
          detail['versions'],
        ).where((v) => v['recoverable'] == true)) {
          versions[jsonText(version['id'])] =
              '${asset['name']} · ${version['version_label']}';
        }
      }
      for (final binding in previous) {
        final versionId = jsonText(binding['version_id']);
        versions.putIfAbsent(
          versionId,
          () => '已绑定版本（${binding['version_label'] ?? versionId} · 快照待补充）',
        );
      }
      const bindingRoles = {
        'data': '数据版本',
        'code': '代码版本',
        'config': '配置版本',
        'output': '输出版本',
        'environment': '环境文件版本',
      };
      final slots = [
        for (final role in bindingRoles.keys)
          if (previous.any((b) => b['role'] == role))
            for (final binding in previous.where((b) => b['role'] == role))
              (role, jsonText(binding['version_id']))
          else
            (role, ''),
      ];
      if (!mounted) return;
      final values = await workbenchForm(context, '实验输入、环境与输出', [
        for (final (index, (role, versionId)) in slots.indexed)
          InputSpec(
            'binding_$index',
            bindingRoles[role]!,
            options: versions,
            required: false,
            value: versionId,
          ),
        InputSpec(
          'code_commit',
          '代码提交 SHA',
          required: false,
          value: experiment['code_commit'] ?? '',
        ),
        InputSpec(
          'parameters',
          '参数（每行 名称=值）',
          lines: 3,
          required: false,
          value: initialParamText,
        ),
        InputSpec(
          'environment',
          '运行环境（每行 名称=值）',
          lines: 3,
          required: false,
          value: initialEnvText,
        ),
        for (final field in const {
          'random_seed': '随机种子',
          'responsible_person': '负责人',
          'device_info': '设备信息',
          'run_log_path': '运行日志路径',
          'run_log_excerpt': '运行日志摘录',
          'failure_reason': '失败原因',
        }.entries)
          InputSpec(
            field.key,
            field.value,
            required: false,
            value: experiment[field.key],
          ),
        InputSpec(
          'na_reasons',
          '不适用原因（每行 角色=原因）',
          required: false,
          lines: 3,
          value: initialNaText,
        ),
        InputSpec(
          'reproducible',
          '复现状态',
          value: experiment['reproducible'] == 1 ? 'yes' : 'no',
          options: const {'yes': '可复现', 'no': '待复现'},
        ),
      ]);
      if (values == null) return;
      dynamic scalar(String value) {
        try {
          return jsonDecode(value);
        } on FormatException {
          return value;
        }
      }

      JsonMap pairs(String value, {bool typed = false}) {
        if (typed && value.trimLeft().startsWith('{')) {
          final object = scalar(value);
          if (object is Map<String, dynamic>) return object;
          throw const FormatException('Enter a valid JSON object');
        }
        return {
          for (final line in value.split('\n').where((v) => v.contains('=')))
            line.split('=').first.trim(): typed
                ? scalar(line.substring(line.indexOf('=') + 1).trim())
                : line.substring(line.indexOf('=') + 1).trim(),
        };
      }

      await _call('research/experiment_bind', {
        'experiment_id': selected['experiment_id'],
        for (final key in [
          'random_seed',
          'responsible_person',
          'device_info',
          'run_log_path',
          'run_log_excerpt',
          'failure_reason',
        ])
          key: values[key],
        if (values['na_reasons'] != initialNaText.trim())
          'na_reasons': pairs(jsonText(values['na_reasons'])),
        'reproducible': values['reproducible'] == 'yes',
        'code_commit': values['code_commit'],
        if (slots.indexed.any(
          (entry) => jsonText(values['binding_${entry.$1}']) != entry.$2.$2,
        ))
          'bindings': [
            for (final (role, versionId) in {
              for (final (index, (role, _)) in slots.indexed)
                if (jsonText(values['binding_$index']).isNotEmpty)
                  (role, jsonText(values['binding_$index'])),
            })
              {'role': role, 'version_id': versionId},
          ],
        if (values['parameters'] != initialParamText.trim())
          'parameters': pairs(jsonText(values['parameters']), typed: true),
        if (values['environment'] != initialEnvText.trim())
          'environment': pairs(jsonText(values['environment']), typed: true),
      });
    });
  }

  Widget _filter(
    String label,
    String? value,
    Map<String, String> choices,
    ValueChanged<String?> changed,
  ) => SizedBox(
    width: 170,
    child: DropdownButtonFormField<String>(
      initialValue: value,
      key: ValueKey('$label$value'),
      isExpanded: true,
      decoration: InputDecoration(
        labelText: label,
        border: const OutlineInputBorder(),
        isDense: true,
      ),
      items: [
        const DropdownMenuItem(value: '', child: Text('全部')),
        ...choices.entries.map(
          (e) => DropdownMenuItem(
            value: e.key,
            child: Text(e.value, overflow: TextOverflow.ellipsis),
          ),
        ),
      ],
      onChanged: (value) {
        changed(value == '' ? null : value);
        _offset = 0;
        _load();
      },
    ),
  );
  Widget _details() {
    final detail = _detail!;
    final asset = jsonMap(detail['asset']);
    return ListView(
      padding: const EdgeInsets.all(20),
      children: [
        Text(
          jsonText(asset['name']),
          style: Theme.of(context).textTheme.titleLarge,
        ),
        const SizedBox(height: 8),
        Wrap(
          spacing: 8,
          children: [
            if (asset['visibility_level'] == 'L2')
              const VisibilityLevelBadge.projectCollaboration()
            else
              const VisibilityLevelBadge.researchPrivate(),
            switch (asset['confidentiality_level']) {
              'confidential' => const ConfidentialityBadge.confidential(),
              'restricted' => const ConfidentialityBadge.restricted(),
              _ => const ConfidentialityBadge.internal(),
            },
          ],
        ),
        SelectableText(
          '类型：${_typeLabel(asset)}\n状态：${assetStatuses[asset['verification_status']]}',
        ),
        _assetTechnicalValue(
          '位置',
          jsonText(
            asset['managed_path'] ??
                asset['original_path'] ??
                asset['external_url'],
          ),
        ),
        _assetTechnicalValue(
          '来源',
          jsonText(asset['data_source'] ?? asset['original_path']),
        ),
        _assetTechnicalValue(
          'SHA-256',
          jsonText(asset['checksum_sha256']),
          checksum: true,
        ),
        Wrap(
          spacing: 8,
          children: [
            for (final entry in {
              'preview': '预览文件',
              'version': '保存快照',
              'relocate': '重定位 / 接受变更',
              'edit': '编辑 / 标签',
              'dependency': '关联上游资产',
              'paper': '关联论文位置',
            }.entries)
              TextButton(
                onPressed: _busy ? null : () => _assetAction(entry.key),
                child: Text(entry.value),
              ),
          ],
        ),
        const Divider(),
        const Text('历史版本', style: TextStyle(fontWeight: FontWeight.bold)),
        for (final version in jsonMaps(detail['versions']))
          ListTile(
            contentPadding: EdgeInsets.zero,
            title: Text(
              '${version['version_label']} · ${localDateTimeLabel(version['created_at'])}',
            ),
            subtitle: Text(
              '${version['change_notes'] ?? ''}\n${version['recoverable'] == true ? '独立文件快照' : '仅有版本记录 / 快照缺失'}',
            ),
            trailing: TextButton(
              onPressed: _busy || version['recoverable'] != true
                  ? null
                  : () => _restore(version),
              child: const Text('恢复'),
            ),
          ),
        const Divider(),
        const Text('上游依赖'),
        for (final row in jsonMaps(detail['dependencies']))
          ListTile(
            title: Text(jsonText(row['target_name'])),
            onTap: () => _open(jsonText(row['target_asset_id'])),
          ),
        const Divider(),
        const Text('实验关联'),
        for (final row in jsonMaps(detail['experiments']))
          ListTile(
            onTap: () => _traceability(jsonText(row['id'])),
            title: Text(jsonText(row['name'])),
            subtitle: Text(
              '${row['role']} · ${row['version_label']}\n代码提交：${row['code_commit'] ?? ''}\n参数：${row['parameters_json'] ?? ''}',
            ),
          ),
        const Divider(),
        const Text('论文使用位置'),
        for (final row in jsonMaps(detail['paper_uses']))
          ListTile(
            title: Text(jsonText(row['paper_title'])),
            subtitle: Text(jsonText(row['location'])),
          ),
      ],
    );
  }

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: widget.onBack == null
        ? AppBar(
            title: const Text('科研资产管理'),
            actions: [TextButton(onPressed: _jobs, child: const Text('后台任务'))],
          )
        : null,
    floatingActionButton: FloatingJobTracker(
      bridge: widget.bridge,
      onOpenJobs: widget.onOpenJobs,
      kinds: const {'assets/import', 'assets/verify'},
      onCompleted: (_) => _load(),
    ),
    body: FileDropArea(
      onFiles: _import,
      child: Column(
        children: [
          if (widget.onBack != null)
            WorkspaceHeader(
              title: '科研资产管理',
              onBack: widget.onBack,
              backLabel: widget.backLabel,
              actions: [
                TextButton(onPressed: _jobs, child: const Text('后台任务')),
              ],
            ),
          Padding(
            padding: const EdgeInsets.all(12),
            child: Wrap(
              spacing: 10,
              runSpacing: 10,
              crossAxisAlignment: WrapCrossAlignment.center,
              children: [
                _filter('项目', _project, recordOptions(widget.projects), (v) {
                  if (_project != v) _selected.clear();
                  _project = v;
                }),
                _filter('类型', _type, _typeLabels, (v) => _type = v),
                _filter('文件状态', _status, assetStatuses, (v) => _status = v),
                SizedBox(
                  width: 180,
                  child: TextField(
                    controller: _search,
                    decoration: const InputDecoration(
                      labelText: '名称 / 说明',
                      border: OutlineInputBorder(),
                      isDense: true,
                    ),
                    onSubmitted: (_) {
                      _offset = 0;
                      _load();
                    },
                  ),
                ),
                SizedBox(
                  width: 130,
                  child: TextField(
                    controller: _tag,
                    decoration: const InputDecoration(
                      labelText: '标签',
                      border: OutlineInputBorder(),
                      isDense: true,
                    ),
                    onSubmitted: (_) {
                      _offset = 0;
                      _load();
                    },
                  ),
                ),
              ],
            ),
          ),
          const Divider(height: 1),
          Padding(
            padding: const EdgeInsets.all(AppSpace.md),
            child: Wrap(
              spacing: AppSpace.sm,
              runSpacing: AppSpace.sm,
              crossAxisAlignment: WrapCrossAlignment.center,
              children: [
                FilledButton.icon(
                  onPressed: _busy ? null : () => _import(),
                  icon: const Icon(Icons.add),
                  label: const Text('导入文件'),
                ),
                OutlinedButton(
                  onPressed: _busy ? null : _verify,
                  child: Text('校验所选 ${_selected.length} 项'),
                ),
                OutlinedButton(
                  onPressed: _project == null || _busy ? null : _stages,
                  child: const Text('项目阶段'),
                ),
                OutlinedButton(
                  onPressed: _project == null || _busy
                      ? null
                      : () => _bindExperiment(),
                  child: const Text('实验版本关联'),
                ),
                OutlinedButton(
                  onPressed: _project == null || _busy
                      ? null
                      : _submissionCheck,
                  child: const Text('提交前检查'),
                ),
                OutlinedButton(
                  onPressed: _project == null || _busy
                      ? null
                      : () => _perform(() async {
                          await _call('jobs/start', {
                            'kind': 'research/export_package',
                            'params': {'project_id': _project},
                          });
                        }),
                  child: const Text('导出项目材料包'),
                ),
              ],
            ),
          ),
          if (_busy) const LinearProgressIndicator(),
          if (_error != null)
            Padding(
              padding: const EdgeInsets.all(8),
              child: SelectableText(
                _error!,
                style: TextStyle(color: AppPalette.of(context).danger),
              ),
            ),
          Text(
            '可将多个文件拖入此窗口；托管副本和历史快照会包含在存档备份中。',
            style: TextStyle(color: AppPalette.of(context).muted),
          ),
          Expanded(
            child: LayoutBuilder(
              builder: (context, constraints) => Row(
                children: [
                  Expanded(
                    child: Column(
                      children: [
                        Expanded(
                          child: _items.isEmpty
                              ? const Center(child: Text('没有符合条件的资产'))
                              : ListView.builder(
                                  itemCount: _items.length,
                                  itemBuilder: (context, index) {
                                    final row = _items[index];
                                    final id = jsonText(row['id']);
                                    return ListTile(
                                      leading: Checkbox(
                                        value: _selected.contains(id),
                                        onChanged: (v) => setState(() {
                                          if (v == true) {
                                            _selected.add(id);
                                          } else {
                                            _selected.remove(id);
                                          }
                                        }),
                                      ),
                                      selected:
                                          jsonMap(_detail?['asset'])['id'] ==
                                          id,
                                      title: Text(jsonText(row['name'])),
                                      subtitle: Text(
                                        '${row['project_name']} · ${_typeLabel(row)} · ${assetStatuses[row['verification_status']]}\n更新：${row['updated_at']}',
                                      ),
                                      onTap: () async {
                                        await _open(id);
                                        if (context.mounted &&
                                            constraints.maxWidth < 900 &&
                                            _detail != null) {
                                          await showModalBottomSheet<void>(
                                            context: context,
                                            isScrollControlled: true,
                                            builder: (_) => SizedBox(
                                              height:
                                                  MediaQuery.sizeOf(
                                                    context,
                                                  ).height *
                                                  .8,
                                              child: _details(),
                                            ),
                                          );
                                        }
                                      },
                                    );
                                  },
                                ),
                        ),
                        Row(
                          mainAxisAlignment: MainAxisAlignment.center,
                          children: [
                            IconButton(
                              tooltip: '上一页',
                              onPressed: _offset == 0 || _busy
                                  ? null
                                  : () {
                                      _offset -= 50;
                                      _load();
                                    },
                              icon: const Icon(Icons.chevron_left),
                            ),
                            Text('$_total 项 · 第 ${_offset ~/ 50 + 1} 页'),
                            IconButton(
                              tooltip: '下一页',
                              onPressed: _offset + 50 >= _total || _busy
                                  ? null
                                  : () {
                                      _offset += 50;
                                      _load();
                                    },
                              icon: const Icon(Icons.chevron_right),
                            ),
                            IconButton(
                              tooltip: '刷新资产',
                              onPressed: _busy ? null : _load,
                              icon: const Icon(Icons.refresh),
                            ),
                          ],
                        ),
                      ],
                    ),
                  ),
                  if (constraints.maxWidth >= 900 && _detail != null)
                    SizedBox(
                      width: constraints.maxWidth * .48,
                      child: _details(),
                    ),
                ],
              ),
            ),
          ),
        ],
      ),
    ),
  );
}

Widget _assetTechnicalValue(
  String label,
  String value, {
  bool checksum = false,
}) => Row(
  children: [
    Expanded(
      child: Tooltip(
        message: value,
        child: Text(
          '$label：${value.isEmpty
              ? '未记录'
              : checksum
              ? shortChecksum(value)
              : value}',
          maxLines: 1,
          overflow: TextOverflow.ellipsis,
        ),
      ),
    ),
    if (value.isNotEmpty)
      IconButton(
        icon: const Icon(Icons.copy_rounded),
        tooltip: '复制$label',
        onPressed: () => Clipboard.setData(ClipboardData(text: value)),
      ),
  ],
);
