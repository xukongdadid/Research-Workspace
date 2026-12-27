import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import 'design_tokens.dart';
import 'full_bridge_client.dart';
import 'models.dart';

const _backupFilter = '生活域加密备份 (*.zip)';
const _savedCode = '我已妥善抄写并保存一次性恢复码（遗忘口令且丢失恢复码将无法找回生活数据）';

Widget _minutes(int value, ValueChanged<int?>? onChanged) =>
    DropdownButton<int>(
      value: const [5, 15, 30, 60].contains(value) ? value : null,
      hint: const Text('自动锁定时间'),
      onChanged: onChanged,
      items: [
        for (final minutes in const [5, 15, 30, 60])
          DropdownMenuItem(value: minutes, child: Text('$minutes 分钟')),
      ],
    );

Widget _error(BuildContext context, String message) {
  final palette = AppPalette.of(context);
  return Semantics(
    liveRegion: true,
    child: Container(
      padding: const EdgeInsets.all(12),
      color: palette.dangerSoft,
      child: Text(message, style: TextStyle(color: palette.danger)),
    ),
  );
}

Future<void> _showRecoveryCode(BuildContext context, String code) =>
    showDialog<void>(
      context: context,
      barrierDismissible: false,
      builder: (_) => _RecoveryCodeDialog(code: code),
    );

class _RecoveryCodeDialog extends StatefulWidget {
  const _RecoveryCodeDialog({required this.code});
  final String code;

  @override
  State<_RecoveryCodeDialog> createState() => _RecoveryCodeDialogState();
}

class _RecoveryCodeDialogState extends State<_RecoveryCodeDialog> {
  bool _saved = false;

  @override
  Widget build(BuildContext context) {
    final palette = AppPalette.of(context);
    return PopScope(
      canPop: false,
      child: AlertDialog(
        backgroundColor: palette.surface,
        title: const Text('一次性恢复码'),
        content: SizedBox(
          width: 480,
          child: SingleChildScrollView(
            child: Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                SelectableText(
                  widget.code,
                  style: AppText.section.copyWith(color: palette.accent),
                ),
                TextButton.icon(
                  onPressed: () async {
                    try {
                      await Clipboard.setData(ClipboardData(text: widget.code));
                    } catch (_) {
                      if (context.mounted) {
                        ScaffoldMessenger.of(context).showSnackBar(
                          const SnackBar(content: Text('无法复制，请手动抄写恢复码。')),
                        );
                      }
                    }
                  },
                  icon: const Icon(Icons.copy),
                  label: const Text('复制恢复码'),
                ),
                CheckboxListTile(
                  contentPadding: EdgeInsets.zero,
                  title: const Text(_savedCode),
                  value: _saved,
                  onChanged: (value) => setState(() => _saved = value == true),
                ),
              ],
            ),
          ),
        ),
        actions: [
          FilledButton(
            onPressed: _saved ? () => Navigator.pop(context) : null,
            child: const Text('完成'),
          ),
        ],
      ),
    );
  }
}

const _cleanupPendingMessage = '存在待完成的安全清理（明文残留待清除）';

Future<void> showEnableLifeVaultDialog(
  BuildContext context,
  FullBridgeClient bridge,
) async {
  final result = await _showVaultForm(
    context,
    title: '启用生活域加密',
    enable: true,
    submit: (params) => bridge.request('life_vault/enable', params),
  );
  final code = result?['recovery_code'];
  if (context.mounted && code is String && code.isNotEmpty) {
    await _showRecoveryCode(context, code);
  }
  if (!context.mounted || result == null) return;
  final warnings = <String>[
    if (jsonText(result['attach_warning']).isNotEmpty)
      jsonText(result['attach_warning']),
    if (result['cleanup_pending'] == true) ...[
      _cleanupPendingMessage,
      if (result['cleanup_warnings'] is List)
        ...(result['cleanup_warnings'] as List).map(jsonText),
    ],
  ];
  if (warnings.isNotEmpty) {
    await showDialog<void>(
      context: context,
      builder: (context) => AlertDialog(
        title: const Text('生活域启用警告'),
        content: Text(warnings.join('\n')),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(context),
            child: const Text('确定'),
          ),
        ],
      ),
    );
  }
}

Future<JsonMap?> _showVaultForm(
  BuildContext context, {
  required String title,
  required Future<JsonMap> Function(JsonMap) submit,
  bool enable = false,
  bool change = false,
  bool restore = false,
  bool rebindFresh = false,
  bool unlock = false,
  String? detail,
}) => showDialog<JsonMap>(
  context: context,
  barrierDismissible: false,
  builder: (context) => _VaultForm(
    title: title,
    submit: submit,
    enable: enable,
    change: change,
    restore: restore,
    rebindFresh: rebindFresh,
    unlock: unlock,
    detail: detail,
  ),
);

class _VaultForm extends StatefulWidget {
  const _VaultForm({
    required this.title,
    required this.submit,
    this.enable = false,
    this.change = false,
    this.restore = false,
    this.rebindFresh = false,
    this.unlock = false,
    this.detail,
    this.inline = false,
    this.onBackHome,
  });

  final String title;
  final Future<JsonMap> Function(JsonMap) submit;
  final bool enable, change, restore, unlock, inline, rebindFresh;
  final String? detail;
  final VoidCallback? onBackHome;

  @override
  State<_VaultForm> createState() => _VaultFormState();
}

class _VaultFormState extends State<_VaultForm> {
  final _form = GlobalKey<FormState>();
  final _credential = TextEditingController();
  final _newPassphrase = TextEditingController();
  bool _recovery = false;
  bool _busy = false;
  int _autoLock = 15;
  String? _message;

  @override
  void dispose() {
    _credential.dispose();
    _newPassphrase.dispose();
    super.dispose();
  }

  Future<void> _submit() async {
    if (_busy || !_form.currentState!.validate()) return;
    final credential = _credential.text;
    final newPassphrase = _newPassphrase.text;
    final JsonMap params;
    if (widget.enable) {
      params = {
        'passphrase': credential,
        'auto_lock_minutes': _autoLock,
        'sync_enabled': false,
      };
    } else if (widget.unlock) {
      params = {
        if (_recovery)
          'recovery_code': credential.trim()
        else
          'passphrase': credential,
        if (_recovery && newPassphrase.isNotEmpty)
          'new_passphrase': newPassphrase,
      };
    } else {
      params = {
        'credential': _recovery ? credential.trim() : credential,
        'recovery': _recovery,
        if (widget.change ||
            (widget.restore && _recovery && newPassphrase.isNotEmpty))
          'new_passphrase': newPassphrase,
      };
    }
    setState(() {
      _busy = true;
      _message = null;
    });
    try {
      final result = await widget.submit(params);
      if (!mounted) return;
      _credential.clear();
      _newPassphrase.clear();
      if (!widget.inline) Navigator.pop(context, result);
    } catch (_) {
      if (mounted) {
        setState(
          () => _message = widget.unlock ? '解锁失败，请核对凭据后重试。' : '操作失败，请核对输入后重试。',
        );
      }
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Widget _field(
    String label, {
    TextEditingController? controller,
    String? hint,
    required String? Function(String) validate,
  }) => Padding(
    padding: const EdgeInsets.only(top: 12),
    child: TextFormField(
      key: ValueKey(label),
      controller: controller,
      decoration: InputDecoration(labelText: label, hintText: hint),
      obscureText: true,
      autocorrect: false,
      enableSuggestions: false,
      enabled: !_busy,
      validator: (value) => validate(value ?? ''),
      onFieldSubmitted: (_) => _submit(),
    ),
  );

  String? _validatePassphrase(String value, {bool optional = false}) =>
      (optional && value.isEmpty) || value.runes.length >= 8
      ? null
      : '口令至少需要 8 个字符';

  @override
  Widget build(BuildContext context) {
    final palette = AppPalette.of(context);
    final fields = Form(
      key: _form,
      child: Column(
        mainAxisSize: MainAxisSize.min,
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          if (widget.detail != null) Text(widget.detail!),
          if (_message != null) _error(context, _message!),
          _field(
            _recovery ? '一次性恢复码' : '口令',
            controller: _credential,
            hint: widget.enable ? '至少 8 个字符，建议 12 个或更多' : null,
            validate: (value) => widget.enable
                ? _validatePassphrase(value)
                : (value.trim().isEmpty ? '请输入凭据' : null),
          ),
          if (!widget.enable)
            TextButton(
              onPressed: _busy
                  ? null
                  : () {
                      _credential.clear();
                      _newPassphrase.clear();
                      setState(() {
                        _recovery = !_recovery;
                        _message = null;
                      });
                    },
              child: Text(
                _recovery
                    ? (widget.unlock ? '改用口令解锁' : '改用口令')
                    : widget.unlock
                    ? '使用一次性恢复码解锁'
                    : '使用一次性恢复码',
              ),
            ),
          if (widget.enable)
            _field(
              '确认口令',
              validate: (value) => value == _credential.text ? null : '两次口令不一致',
            ),
          if (widget.enable)
            Row(
              children: [
                const Text('自动锁定'),
                const SizedBox(width: 12),
                _minutes(
                  _autoLock,
                  _busy
                      ? null
                      : (value) {
                          if (value != null) setState(() => _autoLock = value);
                        },
                ),
              ],
            ),
          if (widget.change || ((widget.unlock || widget.restore) && _recovery))
            _field(
              widget.change || (widget.restore && widget.rebindFresh)
                  ? '新口令'
                  : widget.restore
                  ? '新口令（可选，8位以上）'
                  : '设置新口令（可选）',
              controller: _newPassphrase,
              hint: '至少 8 个字符，建议 12 个或更多',
              validate: (value) => _validatePassphrase(
                value,
                optional:
                    !widget.change && !(widget.restore && widget.rebindFresh),
              ),
            ),
        ],
      ),
    );
    final actions = [
      TextButton(
        onPressed: _busy
            ? null
            : widget.onBackHome ?? () => Navigator.pop(context),
        child: Text(widget.inline ? '返回首页' : '取消'),
      ),
      FilledButton(
        onPressed: _busy ? null : _submit,
        child: Text(
          _busy
              ? (widget.unlock ? '正在验证…' : '正在处理…')
              : (widget.unlock
                    ? '解锁生活域'
                    : widget.enable
                    ? '启用加密'
                    : '确认'),
        ),
      ),
    ];
    if (!widget.inline) {
      return PopScope(
        canPop: !_busy,
        child: AlertDialog(
          backgroundColor: palette.surface,
          title: Text(widget.title),
          content: SizedBox(
            width: 450,
            child: SingleChildScrollView(child: fields),
          ),
          actions: actions,
        ),
      );
    }
    return PopScope(
      canPop: !_busy,
      child: Center(
        child: SingleChildScrollView(
          padding: const EdgeInsets.all(16),
          child: SizedBox(
            width: 480,
            child: Card(
              color: palette.surface,
              child: Padding(
                padding: const EdgeInsets.all(24),
                child: Column(
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    Icon(Icons.lock, size: 36, color: palette.accent),
                    const SizedBox(height: 12),
                    Text(
                      widget.title,
                      style: AppText.page.copyWith(color: palette.ink),
                    ),
                    const SizedBox(height: 8),
                    fields,
                    const SizedBox(height: 12),
                    Wrap(spacing: 8, children: actions),
                  ],
                ),
              ),
            ),
          ),
        ),
      ),
    );
  }
}

class AppLockScreen extends StatelessWidget {
  const AppLockScreen({
    super.key,
    required this.bridge,
    required this.onUnlocked,
    required this.onBackHome,
  });

  final FullBridgeClient bridge;
  final Future<void> Function() onUnlocked;
  final VoidCallback onBackHome;

  @override
  Widget build(BuildContext context) => _VaultForm(
    title: '生活域已锁定',
    detail: '财务、日常复盘与个人生活记录已在本地独立加密，仅本人可解锁查看。',
    unlock: true,
    inline: true,
    onBackHome: onBackHome,
    submit: (params) async {
      final navigator = Navigator.of(context, rootNavigator: true);
      final result = await bridge.request('life_vault/unlock', params);
      final code = result['recovery_code'];
      if (navigator.mounted && code is String && code.isNotEmpty) {
        await _showRecoveryCode(navigator.context, code);
      }
      if (navigator.mounted) await onUnlocked();
      return result;
    },
  );
}

class LifeVaultLockPill extends StatelessWidget {
  const LifeVaultLockPill({
    super.key,
    required this.locked,
    required this.onPressed,
  });

  final bool locked;
  final VoidCallback? onPressed;

  @override
  Widget build(BuildContext context) {
    final palette = AppPalette.of(context);
    return TextButton.icon(
      style: TextButton.styleFrom(
        backgroundColor: palette.accentSoft,
        foregroundColor: palette.accentOnSoft,
      ),
      onPressed: onPressed,
      icon: Icon(locked ? Icons.lock : Icons.lock_open),
      label: Text(locked ? '生活域已锁定' : '生活域已解锁 · 锁定'),
    );
  }
}

class LifeVaultSettingsCard extends StatefulWidget {
  const LifeVaultSettingsCard({
    super.key,
    required this.bridge,
    required this.status,
    required this.onChanged,
    this.onLock,
  });

  final FullBridgeClient bridge;
  final JsonMap status;
  final Future<void> Function() onChanged;
  final Future<void> Function()? onLock;

  @override
  State<LifeVaultSettingsCard> createState() => _LifeVaultSettingsCardState();
}

class _LifeVaultSettingsCardState extends State<LifeVaultSettingsCard> {
  bool _busy = false;
  String? _message;

  Future<void> _run(Future<void> Function() action) async {
    if (_busy) return;
    setState(() {
      _busy = true;
      _message = null;
    });
    try {
      await action();
      if (mounted) await widget.onChanged();
    } catch (_) {
      if (mounted) setState(() => _message = '生活域操作失败，请核对当前状态后重试。');
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _settings(JsonMap params) => _run(() async {
    await widget.bridge.request('life_vault/settings', params);
  });

  Future<void> _setSyncEnabled(bool enabled) async {
    if (!enabled) {
      await _settings({'sync_enabled': false});
      return;
    }
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        title: const Text('开启生活数据同步'),
        content: const Text(
          '默认仅做本地加密与独立备份；开启同步设置仅用于后续本人可解密同步策略，不会向管理员暴露明文。确认开启？',
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(context),
            child: const Text('取消'),
          ),
          FilledButton(
            onPressed: () => Navigator.pop(context, true),
            child: const Text('确认开启'),
          ),
        ],
      ),
    );
    if (mounted && confirmed == true) {
      await _settings({'sync_enabled': true, 'sync_confirmed': true});
    }
  }

  Future<void> _backup() async {
    final result = await widget.bridge.request('choose_path', {
      'save': true,
      'name': 'DWS_LifeVault_Backup.zip',
      'filter': _backupFilter,
    });
    final path = jsonText(result['path']);
    if (!mounted || path.isEmpty) return;
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        title: const Text('确认创建独立生活备份'),
        content: SelectableText(path),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(context),
            child: const Text('取消'),
          ),
          FilledButton(
            onPressed: () => Navigator.pop(context, true),
            child: const Text('确认备份'),
          ),
        ],
      ),
    );
    if (mounted && confirmed == true) {
      await widget.bridge.request('life_vault/backup', {
        'output_path': path,
        'confirmed': true,
      });
    }
  }

  Future<void> _restore() async {
    final fresh = widget.status['enabled'] != true;
    final result = await widget.bridge.request('choose_path', {
      'filter': _backupFilter,
    });
    final path = jsonText(result['path']);
    if (!mounted || path.isEmpty) return;
    final restored = await _showVaultForm(
      context,
      title: '确认从生活备份恢复',
      restore: true,
      rebindFresh: fresh,
      detail: fresh
          ? '将验证备份凭据并把生活域加密重新绑定到当前本地档案。\n$path'
          : '恢复将替换当前生活域数据。请验证备份凭据后确认。\n$path',
      submit: (params) => widget.bridge.request('life_vault/restore', {
        ...params,
        'backup_path': path,
        if (fresh) 'allow_rebind_fresh': true,
        'confirmed': true,
      }),
    );
    final code = jsonText(restored?['recovery_code']);
    if (mounted && code.isNotEmpty) await _showRecoveryCode(context, code);
  }

  Future<void> _unlock() => showDialog<void>(
    context: context,
    barrierDismissible: false,
    builder: (context) => Dialog(
      child: AppLockScreen(
        bridge: widget.bridge,
        onBackHome: () => Navigator.pop(context),
        onUnlocked: () async => Navigator.pop(context),
      ),
    ),
  );

  @override
  Widget build(BuildContext context) {
    final palette = AppPalette.of(context);
    final status = widget.status;
    final enabled = status['enabled'] == true;
    final locked = status['locked'] == true;
    return Card(
      color: palette.surface,
      child: Padding(
        padding: const EdgeInsets.all(16),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text('生活域保护', style: AppText.section.copyWith(color: palette.ink)),
            const SizedBox(height: 8),
            Chip(
              label: Text(
                !enabled
                    ? '未启用独立加密'
                    : locked
                    ? '已加密 · 已锁定'
                    : '已加密 · 已解锁',
              ),
            ),
            if (_message != null) _error(context, _message!),
            if (status['cleanup_pending'] == true) ...[
              _error(context, _cleanupPendingMessage),
              OutlinedButton(
                onPressed: _busy
                    ? null
                    : () => _run(() async {
                        await widget.bridge.request(
                          'life_vault/retry_cleanup',
                          {},
                        );
                      }),
                child: const Text('重试安全清理'),
              ),
            ],
            if (!enabled) ...[
              const Text('生活数据存放在本地独立的 AES-256-GCM 加密容器中，与科研数据隔离。'),
              const SizedBox(height: 8),
              Wrap(
                spacing: 8,
                runSpacing: 8,
                children: [
                  FilledButton(
                    onPressed: _busy
                        ? null
                        : () => _run(
                            () => showEnableLifeVaultDialog(
                              context,
                              widget.bridge,
                            ),
                          ),
                    child: const Text('启用生活域加密'),
                  ),
                  OutlinedButton(
                    onPressed: _busy ? null : () => _run(_restore),
                    child: const Text('从生活备份恢复'),
                  ),
                ],
              ),
            ] else ...[
              Text('密钥版本 v${status['key_version']}'),
              Text('指纹 ${jsonText(status['key_fingerprint'])}'),
              if (!locked) ...[
                Text('上次生活备份时间：${status['last_life_backup_at'] ?? '暂无'}'),
              ],
              Row(
                children: [
                  const Text('自动锁定'),
                  const SizedBox(width: 12),
                  _minutes(
                    int.tryParse('${status['auto_lock_minutes']}') ?? 15,
                    _busy
                        ? null
                        : (value) {
                            if (value != null) {
                              _settings({'auto_lock_minutes': value});
                            }
                          },
                  ),
                ],
              ),
              SwitchListTile(
                contentPadding: EdgeInsets.zero,
                title: const Text('生活数据同步（默认关闭 · 仅限后续本人可解密方案）'),
                value: status['sync_enabled'] == true,
                onChanged: _busy ? null : _setSyncEnabled,
              ),
              Text(
                '默认只做本地加密与独立备份，管理员不可解密',
                style: TextStyle(color: palette.muted),
              ),
              const SizedBox(height: 8),
              Wrap(
                spacing: 8,
                runSpacing: 8,
                children: [
                  OutlinedButton(
                    onPressed: _busy
                        ? null
                        : () => _run(
                            locked
                                ? _unlock
                                : () async {
                                    if (widget.onLock != null) {
                                      await widget.onLock!();
                                    } else {
                                      await widget.bridge.request(
                                        'life_vault/lock',
                                      );
                                    }
                                  },
                          ),
                    child: Text(locked ? '解锁生活域' : '立即锁定'),
                  ),
                  OutlinedButton(
                    onPressed: _busy
                        ? null
                        : () => _run(() async {
                            final result = await _showVaultForm(
                              context,
                              title: '修改口令',
                              change: true,
                              submit: (params) => widget.bridge.request(
                                'life_vault/change_passphrase',
                                params,
                              ),
                            );
                            final code = jsonText(result?['recovery_code']);
                            if (context.mounted && code.isNotEmpty) {
                              await _showRecoveryCode(context, code);
                            }
                          }),
                    child: const Text('修改口令'),
                  ),
                  OutlinedButton(
                    onPressed: _busy || locked ? null : () => _run(_backup),
                    child: const Text('创建独立生活备份'),
                  ),
                  OutlinedButton(
                    onPressed: _busy ? null : () => _run(_restore),
                    child: const Text('从生活备份恢复'),
                  ),
                ],
              ),
            ],
          ],
        ),
      ),
    );
  }
}
