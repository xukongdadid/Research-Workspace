import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:youth_research_flutter_ui/ai_settings.dart';
import 'package:youth_research_flutter_ui/full_app.dart';
import 'package:youth_research_flutter_ui/full_bridge_client.dart';
import 'package:youth_research_flutter_ui/literature_reader_page.dart';
import 'package:youth_research_flutter_ui/models.dart';

class _Bridge extends FullBridgeClient {
  JsonMap? provider;
  String? dismissed;

  @override
  Future<JsonMap> request(String method, [JsonMap params = const {}]) async {
    switch (method) {
      case 'ai_providers/list':
        return {
          'items': [if (provider != null) provider],
        };
      case 'ai_providers/save':
        provider = {
          ...params,
          'id': 'mock-id',
          'has_api_key': true,
          'api_key_masked': '****1234',
        }..remove('api_key');
        return provider!;
      case 'ai_request':
        if (params['confirmed'] == true) {
          throw FullBridgeException('请先开启允许 AI 网络调用');
        }
        return {
          'preview': {'redacted_payload_text': '离线预览 [REDACTED_EMAIL]'},
        };
      case 'notifications/list':
        return {
          'items': [
            if (dismissed == null)
              {
                'reminder_id': 'due',
                'entity_type': 'task',
                'title': '提交研究报告',
                'is_due': true,
                'remind_at': '2000-01-01',
              },
          ],
        };
      case 'notifications/dismiss':
        dismissed = params['reminder_id'] as String;
        return {'dismissed': true};
      default:
        return {};
    }
  }
}

Future<void> _mount(WidgetTester tester, Widget child) async {
  await tester.binding.setSurfaceSize(const Size(1400, 950));
  addTearDown(() => tester.binding.setSurfaceSize(null));
  await tester.pumpWidget(MaterialApp(home: child));
  await tester.pumpAndSettle();
}

void main() {
  testWidgets('AI page shows offline preview and confirmed validation', (
    tester,
  ) async {
    await _mount(tester, FullAppShell(bridge: _Bridge()));
    await tester.tap(find.text('AI助手').first);
    await tester.pumpAndSettle();
    expect(find.text('配置 AI 模型'), findsOneWidget);
    await tester.enterText(
      find.byType(TextField).last,
      'Review example@example.test',
    );
    await tester.tap(find.text('预览请求'));
    await tester.pumpAndSettle();
    expect(find.text('离线预览 [REDACTED_EMAIL]'), findsOneWidget);
    await tester.tap(find.text('确认调用'));
    await tester.pumpAndSettle();
    expect(find.textContaining('请先开启允许 AI 网络调用'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets('provider validates required fields and displays masked key', (
    tester,
  ) async {
    final bridge = _Bridge();
    await _mount(
      tester,
      Scaffold(
        body: Builder(
          builder: (context) => TextButton(
            onPressed: () => showAiProviderSettings(context, bridge),
            child: const Text('打开配置'),
          ),
        ),
      ),
    );
    await tester.tap(find.text('打开配置'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('添加 AI 模型'));
    await tester.pumpAndSettle();
    Finder field(String label) => find.widgetWithText(TextField, label);
    await tester.enterText(field('Model Name'), '');
    await tester.enterText(field('Base URL'), '');
    await tester.tap(find.text('保存'));
    await tester.pumpAndSettle();
    expect(find.text('请输入 1–80 字的名称'), findsOneWidget);
    expect(find.text('请输入 1–120 字的模型名称'), findsOneWidget);
    expect(find.text('请输入 HTTPS 或本机 HTTP 地址'), findsOneWidget);
    expect(bridge.provider, isNull);
    await tester.enterText(field('名称'), '研究模型');
    await tester.enterText(field('Model Name'), 'test-model');
    await tester.enterText(field('Base URL'), 'https://example.test/v1');
    await tester.enterText(field('API Key'), 'synthetic-key-1234');
    await tester.tap(find.text('保存'));
    await tester.pumpAndSettle();
    expect(find.text('研究模型'), findsOneWidget);
    expect(find.textContaining('****1234'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets('reader shows preview and analysis inside assistant', (
    tester,
  ) async {
    final root = Directory.systemTemp.createTempSync('dws-ai-reader-');
    addTearDown(() => root.deleteSync(recursive: true));
    await _mount(
      tester,
      LiteratureReaderPage(
        archivePath: root.path,
        literature: const [
          {'id': 'paper', 'title': 'Study', 'abstract': 'Study abstract'},
        ],
        activeLiteratureId: 'paper',
        projectId: null,
        projects: const [],
        onBack: () {},
        onSelectLiterature: (_) {},
        onResearchSurface: (_) {},
        onOpenDocument: (_, _) async => throw StateError('PDF missing'),
        onSaveReaderState: (_, _, _, _, _, _) async {},
        onLoadAnnotations: (_, _) async => [],
        onSaveAnnotation: (_, _, _, _, _, _, _) async {},
        onDeleteAnnotation: (_) async {},
        onLoadNotes: (_, _) async => [
          {'id': 'saved', 'title': '已保存的测试笔记', 'markdown_text': '## 核心观点'},
        ],
        onSaveNote: (_, _, _, _, _) async {},
        onSaveNoteWithSource: (_, _, _) async => 'note',
        onLinkProject: (_, _) async {},
        onTranslate: (_, _) async => '',
        onAiPreview: (scope, task, id, text) async {
          expect((scope, id, text), ('document', 'paper', 'Study abstract'));
          return {
            'preview': {'redacted_payload_text': '文献脱敏预览'},
          };
        },
        onAiAssist: (_, _, _, _) async => {'response_text': '文献解读结果'},
      ),
    );
    final placement = find.widgetWithIcon(IconButton, Icons.text_fields);
    await tester.tap(placement);
    await tester.pump();
    expect(tester.widget<IconButton>(placement).isSelected, isTrue);
    await tester.tap(placement);
    await tester.pump();
    await tester.tap(find.text('AI文献助手').first);
    await tester.pumpAndSettle();
    await tester.tap(find.text('文献摘要'));
    await tester.pumpAndSettle();
    final preview = find.byTooltip('预览提示词');
    await tester.ensureVisible(preview);
    await tester.tap(preview);
    await tester.pumpAndSettle();
    expect(find.text('文献脱敏预览'), findsOneWidget);
    final run = find.byTooltip('发送');
    await tester.ensureVisible(run);
    await tester.tap(run);
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 300));
    await tester.tap(find.byType(CheckboxListTile));
    await tester.pump();
    await tester.tap(find.text('确认解读'));
    await tester.pumpAndSettle();
    expect(find.text('文献解读结果', findRichText: true), findsOneWidget);
    expect(find.text('助手任务'), findsNothing);
    expect(find.textContaining('先预览脱敏提示词'), findsNothing);
    expect(
      tester.getSize(find.byKey(const ValueKey('reader-top-bar'))).height,
      54,
    );
    await tester.tap(find.byTooltip('悬浮窗'));
    await tester.pumpAndSettle();
    expect(find.text('文献解读结果', findRichText: true), findsOneWidget);
    await tester.tap(find.text('预设提示词'));
    await tester.pumpAndSettle();
    for (final label in ['内容解读', '术语解释', '上下文关联', '研究启示']) {
      expect(find.widgetWithText(ListTile, label), findsOneWidget);
    }
    await tester.tap(find.text('术语解释'));
    await tester.pumpAndSettle();
    expect(find.text('说明专业概念及常见用法'), findsOneWidget);
    await tester.tap(find.byTooltip('停靠右侧'));
    await tester.pumpAndSettle();
    expect(find.text('文献解读结果', findRichText: true), findsOneWidget);
    final composer = find.byType(TextField).last;
    await tester.enterText(composer, '我的自定义问题');
    await tester.tap(find.text('当前页面'));
    await tester.tap(find.byTooltip('发送'));
    await tester.pumpAndSettle();
    expect(find.text('请先选择文字，或打开含有可提取文字的 PDF 页面。'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets('notification center shows due reminders and dismisses', (
    tester,
  ) async {
    final bridge = _Bridge();
    await _mount(tester, FullAppShell(bridge: bridge));
    await tester.tap(find.byTooltip('应用内通知'));
    await tester.pumpAndSettle();
    expect(find.text('提交研究报告'), findsOneWidget);
    expect(find.textContaining('已到期'), findsOneWidget);
    await tester.tap(find.text('知道了 / 关闭提醒'));
    await tester.pumpAndSettle();
    expect(bridge.dismissed, 'due');
    expect(find.text('暂无提醒'), findsOneWidget);
  });

  test('Python override wins and WindowsApps stubs are skipped', () {
    const stub = r'C:\User\Microsoft\WindowsApps';
    const real = r'C:\Python312';
    const override = r'D:\Custom\python.exe';
    String find(String? configured) => discoverPython(
      r'C:\Project',
      override: configured,
      path: '$stub;$real',
      windows: true,
      exists: (candidate) => !candidate.contains('.venv'),
    );
    expect(find(override), override);
    expect(find(null), r'C:\Python312\python.exe');
  });
}
