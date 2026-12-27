import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:youth_research_flutter_ui/design_tokens.dart';
import 'package:youth_research_flutter_ui/full_app.dart';
import 'package:youth_research_flutter_ui/full_bridge_client.dart';
import 'package:youth_research_flutter_ui/models.dart';
import 'package:youth_research_flutter_ui/version_baseline_card.dart';
import 'package:youth_research_flutter_ui/workbench_components.dart';

class _SettingsBridge extends FullBridgeClient {
  bool baselineRequested = false;

  @override
  Future<JsonMap> request(String method, [JsonMap params = const {}]) async {
    if (method == 'version/baseline') {
      baselineRequested = true;
      return {'schema_version': '1.10.0', 'version_consistent': false};
    }
    return {};
  }
}

void main() {
  testWidgets('Settings loads the baseline from the bridge', (tester) async {
    await tester.binding.setSurfaceSize(const Size(1400, 950));
    addTearDown(() => tester.binding.setSurfaceSize(null));
    final bridge = _SettingsBridge();
    await tester.pumpWidget(MaterialApp(home: FullAppShell(bridge: bridge)));
    await tester.pumpAndSettle();
    await tester.tap(find.text('设置与偏好'));
    await tester.pumpAndSettle();
    expect(bridge.baselineRequested, isTrue);
    expect(find.byType(VersionBaselineCard), findsOneWidget);
    expect(find.text('1.10.0'), findsOneWidget);
    final banner = find.descendant(
      of: find.byType(VersionBaselineCard),
      matching: find.byType(AppBanner),
    );
    expect(tester.widget<AppBanner>(banner).tone, AppTone.danger);
    final mismatch = find.descendant(
      of: banner,
      matching: find.text('版本基线不一致，建议联系管理员检查或备份后重试'),
    );
    await tester.ensureVisible(mismatch);
    await tester.pumpAndSettle();
    expect(mismatch.hitTestable(), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  test('info tokens match both palettes', () {
    const light = AppPalette(Brightness.light);
    const dark = AppPalette(Brightness.dark);
    expect(light.info, const Color(0xFF1D5FBF));
    expect(light.infoSoft, const Color(0xFFEAF1FD));
    expect(dark.info, const Color(0xFFA9C6FF));
    expect(dark.infoSoft, const Color(0xFF1E2A44));
  });

  for (final brightness in Brightness.values) {
    testWidgets('badge styles match the visual spec in $brightness', (
      tester,
    ) async {
      final palette = AppPalette(brightness);
      final (success, successBackground, _) = AppTone.success.resolve(palette);
      final (warning, warningBackground, _) = AppTone.warning.resolve(palette);
      final cases = [
        (
          const VisibilityLevelBadge.lifePrivate(),
          '仅本人',
          AppTone.neutral,
          Icons.lock_outline,
          palette.dark ? palette.canvas : Colors.white,
          palette.ink,
          null,
        ),
        (
          const VisibilityLevelBadge.researchPrivate(),
          '私人',
          AppTone.neutral,
          Icons.lock_outline,
          palette.muted,
          Colors.transparent,
          Border.all(color: palette.border),
        ),
        (
          const VisibilityLevelBadge.archived(),
          '已归档 · 只读',
          AppTone.success,
          Icons.archive_outlined,
          success,
          successBackground,
          null,
        ),
        (
          AppBadge.ocr,
          'OCR',
          AppTone.warning,
          Icons.document_scanner_outlined,
          warning,
          warningBackground,
          null,
        ),
        (
          AppBadge.manuallyEdited,
          '人工修订',
          AppTone.warning,
          Icons.edit_outlined,
          warning,
          warningBackground,
          null,
        ),
      ];
      await tester.pumpWidget(
        MaterialApp(
          theme: ThemeData(brightness: brightness),
          home: Scaffold(
            body: Column(
              children: [for (final (badge, _, _, _, _, _, _) in cases) badge],
            ),
          ),
        ),
      );
      for (final (badge, label, tone, icon, foreground, background, border)
          in cases) {
        expect(badge.tone, tone, reason: label);
        final scope = find.byWidget(badge);
        final decoration =
            tester
                    .widget<DecoratedBox>(
                      find.descendant(
                        of: scope,
                        matching: find.byType(DecoratedBox),
                      ),
                    )
                    .decoration
                as BoxDecoration;
        final text = tester.widget<Text>(
          find.descendant(of: scope, matching: find.text(label)),
        );
        final glyph = tester.widget<Icon>(
          find.descendant(of: scope, matching: find.byIcon(icon)),
        );
        expect(decoration.color, background, reason: label);
        expect(decoration.border, border, reason: label);
        expect(text.style?.color, foreground, reason: label);
        expect(glyph.color, foreground, reason: label);
      }
    });

    testWidgets('shared components render in $brightness', (tester) async {
      bool? confirmed;
      await tester.pumpWidget(
        MaterialApp(
          theme: ThemeData(brightness: brightness),
          home: Scaffold(
            body: Center(
              child: SizedBox(
                width: 270,
                child: ListView(
                  children: [
                    const VisibilityLevelBadge.lifePrivate(),
                    const VisibilityLevelBadge.researchPrivate(),
                    const VisibilityLevelBadge.projectCollaboration(),
                    const VisibilityLevelBadge.advisorReading(),
                    const VisibilityLevelBadge.submissionCandidate(),
                    const VisibilityLevelBadge.archived(),
                    AppBadge.machineTranslation,
                    AppBadge.ocr,
                    AppBadge.aiGenerated,
                    AppBadge.manuallyEdited,
                    Wrap(
                      children: [
                        for (final tone in AppTone.values)
                          AppStatusChip(tone.name, tone: tone),
                      ],
                    ),
                    AppBanner(
                      '需要操作',
                      action: TextButton(
                        onPressed: () {},
                        child: const Text('查看'),
                      ),
                    ),
                    const AppStateView.empty(),
                    const AppStateView.forbidden(),
                    const AppStateView.offline(),
                    const AppStateView.error(),
                    Builder(
                      builder: (context) => TextButton(
                        onPressed: () async =>
                            confirmed = await AppConfirmDialog.show(
                              context,
                              title: '删除记录',
                              message: '此操作不可撤销',
                              danger: true,
                            ),
                        child: const Text('打开确认'),
                      ),
                    ),
                  ],
                ),
              ),
            ),
          ),
        ),
      );
      expect(find.text('仅本人'), findsOneWidget);
      final list = find.byType(Scrollable);
      await tester.scrollUntilVisible(
        find.text('无权访问此内容或内容不存在'),
        160,
        scrollable: list,
      );
      expect(find.text('无权访问此内容或内容不存在'), findsOneWidget);
      await tester.scrollUntilVisible(find.text('打开确认'), 160, scrollable: list);
      await tester.tap(find.text('打开确认'));
      await tester.pumpAndSettle();
      expect(find.text('此操作不可撤销'), findsOneWidget);
      await tester.tap(find.text('确认'));
      await tester.pumpAndSettle();
      expect(confirmed, isTrue);
      expect(tester.takeException(), isNull);
    });
  }

  testWidgets('F43 fallback and mismatch with sanitized clipboard', (
    tester,
  ) async {
    Widget host(VersionBaselineCard card) =>
        MaterialApp(home: Scaffold(body: card));
    await tester.pumpWidget(host(const VersionBaselineCard()));
    for (final text in [
      '关于与版本',
      '0.1.0+1',
      '1.20.0',
      'open-source',
    ]) {
      expect(find.text(text), findsOneWidget);
    }
    expect(find.text('0.1.0'), findsNWidgets(2));
    expect(find.byType(AppBanner), findsNothing);
    await tester.pumpWidget(
      host(
        const VersionBaselineCard(
          baseline: {'schema_version': '1.20.0', 'version_consistent': true},
        ),
      ),
    );
    expect(find.text('1.20.0'), findsOneWidget);
    expect(find.byType(AppBanner), findsNothing);

    final messenger =
        TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger;
    String? copied;
    messenger.setMockMethodCallHandler(SystemChannels.platform, (call) async {
      if (call.method == 'Clipboard.setData') {
        copied = (call.arguments as Map)['text'] as String;
      }
      return null;
    });
    addTearDown(
      () => messenger.setMockMethodCallHandler(SystemChannels.platform, null),
    );
    await tester.pumpWidget(
      host(
        const VersionBaselineCard(
          baseline: {
            'schema_version': '1.10.0',
            'version_consistent': false,
            'channel': 'C:/private/archive',
            'release_name': 'private title',
            'provider_key': 'fake-test-secret',
          },
        ),
      ),
    );
    expect(find.text('1.10.0'), findsOneWidget);
    final banner = tester.widget<AppBanner>(find.byType(AppBanner));
    expect(banner.tone, AppTone.danger);
    expect(banner.message, '版本基线不一致，建议联系管理员检查或备份后重试');
    await tester.tap(find.text('复制版本信息'));
    await tester.pump();
    expect(
      copied,
      '应用版本：0.1.0\n构建号：0.1.0+1\n数据库架构版本：1.10.0\n'
      '更新通道：open-source\n最低可升级版本：0.1.0',
    );
    expect(find.text('版本信息已复制'), findsOneWidget);
    await tester.pump(const Duration(seconds: 2));
    expect(tester.takeException(), isNull);
  });
}
