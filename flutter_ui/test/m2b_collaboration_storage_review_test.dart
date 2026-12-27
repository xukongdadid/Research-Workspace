import 'dart:async';
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:youth_research_flutter_ui/app.dart';
import 'package:youth_research_flutter_ui/full_bridge_client.dart';
import 'package:youth_research_flutter_ui/collaboration_storage_pages.dart';
import 'package:youth_research_flutter_ui/version_baseline_card.dart';

void main() {
  test('authenticated timeout retries replay committed mutations', () async {
    final python = Platform.environment['DWS_TEST_PYTHON']!;
    final archive = await Directory.systemTemp.createTemp('dws-retry');
    final root = Directory.current.parent;
    final process = await Process.start(
      python,
      [
        '-u',
        '-c',
        r"""
import json, os, sys
from base64 import b64encode
from hashlib import sha256
from pathlib import Path
from youth_research.flutter_bridge import Bridge
from youth_research.application.auth_security_service import AuthSecurityService
from test_m2a_security_org_rbac import add_user

bridge = Bridge()
db = bridge.service.connection_manager
user = bridge.service.user_id
auth = AuthSecurityService(db)
with db.transaction() as conn:
    conn.execute("UPDATE users SET username='retry-fixture' WHERE id=?", (user,))
    conn.execute("INSERT INTO org_settings VALUES ('auth_mode','authenticated',?)", (auth.stamp(),))
auth.provision(user, 'Synthetic-Retry-87', force_change=False)
token = auth.login('retry-fixture', 'Synthetic-Retry-87')['auth_token']

def call(method, **params):
    return bridge.dispatch(method, {'auth_token': token, **params})

project = call('create_project', name='Retry project')['project_id']
payload = b'Research output'
source = Path(os.environ['YOUTH_RESEARCH_DATA_DIR']).parent / 'output.txt'
source.write_bytes(payload)
asset = bridge._actor_bridge.service.research.add_asset(user_id=user, project_id=project,
    name='Output', asset_type='other', source_path=source, storage_mode='managed_copy',
    classification_reason='Plain research output')
with db.read_connection() as conn:
    version = conn.execute('SELECT id FROM asset_versions WHERE asset_id=?', (asset,)).fetchone()[0]
check = call('workbench/research/pre_submission_check', project_id=project,
    asset_ids=[asset], confirmed=True)
assert check['status'] == 'passed', check
check = check['id']
advisor = add_user(db, auth, 'retry-advisor')
auth.provision(advisor, 'Synthetic-Retry-87', force_change=False)
advisor_token = auth.login('retry-advisor', 'Synthetic-Retry-87')['auth_token']
call('collab/project_member_upsert', project_id=project, user_id=advisor,
    project_role='advisor', can_approve=True)
init = dict(project_id=project, file_name='output.txt', expected_size=len(payload),
    expected_sha256=sha256(payload).hexdigest(), asset_id=asset, asset_version_id=version)
upload = call('storage/upload_init', **init)['upload_id']
call('storage/upload_chunk', upload_id=upload, chunk_index=0, data_base64=b64encode(payload).decode())
call('storage/upload_complete', upload_id=upload)
freeze = dict(project_id=project, title='Candidate', upload_ids=[upload], precheck_run_id=check)
config = dict(token=token, advisor=advisor_token, init=init, freeze=freeze,
    note=dict(project_id=project, title='Shared note', content_markdown='Shared output', confirmed=True),
    comment=dict(project_id=project, target_type='project', target_id=project, body_text='Feedback'),
    stage=dict(project_id=project, to_stage='Review'))

tables = {
    'submission/freeze': 'submission_packages',
    'storage/upload_init': 'upload_sessions',
    'collab/share_note': 'project_shared_notes',
    'collab/add_comment': 'project_comments',
    'collab/project_update_stage': 'project_stage_gates',
    'submission/review': 'submission_reviews',
}

seen = {}
for line in sys.stdin:
    req = json.loads(line)
    method, params = req['method'], req['params']
    if method == 'fixture':
        print(json.dumps(dict(id=req['id'], ok=True, result=config)), flush=True)
        continue
    op = params['_operation_id']
    result = bridge.dispatch(method, params)
    if method not in tables:
        print(json.dumps(dict(id=req['id'], ok=True, result=result)), flush=True)
        continue
    if method not in seen:
        seen[method] = (op, result)
        print(json.dumps(dict(id=req['id'], simulate_timeout=True)), flush=True)
        continue
    first_op, first_result = seen[method]
    assert result == first_result
    table = tables[method]
    with db.read_connection() as conn:
        count = conn.execute(f'SELECT count(*) FROM {table}').fetchone()[0]
    print(json.dumps(dict(id=req['id'], ok=True, result=dict(operation_id=op,
        first_operation_id=first_op, count=count, data=result))), flush=True)
""",
      ],
      workingDirectory: root.path,
      environment: {
        'PYTHONPATH': [
          root.path,
          'src',
          'tests',
        ].join(Platform.isWindows ? ';' : ':'),
        'YOUTH_RESEARCH_DATA_DIR': Directory.fromUri(
          archive.uri.resolve('archive/'),
        ).path,
        'PYTHONUTF8': '1',
        'PYTHONDONTWRITEBYTECODE': '1',
      },
    );
    final client = FullBridgeClient(
      processStarter: () async => process,
      responseTimeout: (response, timeout, onTimeout) async {
        final envelope = await response;
        return envelope['simulate_timeout'] == true ? onTimeout() : envelope;
      },
    );
    try {
      final config = await client.request('fixture');
      client.authenticatedToken = config['token'] as String;
      String? submissionId;
      for (final (method, key, count) in [
        ('submission/freeze', 'freeze', 1),
        ('storage/upload_init', 'init', 2),
        ('collab/share_note', 'note', 1),
        ('collab/add_comment', 'comment', 1),
        ('collab/project_update_stage', 'stage', 1),
      ]) {
        final params = config[key] as Map<String, dynamic>;
        await expectLater(
          client.request(method, params),
          throwsA(isA<FullBridgeException>()),
        );
        final result = await client.request(method, {
          for (final key in params.keys.toList().reversed) key: params[key],
        });
        expect(result['operation_id'], result['first_operation_id']);
        expect(result['count'], count);
        if (method == 'submission/freeze') {
          submissionId =
              (result['data'] as Map<String, dynamic>)['submission_id']
                  as String;
        }
      }
      await client.request('submission/submit', {
        'submission_id': submissionId,
      });
      client.authenticatedToken = config['advisor'] as String;
      final review = {
        'submission_id': submissionId,
        'decision': 'comment',
        'comment_text': 'Review feedback',
      };
      await expectLater(
        client.request('submission/review', review),
        throwsA(isA<FullBridgeException>()),
      );
      final result = await client.request('submission/review', review);
      expect(result['operation_id'], result['first_operation_id']);
      expect(result['count'], 1);
    } finally {
      await client.dispose();
      await process.exitCode;
      await archive.delete(recursive: true);
    }
  });

  testWidgets('L3 page shows bibliography and a live access failure', (
    tester,
  ) async {
    var revoked = false;
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: StudentReadingL3Page(
            loadProjects: () async => [
              {
                'project_id': 'p1',
                'owner_id': 'u1',
                'name': 'Project',
                'owner_name': 'Student',
              },
              {
                'project_id': 'p2',
                'owner_id': 'u1',
                'name': 'Second',
                'owner_name': 'Student',
              },
            ],
            loadReading: (project, student) async {
              expect(student, 'u1');
              if (revoked) throw StateError(restrictedAccessMessage);
              expect(project, 'p1');
              return [
                {
                  'title': 'Visible paper',
                  'doi': '10.1234/example',
                  'reading_state': 'reading',
                },
              ];
            },
          ),
        ),
      ),
    );
    await tester.pumpAndSettle();
    expect(find.text(l3PrivacyNotice), findsOneWidget);
    await tester.tap(find.byType(DropdownButton<String>));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Project · Student').last);
    await tester.pumpAndSettle();
    expect(find.text('Visible paper'), findsOneWidget);
    expect(find.text('10.1234/example'), findsOneWidget);
    revoked = true;
    await tester.tap(find.byType(DropdownButton<String>));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Second · Student').last);
    await tester.pumpAndSettle();
    expect(find.text(restrictedAccessMessage), findsOneWidget);
    expect(find.text('Visible paper'), findsNothing);
  });

  testWidgets('schema baseline displays 1.20.0', (tester) async {
    await tester.pumpWidget(
      const MaterialApp(
        home: Scaffold(
          body: VersionBaselineCard(
            baseline: {'schema_version': '1.20.0', 'version_consistent': true},
          ),
        ),
      ),
    );
    expect(find.text('1.20.0'), findsOneWidget);
  });

  testWidgets(
    'project stage, notes, search, and notification reopen use bridge routes',
    (tester) async {
      final calls = <String>[];
      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: CollaborationWorkbench(
              request: (method, params) async {
                calls.add(method);
                return switch (method) {
                  'collab/projects' => {
                    'items': [
                      {
                        'id': 'p',
                        'name': 'Project',
                        'project_roles': ['owner'],
                      },
                    ],
                  },
                  'collab/project_detail' => {
                    'name': 'Project',
                    'current_stage': 'Design',
                    'members': [
                      {
                        'display_name': 'Advisor',
                        'project_role': 'advisor',
                        'status': 'active',
                      },
                    ],
                    'history': [
                      {
                        'from_stage': 'Idea',
                        'to_stage': 'Design',
                        'summary_notes': 'Approved',
                      },
                    ],
                  },
                  'submission/list' => {'items': []},
                  'collab/search' => {
                    'items': [
                      {'title': 'Visible note', 'type': 'shared_note'},
                    ],
                  },
                  'collab/notifications_list' => {
                    'items': [
                      {'notification_id': 'n', 'title': 'Review ready'},
                    ],
                  },
                  'collab/notification_open' => throw StateError(
                    restrictedAccessMessage,
                  ),
                  'collab/share_note' => {'note_id': 'note'},
                  _ => throw StateError(method),
                };
              },
            ),
          ),
        ),
      );
      await tester.pumpAndSettle();
      await tester.tap(find.byType(DropdownButton<String>));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Project').last);
      await tester.pumpAndSettle();
      expect(find.text('Approved'), findsOneWidget);
      expect(find.text('Advisor'), findsOneWidget);
      await tester.tap(find.text('Confirm and share note'));
      await tester.pumpAndSettle();
      expect(calls, isNot(contains('collab/share_note')));
      await tester.enterText(find.byType(TextField).at(1), 'Title');
      await tester.enterText(find.byType(TextField).at(2), 'Exact shared note');
      await tester.tap(find.text('Confirm'));
      await tester.pumpAndSettle();
      expect(calls, contains('collab/share_note'));
      await tester.enterText(find.byType(TextField).first, 'Visible');
      await tester.testTextInput.receiveAction(TextInputAction.done);
      await tester.pumpAndSettle();
      expect(find.text('Visible note'), findsOneWidget);
      await tester.tap(find.byTooltip('Collaboration notifications'));
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 300));
      await tester.tap(find.text('Review ready'));
      await tester.pumpAndSettle();
      expect(calls, contains('collab/notification_open'));
      expect(find.textContaining(restrictedAccessMessage), findsOneWidget);
    },
  );

  testWidgets(
    'freeze confirms the exact versions and opens an immutable archive timeline',
    (tester) async {
      tester.view.physicalSize = const Size(1100, 900);
      tester.view.devicePixelRatio = 1;
      addTearDown(tester.view.resetPhysicalSize);
      addTearDown(tester.view.resetDevicePixelRatio);
      String state = 'frozen';
      final calls = <String>[];
      final candidate = <String, dynamic>{
        'submission_id': 'candidate',
        'project_id': 'project',
        'title': 'Package',
        'round_number': 2,
        'require_lead_final': true,
        'manifest': {
          'items': [
            {
              'relative_path': 'files/version/data.txt',
              'sha256': 'verified hash',
            },
          ],
        },
        'reviews': [
          {
            'decision': 'approve',
            'reviewer_role': 'advisor',
            'comment_text': 'Reviewed',
          },
        ],
      };
      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: CollaborationWorkbench(
              request: (method, params) async {
                calls.add(method);
                switch (method) {
                  case 'collab/projects':
                    return {
                      'items': [
                        {
                          'id': 'project',
                          'name': 'Project',
                          'project_roles': ['owner', 'advisor', 'subject_lead'],
                        },
                      ],
                    };
                  case 'collab/project_detail':
                    return {
                      'can_approve': true,
                      'members': [
                        {
                          'display_name': 'Reviewer',
                          'project_role': 'advisor',
                          'status': 'active',
                        },
                      ],
                    };
                  case 'submission/list':
                    return {'items': []};
                  case 'collab/submission_options':
                    return {
                      'uploads': [
                        {
                          'upload_id': 'upload-id',
                          'file_name': 'data.txt',
                          'asset_version_id': 'version',
                        },
                      ],
                      'prechecks': [
                        {
                          'precheck_run_id': 'check-id',
                          'status': 'passed',
                          'created_at': 'today',
                        },
                      ],
                    };
                  case 'submission/freeze':
                    expect(params['upload_ids'], ['upload-id']);
                    expect(params['precheck_run_id'], 'check-id');
                    return {...candidate, 'status': state};
                  case 'submission/submit':
                    state = 'submitted';
                    return {};
                  case 'submission/review':
                    if (params['decision'] == 'approve') {
                      state = 'advisor_approved';
                    } else if (params['decision'] == 'lead_final_approve') {
                      state = 'final_approved';
                    }
                    return {};
                  case 'submission/detail':
                    return {...candidate, 'status': state};
                  case 'archive/finalize':
                    state = 'archived';
                    return {
                      'id': 'archive-id',
                      'archive_no': 'DWS-test-v2',
                      'revision_number': 2,
                      'timeline': [
                        {
                          'archive_no': 'DWS-test-v1',
                          'revision_number': 1,
                          'archived_at': 'yesterday',
                        },
                        {
                          'archive_no': 'DWS-test-v2',
                          'revision_number': 2,
                          'archived_at': 'today',
                        },
                      ],
                    };
                  default:
                    throw StateError(method);
                }
              },
            ),
          ),
        ),
      );
      await tester.pumpAndSettle();
      await tester.tap(find.byType(DropdownButton<String>));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Project').last);
      await tester.pumpAndSettle();
      await tester.tap(find.text('Freeze submission'));
      await tester.pumpAndSettle();
      await tester.enterText(
        find.widgetWithText(TextField, 'Submission title'),
        'Package',
      );
      await tester.tap(
        find.descendant(
          of: find.byType(AlertDialog),
          matching: find.byType(DropdownButton<String>),
        ),
      );
      await tester.pumpAndSettle();
      await tester.tap(find.text('today · passed').last);
      await tester.pumpAndSettle();
      await tester.tap(find.text('data.txt'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Review visibility'));
      await tester.pumpAndSettle();
      expect(find.text('data.txt · version'), findsOneWidget);
      expect(find.text('Reviewer · advisor'), findsOneWidget);
      expect(calls, isNot(contains('submission/freeze')));
      await tester.tap(find.text('Freeze package'));
      await tester.pumpAndSettle();
      expect(find.text('files/version/data.txt'), findsOneWidget);
      await tester.tap(find.text('Submit'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Approve'));
      await tester.pumpAndSettle();
      expect(find.text('Subject lead final approval required'), findsOneWidget);
      expect(find.text('Finalize archive'), findsNothing);
      await tester.tap(find.text('Final approval'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Finalize archive'));
      await tester.pumpAndSettle();
      expect(find.text('DWS-test-v2 · v2'), findsOneWidget);
      expect(find.text('DWS-test-v1'), findsOneWidget);
    },
  );

  testWidgets(
    'upload dialog skips received chunks and displays SHA-256 verification',
    (tester) async {
      final directory = Directory.systemTemp.createTempSync('dws-upload-test');
      addTearDown(() => directory.deleteSync(recursive: true));
      final source = File.fromUri(directory.uri.resolve('script.py'))
        ..writeAsStringSync('abc');
      final completed = Completer<void>();
      final chunks = <int>[];
      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: ResumableUploadDialog(
              projectId: 'project',
              request: (method, params) async {
                switch (method) {
                  case 'storage/upload_init':
                    expect(params['file_name'], 'script.py');
                    expect(params['expected_size'], 3);
                    expect(params.containsKey('asset_id'), isFalse);
                    expect(params.containsKey('asset_version_id'), isFalse);
                    expect(
                      params['expected_sha256'],
                      'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad',
                    );
                    return {
                      'upload_id': 'resumable',
                      'expected_sha256': params['expected_sha256'],
                      'total_chunks': 2,
                      'chunk_size': 2,
                      'received_chunks': [1],
                    };
                  case 'storage/upload_chunk':
                    chunks.add(params['chunk_index'] as int);
                    expect(params['data_base64'], 'YWI=');
                    return {};
                  case 'storage/upload_complete':
                    completed.complete();
                    return {'sha256_verified': true};
                  default:
                    throw StateError(method);
                }
              },
            ),
          ),
        ),
      );
      await tester.enterText(
        find.widgetWithText(TextField, 'Local file path'),
        source.path,
      );
      await tester.enterText(
        find.widgetWithText(TextField, 'Asset ID'),
        ' ',
      );
      await tester.enterText(
        find.widgetWithText(TextField, 'Asset version ID'),
        ' ',
      );
      await tester.runAsync(() async {
        await tester.tap(find.text('Upload or resume'));
      });
      for (
        var attempt = 0;
        attempt < 100 && !completed.isCompleted;
        attempt++
      ) {
        await tester.runAsync(
          () => Future<void>.delayed(const Duration(milliseconds: 20)),
        );
        await tester.pump();
        if (find.byType(SelectableText).evaluate().isNotEmpty) break;
      }
      await tester.pumpAndSettle();
      final message = tester
          .widget<SelectableText>(find.byType(SelectableText))
          .data;
      expect(completed.isCompleted, isTrue, reason: message);
      expect(chunks, [0]);
      expect(find.textContaining('SHA-256 verified'), findsOneWidget);
    },
  );
}
