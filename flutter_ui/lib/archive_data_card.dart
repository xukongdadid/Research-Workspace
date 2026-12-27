import 'app_feedback.dart';
import 'package:flutter/material.dart';
import 'full_bridge_client.dart';
import 'models.dart';

class ArchiveDataCard extends StatefulWidget {
  const ArchiveDataCard({
    super.key,
    required this.bridge,
    required this.onAssets,
    required this.onLiterature,
  });

  final FullBridgeClient bridge;
  final VoidCallback onAssets, onLiterature;

  @override
  State<ArchiveDataCard> createState() => _ArchiveDataCardState();
}

class _ArchiveDataCardState extends State<ArchiveDataCard> {
  bool busy = false;

  Future<void> run(bool export) async {
    setState(() => busy = true);
    try {
      final result = await widget.bridge.request(
        export
            ? 'workbench/data/export_portable_bundle'
            : 'workbench/data/health_check',
      );
      if (!mounted) return;
      final lines = <String>[];
      final actions = <Widget>[];
      if (export) {
        lines.addAll(['${result['path']}', '已排除 PDF、大型资产和私密密钥。']);
      } else {
        lines.addAll([
          result['ok'] == true ? '归档健康' : '归档存在问题',
          '数据库：${result['database_ok'] == true ? '正常' : '异常'}',
          '外键问题：${jsonMaps(result['foreign_key_issues']).length}',
          '孤立记录：${jsonMaps(result['orphan_records']).length}',
          ...?(result['database_errors'] as List?)?.map((error) => '$error'),
        ]);
        for (final (key, label, action) in [
          ('assets', '科研资产', widget.onAssets),
          ('literature_files', '文献库', widget.onLiterature),
        ]) {
          final scan = result[key] as Map;
          lines.add(
            '$label：共 ${scan['total']}，正常 ${scan['ok']}，'
            '缺失 ${scan['missing']}，已更改 ${scan['changed']}，无法读取 ${scan['unreadable']}',
          );
          final issues = jsonMaps(scan['issues']);
          for (final issue in issues) {
            lines.add('${issue['status']}：${issue['path'] ?? issue['id']}');
          }
          if (issues.isNotEmpty) {
            actions.add(
              TextButton(
                onPressed: () {
                  Navigator.of(context).pop();
                  action();
                },
                child: Text('前往$label'),
              ),
            );
          }
        }
      }
      await showDialog<void>(
        context: context,
        builder: (dialogContext) => AlertDialog(
          title: Text(export ? '便携同步包已导出' : '数据健康检查结果'),
          content: SingleChildScrollView(
            child: SelectableText(lines.join('\n')),
          ),
          actions: [
            ...actions,
            TextButton(
              onPressed: () => Navigator.pop(dialogContext),
              child: const Text('关闭'),
            ),
          ],
        ),
      );
    } catch (error) {
      if (mounted) {
        showAppToast(context, '$error', isError: true);
      }
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  @override
  Widget build(BuildContext context) => Card(
    child: ListTile(
      title: const Text('数据健康与便携同步'),
      subtitle: Wrap(
        children: [
          TextButton(
            onPressed: busy ? null : () => run(false),
            child: const Text('运行数据健康检查'),
          ),
          TextButton(
            onPressed: busy ? null : () => run(true),
            child: const Text('导出轻量便携同步包'),
          ),
        ],
      ),
    ),
  );
}
