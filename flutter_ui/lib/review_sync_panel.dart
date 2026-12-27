import 'dart:async';
import 'package:flutter/material.dart';
import 'app.dart';
import 'daily_review_page.dart' show reviewDateKey, reviewStatusLabel;
import 'full_bridge_client.dart';
import 'models.dart';

/// Reads the canonical review record; never copies notes into module data.
class ReviewSyncPanel extends StatefulWidget {
  const ReviewSyncPanel({
    super.key,
    required this.bridge,
    required this.module,
    required this.onOpenReview,
    this.projectId,
    this.revision = 0,
    this.locked = false,
  });
  final FullBridgeClient bridge;
  final String module;
  final String? projectId;
  final int revision;
  final bool locked;
  final ValueChanged<String> onOpenReview;
  @override
  State<ReviewSyncPanel> createState() => _ReviewSyncPanelState();
}

class _ReviewSyncPanelState extends State<ReviewSyncPanel> {
  bool _expanded = false;
  List<JsonMap> _items = [];
  String? _error;
  bool _loading = true;
  int _request = 0;
  String get _title => switch (widget.module) {
    'research' => '科研复盘',
    'finance' => '记账复盘',
    _ => '计划完成情况复盘',
  };
  @override
  void initState() {
    super.initState();
    unawaited(_load());
  }

  @override
  void didUpdateWidget(covariant ReviewSyncPanel old) {
    super.didUpdateWidget(old);
    if (old.locked != widget.locked ||
        old.projectId != widget.projectId ||
        old.module != widget.module ||
        old.revision != widget.revision) {
      unawaited(_load());
    }
  }

  Future<void> _load() async {
    final request = ++_request;
    if (widget.locked) {
      setState(() {
        _items = [];
        _error = null;
        _loading = false;
      });
      return;
    }
    setState(() {
      _loading = true;
      _error = null;
    });
    try {
      final response = await widget.bridge
          .request('daily_review_module_snapshot', {
            'module': widget.module,
            'limit': 20,
            if (widget.projectId != null && widget.projectId!.isNotEmpty)
              'project_id': widget.projectId,
          });
      if (mounted && request == _request) {
        setState(() => _items = jsonMaps(response['items']));
      }
    } catch (error) {
      if (mounted && request == _request) {
        setState(() {
          _items = [];
          _error = '$error';
        });
      }
    } finally {
      if (mounted && request == _request) setState(() => _loading = false);
    }
  }

  @override
  Widget build(BuildContext context) => Material(
    color: AppPalette.of(context).surface,
    shape: RoundedRectangleBorder(
      borderRadius: BorderRadius.circular(14),
      side: BorderSide(color: AppPalette.of(context).line),
    ),
    clipBehavior: Clip.antiAlias,
    child: ExpansionTile(
      key: ValueKey('review-sync-${widget.module}'),
      leading: Icon(
        widget.module == 'plan'
            ? Icons.repeat_rounded
            : Icons.edit_note_rounded,
        color: kAccent,
      ),
      dense: true,
      onExpansionChanged: (value) => setState(() => _expanded = value),
      title: Text(
        '今日复盘联动',
        style: TextStyle(
          fontSize: 16,
          color: AppPalette.of(context).ink,
          fontWeight: FontWeight.w600,
        ),
      ),
      subtitle: widget.locked
          ? const Text('生活域已锁定，请解锁后查看今日复盘联动')
          : !_expanded
          ? null
          : Text(
              _loading
                  ? '正在读取$_title…'
                  : _error != null
                  ? '复盘记录暂未读取成功'
                  : _items.isEmpty
                  ? '与每日复盘同步，暂无已保存内容'
                  : '${jsonText(_items.first['review_date'])} · ${jsonText(_items.first['content'])}',
              maxLines: 2,
              overflow: TextOverflow.ellipsis,
              style: TextStyle(
                fontSize: 14,
                color: AppPalette.of(context).muted,
              ),
            ),
      childrenPadding: const EdgeInsets.fromLTRB(18, 0, 18, 14),
      children: [
        if (_error != null)
          Text(_error!, style: const TextStyle(color: kCoral, fontSize: 14)),
        if (!widget.locked)
          for (final item in _items)
            ListTile(
              contentPadding: EdgeInsets.zero,
              title: Text(
                jsonText(item['content']),
                style: const TextStyle(fontSize: 15),
              ),
              subtitle: Text(
                '${jsonText(item['review_date'])} · ${reviewStatusLabel(item['status'])}',
                style: const TextStyle(fontSize: 13),
              ),
              trailing: const Icon(Icons.chevron_right, size: 20),
              onTap: () => widget.onOpenReview(jsonText(item['review_date'])),
            ),
        Row(
          mainAxisAlignment: MainAxisAlignment.end,
          children: [
            TextButton(
              onPressed: _loading ? null : _load,
              child: const Text('刷新'),
            ),
            const SizedBox(width: 8),
            TextButton.icon(
              onPressed: () =>
                  widget.onOpenReview(reviewDateKey(DateTime.now())),
              icon: const Icon(Icons.edit_note_rounded),
              label: const Text('打开每日复盘'),
            ),
          ],
        ),
      ],
    ),
  );
}
