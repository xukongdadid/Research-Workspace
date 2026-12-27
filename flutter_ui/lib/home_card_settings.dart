import 'package:flutter/material.dart';
import 'models.dart';

class HomeCardSettingsDialog extends StatefulWidget {
  const HomeCardSettingsDialog({
    super.key,
    required this.keys,
    required this.onSave,
  });
  final List<String> keys;
  final Future<void> Function(List<String>) onSave;
  @override
  State<HomeCardSettingsDialog> createState() => _HomeCardSettingsDialogState();
}

class _HomeCardSettingsDialogState extends State<HomeCardSettingsDialog> {
  late final Set<String> _selected = widget.keys.toSet();
  bool _busy = false;
  String? _error;
  Future<void> _save() async {
    if (_busy) return;
    setState(() {
      _busy = true;
      _error = null;
    });
    try {
      await widget.onSave(_selected.toList());
      if (!mounted) return;
      setState(() => _busy = false);
      Navigator.pop(context);
    } catch (_) {
      if (mounted) {
        setState(() {
          _error = '保存失败，已保留本次选择，请重试。';
          _busy = false;
        });
      }
    }
  }

  @override
  Widget build(BuildContext context) => PopScope(
    canPop: !_busy,
    child: AlertDialog(
      title: const Text('首页卡片'),
      content: SizedBox(
        width: 480,
        child: SingleChildScrollView(
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              const Text('选择首页显示的内容，隐藏卡片不会删除数据。'),
              const SizedBox(height: 16),
              for (final entry in homeCardLabels.entries)
                CheckboxListTile(
                  contentPadding: EdgeInsets.zero,
                  title: Text(entry.value),
                  value: _selected.contains(entry.key),
                  onChanged: _busy
                      ? null
                      : (v) => setState(() {
                          if (v == true) {
                            _selected.add(entry.key);
                          } else {
                            _selected.remove(entry.key);
                          }
                        }),
                ),
              if (_error != null)
                Text(
                  _error!,
                  style: TextStyle(color: Theme.of(context).colorScheme.error),
                ),
            ],
          ),
        ),
      ),
      actions: [
        TextButton(
          onPressed: _busy
              ? null
              : () => setState(() => _selected.addAll(homeCardLabels.keys)),
          child: const Text('全部显示'),
        ),
        TextButton(
          onPressed: _busy ? null : () => Navigator.pop(context),
          child: const Text('取消'),
        ),
        FilledButton(
          onPressed: _busy ? null : _save,
          child: Text(_busy ? '保存中…' : '保存'),
        ),
      ],
    ),
  );
}
