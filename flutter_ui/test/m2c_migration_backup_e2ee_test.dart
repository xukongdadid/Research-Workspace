import 'dart:async';
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:youth_research_flutter_ui/collaboration_storage_pages.dart';
import 'package:youth_research_flutter_ui/migration_backup_pages.dart';
import 'package:youth_research_flutter_ui/full_bridge_client.dart';
import 'package:youth_research_flutter_ui/version_baseline_card.dart';

void main() {
  WidgetController.hitTestWarningShouldBeFatal = true;
  test(
    'live bridge injects scoped reauth for migration and life consent',
    () async {
      final python = Platform.environment['DWS_TEST_PYTHON']!;
      final root = Directory.current.parent;
      final archive = await Directory.systemTemp.createTemp('dws-m2c-reauth');
      final environment = {
        'PYTHONPATH': '${root.path}${Platform.pathSeparator}src',
        'YOUTH_RESEARCH_DATA_DIR': archive.path,
        'PYTHONUTF8': '1',
      };
      const password = 'Synthetic-Migration-42';
      Process? process;
      final client = FullBridgeClient(
        processStarter: () async => process = await Process.start(
          python,
          ['-u', 'scripts/flutter_full_bridge.py'],
          workingDirectory: root.path,
          environment: environment,
        ),
      );
      try {
        final setup = await Process.run(
          python,
          [
            '-c',
            """
from youth_research.flutter_bridge import Bridge
from youth_research.application.auth_security_service import AuthSecurityService
b = Bridge()
db = b.service.connection_manager
auth = AuthSecurityService(db)
user = b.service.user_id
stamp = auth.stamp()
with db.transaction() as c:
    c.execute("UPDATE users SET username='m2c-owner' WHERE id=?", (user,))
    c.execute("INSERT INTO org_settings VALUES ('auth_mode','authenticated',?)", (stamp,))
    c.execute("INSERT INTO role_grants(id,user_id,role_name,scope_type,granted_by,valid_from,created_at) VALUES ('m2c-grant',?,'student','global',?,?,?)", (user,user,stamp,stamp))
    c.execute("INSERT INTO literature_items(id,user_id,title,visibility_level,created_at,updated_at) VALUES ('m2c-lit',?,'Fixture','L2',?,?)", (user,stamp,stamp))
auth.provision(user, '$password', force_change=False)
""",
          ],
          workingDirectory: root.path,
          environment: environment,
        );
        expect(setup.exitCode, 0, reason: setup.stderr.toString());
        await client.request('session/current');
        final login = await client.request('auth/login', {
          'username': 'm2c-owner',
          'password': password,
        });
        client.authenticatedToken = login['auth_token'] as String;
        final project = await client.request('create_project', {
          'name': 'Migration destination',
        });
        final scopes = <String>[];
        client.onReauthRequired = (scope) async {
          scopes.add(scope);
          final response = await client.request('auth/verify_reauth', {
            'auth_token': login['auth_token'],
            'credential': password,
            'action_scope': scope,
          });
          return response['reauth_token'] as String;
        };
        final migration = await client.request('migration/execute', {
          'target_project_id': project['project_id'],
          'operation_id': 'live-reauth-migration',
          'selected_items': ['literature_item:m2c-lit'],
          'confirm_shareable': true,
        });
        expect(migration['migrated_count'], 1);
        final consent = await client.request('life_sync/set_consent', {
          'consent_enabled': false,
        });
        expect(consent['consent_enabled'], false);
        expect(scopes, ['migration/execute', 'life_sync/set_consent']);
      } finally {
        await client.dispose();
        await process?.exitCode.timeout(
          const Duration(seconds: 3),
          onTimeout: () => -1,
        );
        await archive.delete(recursive: true);
      }
    },
    skip: Platform.environment['DWS_TEST_PYTHON'] == null,
  );

  testWidgets(
    'migration confirms a selected conflict and renders reconciliation',
    (tester) async {
      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: SingleChildScrollView(
              child: SelectiveMigrationPanel(
                request: (route, params) async {
                  if (route == 'migration/preview') {
                    expect(params['target_project_id'], 'target');
                    return {
                      'excluded_life_count': 2,
                      'items': [
                        {
                          'key': 'paper:source',
                          'label': 'Research paper',
                          'entity_type': 'paper',
                          'conflict': {'count': 1},
                        },
                      ],
                    };
                  }
                  expect(route, 'migration/execute');
                  expect(params['confirm_shareable'], isTrue);
                  expect(params['operation_id'], isNotEmpty);
                  expect(params['selected_items'], ['paper:source']);
                  expect(params['decisions'], {'paper:source': 'create_copy'});
                  return {
                    'items': [
                      {
                        'entity_type': 'paper',
                        'entity_id': 'source',
                        'action_taken': 'kept_copy',
                      },
                    ],
                  };
                },
              ),
            ),
          ),
        ),
      );
      await tester.enterText(find.byType(TextField), 'target');
      await tester.tap(find.text('预览可迁移条目'));
      await tester.pumpAndSettle();
      expect(find.textContaining('已自动剔除生活隐私数据，绝不上传'), findsOneWidget);
      await tester.tap(find.text('Research paper'));
      await tester.pumpAndSettle();
      await tester.tap(find.byType(DropdownButton<String>));
      await tester.pumpAndSettle();
      await tester.tap(find.text('create_copy').last);
      await tester.pumpAndSettle();
      await tester.tap(find.text('执行迁移'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('确认并验证身份'));
      await tester.pumpAndSettle();
      expect(find.text('kept_copy'), findsOneWidget);
    },
  );

  testWidgets('editing the target invalidates the migration preview', (
    tester,
  ) async {
    final previewTargets = <Object?>[];
    final executeTargets = <Object?>[];
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: SelectiveMigrationPanel(
            request: (route, params) async {
              final target = params['target_project_id'];
              if (route == 'migration/preview') {
                previewTargets.add(target);
                return {
                  'items': [
                    {'key': 'paper:source', 'label': 'Research paper'},
                  ],
                };
              }
              expect(route, 'migration/execute');
              executeTargets.add(target);
              expect(params['selected_items'], ['paper:source']);
              return {'items': []};
            },
          ),
        ),
      ),
    );

    final target = find.byType(TextField);
    final preview = find.text('预览可迁移条目');
    final paper = find.text('Research paper');
    final execute = find.widgetWithText(FilledButton, '执行迁移');

    await tester.enterText(target, 'A');
    await tester.tap(preview);
    await tester.pumpAndSettle();
    await tester.tap(paper);
    await tester.pumpAndSettle();
    expect(tester.widget<FilledButton>(execute).onPressed, isNotNull);

    await tester.enterText(target, 'B');
    await tester.pumpAndSettle();
    expect(paper, findsNothing);
    expect(tester.widget<FilledButton>(execute).onPressed, isNull);
    await tester.tap(execute);
    await tester.pumpAndSettle();
    expect(executeTargets, isEmpty);

    await tester.tap(preview);
    await tester.pumpAndSettle();
    expect(previewTargets, ['A', 'B']);
    expect(tester.widget<FilledButton>(execute).onPressed, isNull);
    expect(tester.widget<CheckboxListTile>(find.byType(CheckboxListTile)).value,
        isFalse);
    await tester.tap(paper);
    await tester.pumpAndSettle();
    await tester.tap(execute);
    await tester.pumpAndSettle();
    await tester.tap(find.text('确认并验证身份'));
    await tester.pumpAndSettle();
    expect(executeTargets, ['B']);
  });

  testWidgets('research backup verifies the server domain independently', (
    tester,
  ) async {
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: LifeBackupDrillPanel(
            domain: 'research_server',
            request: (route, params) async {
              expect(params['domain'], 'research_server');
              expect(params['passphrase'], 'research passphrase');
              if (route == 'ops/backup_create') {
                return {'backup_id': 'research'};
              }
              expect(params['backup_id'], 'research');
              return {
                'status': 'passed',
                'db_integrity_ok': true,
                'foreign_key_ok': true,
                'files_checked': 2,
                'files_mismatch': 0,
                'rbac_smoke_ok': true,
                'schema_version': '1.20.0',
              };
            },
          ),
        ),
      ),
    );
    await tester.enterText(find.byType(TextField), 'research passphrase');
    await tester.tap(find.text('创建加密备份'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('恢复演练'));
    await tester.pumpAndSettle();
    expect(find.text('科研服务器加密备份'), findsOneWidget);
    expect(find.textContaining('权限隔离 true'), findsOneWidget);
    expect(find.textContaining('文件不匹配 0'), findsOneWidget);
  });

  testWidgets('life backup drill displays persisted failure details', (
    tester,
  ) async {
    final calls = <String>[];
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: LifeBackupDrillPanel(
            request: (route, params) async {
              calls.add(route);
              expect(params['domain'], 'life_local');
              expect(params['passphrase'], 'test passphrase');
              if (route == 'ops/backup_create') {
                return {'backup_id': 'backup-1'};
              }
              expect(params['backup_id'], 'backup-1');
              return {
                'status': 'failed',
                'created_at': '2026-12-19',
                'files_checked': 2,
                'files_mismatch': 1,
                'db_integrity_ok': false,
                'foreign_key_ok': false,
                'rbac_smoke_ok': false,
                'schema_version': '1.20.0',
              };
            },
          ),
        ),
      ),
    );
    await tester.enterText(find.byType(TextField), 'test passphrase');
    await tester.tap(find.text('创建加密备份'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('恢复演练'));
    await tester.pumpAndSettle();
    expect(calls, ['ops/backup_create', 'ops/recovery_drill']);
    expect(find.textContaining('failed'), findsOneWidget);
    expect(find.textContaining('文件不匹配 1'), findsOneWidget);
  });

  testWidgets('life sync is off and requires acknowledgement', (tester) async {
    final routes = <String>[];
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: LifeSyncConsentPanel(
            request: (route, params) async {
              routes.add(route);
              return {'consent_enabled': false};
            },
          ),
        ),
      ),
    );
    await tester.pumpAndSettle();
    expect(
      tester.widget<SwitchListTile>(find.byType(SwitchListTile)).value,
      false,
    );
    await tester.tap(find.byType(SwitchListTile));
    await tester.pumpAndSettle();
    expect(
      tester.widget<FilledButton>(find.byType(FilledButton)).onPressed,
      null,
    );
    expect(routes, ['life_sync/status']);
  });

  testWidgets('schema baseline displays 1.20.0', (tester) async {
    await tester.pumpWidget(
      const MaterialApp(home: Scaffold(body: VersionBaselineCard())),
    );
    expect(find.text('1.20.0'), findsOneWidget);
  });

  testWidgets('closing an active upload aborts its reservation', (
    tester,
  ) async {
    final directory = Directory.systemTemp.createTempSync('dws-m2c-upload');
    addTearDown(() => directory.deleteSync(recursive: true));
    final file = File.fromUri(directory.uri.resolve('sample.txt'))
      ..writeAsStringSync('data');
    final transfer = Completer<Map<String, dynamic>>();
    final started = Completer<void>();
    final aborted = <String>[];

    await tester.pumpWidget(
      MaterialApp(
        home: Builder(
          builder: (context) => Scaffold(
            body: TextButton(
              onPressed: () => showDialog<void>(
                context: context,
                builder: (_) => ResumableUploadDialog(
                  projectId: 'project',
                  request: (route, params) async {
                    switch (route) {
                      case 'storage/upload_init':
                        expect(params.containsKey('asset_id'), false);
                        expect(params.containsKey('asset_version_id'), false);
                        return {
                          'upload_id': 'reserved',
                          'expected_sha256': params['expected_sha256'],
                          'total_chunks': 1,
                          'chunk_size': 4,
                          'received_chunks': <int>[],
                        };
                      case 'storage/upload_chunk':
                        started.complete();
                        return transfer.future;
                      case 'storage/upload_abort':
                        aborted.add(params['upload_id'] as String);
                        return {};
                      default:
                        fail('Unexpected request: $route');
                    }
                  },
                ),
              ),
              child: const Text('Open upload'),
            ),
          ),
        ),
      ),
    );
    await tester.tap(find.text('Open upload'));
    await tester.pumpAndSettle();
    await tester.enterText(
      find.widgetWithText(TextField, 'Local file path'),
      file.path,
    );
    await tester.runAsync(() async {
      await tester.tap(find.text('Upload or resume'));
    });
    for (var attempt = 0; attempt < 100 && !started.isCompleted; attempt++) {
      await tester.runAsync(
        () => Future<void>.delayed(const Duration(milliseconds: 20)),
      );
      await tester.pump();
    }
    expect(started.isCompleted, isTrue);
    await tester.tap(find.text('Close'));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 400));
    expect(aborted, ['reserved']);
    transfer.complete({});
    await tester.pumpAndSettle();
  });

  testWidgets('review-only advisors can request changes but cannot approve', (
    tester,
  ) async {
    const candidate = {
      'submission_id': 'candidate',
      'title': 'Candidate',
      'round_number': 1,
      'status': 'submitted',
    };
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: CollaborationWorkbench(
            request: (route, _) async => switch (route) {
              'collab/projects' => {
                'items': [
                  {
                    'id': 'project',
                    'name': 'Advised project',
                    'project_roles': ['advisor'],
                  },
                ],
              },
              'collab/project_detail' => {
                'can_collaborate': true,
                'can_approve': false,
              },
              'submission/list' => {
                'items': [candidate],
              },
              'submission/detail' => candidate,
              _ => throw StateError(route),
            },
          ),
        ),
      ),
    );
    await tester.pumpAndSettle();
    await tester.tap(find.byType(DropdownButton<String>));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Advised project').last);
    await tester.pumpAndSettle();
    await tester.tap(find.text('Candidate'));
    await tester.pumpAndSettle();
    expect(find.text('Request changes'), findsOneWidget);
    expect(find.text('Approve'), findsNothing);
  });
}
