import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

({String summary, String? detail}) formatFriendlyError(Object error) {
  final raw = error.toString();
  final input = RegExp(
    r'(?:ValidationError|ValueError):\s*(.*)',
  ).firstMatch(raw);
  final status = RegExp(
    r'(?:HTTP(?:/\d(?:\.\d)?)?\s*|status(?: code)?[:=]?\s*)([45]\d{2})',
    caseSensitive: false,
  ).firstMatch(raw)?.group(1);
  final (title, reason, next) = switch (raw) {
    _ when input != null => (
      '输入校验失败',
      input.group(1)!.trim().isEmpty ? '输入内容不符合要求。' : input.group(1)!.trim(),
      '请检查输入内容后重试。',
    ),
    _ when raw.contains('TimeoutException') => (
      '请求超时',
      '服务未在预期时间内响应。',
      '请检查本地服务或网络设置后重试。',
    ),
    _ when raw.contains('SocketException') => (
      '无法连接服务',
      '本地服务或网络连接可能已中断。',
      '请检查本地服务或网络设置后重试。',
    ),
    _ when status != null => (
      '服务请求失败',
      status.startsWith('5') ? '服务暂时无法处理请求。' : '服务拒绝了请求，权限或请求内容可能有误。',
      status.startsWith('5') ? '请检查服务状态后重试。' : '请检查权限和输入内容后重试。',
    ),
    _ => ('操作失败', '处理过程中发生了意外错误。', '请重试，若问题持续，可复制诊断信息以便排查。'),
  };
  return (summary: '$title\n$reason\n$next', detail: raw.isEmpty ? null : raw);
}

final _activeToasts = Expando<VoidCallback>();

void showAppToast(
  BuildContext context,
  String message, {
  bool isError = false,
  VoidCallback? onUndo,
  String undoLabel = '撤销',
  Duration? duration,
  String? detail,
}) {
  if (!context.mounted) return;
  final overlay = Overlay.maybeOf(context, rootOverlay: true);
  if (overlay == null) return;
  _activeToasts[overlay]?.call();
  final colors = Theme.of(context).colorScheme;
  final padding = MediaQuery.paddingOf(context);
  final width = (MediaQuery.sizeOf(context).width - 32).clamp(0.0, 360.0);
  late final OverlayEntry entry;
  Timer? timer;
  var expanded = false;
  void dismiss() {
    timer?.cancel();
    _activeToasts[overlay] = null;
    entry.remove();
    entry.dispose();
  }

  entry = OverlayEntry(
    builder: (_) => Positioned(
      top: padding.top + 16,
      right: 16,
      child: ConstrainedBox(
        constraints: BoxConstraints(maxWidth: width.toDouble()),
        child: Material(
          key: const Key('app-toast'),
          color: colors.surfaceContainerHigh,
          elevation: 4,
          shape: RoundedRectangleBorder(
            borderRadius: BorderRadius.circular(18),
            side: BorderSide(color: colors.outlineVariant),
          ),
          child: Padding(
            padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 6),
            child: Row(
              mainAxisSize: MainAxisSize.min,
              children: [
                Flexible(
                  child: ConstrainedBox(
                    constraints: const BoxConstraints(maxHeight: 280),
                    child: SingleChildScrollView(
                      child: StatefulBuilder(
                        builder: (context, setState) => Column(
                          mainAxisSize: MainAxisSize.min,
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: [
                            Semantics(
                              liveRegion: true,
                              child: Text(
                                message,
                                style: TextStyle(
                                  color: isError
                                      ? colors.error
                                      : colors.onSurface,
                                ),
                              ),
                            ),
                            if (detail != null)
                              TextButton(
                                onPressed: () =>
                                    setState(() => expanded = !expanded),
                                child: Text(expanded ? '收起详情' : '查看详情'),
                              ),
                            if (detail != null && expanded) ...[
                              SelectableText(detail),
                              TextButton(
                                onPressed: () => Clipboard.setData(
                                  ClipboardData(text: detail),
                                ),
                                child: const Text('复制诊断信息'),
                              ),
                            ],
                          ],
                        ),
                      ),
                    ),
                  ),
                ),
                if (isError)
                  IconButton(
                    onPressed: dismiss,
                    tooltip: '关闭',
                    icon: const Icon(Icons.close),
                  ),
                if (onUndo != null)
                  TextButton(
                    onPressed: () {
                      dismiss();
                      if (context.mounted) onUndo();
                    },
                    child: Text(undoLabel),
                  ),
              ],
            ),
          ),
        ),
      ),
    ),
  );
  _activeToasts[overlay] = dismiss;
  overlay.insert(entry);
  if (!isError) {
    timer = Timer(
      duration ?? Duration(seconds: onUndo == null ? 2 : 5),
      dismiss,
    );
  }
}
