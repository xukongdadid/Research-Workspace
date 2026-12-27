import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:youth_research_flutter_ui/app.dart';
import 'package:youth_research_flutter_ui/auth_security_pages.dart';
import 'package:youth_research_flutter_ui/full_app.dart';
import 'package:youth_research_flutter_ui/full_bridge_client.dart';
import 'package:youth_research_flutter_ui/org_audit_admin_pages.dart';
import 'package:youth_research_flutter_ui/reader_draft_store.dart';

class _AuthenticatedBridge extends FullBridgeClient {
  _AuthenticatedBridge({this.mfa = false});
  final bool mfa;
  final routes = <String>[];

  @override
  Future<Map<String, dynamic>> request(
    String method, [
    Map<String, dynamic> params = const {},
  ]) async {
    routes.add(method);
    return switch (method) {
      'session/current' => {
        'auth_mode': 'authenticated',
        'storage': <String, dynamic>{},
      },
      'auth/login' => {'auth_token': 'fixture', 'state': 'active'},
      'auth/current' => {
        'user_id': 'student',
        'session_id': 'session',
        'roles': ['student'],
        'mfa_enabled': mfa,
      },
      'auth/verify_reauth' => {'reauth_token': 'proof'},
      'auth/mfa_rotate' => {
        'manual_key': 'NEWKEY',
        'recovery_codes': ['new-code'],
      },
      'auth/sessions' || 'org/list_units' || 'audit/list' => {'value': []},
      _ => <String, dynamic>{},
    };
  }
}

void main() {
  test('clearing one authenticated journal preserves other users', () {
    final archive = Directory.systemTemp.createTempSync('dws-drafts-');
    addTearDown(() => archive.deleteSync(recursive: true));
    final first = ReaderDraftStore(archive.path, userId: 'primary');
    final second = ReaderDraftStore(archive.path, userId: 'second');
    first.save('literature', null, '', {'text': 'first'});
    second.save('literature', null, '', {'text': 'second'});
    first.clearAll();
    expect(first.directory.listSync(), isEmpty);
    expect(second.directory.listSync(), hasLength(1));
  });

  test(
    'real FullBridgeClient envelope carries authenticated governance requests',
    () async {
      final python = Platform.environment['DWS_TEST_PYTHON']!;
      final archive = await Directory.systemTemp.createTemp(
        'dws-m2a-envelope-',
      );
      final root = Directory.current.parent;
      final environment = {
        'PYTHONPATH': '${root.path}${Platform.pathSeparator}src',
        'YOUTH_RESEARCH_DATA_DIR': archive.path,
        'PYTHONUTF8': '1',
        'PYTHONDONTWRITEBYTECODE': '1',
      };
      Process? startedProcess;
      final client = FullBridgeClient(
        processStarter: () async {
          startedProcess = await Process.start(
            python,
            ['-u', 'scripts/flutter_full_bridge.py'],
            workingDirectory: root.path,
            environment: environment,
          );
          return startedProcess!;
        },
      );
      try {
        final setup = await Process.run(
          python,
          [
            '-c',
            """
from youth_research.flutter_bridge import Bridge
from youth_research.application.auth_security_service import AuthSecurityService
from uuid import uuid4
b = Bridge()
db = b.service.connection_manager
auth = AuthSecurityService(db)
user = b.service.user_id
with db.transaction() as c:
    c.execute("UPDATE users SET username='envelope-fixture' WHERE id=?", (user,))
    c.execute("INSERT INTO org_settings VALUES ('auth_mode','authenticated',?)", (auth.stamp(),))
    c.execute("INSERT INTO role_grants(id,user_id,role_name,scope_type,granted_by,valid_from,created_at) VALUES (?,?,'student','global',?,?,?)",
              (str(uuid4()), user, user, auth.stamp(), auth.stamp()))
auth.provision(user, 'Synthetic-Envelope-87', force_change=False)
""",
          ],
          workingDirectory: root.path,
          environment: environment,
        );
        expect(setup.exitCode, 0, reason: setup.stderr.toString());
        expect(
          (await client.request('session/current'))['auth_mode'],
          'authenticated',
        );
        final login = await client.request('auth/login', {
          'username': 'envelope-fixture',
          'password': 'Synthetic-Envelope-87',
        });
        final token = login['auth_token'] as String;
        client.authenticatedToken = token;
        final identity = await client.request('auth/status', {
          'auth_token': token,
        });
        expect(identity['roles'], ['student']);
        final mfa = await client.request('auth/mfa_setup', {
          'auth_token': token,
        });
        final factor = await Process.run(
          python,
          [
            '-c',
            'import base64,sys,time; from youth_research.application.auth_security_service import totp; '
                'print(totp(base64.b32decode(sys.argv[1]), int(time.time()) // 30))',
            mfa['manual_key'] as String,
          ],
          workingDirectory: root.path,
          environment: environment,
        );
        expect(factor.exitCode, 0);
        final verified = await client.request('auth/mfa_verify', {
          'auth_token': token,
          'code': factor.stdout.toString().trim(),
        });
        expect(verified['state'], 'active');
        expect((await client.request('org/tree'))['value'], isEmpty);
        expect(
          securityRows(
            await client.request('audit/logs_list', {
              'filters': {'action': 'login'},
            }),
          ).single['action'],
          'login',
        );
        await client.request('auth/logout', {'auth_token': token});
        await expectLater(
          client.request('org/tree'),
          throwsA(isA<FullBridgeException>()),
        );
      } finally {
        await client.dispose();
        await startedProcess?.exitCode.timeout(
          const Duration(seconds: 3),
          onTimeout: () => -1,
        );
        for (var attempt = 0; attempt < 10; attempt++) {
          try {
            if (archive.existsSync()) {
              await archive.delete(recursive: true);
            }
            break;
          } on FileSystemException {
            if (attempt == 9) rethrow;
            await Future<void>.delayed(const Duration(milliseconds: 100));
          }
        }
      }
    },
    skip: Platform.environment['DWS_TEST_PYTHON'] == null,
  );

  testWidgets('authenticated shell switches between workbench and governance', (
    tester,
  ) async {
    tester.view.physicalSize = const Size(1400, 900);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    final bridge = _AuthenticatedBridge();
    await tester.pumpWidget(MaterialApp(home: FullAppShell(bridge: bridge)));
    await tester.pumpAndSettle();
    await tester.tap(find.text('登录'));
    await tester.pumpAndSettle();
    await tester.tap(find.widgetWithText(ListTile, '工作台'));
    await tester.pumpAndSettle();
    expect(find.text('科研进展'), findsWidgets);
    expect(bridge.routes, contains('home_snapshot'));
    await tester.tap(find.widgetWithText(ListTile, '组织成员'));
    await tester.pumpAndSettle();
    expect(find.byType(OrgMembersPage), findsOneWidget);
    await tester.tap(find.widgetWithText(ListTile, '安全审计'));
    await tester.pumpAndSettle();
    expect(find.byType(SecurityAuditPage), findsOneWidget);
    expect(bridge.authenticatedToken, 'fixture');
    await tester.pumpWidget(const SizedBox.shrink());
  });

  testWidgets('F32 masks credentials and shows a uniform sign-in error', (
    tester,
  ) async {
    var offline = false;
    await tester.pumpWidget(
      MaterialApp(
        home: AuthLoginPage(
          request: (route, params) async => throw Exception('账号或密码错误'),
          onSignedIn: (_) {},
          expired: true,
          onOffline: () => offline = true,
        ),
      ),
    );
    final fields = find.byType(TextField);
    expect(tester.widget<TextField>(fields.at(1)).obscureText, isTrue);
    await tester.tap(find.byTooltip('显示密码'));
    await tester.pump();
    expect(tester.widget<TextField>(fields.at(1)).obscureText, isFalse);
    await tester.tap(find.text('登录'));
    await tester.pumpAndSettle();
    expect(find.textContaining('账号或密码错误'), findsOneWidget);
    expect(find.textContaining('草稿已保护'), findsOneWidget);
    await tester.ensureVisible(find.text('离线使用仅个人工作台'));
    await tester.tap(find.text('离线使用仅个人工作台'));
    expect(offline, isTrue);
  });

  testWidgets('F33 six cells are required for TOTP confirmation', (
    tester,
  ) async {
    await tester.pumpWidget(
      const MaterialApp(home: Scaffold(body: MfaChallengeView())),
    );
    expect(
      tester
          .widget<FilledButton>(find.widgetWithText(FilledButton, '验证'))
          .onPressed,
      isNull,
    );
    for (var i = 0; i < 6; i++) {
      await tester.enterText(find.byKey(ValueKey('otp-$i')), '$i');
      await tester.pump();
    }
    expect(
      tester
          .widget<FilledButton>(find.widgetWithText(FilledButton, '验证'))
          .onPressed,
      isNotNull,
    );
  });

  testWidgets('switching factor mode clears both inputs', (tester) async {
    await tester.pumpWidget(
      const MaterialApp(
        home: Scaffold(body: MfaChallengeView(allowRecovery: true)),
      ),
    );
    await tester.enterText(find.byKey(const ValueKey('otp-0')), '4');
    await tester.tap(find.text('使用恢复码'));
    await tester.pumpAndSettle();
    await tester.enterText(find.byType(TextField), 'fixture-recovery');
    await tester.tap(find.text('使用验证码'));
    await tester.pumpAndSettle();
    expect(
      tester
          .widget<TextField>(find.byKey(const ValueKey('otp-0')))
          .controller!
          .text,
      isEmpty,
    );
    await tester.tap(find.text('使用恢复码'));
    await tester.pumpAndSettle();
    expect(
      tester.widget<TextField>(find.byType(TextField)).controller!.text,
      isEmpty,
    );
  });

  testWidgets('reauth without MFA omits the factor input', (tester) async {
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: ReauthDialog(
            request: (method, params) async => {'reauth_token': 'fixture'},
            actionScope: 'audit/logs_export',
          ),
        ),
      ),
    );
    expect(find.text('验证码或恢复码'), findsNothing);
    expect(find.byType(TextField), findsOneWidget);
  });

  testWidgets('F34 shows the current device and revokes the selected ID', (
    tester,
  ) async {
    String? revoked;
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: DeviceSessionsSection(
            devices: const [
              {
                'id': 'device-1',
                'device_name': 'Laptop',
                'os_name': 'Windows',
                'last_active_at': '2026-01-01',
                'is_current': true,
              },
            ],
            onRevoke: (id) => revoked = id,
          ),
        ),
      ),
    );
    expect(find.textContaining('当前设备'), findsOneWidget);
    await tester.tap(find.text('撤销'));
    expect(revoked, 'device-1');
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: ReauthDialog(
            request: (method, params) async => {'reauth_token': 'fixture'},
            actionScope: 'role_grant',
            mfa: true,
          ),
        ),
      ),
    );
    expect(find.text('重新验证身份'), findsOneWidget);
    expect(find.text('验证码或恢复码'), findsOneWidget);
  });

  testWidgets('F24 shows three organization panes', (tester) async {
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: OrgMembersPage(
            request: (method, params) async => {
              'value': [
                {'id': 'one', 'name': '学院', 'tier_level': 1},
                {'id': 'two', 'name': '课题组', 'tier_level': 2},
                {'id': 'three', 'name': '小组', 'tier_level': 3},
              ],
            },
          ),
        ),
      ),
    );
    await tester.pumpAndSettle();
    for (final label in ['组织树', '成员', '角色授权与指导关系', '小组', '历史署名将保留']) {
      expect(find.text(label), findsOneWidget);
    }
  });

  testWidgets('F35 renders audit identifiers without entity names', (
    tester,
  ) async {
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: SecurityAuditPage(
            request: (method, params) async => {
              'value': [
                {
                  'target_id': 'target-1',
                  'created_at': '2026-01-01',
                  'action': 'login',
                  'object_name': 'Private title',
                },
              ],
            },
          ),
        ),
      ),
    );
    await tester.pumpAndSettle();
    expect(find.text('target-1'), findsOneWidget);
    expect(find.text('Private title'), findsNothing);
  });

  testWidgets('F36 exposes account controls only on the admin destination', (
    tester,
  ) async {
    expect(securityDestinations({'admin'}), contains('账号管理'));
    expect(
      securityDestinations({'student'}),
      containsAll(['工作台', '安全审计', '组织成员']),
    );
    expect(
      securityDestinations({'auditor'}),
      unorderedEquals(['工作台', '账号与安全', '安全审计']),
    );
    expect(securityDestinations({'advisor'}), isNot(contains('账号管理')));
    expect(securityDestinations({'auditor'}), isNot(contains('组织成员')));
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: AdminAccountsPage(
            request: (method, params) async => {
              'value': [
                {
                  'id': 'one',
                  'display_name': 'Fixture account',
                  'account_status': 'active',
                },
              ],
            },
          ),
        ),
      ),
    );
    await tester.pumpAndSettle();
    await tester.tap(find.byTooltip('账号操作'));
    await tester.pumpAndSettle();
    expect(find.text('重置密码'), findsOneWidget);
    expect(find.text('撤销会话'), findsOneWidget);
    await tester.pumpWidget(
      const MaterialApp(home: Scaffold(body: RestrictedAccessView())),
    );
    expect(find.text('无权访问此内容或内容不存在'), findsOneWidget);
  });

  testWidgets('activation uses the confirmed dialog password', (tester) async {
    Map<String, dynamic>? activation;
    await tester.pumpWidget(
      MaterialApp(
        home: AuthLoginPage(
          request: (route, params) async {
            expect(route, 'auth/activate');
            activation = params;
            return {'auth_token': 'fixture', 'state': 'active'};
          },
          onSignedIn: (_) {},
        ),
      ),
    );
    final button = find.text('使用激活令牌');
    await tester.ensureVisible(button);
    await tester.tap(button);
    await tester.pumpAndSettle();
    final fields = find.descendant(
      of: find.byType(AlertDialog),
      matching: find.byType(TextField),
    );
    await tester.enterText(fields.at(0), 'one-time-token');
    await tester.enterText(fields.at(1), 'Dialog-Password-1');
    await tester.enterText(fields.at(2), 'Dialog-Password-1');
    await tester.pump();
    await tester.tap(find.text('激活'));
    await tester.pumpAndSettle();
    expect(activation?['activation_token'], 'one-time-token');
    expect(activation?['password'], 'Dialog-Password-1');
  });

  testWidgets('MFA rotation displays the new key and codes after reauth', (
    tester,
  ) async {
    final bridge = _AuthenticatedBridge(mfa: true);
    await tester.pumpWidget(MaterialApp(home: FullAppShell(bridge: bridge)));
    await tester.pumpAndSettle();
    await tester.tap(find.text('登录'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('更换验证器 / 重新生成恢复码'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('确认'));
    await tester.pumpAndSettle();
    expect(
      bridge.routes,
      containsAllInOrder(['auth/verify_reauth', 'auth/mfa_rotate']),
    );
    expect(find.textContaining('NEWKEY', findRichText: true), findsOneWidget);
  });

  testWidgets('admin opens the recovery outbox after reauth', (tester) async {
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: AdminAccountsPage(
            request: (route, params) async => switch (route) {
              'admin/list_accounts' => {'value': []},
              'auth/verify_reauth' => {'reauth_token': 'proof'},
              'admin/recovery_outbox' => {
                'items': [
                  {'username': 'recipient', 'recovery_token': 'delivery-token'},
                ],
              },
              _ => throw StateError(route),
            },
          ),
        ),
      ),
    );
    await tester.pumpAndSettle();
    await tester.tap(find.text('恢复令牌协助收件箱'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('确认'));
    await tester.pumpAndSettle();
    expect(
      find.textContaining('delivery-token', findRichText: true),
      findsOneWidget,
    );
  });

  testWidgets('advisor opens the selected project literature detail', (
    tester,
  ) async {
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: OrgMembersPage(
            showProjectLiterature: true,
            request: (route, params) async {
              if (route == 'content/literature_list' ||
                  route == 'content/literature_detail') {
                expect(params['project_id'], 'project-a');
                expect(params['owner_id'], 'student-a');
              }
              return switch (route) {
                'org/list_units' => {'value': []},
                'content/literature_projects' => {
                  'value': [
                    {
                      'project_id': 'project-a',
                      'owner_id': 'student-a',
                      'name': 'Project A',
                      'owner_name': 'Student A',
                    },
                  ],
                },
                'content/literature_list' => {
                  'value': [
                    {'id': 'paper-a', 'title': 'Shared paper'},
                  ],
                },
                'content/literature_detail' => {
                  'title': 'Shared paper',
                  'abstract': 'Project abstract',
                },
                _ => throw StateError(route),
              };
            },
          ),
        ),
      ),
    );
    await tester.pumpAndSettle();
    await tester.tap(find.text('团队授权文献'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Project A · Student A'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Shared paper'));
    await tester.pumpAndSettle();
    expect(find.text('Project abstract', findRichText: true), findsOneWidget);
  });
}
