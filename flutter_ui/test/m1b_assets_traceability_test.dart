import 'dart:convert';
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:youth_research_flutter_ui/asset_manager_page.dart';
import 'package:youth_research_flutter_ui/design_tokens.dart';
import 'package:youth_research_flutter_ui/full_app.dart';
import 'package:youth_research_flutter_ui/research_progress_page.dart';
import 'package:youth_research_flutter_ui/revised_home.dart';
import 'package:youth_research_flutter_ui/asset_traceability_widgets.dart';
import 'package:youth_research_flutter_ui/workbench_components.dart';
import 'package:youth_research_flutter_ui/full_bridge_client.dart';
import 'package:youth_research_flutter_ui/models.dart';

class _SubmissionBridge extends FullBridgeClient {
  JsonMap? exception;
  String level = 'internal';
  bool routeFix = false;
  bool confirmScope = false;
  bool confirmPrivacy = false;
  List<JsonMap> bindings = [];
  JsonMap? summary;
  String naReasonsJson = '{"data":"N/A"}';
  String parametersJson = 'not-json';
  final calls = <(String, JsonMap)>[];

  @override
  Future<JsonMap> request(String method, [JsonMap params = const {}]) async {
    calls.add((method, params));
    if (method == 'workbench/research/project_security') {
      level = params['default_confidentiality_level'] as String;
      return {'saved': true};
    }
    if (method == 'research_progress_snapshot') {
      return {
        'projects': [
          {
            'id': 'project',
            'name': 'Study',
            'default_confidentiality_level': level,
          },
        ],
      };
    }
    if (!method.startsWith('workbench/')) return {};

    if (method == 'workbench/assets/list') return {'items': [], 'total': 0};
    if (method == 'workbench/assets/detail') return {};
    if (method == 'workbench/research/experiment_detail') {
      return {
        'experiment': {
          'name': 'Target experiment',
          'parameters_json': parametersJson,
          'environment_json': 'broken environment',
          'na_reasons_json': naReasonsJson,
        },
        'bindings': bindings,
        'missing_roles': ['data'],
      };
    }
    if (method == 'workbench/research/pre_submission_exception') {
      exception = params;
    }
    final status = exception == null
        ? 'needs_confirm'
        : confirmScope || confirmPrivacy
        ? 'passed'
        : 'exception';
    return {
      'run_id': 'run',
      'summary': summary,
      'status': status,
      'items': [
        {
          'rule_code': confirmScope
              ? 'R8_scope_confirmation'
              : confirmPrivacy
              ? 'R4_secrets_privacy_scan'
              : 'R5_path_portability',
          'rule_title': confirmScope ? '范围确认' : '路径可移植性',
          'status': status,
          'detail_text': '发现本机绝对路径',
          'exception_reason': exception?['exception_reason'],
          if (routeFix) ...{
            'target_entity_type': 'experiment',
            'target_entity_id': 'selected',
          },
        },
      ],
    };
  }
}

class _TaxonomyBridge extends FullBridgeClient {
  _TaxonomyBridge(this.fixture);
  final JsonMap fixture;

  @override
  Future<JsonMap> request(String method, [JsonMap params = const {}]) async {
    return switch (method) {
      'workbench/assets/schemas' => jsonMap(fixture['schemas']),
      'workbench/assets/list' => jsonMap(
        jsonMap(fixture['lists'])[params['asset_type'] ?? ''],
      ),
      'workbench/assets/detail' => jsonMap(
        jsonMap(fixture['details'])[params['asset_id']],
      ),
      _ => {},
    };
  }
}

Future<void> _tapVisible(WidgetTester tester, Finder finder) async {
  await tester.ensureVisible(finder);
  await tester.tap(finder);
  await tester.pumpAndSettle();
}

Future<void> _mountProgress(
  WidgetTester tester,
  _SubmissionBridge bridge,
) async {
  await tester.binding.setSurfaceSize(const Size(1400, 950));
  addTearDown(() => tester.binding.setSurfaceSize(null));
  await tester.pumpWidget(MaterialApp(home: FullAppShell(bridge: bridge)));
  await tester.pumpAndSettle();
  await _tapVisible(
    tester,
    find.descendant(
      of: find.byType(HomeProjectTree),
      matching: find.text('科研进展'),
    ),
  );
  expect(find.byType(ResearchProgressPage), findsOneWidget);
}

class _AssetEditBridge extends FullBridgeClient {
  String classification = 'research_internal';
  JsonMap? saved;

  JsonMap get asset => {
    'id': 'asset',
    'name': 'Sample',
    'project_id': 'project',
    'canonical_asset_type': 'text_data',
    'visibility_level': 'L1',
    'confidentiality_level': 'internal',
    'data_classification': classification,
    ...?saved,
  };

  @override
  Future<JsonMap> request(String method, [JsonMap params = const {}]) async {
    return switch (method) {
      'workbench/assets/list' => {
        'items': [asset],
        'total': 1,
      },
      'workbench/assets/detail' => {'asset': asset},
      'workbench/assets/schemas' => {
        'schemas': {
          'text_data': {'label': '文本数据', 'group': '实验与数据'},
        },
      },
      'workbench/assets/update' => saved = params,
      _ => {},
    };
  }
}

void main() {
  testWidgets('project default selector sends security update', (tester) async {
    final bridge = _SubmissionBridge();
    await _mountProgress(tester, bridge);
    final picker = find.byKey(
      const ValueKey('project-default-confidentiality'),
    );
    await _tapVisible(tester, picker);
    await _tapVisible(tester, find.text('受限').last);
    expect(
      bridge.calls
          .singleWhere(
            (call) => call.$1 == 'workbench/research/project_security',
          )
          .$2,
      {'project_id': 'project', 'default_confidentiality_level': 'restricted'},
    );
    expect(tester.widget<DropdownButton<String>>(picker).value, 'restricted');
    await tester.pump(const Duration(seconds: 2));
    await tester.pumpAndSettle();
  });

  for (final fromProgress in [false, true]) {
    testWidgets(
      'R5 fix opens experiment traceability from progress=$fromProgress',
      (tester) async {
        final bridge = _SubmissionBridge()..routeFix = true;
        if (fromProgress) {
          await _mountProgress(tester, bridge);
        } else {
          await tester.binding.setSurfaceSize(const Size(1400, 950));
          addTearDown(() => tester.binding.setSurfaceSize(null));
          await tester.pumpWidget(
            MaterialApp(
              home: AssetManagerPage(
                bridge: bridge,
                projects: const [
                  {'id': 'project', 'name': 'Study'},
                ],
                projectId: 'project',
              ),
            ),
          );
          await tester.pumpAndSettle();
        }
        await _tapVisible(tester, find.text('提交前检查'));
        await _tapVisible(tester, find.text('路径可移植性'));
        await _tapVisible(tester, find.text('去修复'));
        expect(find.text('Target experiment'), findsOneWidget);
        expect(
          bridge.calls
              .singleWhere(
                (call) => call.$1 == 'workbench/research/experiment_detail',
              )
              .$2,
          {'experiment_id': 'selected'},
        );
      },
    );
  }

  for (final classification in ['life_private', 'unknown_classification']) {
    testWidgets('asset editor opens with classification $classification', (
      tester,
    ) async {
      final bridge = _AssetEditBridge()..classification = classification;
      await tester.binding.setSurfaceSize(const Size(1400, 950));
      addTearDown(() => tester.binding.setSurfaceSize(null));
      await tester.pumpWidget(
        MaterialApp(
          home: AssetManagerPage(bridge: bridge, projects: const []),
        ),
      );
      await tester.pumpAndSettle();
      await _tapVisible(tester, find.text('Sample'));
      await tester.tap(find.text('编辑 / 标签'));
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 400));
      await tester.tap(find.text('保存 · Ctrl+Enter'));
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 400));
      await tester.tap(find.text('文本数据').last);
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 400));
      final field = find.widgetWithText(
        DropdownButtonFormField<String>,
        '数据分类',
      );
      expect(field, findsOneWidget);
      expect(
        tester.widget<DropdownButtonFormField<String>>(field).initialValue,
        isNull,
      );
      expect(assetClassifications, isNot(contains('life_private')));
      expect(
        find.text('生活私密数据禁止留作科研资产，保存前请切换为科研分类'),
        classification == 'life_private' ? findsOneWidget : findsNothing,
      );
      expect(tester.takeException(), isNull);
    });
  }

  for (final (type, metadata) in [
    ('document', <String, dynamic>{'version': 'v2026.1'}),
    (
      'text_data',
      <String, dynamic>{
        'field_dictionary': {'col': 'int'},
        'unit': ['seconds'],
        'provenance_note': 'x',
      },
    ),
    (
      'model',
      <String, dynamic>{
        'checksum_sha256': 'meta-digest',
        'record_count': 100,
        'secrets_stripped': true,
        'score': 1.5,
      },
    ),
  ]) {
    testWidgets('metadata editor preserves stored values for $type', (
      tester,
    ) async {
      JsonMap? saved;
      final schemaFields = metadata.keys.where(
        (key) => key != 'provenance_note',
      );
      await tester.binding.setSurfaceSize(const Size(1200, 1000));
      addTearDown(() => tester.binding.setSurfaceSize(null));
      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: Builder(
              builder: (context) => TextButton(
                onPressed: () async {
                  saved = await editAssetControls(
                    context,
                    {
                      type: {
                        'label': type,
                        'group': 'Research',
                        'optional_metadata': schemaFields.toList(),
                      },
                    },
                    asset: {
                      'canonical_asset_type': type,
                      'version': 3,
                      'checksum_sha256': 'row-digest',
                      'type_metadata_json': jsonEncode(metadata),
                      'na_reasons_json': '{"legacy_extra":"historic N/A reason"}',
                    },
                  );
                },
                child: const Text('Open editor'),
              ),
            ),
          ),
        ),
      );
      await _tapVisible(tester, find.text('Open editor'));
      await tester.tap(find.text(type));
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 400));
      await _tapVisible(tester, find.text('可选信息'));
      final fieldValues = tester
          .widgetList<EditableText>(find.byType(EditableText))
          .map((field) => field.controller.text);
      expect(
        fieldValues,
        containsAll(
          schemaFields.map((key) {
            final value = metadata[key];
            return value is Map || value is List ? jsonEncode(value) : '$value';
          }),
        ),
      );
      expect(fieldValues, isNot(contains('3')));
      expect(fieldValues, isNot(contains('row-digest')));
      await _tapVisible(
        tester,
        find.widgetWithText(DropdownButtonFormField<String>, '可见级别'),
      );
      await _tapVisible(tester, find.text('L2 · 项目协作').last);
      await _tapVisible(tester, find.text('保存'));
      expect(saved?['visibility_level'], 'L2');
      expect(saved?['type_metadata'], metadata);
      expect(saved?['na_reasons'], {'legacy_extra': 'historic N/A reason'});
    });
  }

  testWidgets('asset controls save independently and update detail badges', (
    tester,
  ) async {
    final bridge = _AssetEditBridge();
    await tester.binding.setSurfaceSize(const Size(1400, 950));
    addTearDown(() => tester.binding.setSurfaceSize(null));
    await tester.pumpWidget(
      MaterialApp(
        home: AssetManagerPage(
          bridge: bridge,
          projects: const [
            {'id': 'project', 'name': 'Study'},
          ],
          projectId: 'project',
        ),
      ),
    );
    await tester.pumpAndSettle();
    await _tapVisible(tester, find.text('Sample'));
    final badge = find.byType(ConfidentialityBadge);
    BoxDecoration decoration() =>
        tester
                .widget<DecoratedBox>(
                  find
                      .descendant(
                        of: badge,
                        matching: find.byType(DecoratedBox),
                      )
                      .first,
                )
                .decoration
            as BoxDecoration;
    expect(tester.widget<ConfidentialityBadge>(badge).label, '内部');
    expect(decoration().color, Colors.transparent);
    expect(decoration().border, isNotNull);
    expect(find.byType(VisibilityLevelBadge), findsOneWidget);
    Future<void> advanceDialog(Finder finder) async {
      await tester.ensureVisible(finder);
      await tester.tap(finder);
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 400));
    }

    await advanceDialog(find.text('编辑 / 标签'));
    await advanceDialog(find.text('保存 · Ctrl+Enter'));
    await advanceDialog(find.text('文本数据').last);
    Future<void> choose(String field, String option) async {
      await advanceDialog(
        find.widgetWithText(DropdownButtonFormField<String>, field),
      );
      await advanceDialog(find.text(option).last);
    }

    await choose('数据分类', '公开参考');
    await choose('可见级别', 'L2 · 项目协作');
    final ownership = find.widgetWithText(
      DropdownButtonFormField<String>,
      '归属',
    );
    final visibility = find.widgetWithText(
      DropdownButtonFormField<String>,
      '可见级别',
    );
    expect(
      tester.widget<DropdownButtonFormField<String>>(ownership).initialValue,
      'project',
    );
    await choose('归属', '个人');
    expect(
      tester.widget<DropdownButtonFormField<String>>(visibility).initialValue,
      'L1',
    );
    await choose('可见级别', 'L2 · 项目协作');
    await choose('保密级别', '机密');
    await _tapVisible(tester, find.text('保存'));
    expect(bridge.saved, {
      'asset_id': 'asset',
      'asset_type': 'text_data',
      'name': 'Sample',
      'tags': <String>[],
      'description': '',
      'ownership': 'project',
      'data_classification': 'public_reference',
      'visibility_level': 'L2',
      'confidentiality_level': 'confidential',
      'secondary_type': '',
      'license_info': '',
      'type_metadata': <String, String>{},
      'na_reasons': <String, String>{},
    });
    expect(find.byType(VisibilityLevelBadge), findsOneWidget);
    expect(
      tester
          .widget<VisibilityLevelBadge>(find.byType(VisibilityLevelBadge))
          .label,
      '项目协作',
    );
    expect(
      find.descendant(of: badge, matching: find.byIcon(Icons.lock)),
      findsOneWidget,
    );
    expect(decoration().color, AppPalette.of(tester.element(badge)).dangerSoft);
  });

  testWidgets('real taxonomy filters and labels canonical assets', (
    tester,
  ) async {
    final fixture = await tester.runAsync(() async {
      final python =
          [
            Platform.environment['DWS_TEST_PYTHON'],
            Platform.environment['YOUTH_RESEARCH_PYTHON'],
            '../.venv/Scripts/python.exe',
            '../.venv/bin/python',
          ].whereType<String>().firstWhere(
            (candidate) => candidate.isNotEmpty && File(candidate).existsSync(),
            orElse: () => 'python',
          );
      final result = await Process.run(python, [
        'test/m1b_taxonomy_fixture.py',
      ]);
      expect(result.exitCode, 0, reason: result.stderr.toString());
      return jsonMap(jsonDecode(result.stdout as String));
    });
    final bridge = _TaxonomyBridge(fixture!);
    final schemas = jsonMap(jsonMap(fixture['schemas'])['schemas']);
    expect(schemas, hasLength(14));
    tester.view.physicalSize = const Size(1450, 1000);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    await tester.pumpWidget(
      MaterialApp(
        home: AssetManagerPage(bridge: bridge, projects: const []),
      ),
    );
    await tester.pumpAndSettle();
    final filter = find.widgetWithText(DropdownButtonFormField<String>, '类型');
    for (final kind in [
      'text_data',
      'simulation_code',
      'external_resource',
      'other',
    ]) {
      final label = jsonText(jsonMap(schemas[kind])['label']);
      await tester.tap(filter);
      await tester.pumpAndSettle();
      final option = find.text(label).last;
      await tester.ensureVisible(option);
      await tester.tap(option);
      await tester.pumpAndSettle();
      expect(find.textContaining('Taxonomy · $label'), findsOneWidget);
      await tester.tap(find.text('Fixture $kind'));
      await tester.pumpAndSettle();
      expect(find.textContaining('类型：$label'), findsOneWidget);
      expect(tester.takeException(), isNull);
    }
  });

  testWidgets('searchable taxonomy and required classification rationale', (
    tester,
  ) async {
    final schemas = {
      for (var index = 0; index < 13; index++)
        'type_$index': {
          'group': '实验与数据',
          'label': '资产 $index',
          'description': '登记资产',
          'required_metadata': ['source'],
        },
      'other': {
        'group': '其他资源',
        'label': '其他',
        'description': '登记其他资产',
        'required_metadata': ['classification_reason'],
      },
    };
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: Builder(
            builder: (context) => TextButton(
              onPressed: () => editAssetControls(context, schemas),
              child: const Text('编辑'),
            ),
          ),
        ),
      ),
    );
    await tester.tap(find.text('编辑'));
    await tester.pumpAndSettle();
    await tester.enterText(find.byType(TextField), 'other');
    await tester.pumpAndSettle();
    expect(find.text('资产 0'), findsNothing);
    await tester.tap(find.text('其他'));
    await tester.pumpAndSettle();
    expect(find.text('分类原因 *'), findsOneWidget);
    expect(find.text('不适用'), findsNothing);
    expect(find.text('数据分类'), findsOneWidget);
    expect(find.text('可见级别'), findsOneWidget);
    expect(find.text('保密级别'), findsOneWidget);
    await tester.tap(find.text('保存'));
    await tester.pumpAndSettle();
    expect(find.text('请填写必填信息'), findsOneWidget);
  });

  testWidgets(
    'N/A requires an explanation and confidential assets have a lock',
    (tester) async {
      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: Builder(
              builder: (context) => Column(
                children: [
                  const ConfidentialityBadge.confidential(),
                  TextButton(
                    onPressed: () => editAssetControls(context, {
                      'text_data': {
                        'group': '实验与数据',
                        'label': '文本数据',
                        'description': '登记文本数据',
                        'required_metadata': ['source'],
                      },
                    }),
                    child: const Text('编辑'),
                  ),
                ],
              ),
            ),
          ),
        ),
      );
      expect(find.byIcon(Icons.lock), findsOneWidget);
      await tester.tap(find.text('编辑'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('文本数据'));
      await tester.pumpAndSettle();
      await tester.ensureVisible(find.text('不适用'));
      await tester.tap(find.text('不适用'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('保存'));
      await tester.pumpAndSettle();
      await tester.ensureVisible(find.text('请填写原因'));
      expect(find.text('请填写原因'), findsOneWidget);
    },
  );

  testWidgets('new asset saves JSON metadata as objects and arrays', (
    tester,
  ) async {
    JsonMap? saved;
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: Builder(
            builder: (context) => TextButton(
              onPressed: () async {
                saved = await editAssetControls(context, {
                  'text_data': {
                    'group': 'Research',
                    'label': 'Text data',
                    'required_metadata': ['field_dictionary', 'dependencies'],
                  },
                });
              },
              child: const Text('Open editor'),
            ),
          ),
        ),
      ),
    );
    await _tapVisible(tester, find.text('Open editor'));
    await tester.tap(find.text('Text data'));
    await tester.pumpAndSettle();
    final dictionary = find.widgetWithText(TextFormField, 'field_dictionary *');
    await tester.ensureVisible(dictionary);
    await tester.enterText(dictionary, '{"col":"int"}');
    final dependencies = find.widgetWithText(TextFormField, 'dependencies *');
    await tester.ensureVisible(dependencies);
    await tester.enterText(dependencies, '["numpy>=2"]');
    await _tapVisible(tester, find.text('保存'));
    expect(saved?['type_metadata'], {
      'field_dictionary': {'col': 'int'},
      'dependencies': ['numpy>=2'],
    });
  });

  testWidgets(
    'checks render their eight rules and call fix and exception actions',
    (tester) async {
      final calls = <String>[];
      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: SingleChildScrollView(
              child: AppCheckList(
                status: 'failed',
                items: [
                  for (var index = 1; index <= 8; index++)
                    {
                      'rule_code': 'R${index}_rule',
                      'rule_title': 'Rule $index',
                      'status': [
                        'failed',
                        'needs_confirm',
                        'passed',
                        'exception',
                      ][(index - 1) % 4],
                      'detail_text': 'Masked sk-***',
                      'target_entity_id': 'asset',
                    },
                ],
                onFix: (item) => calls.add('fix ${item['rule_code']}'),
                onException: (item) =>
                    calls.add('exception ${item['rule_code']}'),
              ),
            ),
          ),
        ),
      );
      expect(find.byType(ExpansionTile), findsNWidgets(8));
      expect(find.byIcon(Icons.cancel), findsNWidgets(2));
      expect(find.byIcon(Icons.warning_amber), findsNWidgets(2));
      expect(find.byIcon(Icons.check_circle), findsNWidgets(2));
      expect(find.byIcon(Icons.info), findsNWidgets(2));
      await tester.tap(find.text('Rule 1'));
      await tester.pumpAndSettle();
      expect(find.text('Masked sk-***'), findsOneWidget);
      await tester.tap(find.text('去修复'));
      await tester.tap(find.text('登记例外'));
      expect(calls, ['fix R1_rule', 'exception R1_rule']);
    },
  );

  testWidgets('traceability shows all sections, roles and missing bindings', (
    tester,
  ) async {
    await tester.pumpWidget(
      const MaterialApp(
        home: Scaffold(
          body: SingleChildScrollView(
            child: ExperimentTraceability(
              detail: {
                'experiment': {
                  'random_seed': '42',
                  'na_reasons_json': '{"config":"默认配置"}',
                },
                'bindings': [
                  {
                    'role': 'data',
                    'asset_name': 'Input',
                    'version_label': 'v2',
                    'recoverable': true,
                  },
                  {
                    'role': 'data',
                    'asset_name': 'Broken',
                    'version_label': 'v1',
                    'recoverable': false,
                  },
                ],
                'missing_roles': ['code', 'environment', 'output'],
              },
            ),
          ),
        ),
      ),
    );
    expect(find.byIcon(Icons.data_object), findsOneWidget);
    expect(find.byIcon(Icons.insert_chart), findsOneWidget);
    expect(find.text('⚠ 去绑定'), findsNWidgets(3));
    expect(find.textContaining('随机种子 42'), findsOneWidget);
    expect(find.text('不适用：默认配置'), findsOneWidget);
    expect(find.text('Broken · v1 · ⚠ 快照不可恢复'), findsOneWidget);
    expect(find.text('可恢复'), findsOneWidget);
    expect(find.text('输出、运行日志与失败原因'), findsOneWidget);
  });

  testWidgets(
    'exception dialog submits the selected rule and refreshes its status',
    (tester) async {
      final bridge = _SubmissionBridge();
      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: Builder(
              builder: (context) => TextButton(
                onPressed: () =>
                    showSubmissionCheck(context, bridge, 'project'),
                child: const Text('提交前检查'),
              ),
            ),
          ),
        ),
      );
      await tester.tap(find.text('提交前检查'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('路径可移植性'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('登记例外'));
      await tester.pumpAndSettle();
      await tester.enterText(
        find.byType(TextFormField),
        'Documented dependency',
      );
      await tester.tap(find.text('保存 · Ctrl+Enter'));
      await tester.pumpAndSettle();
      expect(bridge.exception, {
        'run_id': 'run',
        'rule_code': 'R5_path_portability',
        'action': 'exception',
        'exception_reason': 'Documented dependency',
      });
      expect(find.text('已登记例外'), findsOneWidget);
    },
  );
  for (var rule = 1; rule <= 8; rule++) {
    testWidgets('exception gating for R$rule', (tester) async {
      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: AppCheckList(
              status: 'failed',
              items: [
                {
                  'rule_code': 'R${rule}_rule',
                  'rule_title': 'Rule',
                  'status': 'failed',
                },
              ],
              onException: (_) {},
            ),
          ),
        ),
      );
      await tester.tap(find.text('Rule'));
      await tester.pumpAndSettle();
      expect(
        find.text('登记例外'),
        {1, 3, 5, 6}.contains(rule) ? findsOneWidget : findsNothing,
      );
    });
  }

  testWidgets('R4 confirmation requires a reason', (tester) async {
    final bridge = _SubmissionBridge()..confirmPrivacy = true;
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: Builder(
            builder: (context) => TextButton(
              onPressed: () => showSubmissionCheck(context, bridge, 'project'),
              child: const Text('检查'),
            ),
          ),
        ),
      ),
    );
    await _tapVisible(tester, find.text('检查'));
    await _tapVisible(tester, find.text('路径可移植性'));
    await _tapVisible(tester, find.text('确认'));
    await _tapVisible(tester, find.text('保存 · Ctrl+Enter'));
    expect(bridge.exception, isNull);
    await tester.enterText(
      find.widgetWithText(TextFormField, '确认原因'),
      'Reviewed source',
    );
    await _tapVisible(tester, find.text('保存 · Ctrl+Enter'));
    expect(bridge.exception, {
      'run_id': 'run',
      'rule_code': 'R4_secrets_privacy_scan',
      'action': 'confirm',
      'exception_reason': 'Reviewed source',
    });
  });

  testWidgets('R8 confirmation refreshes the run', (tester) async {
    final bridge = _SubmissionBridge()
      ..confirmScope = true
      ..summary = {
        'project_id': 'project',
        'project_name': 'Study',
        'paper_id': 'paper',
        'paper_title': 'Article',
        'assets': [
          {
            'asset_id': 'reference',
            'canonical_asset_type': 'external_resource',
            'secondary_type': 'Publisher archive',
            'ownership': 'project',
            'visibility_level': 'L2',
            'confidentiality_level': 'restricted',
            'data_classification': 'restricted',
            'external_url': '***',
            'license_info': 'CC BY',
            'classification_reason': '***',
            'metadata': {'snapshot_note': '***', 'source': 'Publisher'},
            'na_reasons': {'version': 'Publisher has no version identifier'},
            'versions': [
              {'label': 'v1', 'id': 'reference-v1', 'file': 'archive.txt'},
            ],
          },
        ],
      };
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: Builder(
            builder: (context) => TextButton(
              onPressed: () => showSubmissionCheck(context, bridge, 'project'),
              child: const Text('检查'),
            ),
          ),
        ),
      ),
    );
    await tester.tap(find.text('检查'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('范围确认'));
    await tester.pumpAndSettle();
    expect(find.text('登记例外'), findsNothing);
    await tester.tap(find.text('确认'));
    await tester.pumpAndSettle();
    expect(bridge.exception, {
      'run_id': 'run',
      'rule_code': 'R8_scope_confirmation',
      'action': 'confirm',
    });
    expect(find.text('待确认'), findsNothing);
    expect(find.text('通过'), findsWidgets);
    expect(find.text('提交范围'), findsOneWidget);
    expect(find.text('Article'), findsOneWidget);
    expect(find.textContaining('保密级别 · restricted'), findsOneWidget);
    expect(find.textContaining('资产类型 · external_resource'), findsOneWidget);
    expect(find.textContaining('外部链接 · ***'), findsOneWidget);
    expect(find.textContaining('snapshot_note · ***'), findsOneWidget);
    expect(find.text('archive.txt'), findsOneWidget);
    expect(find.textContaining('synthetic-r8-credential'), findsNothing);
  });

  for (final naReasonsJson in ['not-json', '{"data":"N/A"}']) {
    testWidgets(
      'seed-only save preserves broken bindings and malformed JSON ($naReasonsJson)',
      (tester) async {
        final bridge = _SubmissionBridge()
          ..naReasonsJson = naReasonsJson
          ..bindings = [
            {
              'role': 'data',
              'version_id': 'broken',
              'version_label': 'v0',
              'recoverable': false,
            },
            {
              'role': 'data',
              'version_id': 'older',
              'version_label': 'v1',
              'recoverable': true,
            },
          ];
        await tester.pumpWidget(
          MaterialApp(
            home: AssetManagerPage(
              bridge: bridge,
              projects: const [
                {'id': 'project', 'name': 'Project'},
              ],
              projectId: 'project',
              initialFix: const {
                'target_entity_type': 'experiment',
                'target_entity_id': 'selected',
              },
            ),
          ),
        );
        await tester.pumpAndSettle();
        await tester.tap(find.text('⚠ 去绑定'));
        await tester.pump();
        await tester.pump(const Duration(milliseconds: 500));
        await tester.pump(const Duration(milliseconds: 500));
        expect(find.text('实验输入、环境与输出'), findsOneWidget);
        expect(find.text('not-json'), findsNothing);
        expect(find.text('已绑定版本（v0 · 快照待补充）'), findsWidgets);
        final seed = find.widgetWithText(TextFormField, '随机种子');
        await tester.ensureVisible(seed);
        await tester.enterText(seed, '99');
        await _tapVisible(tester, find.text('保存 · Ctrl+Enter'));
        final payload = bridge.calls
            .singleWhere(
              (call) => call.$1 == 'workbench/research/experiment_bind',
            )
            .$2;
        expect(payload['random_seed'], '99');
        for (final key in [
          'bindings',
          'parameters',
          'environment',
          'na_reasons',
        ]) {
          expect(payload.containsKey(key), isFalse);
        }
        expect(tester.takeException(), isNull);
      },
    );
  }

  for (final target in ['research_asset', 'experiment']) {
    testWidgets('submission fix routes to $target', (tester) async {
      final bridge = _SubmissionBridge();
      await tester.pumpWidget(
        MaterialApp(
          home: AssetManagerPage(
            bridge: bridge,
            projects: const [
              {'id': 'project', 'name': 'Study'},
            ],
            projectId: 'project',
            initialFix: {
              'target_entity_type': target,
              'target_entity_id': 'selected',
            },
          ),
        ),
      );
      await tester.pumpAndSettle();
      if (target == 'experiment') {
        expect(
          bridge.calls
              .singleWhere(
                (call) => call.$1 == 'workbench/research/experiment_detail',
              )
              .$2,
          {'experiment_id': 'selected'},
        );
        expect(find.text('Target experiment'), findsOneWidget);
      } else {
        expect(
          bridge.calls
              .singleWhere((call) => call.$1 == 'workbench/assets/detail')
              .$2,
          {'asset_id': 'selected'},
        );
      }
    });
  }
}
