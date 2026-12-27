import 'package:flutter/material.dart';

import 'full_bridge_client.dart';
import 'models.dart';

Future<void> showAiProviderSettings(
  BuildContext context,
  FullBridgeClient bridge,
) => showDialog<void>(context: context, builder: (_) => _AiSettings(bridge));

const _providers = {
  'openai': ('OpenAI', 'https://api.openai.com/v1', 'gpt-5-mini'),
  'deepseek': ('DeepSeek', 'https://api.deepseek.com/v1', 'deepseek-chat'),
  'qwen': (
    '通义千问',
    'https://dashscope.aliyuncs.com/compatible-mode/v1',
    'qwen-plus',
  ),
  'zhipu': ('智谱', 'https://open.bigmodel.cn/api/paas/v4', 'glm-4.5'),
  'openai_compatible': ('OpenAI 兼容', '', ''),
};

class _AiSettings extends StatefulWidget {
  const _AiSettings(this.bridge);
  final FullBridgeClient bridge;

  @override
  State<_AiSettings> createState() => _AiSettingsState();
}

class _AiSettingsState extends State<_AiSettings> {
  List<JsonMap> items = [];
  bool busy = true;
  String? error;

  @override
  void initState() {
    super.initState();
    refresh();
  }

  Future<void> refresh([Future<void> Function()? change]) async {
    setState(() {
      busy = true;
      error = null;
    });
    try {
      await change?.call();
      final result = await widget.bridge.request('ai_providers/list');
      if (mounted) {
        setState(
          () => items = (result['items'] as List? ?? []).map(jsonMap).toList(),
        );
      }
    } catch (e) {
      if (mounted) setState(() => error = e.toString());
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  Future<void> edit([JsonMap? item]) async {
    final saved = await showDialog<bool>(
      context: context,
      builder: (_) => _ProviderEditor(widget.bridge, item),
    );
    if (saved == true && mounted) await refresh();
  }

  String? testResult;

  Future<void> testConnection(JsonMap item) async {
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (dialog) => AlertDialog(
        title: const Text('测试 AI 连接'),
        content: const Text('通过所选模型发送测试提示词“请回复 OK”。'),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(dialog),
            child: const Text('取消'),
          ),
          FilledButton(
            onPressed: () => Navigator.pop(dialog, true),
            child: const Text('发送测试'),
          ),
        ],
      ),
    );
    if (!mounted || confirmed != true) return;
    setState(() {
      busy = true;
      testResult = null;
    });
    try {
      final result = await widget.bridge.request('ai_request', {
        'provider_config_id': item['id'],
        'feature_type': 'other',
        'prompt_text': '请回复 OK',
        'confirmed': true,
        'save_record': false,
      });
      if (mounted) {
        setState(
          () => testResult = result['status'] == 'success'
              ? '连接成功'
              : aiResultText(result, confirmed: true),
        );
      }
    } catch (e) {
      if (mounted) setState(() => testResult = e.toString());
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  @override
  Widget build(BuildContext context) => AlertDialog(
    title: const Text('AI 模型配置'),
    content: SizedBox(
      width: 560,
      child: SingleChildScrollView(
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            if (busy) const LinearProgressIndicator(),
            if (error != null) Text(error!),
            if (testResult != null) Text(testResult!),
            if (!busy && items.isEmpty) const Text('尚未配置 AI 模型'),
            for (final item in items)
              ListTile(
                title: Text(jsonText(item['name'])),
                subtitle: Text(
                  [
                    jsonText(item['model_name']),
                    if (item['is_default'] == true) '默认',
                    item['is_enabled'] == true ? '已启用' : '已停用',
                    jsonText(item['api_key_masked']),
                  ].join(' · '),
                ),
                onTap: busy ? null : () => edit(item),
                trailing: Wrap(
                  children: [
                    IconButton(
                      tooltip: '测试 AI 连接',
                      onPressed:
                          busy ||
                              item['is_enabled'] != true ||
                              item['has_api_key'] != true
                          ? null
                          : () => testConnection(item),
                      icon: const Icon(Icons.wifi_tethering),
                    ),
                    IconButton(
                      tooltip: '删除 AI 模型',
                      icon: const Icon(Icons.delete_outline),
                      onPressed: busy
                          ? null
                          : () => refresh(() async {
                              final confirmed = await showDialog<bool>(
                                context: context,
                                builder: (dialog) => AlertDialog(
                                  title: const Text('删除 AI 模型配置？'),
                                  actions: [
                                    TextButton(
                                      onPressed: () =>
                                          Navigator.pop(dialog, false),
                                      child: const Text('取消'),
                                    ),
                                    FilledButton(
                                      onPressed: () =>
                                          Navigator.pop(dialog, true),
                                      child: const Text('删除'),
                                    ),
                                  ],
                                ),
                              );
                              if (confirmed == true) {
                                await widget.bridge.request(
                                  'ai_providers/delete',
                                  {'provider_config_id': item['id']},
                                );
                              }
                            }),
                    ),
                  ],
                ),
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
      FilledButton(
        onPressed: busy ? null : () => edit(),
        child: const Text('添加 AI 模型'),
      ),
    ],
  );
}

class _ProviderEditor extends StatefulWidget {
  const _ProviderEditor(this.bridge, this.item);
  final FullBridgeClient bridge;
  final JsonMap? item;

  @override
  State<_ProviderEditor> createState() => _ProviderEditorState();
}

class _ProviderEditorState extends State<_ProviderEditor> {
  final form = GlobalKey<FormState>();
  late String type = jsonText(widget.item?['provider_type'], 'openai');
  late final name = TextEditingController(text: jsonText(widget.item?['name']));
  late final model = TextEditingController(
    text: jsonText(widget.item?['model_name'], _providers[type]!.$3),
  );
  late final url = TextEditingController(
    text: jsonText(widget.item?['base_url'], _providers[type]!.$2),
  );
  late final timeout = TextEditingController(
    text: jsonText(widget.item?['timeout_seconds'], '60'),
  );
  final key = TextEditingController();
  late bool isDefault = widget.item?['is_default'] == true;
  late bool enabled = widget.item?['is_enabled'] != false;
  bool busy = false;
  String? error;

  @override
  void dispose() {
    for (final controller in [name, model, url, timeout, key]) {
      controller.dispose();
    }
    super.dispose();
  }

  Future<void> save() async {
    if (!form.currentState!.validate()) return;
    setState(() {
      busy = true;
      error = null;
    });
    try {
      await widget.bridge.request('ai_providers/save', {
        if (widget.item != null) 'provider_config_id': widget.item!['id'],
        'provider_type': type,
        'name': name.text.trim(),
        'model_name': model.text.trim(),
        'base_url': url.text,
        if (key.text.isNotEmpty) 'api_key': key.text,
        'timeout_seconds': int.parse(timeout.text.trim()),
        'is_default': isDefault,
        'is_enabled': enabled,
      });
      if (mounted) Navigator.pop(context, true);
    } catch (e) {
      if (mounted) {
        setState(() {
          error = e.toString();
          busy = false;
        });
      }
    }
  }

  Widget field(
    String label,
    TextEditingController controller,
    FormFieldValidator<String> validate,
  ) => TextFormField(
    controller: controller,
    decoration: InputDecoration(labelText: label),
    validator: validate,
  );

  @override
  Widget build(BuildContext context) => AlertDialog(
    title: Text(widget.item == null ? '添加 AI 模型' : '编辑 AI 模型'),
    content: SizedBox(
      width: 460,
      child: SingleChildScrollView(
        child: Form(
          key: form,
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              DropdownButtonFormField<String>(
                initialValue: type,
                decoration: const InputDecoration(labelText: '服务商'),
                items: _providers.entries
                    .map(
                      (entry) => DropdownMenuItem(
                        value: entry.key,
                        child: Text(entry.value.$1),
                      ),
                    )
                    .toList(),
                onChanged: busy
                    ? null
                    : (value) {
                        if (value == null) return;
                        setState(() {
                          type = value;
                          url.text = _providers[type]!.$2;
                          model.text = _providers[type]!.$3;
                        });
                      },
              ),
              field(
                '名称',
                name,
                (value) =>
                    (value ?? '').trim().isEmpty ||
                        value!.trim().runes.length > 80
                    ? '请输入 1–80 字的名称'
                    : null,
              ),
              field(
                'Model Name',
                model,
                (value) =>
                    (value ?? '').trim().isEmpty ||
                        value!.trim().runes.length > 120
                    ? '请输入 1–120 字的模型名称'
                    : null,
              ),
              field('Base URL', url, (value) {
                final text = value ?? '';
                final uri = Uri.tryParse(text);
                if (uri == null ||
                    uri.host.isEmpty ||
                    text.contains(RegExp(r'\s')) ||
                    uri.userInfo.isNotEmpty ||
                    uri.hasQuery ||
                    uri.hasFragment ||
                    !(text.startsWith('https://') ||
                        (text.startsWith('http://') &&
                            ['localhost', '127.0.0.1'].contains(uri.host)))) {
                  return '请输入 HTTPS 或本机 HTTP 地址';
                }
                return null;
              }),
              TextFormField(
                controller: key,
                obscureText: true,
                decoration: InputDecoration(
                  labelText: 'API Key',
                  hintText: jsonText(widget.item?['api_key_masked']),
                ),
              ),
              field('超时（秒）', timeout, (value) {
                final seconds = int.tryParse((value ?? '').trim());
                return seconds == null || seconds < 1 || seconds > 300
                    ? '请输入 1–300 秒'
                    : null;
              }),
              SwitchListTile(
                title: const Text('设为默认'),
                value: isDefault,
                onChanged: busy
                    ? null
                    : (value) => setState(() => isDefault = value),
              ),
              SwitchListTile(
                title: const Text('启用'),
                value: enabled,
                onChanged: busy
                    ? null
                    : (value) => setState(() => enabled = value),
              ),
              if (error != null) Text(error!),
            ],
          ),
        ),
      ),
    ),
    actions: [
      TextButton(
        onPressed: busy ? null : () => Navigator.pop(context),
        child: const Text('取消'),
      ),
      FilledButton(onPressed: busy ? null : save, child: const Text('保存')),
    ],
  );
}

String aiResultText(JsonMap result, {required bool confirmed}) {
  if (!confirmed) {
    return jsonText(jsonMap(result['preview'])['redacted_payload_text']);
  }
  return jsonText(
    result['response_text'],
    jsonText(result['error_message'], 'AI 服务未返回文本。'),
  );
}
