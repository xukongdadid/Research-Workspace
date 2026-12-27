import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import 'app_feedback.dart';
import 'design_tokens.dart';
import 'models.dart';
import 'workbench_components.dart';

const kAppDisplayName = '科研工作站';
const kReleaseName = 'opentest-V0.1';

class VersionBaselineCard extends StatelessWidget {
  const VersionBaselineCard({super.key, this.baseline = const {}});

  final JsonMap baseline;

  static final _version = RegExp(r'^[0-9]+\.[0-9]+\.[0-9]+$');
  static final _build = RegExp(r'^[0-9]+\.[0-9]+\.[0-9]+\+[0-9]+$');

  String _value(String key, RegExp pattern, String fallback) {
    final value = baseline[key];
    return value is String &&
            value.length <= 24 &&
            pattern.stringMatch(value) == value
        ? value
        : fallback;
  }

  @override
  Widget build(BuildContext context) {
    final mismatch = baseline['version_consistent'] == false;
    final channel = baseline['channel'];
    final fields = <String, String>{
      '应用版本': _value('app_version', _version, '0.1.0'),
      '构建号': _value('build_number', _build, '0.1.0+1'),
      '数据库架构版本': _value('schema_version', _version, mismatch ? '未知' : '1.20.0'),
      '更新通道':
          const [
            'open-source',
            'internal-pilot',
            'stable',
            'beta',
          ].contains(channel)
          ? channel as String
          : 'open-source',
      '最低可升级版本': _value('min_upgrade_version', _version, '0.1.0'),
    };
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(AppSpace.lg),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Text(
              '关于与版本',
              style: AppText.section.copyWith(
                color: AppPalette.of(context).ink,
              ),
            ),
            const SizedBox(height: AppSpace.md),
            for (final field in fields.entries)
              Padding(
                padding: const EdgeInsets.symmetric(vertical: AppSpace.xs),
                child: Row(
                  children: [
                    Expanded(child: Text(field.key)),
                    const SizedBox(width: AppSpace.sm),
                    Expanded(child: Text(field.value, style: AppText.numeric)),
                  ],
                ),
              ),
            if (mismatch)
              const AppBanner('版本基线不一致，建议联系管理员检查或备份后重试', tone: AppTone.danger),
            Align(
              alignment: Alignment.centerLeft,
              child: TextButton(
                onPressed: () async {
                  await Clipboard.setData(
                    ClipboardData(
                      text: fields.entries
                          .map((entry) => '${entry.key}：${entry.value}')
                          .join('\n'),
                    ),
                  );
                  if (context.mounted) showAppToast(context, '版本信息已复制');
                },
                child: const Text('复制版本信息'),
              ),
            ),
          ],
        ),
      ),
    );
  }
}
