import 'dart:convert';

import 'package:flutter/material.dart';

import 'full_bridge_client.dart';
import 'models.dart';
import 'workbench_components.dart';
import 'workbench_widgets.dart';

Future<void> showSubmissionCheck(
  BuildContext context,
  FullBridgeClient bridge,
  String projectId, {
  List<String>? assetIds,
  ValueChanged<JsonMap>? onFix,
}) => showDialog<void>(
  context: context,
  builder: (_) => _SubmissionDialog(
    bridge: bridge,
    projectId: projectId,
    assetIds: assetIds,
    onFix: onFix,
  ),
);

JsonMap _storedObject(dynamic value) {
  try {
    return jsonMap(jsonDecode(jsonText(value, '{}')));
  } catch (_) {
    return {};
  }
}

bool _isLifePrivacyFinding(JsonMap item) {
  final detail = jsonText(item['detail_text']);
  return jsonText(item['rule_code']).split('_').first == 'R4' &&
      (item['data_classification'] == 'life_private' ||
          detail.contains('life_private') ||
          detail.contains('该文件属于生活/私人数据域'));
}

bool _hasExplanation(dynamic value) =>
    value is String &&
    value.trim().isNotEmpty &&
    !const {'不适用', 'n/a'}.contains(value.trim().toLowerCase());

class _SubmissionDialog extends StatefulWidget {
  const _SubmissionDialog({
    required this.bridge,
    required this.projectId,
    this.assetIds,
    this.onFix,
  });
  final FullBridgeClient bridge;
  final String projectId;
  final List<String>? assetIds;
  final ValueChanged<JsonMap>? onFix;

  @override
  State<_SubmissionDialog> createState() => _SubmissionDialogState();
}

class _SubmissionDialogState extends State<_SubmissionDialog> {
  JsonMap result = {};
  String? error;
  bool busy = true;

  @override
  void initState() {
    super.initState();
    request('research/pre_submission_check', {
      'project_id': widget.projectId,
      if (widget.assetIds != null) 'asset_ids': widget.assetIds,
    });
  }

  Future<void> request(String endpoint, JsonMap params) async {
    setState(() {
      busy = true;
      error = null;
    });
    try {
      final value = await widget.bridge.request('workbench/$endpoint', params);
      if (mounted) setState(() => result = value);
    } catch (exception) {
      if (mounted) setState(() => error = '$exception');
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  Future<void> act(JsonMap item, {bool exception = false}) async {
    String? reason;
    if (exception || item['rule_code'] == 'R4_secrets_privacy_scan') {
      final values = await workbenchForm(
        context,
        exception ? '登记例外' : '确认人工检查',
        [InputSpec('reason', exception ? '例外原因' : '确认原因', lines: 3)],
      );
      if (!mounted || values == null) return;
      reason = jsonText(values['reason']);
    }
    await request('research/pre_submission_exception', {
      'run_id': result['run_id'],
      'rule_code': item['rule_code'],
      'action': exception ? 'exception' : 'confirm',
      if (reason != null) 'exception_reason': reason,
    });
  }

  @override
  Widget build(BuildContext context) => AlertDialog(
    title: const Text('提交前检查'),
    content: SizedBox(
      width: 660,
      child: SingleChildScrollView(
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          mainAxisSize: MainAxisSize.min,
          children: [
            if (busy) const LinearProgressIndicator(),
            if (error != null) Text(error!),
            if (jsonMaps(result['items']).any(_isLifePrivacyFinding))
              const AppBanner(
                'F30：该文件属于生活/私人数据域。请解除文件与项目、实验或论文的关联，或从提交范围移除文件后重新检查。',
                tone: AppTone.danger,
              ),
            AppCheckList(
              items: jsonMaps(result['items']),
              status: jsonText(result['status'], 'checking'),
              onConfirm: busy ? null : (item) => act(item),
              onException: busy ? null : (item) => act(item, exception: true),
              onFix: widget.onFix == null
                  ? null
                  : (item) {
                      Navigator.pop(context);
                      widget.onFix!(item);
                    },
            ),
            ExpansionTile(
              title: const Text('提交范围'),
              initiallyExpanded: true,
              children: [
                for (final entry in const {
                  'project_id': '项目编号',
                  'project_name': '项目',
                  'paper_id': '论文编号',
                  'paper_title': '论文',
                }.entries)
                  if (jsonMap(result['summary'])[entry.key] != null)
                    ListTile(
                      title: Text(entry.value),
                      subtitle: Text(
                        jsonText(jsonMap(result['summary'])[entry.key]),
                      ),
                    ),
                for (final asset in jsonMaps(
                  jsonMap(result['summary'])['assets'],
                ))
                  _SubmissionAssetSummary(asset: asset),
                for (final id
                    in jsonMap(result['summary'])['experiment_ids'] as List? ??
                        [])
                  ListTile(title: Text('实验 · $id')),
              ],
            ),
          ],
        ),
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

class ExperimentTraceability extends StatelessWidget {
  const ExperimentTraceability({super.key, required this.detail, this.onBind});
  final JsonMap detail;
  final VoidCallback? onBind;

  @override
  Widget build(BuildContext context) {
    final experiment = jsonMap(detail['experiment']);
    final bindings = jsonMaps(detail['bindings']);
    final reasons = _storedObject(experiment['na_reasons_json']);
    const roles = {
      'data': (Icons.data_object, '数据'),
      'code': (Icons.code, '代码'),
      'config': (Icons.settings_applications, '配置'),
      'environment': (Icons.terminal, '环境'),
      'output': (Icons.insert_chart, '输出'),
    };
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      mainAxisSize: MainAxisSize.min,
      children: [
        const Text('输入与输出绑定'),
        SingleChildScrollView(
          scrollDirection: Axis.horizontal,
          child: DataTable(
            columns: const [
              DataColumn(label: Text('角色')),
              DataColumn(label: Text('资产')),
              DataColumn(label: Text('版本')),
              DataColumn(label: Text('快照')),
            ],
            dataRowMaxHeight: double.infinity,
            rows: [
              for (final role in roles.entries)
                DataRow(
                  cells: [
                    DataCell(
                      Row(children: [Icon(role.value.$1), Text(role.value.$2)]),
                    ),
                    DataCell(
                      Text(
                        bindings
                            .where((b) => b['role'] == role.key)
                            .map((b) => b['asset_name'])
                            .join('、'),
                      ),
                    ),
                    DataCell(
                      Text(
                        bindings
                            .where((b) => b['role'] == role.key)
                            .map((b) => b['version_label'])
                            .join('、'),
                      ),
                    ),
                    DataCell(
                      Column(
                        mainAxisSize: MainAxisSize.min,
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          for (final binding in bindings.where(
                            (binding) => binding['role'] == role.key,
                          ))
                            Text(
                              binding['recoverable'] == true
                                  ? '可恢复'
                                  : '${binding['asset_name']} · ${binding['version_label']} · ⚠ 快照不可恢复',
                            ),
                          if (_hasExplanation(reasons[role.key]))
                            Text('不适用：${reasons[role.key]}')
                          else if ((detail['missing_roles'] as List? ?? [])
                              .contains(role.key))
                            TextButton(
                              onPressed: onBind,
                              child: const Text('⚠ 去绑定'),
                            ),
                        ],
                      ),
                    ),
                  ],
                ),
            ],
          ),
        ),
        const Divider(),
        const Text('参数、随机种子与环境'),
        Text(
          '代码提交 ${experiment['code_commit'] ?? ''}\n参数 ${experiment['parameters_json'] ?? ''}\n'
          '随机种子 ${experiment['random_seed'] ?? ''}\n环境 ${experiment['environment_json'] ?? ''}\n'
          '设备 ${experiment['device_info'] ?? ''}',
        ),
        const Divider(),
        const Text('输出、运行日志与失败原因'),
        Text(
          '${experiment['result_summary'] ?? ''}\n${experiment['run_log_path'] ?? ''}\n'
          '${experiment['run_log_excerpt'] ?? ''}\n${experiment['failure_reason'] ?? ''}',
        ),
        for (final use in jsonMaps(detail['paper_uses']))
          Text('${use['paper_title']} · ${use['location']}'),
        const Divider(),
        const Text('复现状态与不适用原因'),
        Text(experiment['reproducible'] == 1 ? '可复现' : '待复现'),
        Text('负责人 ${experiment['responsible_person'] ?? ''}'),
        for (final reason in reasons.entries)
          Text('${reason.key} · ${reason.value}'),
      ],
    );
  }
}

const assetClassifications = {
  'public_reference': '公开参考',
  'research_internal': '科研内部',
  'restricted': '受限',
  'confidential': '机密',
};
const assetConfidentiality = {
  'internal': '内部',
  'restricted': '受限',
  'confidential': '机密',
};

Future<JsonMap?> editAssetControls(
  BuildContext context,
  JsonMap schemas, {
  JsonMap? asset,
}) async {
  var query = "";
  String? type = asset?['canonical_asset_type'] as String?;
  final selected = await showDialog<String>(
    context: context,
    builder: (context) => StatefulBuilder(
      builder: (context, refresh) {
        final candidates = schemas.entries.where((entry) {
          final value = jsonMap(entry.value);
          return "${entry.key} ${value['label']} ${value['group']}"
              .toLowerCase()
              .contains(query.trim().toLowerCase());
        }).toList();
        return AlertDialog(
          title: const Text('选择资产类型'),
          content: SizedBox(
            width: 520,
            height: 460,
            child: Column(
              children: [
                TextField(
                  decoration: const InputDecoration(labelText: '搜索资产类型'),
                  onChanged: (value) => refresh(() => query = value),
                ),
                Expanded(
                  child: ListView(
                    children: [
                      for (final group
                          in candidates
                              .map((e) => jsonMap(e.value)['group'])
                              .toSet()) ...[
                        ListTile(title: Text('$group')),
                        for (final entry in candidates.where(
                          (e) => jsonMap(e.value)['group'] == group,
                        ))
                          ListTile(
                            selected: entry.key == type,
                            title: Text(
                              jsonText(jsonMap(entry.value)['label']),
                            ),
                            subtitle: Text(
                              jsonText(jsonMap(entry.value)['description']),
                            ),
                            onTap: () => Navigator.pop(context, entry.key),
                          ),
                      ],
                    ],
                  ),
                ),
              ],
            ),
          ),
        );
      },
    ),
  );
  type = selected;
  if (type == null || !context.mounted) return null;
  return showDialog<JsonMap>(
    context: context,
    builder: (_) => _AssetMetadataDialog(
      type: type!,
      schema: jsonMap(schemas[type]),
      asset: asset,
    ),
  );
}

class _SubmissionAssetSummary extends StatelessWidget {
  const _SubmissionAssetSummary({required this.asset});

  final JsonMap asset;

  @override
  Widget build(BuildContext context) => Column(
    children: [
      ListTile(
        title: Text(jsonText(asset['name'], jsonText(asset['asset_id']))),
        subtitle: Text(
          [
            for (final entry in const {
              'canonical_asset_type': '资产类型',
              'secondary_type': '子类型',
              'ownership': '归属',
              'visibility_level': '可见范围',
              'confidentiality_level': '保密级别',
              'data_classification': '数据分类',
              'license_info': '许可证',
              'classification_reason': '分类原因',
              'external_url': '外部链接',
            }.entries)
              if (jsonText(asset[entry.key]).isNotEmpty)
                '${entry.value} · ${asset[entry.key]}',
            for (final entry in jsonMap(asset['metadata']).entries)
              '${entry.key} · ${entry.value}',
            for (final entry in jsonMap(asset['na_reasons']).entries)
              '不适用 · ${entry.key} · ${entry.value}',
          ].join('\n'),
        ),
      ),
      for (final version in jsonMaps(asset['versions']))
        ListTile(
          title: Text('${version['label']} · ${version['id']}'),
          subtitle: Text(jsonText(version['file'] ?? asset['file'])),
        ),
    ],
  );
}

class _AssetMetadataDialog extends StatefulWidget {
  const _AssetMetadataDialog({
    required this.type,
    required this.schema,
    this.asset,
  });
  final String type;
  final JsonMap schema;
  final JsonMap? asset;
  @override
  State<_AssetMetadataDialog> createState() => _AssetMetadataDialogState();
}

class _AssetMetadataDialogState extends State<_AssetMetadataDialog> {
  final form = GlobalKey<FormState>();
  final fields = <String, TextEditingController>{};
  final reasons = <String, TextEditingController>{};
  final na = <String>{};
  late final JsonMap originalMetadata;
  late final JsonMap originalReasons;
  final controls = <String, String>{};

  List<String> get requiredFields =>
      (widget.schema['required_metadata'] as List? ?? []).cast<String>();
  List<String> get optionalFields =>
      (widget.schema['optional_metadata'] as List? ?? []).cast<String>();

  @override
  void initState() {
    super.initState();
    final asset = widget.asset ?? {};
    originalMetadata = _storedObject(asset['type_metadata_json']);
    originalReasons = _storedObject(asset['na_reasons_json']);
    for (final key in {...requiredFields, ...optionalFields}) {
      final value = key == 'classification_reason'
          ? originalMetadata[key] ?? asset[key]
          : originalMetadata[key];
      fields[key] = TextEditingController(
        text: value is Map || value is List
            ? jsonEncode(value)
            : jsonText(value),
      );
    }
    for (final key in ['secondary_type', 'license_info']) {
      fields[key] = TextEditingController(text: jsonText(asset[key]));
    }
    for (final key in requiredFields) {
      final reason = jsonText(originalReasons[key]);
      if (reason.isNotEmpty && key != 'classification_reason') na.add(key);
      reasons[key] = TextEditingController(text: reason);
    }
    controls.addAll({
      'ownership': jsonText(asset['ownership'], 'personal'),
      'data_classification': jsonText(
        asset['data_classification'],
        'research_internal',
      ),
      'visibility_level': jsonText(asset['visibility_level'], 'L1'),
      'confidentiality_level': jsonText(asset['confidentiality_level']),
    });
  }

  Object _metadataValue(String key) {
    if (na.contains(key)) return '不适用';
    final text = fields[key]!.text.trim();
    final original = originalMetadata[key];
    if (original is Map ||
        original is List ||
        text.startsWith('{') ||
        text.startsWith('[')) {
      try {
        final decoded = jsonDecode(text);
        if (decoded is Map || decoded is List) return decoded;
      } on FormatException {
        return text;
      }
    }
    if (original is bool) {
      return bool.tryParse(text, caseSensitive: false) ?? text;
    }
    if (original is int) return int.tryParse(text) ?? text;
    if (original is double) return double.tryParse(text) ?? text;
    return text;
  }

  @override
  void dispose() {
    for (final controller in [...fields.values, ...reasons.values]) {
      controller.dispose();
    }
    super.dispose();
  }

  Widget choice(String key, String label, Map<String, String> options) =>
      DropdownButtonFormField<String>(
        key: key == 'ownership' || key == 'visibility_level'
            ? ValueKey((key, controls[key]))
            : null,
        initialValue:
            controls[key] != 'life_private' &&
                options.containsKey(controls[key])
            ? controls[key]
            : null,
        decoration: InputDecoration(labelText: label),
        items: [
          for (final option in options.entries)
            DropdownMenuItem(value: option.key, child: Text(option.value)),
        ],
        validator: (value) =>
            key == 'data_classification' &&
                (value == null || value == 'life_private')
            ? '请选择科研分类'
            : null,
        onChanged: (value) => setState(() {
          controls[key] = value!;
          if (key == 'visibility_level' && value == 'L2') {
            controls['ownership'] = 'project';
          }
          if (key == 'ownership' &&
              value == 'personal' &&
              controls['visibility_level'] == 'L2') {
            controls['visibility_level'] = 'L1';
          }
        }),
      );

  Widget field(String key, {bool required = false}) => Column(
    crossAxisAlignment: CrossAxisAlignment.start,
    children: [
      TextFormField(
        controller: fields[key],
        enabled: !na.contains(key),
        decoration: InputDecoration(
          labelText:
              '${const {'classification_reason': '分类原因', 'snapshot_inability_reason': '无法快照原因'}[key] ?? key}${required ? ' *' : ''}',
        ),
        validator: (value) =>
            required && !na.contains(key) && (!_hasExplanation(value))
            ? '请填写必填信息'
            : null,
      ),
      if (required && key != 'classification_reason')
        CheckboxListTile(
          title: const Text('不适用'),
          value: na.contains(key),
          onChanged: (value) =>
              setState(() => value == true ? na.add(key) : na.remove(key)),
        ),
      if (na.contains(key))
        TextFormField(
          controller: reasons[key],
          decoration: const InputDecoration(labelText: '不适用原因 *'),
          validator: (value) => !_hasExplanation(value) ? '请填写原因' : null,
        ),
    ],
  );

  @override
  Widget build(BuildContext context) => AlertDialog(
    title: Text(jsonText(widget.schema['label'])),
    content: SizedBox(
      width: 540,
      child: SingleChildScrollView(
        child: Form(
          key: form,
          child: Column(
            children: [
              Text(
                jsonText(widget.schema['description']),
                style: const TextStyle(fontSize: 13),
              ),
              TextFormField(
                controller: fields['secondary_type'],
                decoration: const InputDecoration(labelText: '二级类型'),
              ),
              choice('ownership', '归属', const {
                'personal': '个人',
                'project': '项目',
              }),
              if (controls['data_classification'] == 'life_private') ...[
                const AppBanner(
                  '个人生活私密 (life_private) — 禁止纳入导师或课题科研归档提交',
                  tone: AppTone.danger,
                ),
                const Text('生活私密数据禁止留作科研资产，保存前请切换为科研分类'),
              ],
              choice('data_classification', '数据分类', const {
                ...assetClassifications,
                'life_private': '个人生活私密 (life_private)',
              }),
              choice('visibility_level', '可见级别', const {
                'L1': 'L1 · 私有',
                'L2': 'L2 · 项目协作',
              }),
              choice('confidentiality_level', '保密级别', const {
                '': '继承项目默认',
                ...assetConfidentiality,
              }),
              for (final fieldName in requiredFields)
                field(fieldName, required: true),
              ExpansionTile(
                title: const Text('可选信息'),
                children: [
                  TextFormField(
                    controller: fields['license_info'],
                    decoration: const InputDecoration(labelText: '许可证'),
                  ),
                  for (final fieldName in optionalFields) field(fieldName),
                ],
              ),
            ],
          ),
        ),
      ),
    ),
    actions: [
      TextButton(
        onPressed: () => Navigator.pop(context),
        child: const Text('取消'),
      ),
      FilledButton(
        onPressed: () {
          if (!form.currentState!.validate()) return;
          final schemaKeys = {...requiredFields, ...optionalFields};
          final requiredSet = requiredFields.toSet();
          final savedMetadata = <String, dynamic>{
            for (final entry in originalMetadata.entries)
              if (!schemaKeys.contains(entry.key)) entry.key: entry.value,
          };
          for (final key in schemaKeys) {
            if (na.contains(key) || fields[key]!.text.trim().isNotEmpty) {
              savedMetadata[key] = _metadataValue(key);
            }
          }
          Navigator.pop(context, {
            'asset_type': widget.type,
            for (final entry in controls.entries)
              entry.key: entry.value.isEmpty ? null : entry.value,
            'secondary_type': fields['secondary_type']!.text.trim(),
            'license_info': fields['license_info']!.text.trim(),
            if (fields.containsKey('classification_reason'))
              'classification_reason': fields['classification_reason']!.text
                  .trim(),
            'type_metadata': savedMetadata,
            'na_reasons': {
              for (final entry in originalReasons.entries)
                if (!requiredSet.contains(entry.key)) entry.key: entry.value,
              for (final key in na) key: reasons[key]!.text.trim(),
            },
          });
        },
        child: const Text('保存'),
      ),
    ],
  );
}
