import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:youth_research_flutter_ui/asset_traceability_widgets.dart';
import 'package:youth_research_flutter_ui/daily_review_page.dart';
import 'package:youth_research_flutter_ui/finance_page.dart';
import 'package:youth_research_flutter_ui/full_app.dart';
import 'package:youth_research_flutter_ui/full_bridge_client.dart';
import 'package:youth_research_flutter_ui/life_vault_widgets.dart';
import 'package:youth_research_flutter_ui/literature_library_page.dart';
import 'package:youth_research_flutter_ui/literature_reader_page.dart';
import 'package:youth_research_flutter_ui/models.dart';
import 'package:youth_research_flutter_ui/personal_finance_page.dart';
import 'package:youth_research_flutter_ui/reader_draft_store.dart';
import 'package:youth_research_flutter_ui/review_sync_panel.dart';
import 'package:youth_research_flutter_ui/workflow_workbench.dart';

class _VaultBridge extends FullBridgeClient {
  _VaultBridge({this.enabled = false, this.locked = false});
  bool enabled, locked;
  int minutes = 15;
  bool sync = false;
  bool switched = false;
  bool failReview = false;
  bool seedResearch = false;
  String? archivePath;
  bool seedReaderDraft = false;
  bool cleanupPending = false;
  bool warnOnEnable = false;
  final calls = <(String, JsonMap)>[];

  static const formal = {
    'kind': 'formal',
    'name': 'Formal',
    'profile_id': 'formal',
  };
  static const demo = {'kind': 'demo', 'name': 'Demo', 'profile_id': 'demo'};

  JsonMap get status => {
    'enabled': enabled,
    'locked': locked,
    'unlocked': enabled && !locked,
    'key_version': 1,
    'auto_lock_minutes': minutes,
    'key_fingerprint': 'test fingerprint',
    'sync_enabled': sync,
    'cleanup_pending': cleanupPending,
  };

  List<JsonMap> payloads(String method) => [
    for (final (name, params) in calls)
      if (name == method) params,
  ];

  @override
  Future<JsonMap> request(String method, [JsonMap params = const {}]) async {
    calls.add((method, {...params}));
    switch (method) {
      case 'session/current':
        return {
          'storage': {
            ...switched ? demo : formal,
            if (archivePath != null) 'data_dir': archivePath,
          },
          'can_manage': true,
        };
      case 'workbench/reader/draft':
        if (seedReaderDraft && !params.containsKey('payload')) {
          return {
            'payload': {'text': 'Draft seed'},
          };
        }
        return {'persisted': false};
      case 'profiles/list':
        return {
          'items': [formal, demo],
        };
      case 'profiles/open':
        switched = true;
        enabled = false;
        locked = false;
        return {'storage': demo, 'can_manage': true};
      case 'life_vault/status':
        return status;
      case 'life_vault/enable':
        enabled = true;
        locked = false;
        minutes = params['auto_lock_minutes'] as int;
        sync = params['sync_enabled'] as bool;
        cleanupPending = warnOnEnable;
        locked = warnOnEnable;
        return {
          ...status,
          'recovery_code': 'initial-code',
          if (warnOnEnable) 'attach_warning': '生活域已锁定，请手动解锁',
          if (warnOnEnable) 'cleanup_warnings': ['database_purge_failed'],
        };
      case 'life_vault/retry_cleanup':
        cleanupPending = false;
        return status;
      case 'life_vault/unlock':
        if (params['passphrase'] != 'correct-passphrase' &&
            params['recovery_code'] != 'initial-code') {
          throw FullBridgeException('Invalid credential');
        }
        locked = false;
        return {
          ...status,
          if (params.containsKey('recovery_code'))
            'recovery_code': 'rotated-code',
        };
      case 'life_vault/lock':
        locked = true;
        return status;
      case 'life_vault/settings':
        minutes = params['auto_lock_minutes'] as int? ?? minutes;
        sync = params['sync_enabled'] as bool? ?? sync;
        return status;
      case 'choose_path':
        return {'path': 'vault.zip'};
      case 'life_vault/backup':
        return {'path': params['output_path'], 'domain_scope': 'life'};
      case 'life_vault/change_passphrase':
        return {...status, 'recovery_code': 'changed-code'};
      case 'life_vault/restore':
        enabled = true;
        locked = true;
        return {
          ...status,
          if (params.containsKey('new_passphrase'))
            'recovery_code': 'restored-code',
        };
      case 'research_progress_snapshot':
      case 'list_papers':
      case 'list_advisor_items':
      case 'list_literature':
        return {
          if (seedResearch && !locked)
            method == 'research_progress_snapshot' ? 'projects' : 'value': [
              {
                'id': 'private',
                'name': 'Private research',
                'title': 'Private research',
              },
            ],
        };
      case 'daily_review_module_snapshot':
        if (failReview) throw FullBridgeException('LifeVaultLockedError');
        return {
          'items': [
            {'content': 'Secret review content', 'review_date': '2026-12-19'},
          ],
        };
      case 'workbench/research/pre_submission_check':
        return {
          'status': 'failed',
          'items': [
            {
              'rule_code': 'R4_secrets_privacy_scan',
              'rule_title': '密钥与隐私扫描',
              'status': 'failed',
              'detail_text': 'F30：该文件属于生活/私人数据域',
            },
          ],
        };
      default:
        return {};
    }
  }
}

Future<void> _size(WidgetTester tester) async {
  await tester.binding.setSurfaceSize(const Size(1400, 950));
  addTearDown(() => tester.binding.setSurfaceSize(null));
}

Future<void> _tap(WidgetTester tester, Finder finder) async {
  await tester.ensureVisible(finder);
  await tester.tap(finder);
  await tester.pumpAndSettle();
}

Finder _field(String label) => find.byKey(ValueKey(label));
Finder _button(String label) => find.widgetWithText(FilledButton, label);

Future<void> _acknowledge(WidgetTester tester, String code) async {
  expect(find.widgetWithText(SelectableText, code), findsOneWidget);
  expect(tester.widget<FilledButton>(_button('完成')).onPressed, isNull);
  await _tap(tester, find.byType(CheckboxListTile));
  await _tap(tester, _button('完成'));
  expect(find.widgetWithText(SelectableText, code), findsNothing);
}

Future<void> _workspace(WidgetTester tester, String key) async {
  final menu = tester.widget<PopupMenuButton<String>>(
    find.byWidgetPredicate(
      (w) => w is PopupMenuButton<String> && w.tooltip == '全部业务功能',
    ),
  );
  menu.onSelected!(key);
  await tester.pumpAndSettle();
}

Future<void> _mountSettings(WidgetTester tester, _VaultBridge bridge) async {
  await _size(tester);
  await tester.pumpWidget(
    MaterialApp(
      home: Scaffold(
        body: StatefulBuilder(
          builder: (context, setState) => LifeVaultSettingsCard(
            bridge: bridge,
            status: bridge.status,
            onChanged: () async => setState(() {}),
          ),
        ),
      ),
    ),
  );
}

void main() {
  testWidgets('R5 shows enable warnings and retries secure cleanup', (
    tester,
  ) async {
    final bridge = _VaultBridge()..warnOnEnable = true;
    await _mountSettings(tester, bridge);
    await _tap(tester, _button('启用生活域加密'));
    await tester.enterText(_field('口令'), 'correct-passphrase');
    await tester.enterText(_field('确认口令'), 'correct-passphrase');
    await _tap(tester, _button('启用加密'));
    await _acknowledge(tester, 'initial-code');
    expect(find.textContaining('生活域已锁定，请手动解锁'), findsOneWidget);
    expect(find.textContaining('database_purge_failed'), findsOneWidget);
    await _tap(tester, find.widgetWithText(TextButton, '确定'));
    final banner = find.text('存在待完成的安全清理（明文残留待清除）');
    expect(banner, findsOneWidget);
    await _tap(tester, find.widgetWithText(OutlinedButton, '重试安全清理'));
    expect(bridge.payloads('life_vault/retry_cleanup'), [<String, dynamic>{}]);
    expect(banner, findsNothing);
  });

  testWidgets('B1 acknowledges the code returned by passphrase change', (
    tester,
  ) async {
    final bridge = _VaultBridge(enabled: true);
    await _mountSettings(tester, bridge);
    await _tap(tester, find.text('修改口令'));
    await tester.enterText(_field('口令'), 'correct-passphrase');
    await tester.enterText(_field('新口令'), 'new-passphrase');
    await _tap(tester, _button('确认'));
    expect(
      bridge.payloads('life_vault/change_passphrase').single['new_passphrase'],
      'new-passphrase',
    );
    await tester.binding.handlePopRoute();
    await tester.pumpAndSettle();
    await _acknowledge(tester, 'changed-code');
  });

  testWidgets(
    'm4/M9 fresh restore confirms rebind and shows the rotated code',
    (tester) async {
      final bridge = _VaultBridge();
      await _mountSettings(tester, bridge);
      expect(_button('启用生活域加密'), findsOneWidget);
      await _tap(tester, find.text('从生活备份恢复'));
      expect(find.textContaining('将验证备份凭据并把生活域加密重新绑定到当前本地档案'), findsOneWidget);
      await _tap(tester, find.text('使用一次性恢复码'));
      await tester.enterText(_field('一次性恢复码'), 'initial-code');
      await _tap(tester, _button('确认'));
      expect(bridge.payloads('life_vault/restore'), isEmpty);
      await tester.enterText(_field('新口令'), 'short');
      await _tap(tester, _button('确认'));
      expect(bridge.payloads('life_vault/restore'), isEmpty);
      await tester.enterText(_field('新口令'), 'new-passphrase');
      await _tap(tester, _button('确认'));
      expect(bridge.payloads('life_vault/restore').single, {
        'backup_path': 'vault.zip',
        'confirmed': true,
        'allow_rebind_fresh': true,
        'recovery': true,
        'credential': 'initial-code',
        'new_passphrase': 'new-passphrase',
      });
      await _acknowledge(tester, 'restored-code');
    },
  );

  testWidgets('m5/m10 locked settings show key metadata and gate sync', (
    tester,
  ) async {
    final bridge = _VaultBridge(enabled: true, locked: true);
    await _mountSettings(tester, bridge);
    expect(find.text('密钥版本 v1'), findsOneWidget);
    expect(find.text('指纹 test fingerprint'), findsOneWidget);
    await _tap(tester, find.byType(SwitchListTile));
    expect(find.textContaining('不会向管理员暴露明文'), findsOneWidget);
    expect(bridge.payloads('life_vault/settings'), isEmpty);
    await _tap(tester, find.text('取消'));
    expect(bridge.payloads('life_vault/settings'), isEmpty);
    await _tap(tester, find.byType(SwitchListTile));
    expect(bridge.payloads('life_vault/settings'), isEmpty);
    await _tap(tester, _button('确认开启'));
    expect(bridge.payloads('life_vault/settings').single, {
      'sync_enabled': true,
      'sync_confirmed': true,
    });
  });

  for (final lockPanel in [true, false]) {
    testWidgets(
      lockPanel
          ? 'B4 clears reviews on lock'
          : 'B4 clears reviews on refresh error',
      (tester) async {
        final bridge = _VaultBridge(enabled: true);
        Widget panel(bool locked) => MaterialApp(
          home: Scaffold(
            body: ReviewSyncPanel(
              bridge: bridge,
              module: 'plan',
              locked: locked,
              onOpenReview: (_) {},
            ),
          ),
        );
        const method = 'daily_review_module_snapshot';
        final secret = find.textContaining(
          'Secret review content',
          skipOffstage: false,
        );
        await tester.pumpWidget(panel(false));
        await tester.pumpAndSettle();
        await _tap(tester, find.text('今日复盘联动'));
        expect(secret, findsWidgets);
        expect(bridge.payloads(method), hasLength(1));
        if (lockPanel) {
          await tester.pumpWidget(panel(true));
          expect(find.text('生活域已锁定，请解锁后查看今日复盘联动'), findsOneWidget);
        } else {
          bridge.failReview = true;
          await tester.tap(find.text('刷新'));
          await tester.pump();
        }
        expect(secret, findsNothing);
        await _tap(tester, find.text('刷新'));
        expect(secret, findsNothing);
        expect(bridge.payloads(method), hasLength(lockPanel ? 1 : 3));
        if (!lockPanel) {
          expect(find.textContaining('LifeVaultLockedError'), findsOneWidget);
        }
      },
    );
  }

  testWidgets(
    'F28 enables vault, acknowledges recovery and confirms backup and restore',
    (tester) async {
      await _size(tester);
      final bridge = _VaultBridge();
      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: SingleChildScrollView(
              child: StatefulBuilder(
                builder: (context, setState) => LifeVaultSettingsCard(
                  bridge: bridge,
                  status: bridge.status,
                  onChanged: () async => setState(() {}),
                ),
              ),
            ),
          ),
        ),
      );
      expect(find.text('未启用独立加密'), findsOneWidget);
      await _tap(tester, _button('启用生活域加密'));
      await tester.enterText(_field('口令'), 'short');
      await _tap(tester, _button('启用加密'));
      expect(find.text('口令至少需要 8 个字符'), findsOneWidget);
      expect(bridge.payloads('life_vault/enable'), isEmpty);
      await tester.enterText(_field('口令'), 'correct-passphrase');
      await tester.enterText(_field('确认口令'), 'different');
      await _tap(tester, _button('启用加密'));
      expect(find.text('两次口令不一致'), findsOneWidget);
      await tester.enterText(_field('确认口令'), 'correct-passphrase');
      await _tap(tester, _button('启用加密'));
      await _acknowledge(tester, 'initial-code');
      expect(find.text('已加密 · 已解锁'), findsOneWidget);
      expect(
        tester.widget<SwitchListTile>(find.byType(SwitchListTile)).value,
        isFalse,
      );
      expect(
        bridge.payloads('life_vault/enable').single['sync_enabled'],
        isFalse,
      );

      await _tap(tester, find.byType(DropdownButton<int>));
      await _tap(tester, find.text('30 分钟').last);
      expect(bridge.payloads('life_vault/settings'), [
        {'auto_lock_minutes': 30},
      ]);

      await _tap(tester, find.text('创建独立生活备份'));
      expect(bridge.payloads('life_vault/backup'), isEmpty);
      expect(bridge.payloads('choose_path').single, {
        'save': true,
        'name': 'DWS_LifeVault_Backup.zip',
        'filter': '生活域加密备份 (*.zip)',
      });
      await _tap(tester, _button('确认备份'));
      expect(bridge.payloads('life_vault/backup'), [
        {'output_path': 'vault.zip', 'confirmed': true},
      ]);

      await _tap(tester, find.text('从生活备份恢复'));
      expect(bridge.payloads('life_vault/restore'), isEmpty);
      await _tap(tester, find.text('使用一次性恢复码'));
      await tester.enterText(_field('一次性恢复码'), 'initial-code');
      await _tap(tester, _button('确认'));
      expect(bridge.payloads('life_vault/restore'), [
        {
          'backup_path': 'vault.zip',
          'credential': 'initial-code',
          'recovery': true,
          'confirmed': true,
        },
      ]);
      expect(find.text('已加密 · 已锁定'), findsOneWidget);
    },
  );

  testWidgets(
    'F29 guards all life pages, unlocks, relocks and clears finance tools data',
    (tester) async {
      await _size(tester);
      final bridge = _VaultBridge(enabled: true, locked: true);
      await tester.pumpWidget(MaterialApp(home: FullAppShell(bridge: bridge)));
      await tester.pumpAndSettle();
      for (final key in ['finance_tools', 'growth', 'finance']) {
        await _workspace(tester, key);
        expect(find.byType(AppLockScreen), findsOneWidget);
        expect(find.byType(FinancePage, skipOffstage: false), findsNothing);
        expect(
          find.byType(PersonalFinancePage, skipOffstage: false),
          findsNothing,
        );
        expect(
          find.byType(WorkflowWorkbench, skipOffstage: false),
          findsNothing,
        );
      }
      expect(bridge.payloads('workflow_snapshot'), isEmpty);
      await tester.enterText(_field('口令'), 'wrong');
      await _tap(tester, _button('解锁生活域'));
      expect(find.text('解锁失败，请核对凭据后重试。'), findsOneWidget);
      expect(find.byType(AppLockScreen), findsOneWidget);
      await tester.enterText(_field('口令'), 'correct-passphrase');
      await _tap(tester, _button('解锁生活域'));
      expect(find.byType(FinancePage), findsOneWidget);

      tester.widget<FinancePage>(find.byType(FinancePage)).onOpenTools!({
        'private': 'cached',
      });
      await tester.pumpAndSettle();
      expect(
        tester
            .widget<PersonalFinancePage>(find.byType(PersonalFinancePage))
            .data['private'],
        'cached',
      );
      await _tap(tester, find.text('生活域已解锁 · 锁定'));
      expect(bridge.payloads('life_vault/lock'), [{}]);
      expect(find.byType(AppLockScreen), findsOneWidget);
      expect(
        find.byType(PersonalFinancePage, skipOffstage: false),
        findsNothing,
      );

      await _tap(tester, find.text('使用一次性恢复码解锁'));
      await tester.enterText(_field('一次性恢复码'), 'initial-code');
      await tester.enterText(_field('设置新口令（可选）'), 'new-passphrase');
      await _tap(tester, _button('解锁生活域'));
      expect(find.byType(PersonalFinancePage), findsNothing);
      await _acknowledge(tester, 'rotated-code');
      expect(bridge.payloads('life_vault/unlock').last, {
        'recovery_code': 'initial-code',
        'new_passphrase': 'new-passphrase',
      });
      expect(
        tester
            .widget<PersonalFinancePage>(find.byType(PersonalFinancePage))
            .data,
        isEmpty,
      );
    },
  );

  testWidgets(
    'F29 guards daily review and refreshes vault after archive switch',
    (tester) async {
      await _size(tester);
      final bridge = _VaultBridge(enabled: true, locked: true);
      await tester.pumpWidget(MaterialApp(home: FullAppShell(bridge: bridge)));
      await tester.pumpAndSettle();
      await _tap(tester, find.text('每日复盘').first);
      expect(find.byType(AppLockScreen), findsOneWidget);
      expect(find.byType(DailyReviewPage, skipOffstage: false), findsNothing);
      await _tap(tester, find.text('设置与偏好'));
      final switchButton = find.text('切换');
      await tester.ensureVisible(switchButton);
      await tester.tap(switchButton);
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 400));
      await _tap(tester, _button('确认切换'));
      expect(bridge.switched, isTrue);
      expect(
        bridge.calls.indexWhere(
          (call) =>
              call.$1 == 'life_vault/status' &&
              bridge.calls.indexOf(call) >
                  bridge.calls.indexWhere((c) => c.$1 == 'profiles/open'),
        ),
        isNonNegative,
      );
      expect(find.byType(LifeVaultLockPill), findsNothing);
      await _tap(tester, find.text('每日复盘').first);
      expect(find.byType(AppLockScreen), findsNothing);
      expect(find.byType(DailyReviewPage), findsOneWidget);
    },
  );

  testWidgets('F30 warns on private classification and gives R4 remediation', (
    tester,
  ) async {
    await _size(tester);
    final bridge = _VaultBridge();
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: Builder(
            builder: (context) => Column(
              children: [
                TextButton(
                  onPressed: () => editAssetControls(context, const {
                    'text_data': {'label': '文本数据', 'group': '实验与数据'},
                  }),
                  child: const Text('编辑'),
                ),
                TextButton(
                  onPressed: () =>
                      showSubmissionCheck(context, bridge, 'project'),
                  child: const Text('检查'),
                ),
              ],
            ),
          ),
        ),
      ),
    );
    await _tap(tester, find.text('编辑'));
    await _tap(tester, find.text('文本数据'));
    await _tap(
      tester,
      find.widgetWithText(DropdownButtonFormField<String>, '数据分类'),
    );
    await _tap(tester, find.text('个人生活私密 (life_private)').last);
    expect(find.textContaining('禁止纳入导师或课题科研归档提交'), findsOneWidget);
    await _tap(tester, find.text('取消'));
    await _tap(tester, find.text('检查'));
    expect(find.textContaining('解除文件与项目、实验或论文的关联'), findsOneWidget);
  });

  for (final (workspace, page) in [('finance', FinancePage), ('research_finance', ResearchFinancePage)]) {
  testWidgets('F29 detects automatic backend locking and unmounts $workspace', (
    tester,
  ) async {
    await _size(tester);
    final bridge = _VaultBridge(enabled: true);
    await tester.pumpWidget(MaterialApp(home: FullAppShell(bridge: bridge)));
    await tester.pumpAndSettle();
    await _workspace(tester, workspace);
    expect(find.byType(page), findsOneWidget);
    bridge.locked = true;
    await tester.pump(const Duration(seconds: 15));
    await tester.pumpAndSettle();
    expect(find.byType(AppLockScreen), findsOneWidget);
    expect(find.byType(page, skipOffstage: false), findsNothing);
    expect(bridge.payloads('life_vault/lock'), isEmpty);
  });
  }

  for (final (label, method) in [
    ('科研进展', 'research_progress_snapshot'),
    ('成果管理', 'list_papers'),
    ('导师', 'list_advisor_items'),
  ]) {
    testWidgets('R4 refreshes $label after locking', (tester) async {
      await _size(tester);
      final bridge = _VaultBridge(enabled: true)..seedResearch = true;
      await tester.pumpWidget(MaterialApp(home: FullAppShell(bridge: bridge)));
      await tester.pumpAndSettle();
      await _tap(tester, find.text(label).first);
      expect(find.text('Private research'), findsWidgets);
      final sectionLoads = bridge.payloads(method).length;
      final homeLoads = bridge.payloads('home_snapshot').length;
      bridge.locked = true;
      await tester.pump(const Duration(seconds: 15));
      await tester.pumpAndSettle();
      expect(find.text('Private research', skipOffstage: false), findsNothing);
      expect(bridge.payloads(method), hasLength(sectionLoads + 1));
      expect(bridge.payloads('home_snapshot'), hasLength(homeLoads + 1));
    });
  }

  for (final locked in [true, false]) {
    testWidgets('R16 purges stale journals at startup (locked: $locked)', (
      tester,
    ) async {
      await _size(tester);
      final scratch = Directory('build')..createSync(recursive: true);
      final archive = scratch.createTempSync('r16-reader-');
      addTearDown(() => archive.deleteSync(recursive: true));
      final drafts = ReaderDraftStore(archive.path).directory
        ..createSync(recursive: true);
      final prefix = drafts.path + Platform.pathSeparator;
      final draft = File('${prefix}draft.json')
        ..writeAsStringSync(
          '{"literature_id":"lit","payload":{"note_id":"note","text":"STARTUPMARKER"}}',
        );
      final pending = File('${prefix}draft.json.next')
        ..writeAsStringSync('{"text":"STARTUPMARKER');
      final bridge = _VaultBridge(enabled: true, locked: locked)
        ..archivePath = archive.path;

      await tester.pumpWidget(MaterialApp(home: FullAppShell(bridge: bridge)));
      await tester.pumpAndSettle();

      expect(drafts.listSync(), isEmpty);
      expect(draft.existsSync(), isFalse);
      expect(pending.existsSync(), isFalse);
      await tester.pumpWidget(const SizedBox.shrink());
    });
  }

  testWidgets('R15 clears draft journals and closes the reader on auto-lock', (
    tester,
  ) async {
    await _size(tester);
    final scratch = Directory('build')..createSync(recursive: true);
    final directory = scratch.createTempSync('r15-reader-');
    addTearDown(() => directory.deleteSync(recursive: true));
    final store = ReaderDraftStore(directory.path);
    final bridge = _VaultBridge(enabled: true)
      ..seedResearch = true
      ..archivePath = directory.path
      ..seedReaderDraft = true;
    await tester.pumpWidget(MaterialApp(home: FullAppShell(bridge: bridge)));
    await tester.pumpAndSettle();
    await _workspace(tester, 'literature');
    final library = tester.widget<LiteratureLibraryPage>(
      find.byType(LiteratureLibraryPage),
    );
    await library.onRead({'id': 'private', 'title': 'Private research'}, null);
    await tester.pumpAndSettle();
    final reader = tester.widget<LiteratureReaderPage>(
      find.byType(LiteratureReaderPage),
    );
    expect(reader.literature.single['id'], 'private');
    expect(reader.activeLiteratureId, 'private');

    final editor = find.widgetWithText(TextField, 'Draft seed');
    expect(editor, findsOneWidget);
    await tester.enterText(editor, 'PrivateDraftSecretMarker');
    await tester.pump(const Duration(milliseconds: 700));
    expect(
      bridge.payloads('workbench/reader/draft').last['payload']['text'],
      'PrivateDraftSecretMarker',
    );
    expect(store.list('private', null), isEmpty);

    // Simulate a journal written by an older client.
    store.save('private', null, 'new', {'text': 'PrivateDraftSecretMarker'});
    bridge.locked = true;
    await tester.pump(const Duration(seconds: 15));
    await tester.pumpAndSettle();
    expect(
      find.byType(LiteratureReaderPage, skipOffstage: false),
      findsNothing,
    );
    expect(store.directory.listSync(), isEmpty);
  });

  testWidgets('R17 FullBridgeClient envelope reaches life_vault and profiles/backup and clears startup drafts', (
    tester,
  ) async {
    await _size(tester);
    final scratch = Directory('build')..createSync(recursive: true);
    final archive = scratch.createTempSync('r17-envelope-');
    addTearDown(() => archive.deleteSync(recursive: true));
    final drafts = Directory('${archive.path}${Platform.pathSeparator}settings${Platform.pathSeparator}reader-drafts')
      ..createSync(recursive: true);
    final p = '${drafts.path}${Platform.pathSeparator}';
    File('${p}draft.json').writeAsStringSync(
      '{"literature_id":"lit","payload":{"note_id":"note","text":"STARTUPMARKER"}}',
    );
    File('${p}draft.json.next').writeAsStringSync('{"text":"STARTUPMARKER');

    final seen = <(String, JsonMap)>[];
    var vaultEnabled = true;
    var vaultLocked = true;
    final proc = _EnvelopeProcess((req) {
      final method = req['method'] as String;
      final params = JsonMap.from(req['params'] as Map);
      seen.add((method, params));
      expect(params['_operation_id'], isA<String>());
      if (method != 'session/current' && !seen.any((e) => e.$1 == 'session/current')) {
        // Initial requests must follow session/current.
      } else if (method != 'session/current') {
        expect(params['_archive_token'], 'tok-r17');
      }
      return switch (method) {
        'session/current' => {
          'storage': {'kind': 'formal', 'name': 'Formal', 'profile_id': 'formal', 'data_dir': archive.path},
          'session_token': 'tok-r17',
          'can_manage': true,
        },
        'life_vault/status' => {
          'enabled': vaultEnabled, 'locked': vaultLocked, 'unlocked': vaultEnabled && !vaultLocked,
          'key_version': 1, 'auto_lock_minutes': 15, 'key_fingerprint': 'fp-r17',
          'sync_enabled': false, 'cleanup_pending': false,
        },
        'life_vault/unlock' => () {
          vaultLocked = false;
          return {
            'enabled': true, 'locked': false, 'unlocked': true,
            'key_version': 1, 'auto_lock_minutes': 15, 'key_fingerprint': 'fp-r17',
            'sync_enabled': false, 'cleanup_pending': false,
          };
        }(),
        'life_vault/lock' => () {
          vaultLocked = true;
          return {
            'enabled': true, 'locked': true, 'unlocked': false,
            'key_version': 1, 'auto_lock_minutes': 15, 'key_fingerprint': 'fp-r17',
            'sync_enabled': false, 'cleanup_pending': false,
          };
        }(),
        'life_vault/backup' => {'path': '${archive.path}${Platform.pathSeparator}life-r17.zip'},
        'profiles/backup' => {'path': '${archive.path}${Platform.pathSeparator}research-r17.zip'},
        'profiles/list' => {
          'current': {'kind': 'formal', 'name': 'Formal', 'profile_id': 'formal', 'data_dir': archive.path},
          'profiles': const [],
        },
        'workflow_snapshot' => <String, dynamic>{},
        'user_profile/current' || 'preferences/get' || 'ai_providers/list' || 'system/notifications' => <String, dynamic>{},
        _ => <String, dynamic>{},
      };
    });
    final client = FullBridgeClient(
      requestTimeout: const Duration(seconds: 5),
      processStarter: () async => proc,
    );
    await tester.pumpWidget(MaterialApp(home: FullAppShell(bridge: client)));
    for (var i = 0; i < 10; i++) {
      await tester.pump(const Duration(milliseconds: 50));
    }

    expect(drafts.listSync(), isEmpty);
    expect(seen.any((entry) => entry.$1 == 'life_vault/status' && entry.$2['_operation_id'] is String), isTrue);

    await client.request('life_vault/unlock', {'passphrase': 'test password'});
    await client.request('life_vault/backup', {'confirmed': true});
    await client.request('profiles/backup', {'confirmed': true});
    await client.request('life_vault/lock');

    for (final expected in ['life_vault/unlock', 'life_vault/backup', 'profiles/backup', 'life_vault/lock']) {
      final match = seen.lastWhere((entry) => entry.$1 == expected);
      expect(match.$2['_operation_id'], isA<String>());
      expect(match.$2['_archive_token'], 'tok-r17');
    }
    await tester.pumpWidget(const SizedBox.shrink());
    await tester.runAsync(() async {
      await client.dispose();
    });
  });
}

class _EnvelopeProcess implements Process {
  _EnvelopeProcess(this.handler);

  final JsonMap Function(JsonMap request) handler;
  final _stdoutController = StreamController<List<int>>(sync: true);
  final _stderrController = StreamController<List<int>>(sync: true);
  final _exitCompleter = Completer<int>();
  late final IOSink _stdinSink = _MemoryIOSink((line) {
    final req = JsonMap.from(jsonDecode(line) as Map);
    Map<String, dynamic> envelope;
    try {
      envelope = {'id': req['id'], 'ok': true, 'result': handler(req)};
    } catch (error) {
      envelope = {'id': req['id'], 'ok': false, 'error': {'type': 'TestError', 'message': '$error'}};
    }
    if (!_stdoutController.isClosed) {
      _stdoutController.add(utf8.encode('${jsonEncode(envelope)}\n'));
    }
  });

  @override
  IOSink get stdin => _stdinSink;

  @override
  Stream<List<int>> get stdout => _stdoutController.stream;

  @override
  Stream<List<int>> get stderr => _stderrController.stream;

  @override
  Future<int> get exitCode => _exitCompleter.future;

  @override
  int get pid => 1;

  @override
  bool kill([ProcessSignal signal = ProcessSignal.sigterm]) {
    if (!_exitCompleter.isCompleted) {
      _exitCompleter.complete(0);
      unawaited(_stdoutController.close());
      unawaited(_stderrController.close());
    }
    return true;
  }
}

class _MemoryIOSink implements IOSink {
  _MemoryIOSink(this.onLine);

  final void Function(String line) onLine;
  final _buffer = StringBuffer();
  final _done = Completer<void>()..complete();

  @override
  Encoding encoding = utf8;

  void _emitCompleteLines() {
    final text = _buffer.toString();
    final parts = text.split('\n');
    for (var i = 0; i < parts.length - 1; i++) {
      final line = parts[i].trim();
      if (line.isNotEmpty) onLine(line);
    }
    _buffer
      ..clear()
      ..write(parts.last);
  }

  @override
  void add(List<int> data) {
    _buffer.write(encoding.decode(data));
    _emitCompleteLines();
  }

  @override
  void addError(Object error, [StackTrace? stackTrace]) {}

  @override
  Future<void> addStream(Stream<List<int>> stream) async {
    await for (final chunk in stream) {
      add(chunk);
    }
  }

  @override
  Future<void> close() async {}

  @override
  Future<void> get done => _done.future;

  @override
  Future<void> flush() async {}

  @override
  void write(Object? object) {
    _buffer.write(object ?? '');
    _emitCompleteLines();
  }

  @override
  void writeAll(Iterable<dynamic> objects, [String separator = '']) {
    _buffer.writeAll(objects, separator);
    _emitCompleteLines();
  }

  @override
  void writeCharCode(int charCode) {
    _buffer.writeCharCode(charCode);
    _emitCompleteLines();
  }

  @override
  void writeln([Object? object = '']) {
    _buffer.writeln(object ?? '');
    _emitCompleteLines();
  }
}
