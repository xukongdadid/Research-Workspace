import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:youth_research_flutter_ui/archive_data_card.dart';
import 'package:youth_research_flutter_ui/full_bridge_client.dart';
import 'package:youth_research_flutter_ui/literature_library_page.dart';
import 'package:youth_research_flutter_ui/models.dart';

class _Bridge extends FullBridgeClient {
  final confirmations = <bool>[];
  String? error;
  bool issues = false;
  bool exported = false;

  @override
  Future<JsonMap> request(String method, [JsonMap params = const {}]) async {
    switch (method) {
      case 'workbench/reader/library':
        return {'items': [], 'total': 0};
      case 'workbench/reader/lookup_identifier':
        final confirmed = params['confirmed'] as bool;
        confirmations.add(confirmed);
        if (error != null && (confirmed || error == '请输入有效编号')) {
          throw FullBridgeException(error!);
        }
        return confirmed
            ? {'title': 'Offline paper', 'authors': 'Ada'}
            : {
                'normalized_id': '10.1234/test',
                'target_url': 'https://api.crossref.org/works/10.1234%2Ftest',
              };
      case 'workbench/data/health_check':
        final scan = {
          'total': 0,
          'ok': 0,
          'changed': 0,
          'missing': 0,
          'unreadable': 0,
          'issues': [],
        };
        return {
          'ok': !issues,
          'database_ok': true,
          'foreign_key_issues': [],
          'orphan_records': [],
          'assets': issues
              ? {
                  ...scan,
                  'total': 1,
                  'missing': 1,
                  'issues': [
                    {'status': 'missing', 'path': 'archive/data.csv'},
                  ],
                }
              : scan,
          'literature_files': scan,
        };
      case 'workbench/data/export_portable_bundle':
        exported = true;
        return {'path': 'archive/exports/portable.zip'};
      default:
        return {};
    }
  }
}

void main() {
  for (final error in [null, '未找到题录（404）', '请输入有效编号']) {
    testWidgets('identifier privacy and preview ($error)', (tester) async {
      final bridge = _Bridge()..error = error;
      await tester.binding.setSurfaceSize(const Size(1400, 950));
      addTearDown(() => tester.binding.setSurfaceSize(null));
      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: LiteratureLibraryPage(
              bridge: bridge,
              projects: const [],
              onRead: (_, _) async {},
            ),
          ),
        ),
      );
      await tester.pumpAndSettle();
      await tester.tap(find.text('通过 DOI / arXiv 入库'));
      await tester.pumpAndSettle();
      await tester.enterText(find.byType(TextFormField).last, '10.1234/test');
      await tester.tap(find.textContaining('下一步'));
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 350));
      expect(bridge.confirmations, [false]);
      if (error == '请输入有效编号') {
        expect(find.text(error!), findsOneWidget);
        return;
      }
      expect(find.text('确认联网查询'), findsOneWidget);
      await tester.tap(find.text('确认查询'));
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 350));
      expect(bridge.confirmations, [false, true]);
      expect(find.text(error ?? 'Offline paper'), findsOneWidget);
    });
  }

  testWidgets('archive health and export dialogs', (tester) async {
    final bridge = _Bridge();
    var openedAssets = false;
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: ArchiveDataCard(
            bridge: bridge,
            onAssets: () => openedAssets = true,
            onLiterature: () {},
          ),
        ),
      ),
    );
    await tester.tap(find.text('运行数据健康检查'));
    await tester.pumpAndSettle();
    expect(find.textContaining('归档健康'), findsOneWidget);
    await tester.tap(find.text('关闭'));
    await tester.pumpAndSettle();
    bridge.issues = true;
    await tester.tap(find.text('运行数据健康检查'));
    await tester.pumpAndSettle();
    expect(find.textContaining('archive/data.csv'), findsOneWidget);
    await tester.tap(find.text('前往科研资产'));
    await tester.pumpAndSettle();
    expect(openedAssets, isTrue);
    await tester.tap(find.text('导出轻量便携同步包'));
    await tester.pumpAndSettle();
    expect(bridge.exported, isTrue);
    expect(find.textContaining('archive/exports/portable.zip'), findsOneWidget);
  });
}

