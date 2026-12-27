import 'package:flutter/material.dart';

import 'design_tokens.dart';

enum AppTone {
  neutral,
  info,
  accent,
  warning,
  success,
  danger;

  (Color, Color, IconData) resolve(AppPalette palette) => switch (this) {
    neutral => (palette.muted, palette.surfaceAlt, Icons.info_outline),
    info => (palette.info, palette.infoSoft, Icons.info_outline),
    accent => (palette.accentOnSoft, palette.accentSoft, Icons.star_outline),
    warning => (palette.warning, palette.warningSoft, Icons.warning_amber),
    success => (
      palette.success,
      palette.successSoft,
      Icons.check_circle_outline,
    ),
    danger => (palette.danger, palette.dangerSoft, Icons.error_outline),
  };
}

enum _PrivateBadgeStyle { solid, outlined }

class AppBadge extends StatelessWidget {
  const AppBadge(
    this.label, {
    super.key,
    this.tone = AppTone.neutral,
    this.icon,
  }) : _privateStyle = null;

  const AppBadge._private(this.label, this._privateStyle, {super.key})
    : tone = AppTone.neutral,
      icon = Icons.lock_outline;

  final String label;
  final AppTone tone;
  final IconData? icon;
  final _PrivateBadgeStyle? _privateStyle;

  static const machineTranslation = AppBadge(
    '机器译文',
    tone: AppTone.info,
    icon: Icons.translate,
  );
  static const ocr = AppBadge(
    'OCR',
    tone: AppTone.warning,
    icon: Icons.document_scanner_outlined,
  );
  static const aiGenerated = AppBadge(
    'AI 生成',
    tone: AppTone.accent,
    icon: Icons.auto_awesome,
  );
  static const manuallyEdited = AppBadge(
    '人工修订',
    tone: AppTone.warning,
    icon: Icons.edit_outlined,
  );

  @override
  Widget build(BuildContext context) {
    final palette = AppPalette.of(context);
    final (toneColor, toneBackground, defaultIcon) = tone.resolve(palette);
    final (color, background, border) = switch (_privateStyle) {
      _PrivateBadgeStyle.solid => (
        palette.dark ? palette.canvas : Colors.white,
        palette.ink,
        null,
      ),
      _PrivateBadgeStyle.outlined => (
        palette.muted,
        Colors.transparent,
        Border.all(color: palette.border),
      ),
      null => (toneColor, toneBackground, null),
    };
    return DecoratedBox(
      decoration: BoxDecoration(
        color: background,
        border: border,
        borderRadius: BorderRadius.circular(AppRadius.tag),
      ),
      child: Padding(
        padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 4),
        child: Wrap(
          spacing: 6,
          crossAxisAlignment: WrapCrossAlignment.center,
          children: [
            Icon(icon ?? defaultIcon, size: 16, color: color),
            Text(label, style: AppText.caption.copyWith(color: color)),
          ],
        ),
      ),
    );
  }
}

class ConfidentialityBadge extends AppBadge {
  const ConfidentialityBadge.internal({Key? key})
    : super._private('内部', _PrivateBadgeStyle.outlined, key: key);

  const ConfidentialityBadge.restricted({Key? key})
    : super('受限', key: key, tone: AppTone.warning, icon: Icons.lock_outline);

  const ConfidentialityBadge.confidential({Key? key})
    : super('机密', key: key, tone: AppTone.danger, icon: Icons.lock);
}

class VisibilityLevelBadge extends AppBadge {
  const VisibilityLevelBadge.lifePrivate({Key? key})
    : super._private('仅本人', _PrivateBadgeStyle.solid, key: key);
  const VisibilityLevelBadge.researchPrivate({Key? key})
    : super._private('私人', _PrivateBadgeStyle.outlined, key: key);
  const VisibilityLevelBadge.projectCollaboration({Key? key})
    : super('项目协作', key: key, tone: AppTone.accent, icon: Icons.group_outlined);
  const VisibilityLevelBadge.advisorReading({Key? key})
    : super(
        '导师可见',
        key: key,
        tone: AppTone.info,
        icon: Icons.visibility_outlined,
      );
  const VisibilityLevelBadge.submissionCandidate({Key? key})
    : super('待审核', key: key, tone: AppTone.warning);
  const VisibilityLevelBadge.archived({Key? key})
    : super(
        '已归档 · 只读',
        key: key,
        tone: AppTone.success,
        icon: Icons.archive_outlined,
      );
}

class AppStatusChip extends AppBadge {
  const AppStatusChip(super.label, {super.key, super.tone, super.icon});
}

class AppBanner extends StatelessWidget {
  const AppBanner(
    this.message, {
    super.key,
    this.tone = AppTone.info,
    this.action,
  });

  final String message;
  final AppTone tone;
  final Widget? action;

  @override
  Widget build(BuildContext context) {
    final (color, background, icon) = tone.resolve(AppPalette.of(context));
    return Container(
      constraints: const BoxConstraints(minHeight: 40),
      decoration: BoxDecoration(
        color: background,
        border: Border(left: BorderSide(color: color, width: 3)),
      ),
      padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
      child: Row(
        children: [
          Icon(icon, color: color, size: 20),
          const SizedBox(width: 8),
          Expanded(
            child: Wrap(
              alignment: WrapAlignment.spaceBetween,
              crossAxisAlignment: WrapCrossAlignment.center,
              spacing: 8,
              children: [
                Text(message, style: AppText.body.copyWith(color: color)),
                if (action != null) action!,
              ],
            ),
          ),
        ],
      ),
    );
  }
}

class AppStateView extends StatelessWidget {
  const AppStateView._(this.message, this.icon, this.tone, {super.key});
  const AppStateView.empty({Key? key, String message = '暂无内容'})
    : this._(message, Icons.inbox_outlined, AppTone.neutral, key: key);
  const AppStateView.forbidden({Key? key})
    : this._('无权访问此内容或内容不存在', Icons.lock_outline, AppTone.neutral, key: key);
  const AppStateView.offline({Key? key, String message = '当前离线'})
    : this._(message, Icons.cloud_off_outlined, AppTone.warning, key: key);
  const AppStateView.error({Key? key, String message = '加载失败，请重试'})
    : this._(message, Icons.error_outline, AppTone.danger, key: key);

  final String message;
  final IconData icon;
  final AppTone tone;

  @override
  Widget build(BuildContext context) {
    final palette = AppPalette.of(context);
    final (color, _, _) = tone.resolve(palette);
    return Padding(
      padding: const EdgeInsets.all(AppSpace.lg),
      child: Column(
        mainAxisSize: MainAxisSize.min,
        children: [
          Icon(icon, color: color),
          const SizedBox(height: AppSpace.sm),
          Text(
            message,
            textAlign: TextAlign.center,
            style: AppText.body.copyWith(color: palette.ink),
          ),
        ],
      ),
    );
  }
}

class AppConfirmDialog extends StatelessWidget {
  const AppConfirmDialog({
    super.key,
    required this.title,
    required this.message,
    this.confirmLabel = '确认',
    this.danger = false,
  });

  final String title, message, confirmLabel;
  final bool danger;

  static Future<bool> show(
    BuildContext context, {
    required String title,
    required String message,
    String confirmLabel = '确认',
    bool danger = false,
  }) async =>
      await showDialog<bool>(
        context: context,
        builder: (_) => AppConfirmDialog(
          title: title,
          message: message,
          confirmLabel: confirmLabel,
          danger: danger,
        ),
      ) ??
      false;

  @override
  Widget build(BuildContext context) {
    final palette = AppPalette.of(context);
    return AlertDialog(
      icon: Icon(danger ? Icons.warning_amber : Icons.help_outline),
      title: Text(title),
      content: Text(message),
      actions: [
        TextButton(
          onPressed: () => Navigator.pop(context, false),
          child: const Text('取消'),
        ),
        FilledButton(
          style: danger
              ? FilledButton.styleFrom(
                  backgroundColor: palette.dangerSoft,
                  foregroundColor: palette.danger,
                )
              : null,
          onPressed: () => Navigator.pop(context, true),
          child: Text(confirmLabel),
        ),
      ],
    );
  }
}

class AppCheckList extends StatelessWidget {
  const AppCheckList({
    super.key,
    required this.items,
    required this.status,
    this.onFix,
    this.onException,
    this.onConfirm,
  });

  final List<Map<String, dynamic>> items;
  final String status;
  final ValueChanged<Map<String, dynamic>>? onFix, onException, onConfirm;

  static const labels = {
    'passed': '通过',
    'failed': '失败',
    'needs_confirm': '待确认',
    'checking': '检查中',
    'exception': '已登记例外',
  };

  @override
  Widget build(BuildContext context) => Column(
    crossAxisAlignment: CrossAxisAlignment.start,
    children: [
      Text('检查结果 · ${labels[status] ?? status}（${items.length} 项）'),
      for (final item in items)
        ExpansionTile(
          key: ValueKey(item['rule_code']),
          leading: Icon(switch (item['status']) {
            'passed' => Icons.check_circle,
            'failed' => Icons.cancel,
            'needs_confirm' => Icons.warning_amber,
            'checking' => Icons.hourglass_empty,
            _ => Icons.info,
          }),
          title: Text('${item['rule_title']}'),
          subtitle: Text(labels[item['status']] ?? ''),
          children: [
            Text('${item['detail_text'] ?? ''}'),
            if (item['exception_reason'] != null)
              Text('${item['exception_reason']}'),
            Wrap(
              children: [
                if (onFix != null && item['target_entity_id'] != null)
                  TextButton(
                    onPressed: () => onFix!(item),
                    child: const Text('去修复'),
                  ),
                if (onConfirm != null && item['status'] == 'needs_confirm')
                  TextButton(
                    onPressed: () => onConfirm!(item),
                    child: const Text('确认'),
                  ),
                if (onException != null &&
                    const {
                      'failed',
                      'needs_confirm',
                    }.contains(item['status']) &&
                    !const {
                      'R2',
                      'R4',
                      'R7',
                      'R8',
                    }.contains('${item['rule_code']}'.split('_').first))
                  TextButton(
                    onPressed: () => onException!(item),
                    child: const Text('登记例外'),
                  ),
              ],
            ),
          ],
        ),
    ],
  );
}
