import 'package:flutter/material.dart';

import 'full_bridge_client.dart';

const _targetLanguages = <String, String>{
  'zh': '简体中文',
  'cht': '繁体中文',
  'en': '英语',
  'jp': '日语',
  'kor': '韩语',
  'fra': '法语',
  'de': '德语',
  'spa': '西班牙语',
  'ru': '俄语',
};

/// Returns masked settings after save; null on cancel. Never returns credentials.
/// Opening/loading/saving the dialog does not contact Baidu.
Future<Map<String, dynamic>?> showTranslationSettings(
  BuildContext context,
  FullBridgeClient bridge,
) => showDialog<Map<String, dynamic>>(
  context: context,
  barrierDismissible: false,
  builder: (_) => _TranslationSettingsDialog(bridge: bridge),
);

/// The reader's main-owned callback must call this BEFORE sending confirmed:true.
/// Cancellation must not be followed by a bridge translation request.
Future<bool> confirmBaiduTranslation(
  BuildContext context,
  FullBridgeClient bridge, {
  Map<String, dynamic>? settings,
}) async {
  final current = settings ?? await bridge.request('translation_settings/get');
  if (!context.mounted) return false;
  // Missing, null, and malformed flags must never imply remembered consent.
  if (current['confirm_before_send'] == false) return true;
  return await showDialog<bool>(
        context: context,
        builder: (_) => _BaiduTranslationConsentDialog(bridge: bridge),
      ) ??
      false;
}

class _BaiduTranslationConsentDialog extends StatefulWidget {
  const _BaiduTranslationConsentDialog({required this.bridge});
  final FullBridgeClient bridge;

  @override
  State<_BaiduTranslationConsentDialog> createState() =>
      _BaiduTranslationConsentDialogState();
}

class _BaiduTranslationConsentDialogState
    extends State<_BaiduTranslationConsentDialog> {
  bool _saving = false;
  String? _error;

  Future<void> _remember() async {
    if (_saving) return;
    setState(() {
      _saving = true;
      _error = null;
    });
    try {
      final result = await widget.bridge.request('translation_settings/save', {
        'confirm_before_send': false,
      });
      if (result['confirm_before_send'] != false) {
        throw StateError('Consent preference was not saved');
      }
    } catch (_) {
      if (mounted) {
        setState(() {
          _saving = false;
          _error = '无法保存授权偏好，尚未发送。请重试或选择“仅本次同意”。';
        });
      }
      return;
    }
    if (!mounted) return;
    // PopScope must be rebuilt before programmatically closing a saved dialog.
    setState(() => _saving = false);
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (mounted) Navigator.pop(context, true);
    });
  }

  @override
  Widget build(BuildContext context) => PopScope(
    canPop: !_saving,
    child: AlertDialog(
      title: const Text('发送至百度翻译？'),
      content: SizedBox(
        width: 700,
        child: SingleChildScrollView(
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              const Text(
                '本次选中或当前页的文本将通过网络发送至百度翻译，可能产生费用。'
                '请确认内容允许发送；不会自动上传整篇文献。',
              ),
              const SizedBox(height: 12),
              const Text(
                '选择“同意且不再提醒”后，今后主动点击百度翻译将直接发送选区或当前页文本。'
                '可在“设置与偏好 → 翻译 API → 配置百度翻译”中恢复每次提醒。',
              ),
              if (_saving) ...[
                const SizedBox(height: 12),
                const LinearProgressIndicator(),
              ],
              if (_error != null) ...[
                const SizedBox(height: 12),
                Semantics(
                  liveRegion: true,
                  child: Text(
                    _error!,
                    style: TextStyle(
                      color: Theme.of(context).colorScheme.error,
                    ),
                  ),
                ),
              ],
            ],
          ),
        ),
      ),
      actions: [
        TextButton(
          onPressed: _saving ? null : () => Navigator.pop(context, false),
          child: const Text('取消'),
        ),
        FilledButton(
          onPressed: _saving ? null : () => Navigator.pop(context, true),
          child: const Text('仅本次同意'),
        ),
        OutlinedButton(
          onPressed: _saving ? null : _remember,
          child: const Text('同意且不再提醒'),
        ),
      ],
    ),
  );
}

class _TranslationSettingsDialog extends StatefulWidget {
  const _TranslationSettingsDialog({required this.bridge});

  final FullBridgeClient bridge;

  @override
  State<_TranslationSettingsDialog> createState() =>
      _TranslationSettingsDialogState();
}

class _TranslationSettingsDialogState
    extends State<_TranslationSettingsDialog> {
  final _form = GlobalKey<FormState>();
  final _appid = TextEditingController();
  final _secret = TextEditingController();
  String _target = 'zh';
  String _appidMasked = '';
  bool _hasAppid = false;
  bool _hasSecret = false;
  bool _confirmBeforeSend = true;
  bool _busy = true;
  bool _loaded = false;
  String? _error;
  String? _testResult;

  @override
  void initState() {
    super.initState();
    _load();
  }

  @override
  void dispose() {
    _appid.dispose();
    _secret.clear();
    _secret.dispose();
    super.dispose();
  }

  String _safeError(Object error) =>
      error is FullBridgeException ? error.message : '翻译设置操作失败，请重试。';

  Future<void> _load() async {
    setState(() {
      _busy = true;
      _error = null;
    });
    try {
      final result = await widget.bridge.request('translation_settings/get');
      if (!mounted) return;
      setState(() {
        _hasAppid = result['has_appid'] == true;
        _hasSecret = result['has_secret'] == true;
        _confirmBeforeSend = result['confirm_before_send'] != false;
        _appidMasked = result['appid_masked'] as String? ?? '';
        final target = result['target'] as String? ?? 'zh';
        _target = _targetLanguages.containsKey(target) ? target : 'zh';
        _loaded = true;
      });
    } catch (error) {
      if (mounted) setState(() => _error = _safeError(error));
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Map<String, dynamic> _values() => {
    'appid': _appid.text.trim(),
    'secret': _secret.text.trim(),
    'source': 'auto',
    'target': _target,
  };

  Future<void> _save() async {
    if (_busy || !_loaded || !_form.currentState!.validate()) return;
    setState(() {
      _busy = true;
      _error = null;
    });
    Map<String, dynamic>? result;
    try {
      result = await widget.bridge.request('translation_settings/save', {
        ..._values(),
        'confirm_before_send': _confirmBeforeSend,
      });
    } catch (error) {
      if (mounted) setState(() => _error = _safeError(error));
    } finally {
      if (mounted) setState(() => _busy = false);
    }
    if (!mounted || result == null) return;
    _secret.clear();
    // Explicit allowlist keeps credentials out of the dialog's return value.
    Navigator.pop(context, <String, dynamic>{
      'provider': 'baidu',
      'appid_masked': result['appid_masked'],
      'has_appid': result['has_appid'] == true,
      'has_secret': result['has_secret'] == true,
      'configured': result['configured'] == true,
      'source': 'auto',
      'target': result['target'],
      'confirm_before_send': result['confirm_before_send'] != false,
    });
  }

  Future<void> _test() async {
    if (_busy || !_loaded || !_form.currentState!.validate()) return;
    setState(() {
      _busy = true;
      _error = null;
      _testResult = null;
    });
    try {
      final confirmed = await showDialog<bool>(
        context: context,
        builder: (context) => AlertDialog(
          title: const Text('确认测试连接'),
          content: const Text(
            '仅发送固定公开测试句子至百度翻译：\n\n'
            'Hello, world. This is a translation connection test.\n\n'
            '使用当前表单配置，不读取或发送你的文献，也不会保存配置。'
            '本次调用可能产生费用。',
          ),
          actions: [
            TextButton(
              onPressed: () => Navigator.pop(context, false),
              child: const Text('取消'),
            ),
            FilledButton(
              onPressed: () => Navigator.pop(context, true),
              child: const Text('确认测试'),
            ),
          ],
        ),
      );
      if (!mounted || confirmed != true) return;
      await widget.bridge.request('translation_settings/test', {
        ..._values(),
        'confirmed': true,
      });
      if (mounted) {
        setState(() => _testResult = '连接成功（当前表单配置，尚未保存）。');
      }
    } catch (error) {
      if (mounted) setState(() => _error = _safeError(error));
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  @override
  Widget build(BuildContext context) => PopScope(
    canPop: !_busy,
    child: AlertDialog(
      title: const Text('百度翻译设置'),
      content: SizedBox(
        width: 460,
        child: SingleChildScrollView(
          child: Form(
            key: _form,
            onChanged: () {
              if (_testResult != null) setState(() => _testResult = null);
            },
            child: Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                const Text(
                  '翻译内容将发送至百度，可能产生费用。默认每次翻译前提醒；'
                  '保存配置不联网，只有点击测试并确认才会发送测试句。',
                ),
                const SizedBox(height: 12),
                TextFormField(
                  key: const Key('translation-appid'),
                  controller: _appid,
                  enabled: _loaded && !_busy,
                  autocorrect: false,
                  keyboardType: TextInputType.number,
                  maxLength: 64,
                  decoration: InputDecoration(
                    labelText: 'AppID',
                    hintText: _hasAppid
                        ? '已保存 $_appidMasked；留空保留'
                        : '百度翻译开放平台 AppID',
                  ),
                  validator: (value) {
                    final input = value?.trim() ?? '';
                    if (input.isEmpty && _hasAppid) return null;
                    return RegExp(r'^[0-9]{1,64}$').hasMatch(input)
                        ? null
                        : '请输入有效的数字 AppID';
                  },
                ),
                TextFormField(
                  key: const Key('translation-secret'),
                  controller: _secret,
                  enabled: _loaded && !_busy,
                  obscureText: true,
                  autocorrect: false,
                  enableSuggestions: false,
                  maxLength: 256,
                  decoration: InputDecoration(
                    labelText: '密钥',
                    hintText: _hasSecret ? '已保存 ••••••••；留空保留' : '输入百度翻译密钥',
                    helperText: '仅 Windows 当前用户 DPAPI 加密保存，不写入数据库或导出。',
                    helperMaxLines: 3,
                  ),
                  validator: (value) {
                    final input = value?.trim() ?? '';
                    if (input.isEmpty && _hasSecret) return null;
                    return input.isEmpty ||
                            RegExp(r'[\s\x00-\x1f]').hasMatch(input)
                        ? '请输入有效密钥（不能包含空白字符）'
                        : null;
                  },
                ),
                const SizedBox(height: 12),
                DropdownButtonFormField<String>(
                  key: ValueKey('translation-target-$_target'),
                  initialValue: _target,
                  decoration: const InputDecoration(labelText: '目标语言（源语言自动检测）'),
                  items: _targetLanguages.entries
                      .map(
                        (entry) => DropdownMenuItem(
                          value: entry.key,
                          child: Text(entry.value),
                        ),
                      )
                      .toList(),
                  onChanged: !_loaded || _busy
                      ? null
                      : (value) => setState(() {
                          _target = value ?? 'zh';
                          _testResult = null;
                        }),
                ),
                const SizedBox(height: 12),
                SwitchListTile.adaptive(
                  key: const Key('translation-confirm-before-send'),
                  contentPadding: EdgeInsets.zero,
                  title: const Text('每次翻译前提醒'),
                  subtitle: const Text(
                    '关闭后，主动点击翻译将直接发送所选或当前页文本。'
                    '更换 AppID 或密钥后将恢复提醒。',
                  ),
                  value: _confirmBeforeSend,
                  onChanged: !_loaded || _busy
                      ? null
                      : (value) => setState(() => _confirmBeforeSend = value),
                ),
                const SizedBox(height: 12),
                const Text('安全配置不随工作台备份迁移，换机或更换 Windows 账户后需重新配置。'),
                if (_busy) ...[
                  const SizedBox(height: 12),
                  const LinearProgressIndicator(),
                ],
                if (_error != null) ...[
                  const SizedBox(height: 12),
                  Semantics(
                    liveRegion: true,
                    child: Text(
                      _error!,
                      style: TextStyle(
                        color: Theme.of(context).colorScheme.error,
                      ),
                    ),
                  ),
                ],
                if (_testResult != null) ...[
                  const SizedBox(height: 12),
                  Semantics(liveRegion: true, child: Text(_testResult!)),
                ],
                if (!_loaded && !_busy)
                  TextButton(onPressed: _load, child: const Text('重试加载')),
              ],
            ),
          ),
        ),
      ),
      actions: [
        TextButton(
          onPressed: _busy ? null : () => Navigator.pop(context),
          child: const Text('取消'),
        ),
        OutlinedButton(
          onPressed: _busy || !_loaded ? null : _test,
          child: const Text('测试连接'),
        ),
        FilledButton(
          onPressed: _busy || !_loaded ? null : _save,
          child: const Text('保存'),
        ),
      ],
    ),
  );
}
