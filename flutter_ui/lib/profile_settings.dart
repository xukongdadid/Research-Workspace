import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import 'app.dart';
import 'version_baseline_card.dart';
import 'models.dart';
import 'full_bridge_client.dart';

String archiveLabel(JsonMap storage) => switch (storage['kind']) {
  'formal' => '正式',
  'test' => '测试',
  'demo' => '演示',
  _ => '未识别',
};

Future<void> updateArchiveWindowTitle(JsonMap session) async {
  final storage = jsonMap(session['storage']);
  try {
    await const MethodChannel('youth_research/window').invokeMethod<void>(
      'setTitle',
      '$kAppDisplayName $kReleaseName — ${archiveLabel(storage)} · ${jsonText(storage['name'])}',
    );
  } on MissingPluginException {
    // Widget tests and non-Windows platforms still show the in-app banner.
  } on PlatformException {
    // The persistent in-app marker remains available if the OS rejects a title.
  }
}

class ArchiveBanner extends StatelessWidget {
  const ArchiveBanner({super.key, required this.session});
  final JsonMap session;

  @override
  Widget build(BuildContext context) {
    final storage = jsonMap(session['storage']);
    final formal = storage['kind'] == 'formal';
    final palette = AppPalette.of(context);
    return Material(
      key: const Key('archive-banner'),
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(AppRadius.control),
        side: BorderSide(color: palette.line),
      ),
      clipBehavior: Clip.antiAlias,
      color: palette.surfaceAlt,
      child: InkWell(
        onTap: () => showDialog<void>(
          context: context,
          builder: (c) => AlertDialog(
            title: Text(
              '${archiveLabel(storage)} · ${jsonText(storage['name'], '存档状态待确认')}',
            ),
            content: SizedBox(
              width: 560,
              child: SingleChildScrollView(
                child: Column(
                  mainAxisSize: MainAxisSize.min,
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(
                      jsonText(
                        jsonMap(session['user'])['display_name'],
                        '本地用户',
                      ),
                    ),
                    SelectableText(jsonText(storage['data_dir'], '尚未连接数据目录')),
                    const SizedBox(height: 16),
                    Text(
                      session['source'] == 'external_override'
                          ? '当前使用外部指定目录，仅限本次启动。请正常启动软件后管理存档。'
                          : '切换和新建请前往“设置与偏好 → 本地存档”。正式、测试存档不共享记录和翻译密钥。',
                    ),
                    if (!formal)
                      const Padding(
                        padding: EdgeInsets.only(top: 12),
                        child: Text('当前不是正式存档。正常启动软件会回到正式存档。'),
                      ),
                  ],
                ),
              ),
            ),
            actions: [
              TextButton(
                onPressed: () => Navigator.pop(c),
                child: const Text('关闭'),
              ),
            ],
          ),
        ),
        child: Padding(
          padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 6),
          child: Row(
            children: [
              Icon(
                formal ? Icons.verified_user_outlined : Icons.science_outlined,
                size: 16,
                color: formal ? palette.success : palette.muted,
              ),
              const SizedBox(width: 8),
              Expanded(
                child: Text(
                  '${archiveLabel(storage)} · ${jsonText(storage['name'], '正在连接')}',
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                  style: TextStyle(
                    fontSize: 13,
                    fontWeight: FontWeight.w600,
                    color: palette.ink,
                  ),
                ),
              ),
              const SizedBox(width: 8),
              Icon(
                Icons.info_outline,
                color: palette.muted,
                size: 15,
                semanticLabel: '查看存档位置',
              ),
            ],
          ),
        ),
      ),
    );
  }
}

class PersonalInfoDialog extends StatefulWidget {
  const PersonalInfoDialog({
    super.key,
    required this.user,
    required this.bridge,
  });
  final JsonMap user;
  final FullBridgeClient bridge;
  @override
  State<PersonalInfoDialog> createState() => _PersonalInfoDialogState();
}

class _PersonalInfoDialogState extends State<PersonalInfoDialog> {
  static const fields = {
    'display_name': ('姓名或昵称', 60),
    'institution': ('学校 / 单位', 120),
    'degree_stage': ('学习 / 职业阶段', 60),
    'research_direction': ('研究方向', 240),
    'bio': ('个人简介', 1000),
  };
  final form = GlobalKey<FormState>();
  late final controllers = {
    for (final key in fields.keys)
      key: TextEditingController(text: jsonText(widget.user[key])),
  };
  bool busy = false;
  String? error;
  @override
  void dispose() {
    for (final controller in controllers.values) {
      controller.dispose();
    }
    super.dispose();
  }

  Future<void> save() async {
    if (busy || !form.currentState!.validate()) return;
    setState(() {
      busy = true;
      error = null;
    });
    try {
      final result = await widget.bridge.request('user_profile/save', {
        for (final entry in controllers.entries)
          entry.key: entry.value.text.trim(),
      });
      if (mounted) Navigator.pop(context, result);
    } catch (e) {
      if (mounted) {
        setState(() {
          busy = false;
          error = '保存失败，填写内容已保留：$e';
        });
      }
    }
  }

  @override
  Widget build(BuildContext context) => PopScope(
    canPop: !busy,
    child: AlertDialog(
      title: const Text('编辑个人信息'),
      content: SizedBox(
        width: 520,
        child: SingleChildScrollView(
          child: Form(
            key: form,
            child: Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  '资料仅保存在当前存档；修改昵称不会改变已有记录的归属。',
                  style: TextStyle(color: AppPalette.of(context).muted),
                ),
                const SizedBox(height: 16),
                for (final entry in fields.entries)
                  Padding(
                    padding: const EdgeInsets.only(bottom: 14),
                    child: TextFormField(
                      key: Key('personal-${entry.key}'),
                      controller: controllers[entry.key],
                      enabled: !busy,
                      maxLength: entry.value.$2,
                      maxLines: entry.key == 'bio' ? 3 : 1,
                      decoration: InputDecoration(
                        labelText: entry.value.$1,
                        border: const OutlineInputBorder(),
                        counterText: '',
                      ),
                      validator: (v) =>
                          entry.key == 'display_name' &&
                              (v ?? '').trim().isEmpty
                          ? '请填写姓名或昵称'
                          : null,
                    ),
                  ),
                if (error != null)
                  Text(
                    error!,
                    style: TextStyle(color: AppPalette.of(context).danger),
                  ),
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
        FilledButton(
          onPressed: busy ? null : save,
          child: Text(busy ? '保存中…' : '保存'),
        ),
      ],
    ),
  );
}

class ArchiveSettingsCard extends StatefulWidget {
  const ArchiveSettingsCard({
    super.key,
    required this.session,
    required this.bridge,
    required this.onSwitch,
    required this.onEditUser,
  });
  final JsonMap session;
  final FullBridgeClient bridge;
  final Future<void> Function(JsonMap) onSwitch;
  final VoidCallback onEditUser;
  @override
  State<ArchiveSettingsCard> createState() => _ArchiveSettingsCardState();
}

class _ArchiveSettingsCardState extends State<ArchiveSettingsCard> {
  List<JsonMap> items = [];
  bool busy = false;
  String? message;
  @override
  void initState() {
    super.initState();
    load();
  }

  Future<void> load() async {
    try {
      final result = await widget.bridge.request('profiles/list');
      if (mounted) setState(() => items = jsonMaps(result['items']));
    } catch (e) {
      if (mounted) setState(() => message = '读取存档失败：$e');
    }
  }

  Future<void> run(Future<void> Function() action) async {
    if (busy) return;
    setState(() {
      busy = true;
      message = null;
    });
    try {
      await action();
    } catch (e) {
      if (mounted) setState(() => message = '$e');
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  Future<void> create() async {
    final values = await showDialog<JsonMap>(
      context: context,
      barrierDismissible: false,
      builder: (_) => const _CreateArchiveDialog(),
    );
    if (values == null) return;
    await run(() async {
      await widget.bridge.request('profiles/create', values);
      await load();
      if (mounted) setState(() => message = '空白存档已创建。点击“切换”后进入，不会自动复制现有内容。');
    });
  }

  Future<void> importArchive() async {
    await run(() async {
      final result = await widget.bridge.request('choose_path', {
        'directory': true,
      });
      if (jsonText(result['path']).isEmpty) return;
      await widget.bridge.request('profiles/import', {'path': result['path']});
      await load();
    });
  }

  Future<void> backup() async {
    await run(() async {
      final result = await widget.bridge.request('profiles/backup', {
        'confirmed': true,
      });
      if (mounted) setState(() => message = '备份已创建（不含翻译密钥）：${result['path']}');
    });
  }

  @override
  Widget build(BuildContext context) {
    final storage = jsonMap(widget.session['storage']);
    final user = jsonMap(widget.session['user']);
    final manage = widget.session['can_manage'] == true;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        _panel('个人信息', [
          Text(
            jsonText(user['display_name'], '本地用户'),
            style: const TextStyle(fontSize: 19, fontWeight: FontWeight.w700),
          ),
          const SizedBox(height: 6),
          Text(
            [
              user['institution'],
              user['degree_stage'],
              user['research_direction'],
            ].map((v) => jsonText(v)).where((v) => v.isNotEmpty).join(' · '),
            style: TextStyle(fontSize: 15, color: AppPalette.of(context).muted),
          ),
          const SizedBox(height: 12),
          Align(
            alignment: Alignment.centerLeft,
            child: OutlinedButton.icon(
              onPressed: busy ? null : widget.onEditUser,
              icon: const Icon(Icons.person_outline),
              label: const Text('编辑个人信息'),
            ),
          ),
        ]),
        const SizedBox(height: 16),
        _panel('本地存档', [
          Text(
            '当前：${archiveLabel(storage)} · ${jsonText(storage['name'], '未识别存档')}',
            style: const TextStyle(fontSize: 17, fontWeight: FontWeight.w700),
          ),
          const SizedBox(height: 8),
          SelectableText(
            jsonText(storage['data_dir'], '尚未读取位置'),
            style: TextStyle(fontSize: 14, color: AppPalette.of(context).muted),
          ),
          const SizedBox(height: 10),
          const Text(
            '正式与测试数据独立保存。测试存档不启动系统提醒，正常重启回到正式存档。',
            style: TextStyle(fontSize: 15),
          ),
          if (!manage)
            const Padding(
              padding: EdgeInsets.only(top: 8),
              child: Text('外部指定目录：为防止测试触及正式数据，此次启动不提供存档切换。'),
            ),
          const SizedBox(height: 14),
          Wrap(
            spacing: 10,
            runSpacing: 10,
            children: [
              FilledButton.icon(
                onPressed: busy || !manage ? null : create,
                icon: const Icon(Icons.add),
                label: const Text('新建存档'),
              ),
              OutlinedButton.icon(
                onPressed: busy || !manage ? null : importArchive,
                icon: const Icon(Icons.folder_open),
                label: const Text('打开已有存档'),
              ),
              OutlinedButton.icon(
                onPressed: busy ? null : backup,
                icon: const Icon(Icons.backup_outlined),
                label: const Text('备份当前存档'),
              ),
              IconButton(
                onPressed: busy ? null : load,
                icon: const Icon(Icons.refresh),
                tooltip: '刷新存档',
              ),
            ],
          ),
          const SizedBox(height: 12),
          for (final item in items)
            ListTile(
              contentPadding: EdgeInsets.zero,
              leading: Icon(
                item['kind'] == 'formal'
                    ? Icons.verified_user_outlined
                    : Icons.science_outlined,
                color: item['kind'] == 'formal'
                    ? AppPalette.of(context).success
                    : AppPalette.of(context).warning,
              ),
              title: Text(
                '${archiveLabel(item)} · ${item['name']}',
                maxLines: 2,
                overflow: TextOverflow.ellipsis,
              ),
              subtitle: item['available'] == false
                  ? const Text('目录或标识异常，无法打开')
                  : null,
              trailing: item['profile_id'] == storage['profile_id']
                  ? const Text('当前')
                  : TextButton(
                      onPressed: busy || !manage || item['available'] == false
                          ? null
                          : () => run(() => widget.onSwitch(item)),
                      child: const Text('切换'),
                    ),
            ),
          if (busy) const LinearProgressIndicator(),
          if (message != null)
            Padding(
              padding: const EdgeInsets.only(top: 12),
              child: SelectableText(message!),
            ),
        ]),
      ],
    );
  }

  Widget _panel(String title, List<Widget> children) => Container(
    padding: const EdgeInsets.all(22),
    decoration: BoxDecoration(
      color: AppPalette.of(context).surface,
      border: Border.all(color: AppPalette.of(context).line),
      borderRadius: BorderRadius.circular(16),
    ),
    child: Material(
      color: Colors.transparent,
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            title,
            style: TextStyle(
              fontSize: 19,
              fontWeight: FontWeight.w700,
              color: AppPalette.of(context).ink,
            ),
          ),
          const SizedBox(height: 14),
          ...children,
        ],
      ),
    ),
  );
}

class _CreateArchiveDialog extends StatefulWidget {
  const _CreateArchiveDialog();
  @override
  State<_CreateArchiveDialog> createState() => _CreateArchiveDialogState();
}

class _CreateArchiveDialogState extends State<_CreateArchiveDialog> {
  final name = TextEditingController();
  final form = GlobalKey<FormState>();
  String kind = 'test';
  @override
  void dispose() {
    name.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => AlertDialog(
    title: const Text('新建空白存档'),
    content: SizedBox(
      width: 430,
      child: SingleChildScrollView(
        child: Form(
          key: form,
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              TextFormField(
                key: const Key('archive-name'),
                controller: name,
                maxLength: 60,
                decoration: const InputDecoration(
                  labelText: '存档名称',
                  border: OutlineInputBorder(),
                ),
                validator: (v) => (v ?? '').trim().isEmpty ? '请输入存档名称' : null,
              ),
              const SizedBox(height: 14),
              DropdownButtonFormField<String>(
                initialValue: kind,
                decoration: const InputDecoration(labelText: '存档类型'),
                items: const [
                  DropdownMenuItem(value: 'test', child: Text('测试 · 验收与试用')),
                  DropdownMenuItem(value: 'formal', child: Text('正式 · 日常工作')),
                ],
                onChanged: (v) => setState(() => kind = v!),
              ),
              const SizedBox(height: 16),
              const Text('只初始化必要的系统字典，不复制当前存档的记录、个人资料或 API 密钥。'),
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
          if (form.currentState!.validate()) {
            Navigator.pop(context, {'name': name.text.trim(), 'kind': kind});
          }
        },
        child: const Text('创建'),
      ),
    ],
  );
}
