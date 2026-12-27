import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import 'design_tokens.dart';

typedef SecurityRequest =
    Future<Map<String, dynamic>> Function(
      String method,
      Map<String, dynamic> params,
    );

class AuthLoginPage extends StatefulWidget {
  const AuthLoginPage({
    super.key,
    required this.request,
    required this.onSignedIn,
    this.onOffline,
    this.expired = false,
  });

  final SecurityRequest request;
  final ValueChanged<String> onSignedIn;
  final VoidCallback? onOffline;
  final bool expired;

  @override
  State<AuthLoginPage> createState() => _AuthLoginPageState();
}

class _AuthLoginPageState extends State<AuthLoginPage> {
  final _username = TextEditingController();
  final _password = TextEditingController();
  bool _hidden = true;
  bool _busy = false;
  String? _error;

  @override
  void dispose() {
    _username.dispose();
    _password.dispose();
    super.dispose();
  }

  Future<void> _login({String? activationToken, String? newPassword}) async {
    setState(() {
      _busy = true;
      _error = null;
    });
    try {
      final result = await widget
          .request(activationToken == null ? 'auth/login' : 'auth/activate', {
            if (activationToken == null) 'username': _username.text.trim(),
            if (activationToken != null) 'activation_token': activationToken,
            'password': newPassword ?? _password.text,
            'device_name': Platform.localHostname,
            'os_name': Platform.operatingSystem,
          });
      final token = result['auth_token'] as String;
      final request = widget.request;
      var state = result['state'];
      Future<Map<String, dynamic>> authenticated(
        String route,
        Map<String, dynamic> input,
      ) => request(route, {...input, 'auth_token': token});
      if (!mounted) return;
      if (state == 'requires_password_change') {
        final password = await _secretDialog(context, '首次登录 · 修改密码', '新密码');
        if (password == null || !mounted) return;
        String? mfaCode;
        if (result['mfa_enabled'] == true) {
          mfaCode = await showDialog<String>(
            context: context,
            builder: (_) => const AlertDialog(
              title: Text('双重验证'),
              content: MfaChallengeView(allowRecovery: true),
            ),
          );
          if (mfaCode == null || !mounted) return;
        }
        final reauth = await authenticated('auth/verify_reauth', {
          'credential': newPassword ?? _password.text,
          'action_scope': 'password_change',
          if (mfaCode != null) 'mfa_code': mfaCode,
        });
        state = (await authenticated('auth/change_password', {
          'password': password,
          'reauth_token': reauth['reauth_token'],
        }))['state'];
      }
      if (!mounted) return;
      if (state == 'requires_mfa_setup') {
        final setup = await authenticated('auth/mfa_setup', {});
        if (!mounted) return;
        final code = await showDialog<String>(
          context: context,
          builder: (_) => MfaSetupDialog(
            uri: setup['uri'] as String,
            manualKey: setup['manual_key'] as String,
          ),
        );
        if (code == null || !mounted) return;
        final verified = await authenticated('auth/mfa_verify', {'code': code});
        final codes = (verified['recovery_codes'] as List).cast<String>();
        if (!mounted) return;
        await showDialog<void>(
          context: context,
          builder: (context) => AlertDialog(
            title: const Text('保存一次性恢复码'),
            content: SelectableText(
              codes.join('\n'),
              style: const TextStyle(fontFamily: 'monospace'),
            ),
            actions: [
              TextButton(
                onPressed: () => Navigator.pop(context),
                child: const Text('完成'),
              ),
            ],
          ),
        );
      } else if (state == 'requires_mfa_verify') {
        final code = await showDialog<String>(
          context: context,
          builder: (_) => const AlertDialog(
            title: Text('双重验证'),
            content: MfaChallengeView(allowRecovery: true),
          ),
        );
        if (code == null || !mounted) return;
        await authenticated('auth/mfa_verify', {'code': code});
      }
      if (mounted) widget.onSignedIn(token);
    } catch (error) {
      if (mounted) setState(() => _error = error.toString());
    } finally {
      _password.clear();
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _activate() async {
    var token = '';
    var password = '';
    var confirmation = '';
    final accepted = await showDialog<bool>(
      context: context,
      builder: (context) => StatefulBuilder(
        builder: (context, update) => AlertDialog(
          title: const Text('激活账号'),
          content: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              TextField(
                decoration: const InputDecoration(labelText: '激活令牌'),
                obscureText: true,
                onChanged: (value) => update(() => token = value.trim()),
              ),
              TextField(
                decoration: const InputDecoration(labelText: '新密码'),
                obscureText: true,
                onChanged: (value) => update(() => password = value),
              ),
              TextField(
                decoration: const InputDecoration(labelText: '确认新密码'),
                obscureText: true,
                onChanged: (value) => update(() => confirmation = value),
              ),
            ],
          ),
          actions: [
            FilledButton(
              onPressed:
                  token.isNotEmpty &&
                      password.isNotEmpty &&
                      password == confirmation
                  ? () => Navigator.pop(context, true)
                  : null,
              child: const Text('激活'),
            ),
          ],
        ),
      ),
    );
    if (accepted == true && mounted) {
      await _login(activationToken: token, newPassword: password);
    }
  }

  Future<void> _recover() async {
    final token = await _secretDialog(context, '恢复账号', '恢复令牌');
    if (token == null || !mounted) return;
    final password = await _secretDialog(context, '恢复账号', '新密码');
    if (password == null || !mounted) return;
    try {
      await widget.request('auth/complete_recovery', {
        'recovery_token': token,
        'password': password,
      });
      if (mounted) setState(() => _error = null);
    } catch (error) {
      if (mounted) setState(() => _error = error.toString());
    }
  }

  Future<void> _requestRecovery() async {
    try {
      await widget.request('auth/request_recovery', {
        'username': _username.text.trim(),
      });
      if (mounted) {
        ScaffoldMessenger.of(
          context,
        ).showSnackBar(const SnackBar(content: Text('请联系管理员获取恢复令牌')));
      }
    } catch (error) {
      if (mounted) setState(() => _error = error.toString());
    }
  }

  @override
  Widget build(BuildContext context) => Scaffold(
    body: Center(
      child: SizedBox(
        width: 400,
        child: Card(
          child: Padding(
            padding: const EdgeInsets.all(AppSpace.xl),
            child: Column(
              mainAxisSize: MainAxisSize.min,
              children: [
                Text(
                  '登录科研工作台',
                  style: Theme.of(context).textTheme.headlineSmall,
                ),
                if (widget.expired) const Text('会话已过期，草稿已保护'),
                TextField(
                  controller: _username,
                  decoration: const InputDecoration(labelText: '账号'),
                ),
                TextField(
                  controller: _password,
                  obscureText: _hidden,
                  onSubmitted: (_) {
                    if (!_busy) _login();
                  },
                  decoration: InputDecoration(
                    labelText: '密码',
                    suffixIcon: IconButton(
                      tooltip: _hidden ? '显示密码' : '隐藏密码',
                      onPressed: () => setState(() => _hidden = !_hidden),
                      icon: Icon(
                        _hidden ? Icons.visibility : Icons.visibility_off,
                      ),
                    ),
                  ),
                ),
                if (_error != null)
                  Text(
                    _error!,
                    style: TextStyle(color: AppPalette.of(context).danger),
                  ),
                const SizedBox(height: 16),
                FilledButton(
                  onPressed: _busy ? null : () => _login(),
                  child: const Text('登录'),
                ),
                TextButton(
                  onPressed: _busy ? null : _activate,
                  child: const Text('使用激活令牌'),
                ),
                TextButton(
                  onPressed: _busy ? null : _recover,
                  child: const Text('使用恢复令牌'),
                ),
                TextButton(
                  onPressed: _busy ? null : _requestRecovery,
                  child: const Text('申请恢复令牌'),
                ),
                TextButton(
                  onPressed: widget.onOffline,
                  child: const Text('离线使用仅个人工作台'),
                ),
              ],
            ),
          ),
        ),
      ),
    ),
  );
}

Future<String?> _secretDialog(
  BuildContext context,
  String title,
  String label,
) async {
  String value = '';
  return showDialog<String>(
    context: context,
    builder: (context) => AlertDialog(
      title: Text(title),
      content: TextField(
        obscureText: true,
        autofocus: true,
        onChanged: (text) => value = text,
        decoration: InputDecoration(labelText: label),
      ),
      actions: [
        FilledButton(
          onPressed: () => Navigator.pop(context, value),
          child: const Text('确认'),
        ),
      ],
    ),
  );
}

class MfaChallengeView extends StatefulWidget {
  const MfaChallengeView({super.key, this.allowRecovery = false});
  final bool allowRecovery;

  @override
  State<MfaChallengeView> createState() => _MfaChallengeViewState();
}

class _MfaChallengeViewState extends State<MfaChallengeView> {
  final _digits = List.generate(6, (_) => TextEditingController());
  final _recoveryCode = TextEditingController();

  @override
  void dispose() {
    for (final controller in _digits) {
      controller.dispose();
    }
    _recoveryCode.dispose();
    super.dispose();
  }

  String get _otp => _digits.map((controller) => controller.text).join();
  bool _recovery = false;

  @override
  Widget build(BuildContext context) => SizedBox(
    width: 300,
    child: Column(
      mainAxisSize: MainAxisSize.min,
      children: [
        if (_recovery)
          TextField(
            controller: _recoveryCode,
            onChanged: (_) => setState(() {}),
            decoration: const InputDecoration(labelText: '一次性恢复码'),
          )
        else
          Row(
            mainAxisAlignment: MainAxisAlignment.spaceBetween,
            children: [
              for (var i = 0; i < 6; i++)
                SizedBox(
                  width: 40,
                  child: TextField(
                    key: ValueKey('otp-$i'),
                    controller: _digits[i],
                    autofocus: i == 0,
                    textAlign: TextAlign.center,
                    keyboardType: TextInputType.number,
                    inputFormatters: [
                      FilteringTextInputFormatter.digitsOnly,
                      LengthLimitingTextInputFormatter(1),
                    ],
                    decoration: const InputDecoration(
                      border: OutlineInputBorder(),
                    ),
                    onChanged: (value) {
                      setState(() {});
                      if (value.isNotEmpty && i < 5) {
                        FocusScope.of(context).nextFocus();
                      }
                    },
                  ),
                ),
            ],
          ),
        if (widget.allowRecovery)
          TextButton(
            onPressed: () => setState(() {
              _recovery = !_recovery;
              for (final controller in _digits) {
                controller.clear();
              }
              _recoveryCode.clear();
            }),
            child: Text(_recovery ? '使用验证码' : '使用恢复码'),
          ),
        const SizedBox(height: 12),
        FilledButton(
          onPressed:
              (_recovery ? _recoveryCode.text.isNotEmpty : _otp.length == 6)
              ? () => Navigator.pop(
                  context,
                  _recovery ? _recoveryCode.text : _otp,
                )
              : null,
          child: const Text('验证'),
        ),
      ],
    ),
  );
}

class MfaSetupDialog extends StatelessWidget {
  const MfaSetupDialog({super.key, required this.uri, required this.manualKey});
  final String uri;
  final String manualKey;

  @override
  Widget build(BuildContext context) => AlertDialog(
    title: const Text('设置双重验证'),
    content: SingleChildScrollView(
      child: SizedBox(
        width: 320,
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            const SizedBox(
              width: 200,
              height: 200,
              child: Icon(Icons.qr_code, size: 96),
            ),
            ExpansionTile(
              title: const Text('手动配置'),
              children: [
                for (final value in [manualKey, uri])
                  ListTile(
                    title: SelectableText(
                      value,
                      style: const TextStyle(fontFamily: 'monospace'),
                    ),
                    trailing: IconButton(
                      tooltip: '复制',
                      icon: const Icon(Icons.copy),
                      onPressed: () =>
                          Clipboard.setData(ClipboardData(text: value)),
                    ),
                  ),
              ],
            ),
            const MfaChallengeView(),
          ],
        ),
      ),
    ),
  );
}

class ReauthDialog extends StatefulWidget {
  const ReauthDialog({
    super.key,
    required this.request,
    required this.actionScope,
    this.mfa = false,
  });
  final SecurityRequest request;
  final String actionScope;
  final bool mfa;

  @override
  State<ReauthDialog> createState() => _ReauthDialogState();
}

class _ReauthDialogState extends State<ReauthDialog> {
  String _password = '';
  String _code = '';
  String? _error;
  bool _busy = false;

  Future<void> _confirm() async {
    setState(() => _busy = true);
    try {
      final result = await widget.request('auth/verify_reauth', {
        'credential': _password,
        'action_scope': widget.actionScope,
        if (widget.mfa) 'mfa_code': _code,
      });
      if (mounted) Navigator.pop(context, result['reauth_token']);
    } catch (error) {
      if (mounted) {
        setState(() {
          _error = error.toString();
          _busy = false;
        });
      }
    }
  }

  @override
  Widget build(BuildContext context) => AlertDialog(
    title: const Text('重新验证身份'),
    content: SizedBox(
      width: 440,
      child: Column(
        mainAxisSize: MainAxisSize.min,
        children: [
          TextField(
            obscureText: true,
            onChanged: (value) => _password = value,
            decoration: const InputDecoration(labelText: '密码'),
          ),
          if (widget.mfa)
            TextField(
              onChanged: (value) => _code = value,
              decoration: const InputDecoration(labelText: '验证码或恢复码'),
            ),
          if (_error != null) Text(_error!),
        ],
      ),
    ),
    actions: [
      FilledButton(onPressed: _busy ? null : _confirm, child: const Text('确认')),
    ],
  );
}

class DeviceSessionsSection extends StatelessWidget {
  const DeviceSessionsSection({
    super.key,
    required this.devices,
    required this.onRevoke,
  });
  final List<Map<String, dynamic>> devices;
  final ValueChanged<String> onRevoke;

  @override
  Widget build(BuildContext context) => SingleChildScrollView(
    scrollDirection: Axis.horizontal,
    child: DataTable(
      columns: const [
        DataColumn(label: Text('设备')),
        DataColumn(label: Text('系统')),
        DataColumn(label: Text('最近活动')),
        DataColumn(label: Text('操作')),
      ],
      rows: devices
          .map(
            (device) => DataRow(
              selected: device['is_current'] == true,
              cells: [
                DataCell(
                  Text(
                    device['is_current'] == true
                        ? "${device['device_name']} · 当前设备"
                        : "${device['device_name']}",
                  ),
                ),
                DataCell(Text("${device['os_name']}")),
                DataCell(Text("${device['last_active_at']}")),
                DataCell(
                  TextButton(
                    style: TextButton.styleFrom(
                      foregroundColor: AppPalette.of(context).danger,
                    ),
                    onPressed: () => onRevoke(device['id'] as String),
                    child: const Text('撤销'),
                  ),
                ),
              ],
            ),
          )
          .toList(),
    ),
  );
}
