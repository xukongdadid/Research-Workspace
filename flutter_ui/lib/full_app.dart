import 'migration_backup_pages.dart';
import 'formatters.dart';
import 'app_feedback.dart';
import 'dart:async';
import 'dart:io';
import 'dart:convert';
import 'package:flutter/services.dart';

import 'package:flutter/material.dart';
import 'package:flutter_localizations/flutter_localizations.dart';

import 'app.dart';
import 'collaboration_storage_pages.dart';
import 'auth_security_pages.dart';
import 'org_audit_admin_pages.dart';
import 'version_baseline_card.dart';
import 'ai_settings.dart';
import 'full_bridge_client.dart';
import 'models.dart';
import 'local_dates.dart';
import 'workflow_workbench.dart';
import 'plan_page.dart';
import 'revised_home.dart';
import 'research_progress_page.dart';
import 'asset_traceability_widgets.dart';
import 'literature_reader_page.dart';
import 'finance_page.dart' hide ResearchFinancePage;
import 'research_finance_page.dart';
import 'personal_finance_page.dart';
import 'translation_settings.dart';
import 'home_card_settings.dart';
import 'daily_review_page.dart' hide localDateTimeLabel;
import 'review_sync_panel.dart';
import 'home_countdown.dart';
import 'profile_settings.dart';
import 'asset_manager_page.dart';
import 'archive_data_card.dart';
import 'life_vault_widgets.dart';
import 'reader_draft_store.dart';
import 'literature_library_page.dart';
import 'workbench_jobs_page.dart';

class FullYouthResearchApp extends StatefulWidget {
  const FullYouthResearchApp({super.key, this.bridge});
  final FullBridgeClient? bridge;

  @override
  State<FullYouthResearchApp> createState() => _FullYouthResearchAppState();
}

class _FullYouthResearchAppState extends State<FullYouthResearchApp> {
  JsonMap _appearance = {};
  @override
  Widget build(BuildContext context) {
    final compact = _appearance['appearance.density'] == 'compact';
    final isDark = _appearance['appearance.theme'] == 'dark';
    final darkTheme = appTheme(Brightness.dark, compact: compact);
    return MaterialApp(
      title: '$kAppDisplayName $kReleaseName',
      debugShowCheckedModeBanner: false,
      localizationsDelegates: GlobalMaterialLocalizations.delegates,
      supportedLocales: const [Locale('zh', 'CN'), Locale('en', 'US')],
      theme: isDark ? darkTheme : appTheme(Brightness.light, compact: compact),
      darkTheme: darkTheme,
      themeMode: isDark ? ThemeMode.dark : ThemeMode.light,
      home: FullAppShell(
        bridge: widget.bridge,
        onAppearance: (settings) => setState(() => _appearance = {...settings}),
      ),
    );
  }
}

class FullAppShell extends StatefulWidget {
  const FullAppShell({super.key, this.bridge, this.onAppearance});
  final ValueChanged<JsonMap>? onAppearance;
  final FullBridgeClient? bridge;

  @override
  State<FullAppShell> createState() => _FullAppShellState();
}

class _FullAppShellState extends State<FullAppShell> {
  late final FullBridgeClient _bridge;
  HomeSnapshot? _snapshot;
  AppSection _section = AppSection.home;
  bool _loading = true;
  final _moduleRequests = <AppSection, Object>{};
  bool get _moduleLoading => _moduleRequests.containsKey(_section);
  String? _error;
  List<JsonMap> _tasks = <JsonMap>[];
  List<JsonMap> _projects = <JsonMap>[];
  JsonMap _researchProgressSnapshot = <String, dynamic>{};
  String? _activeResearchProjectId;
  bool _literatureWorkspaceOpen = false;
  List<JsonMap> _literature = <JsonMap>[];
  String? _activeLiteratureId;
  List<JsonMap> _papers = <JsonMap>[];
  List<JsonMap> _advisorItems = <JsonMap>[];
  final _dailyReviewKey = GlobalKey<DailyReviewPageState>();
  String? _dailyReviewDate;
  int _reviewRevision = 0;
  JsonMap _versionBaseline = const {};
  JsonMap _settings = <String, dynamic>{};
  String? _aiResult;
  bool _aiBusy = false;
  bool _translationRequestPending = false;
  String? _workspaceKey;
  int _workspaceRefresh = 0;
  final _workspaceParent = <(String?, String?, bool)>[];
  JsonMap _financeToolsData = {};
  JsonMap _lifeVault = const {};
  Timer? _lifeVaultPoll;
  bool _lockingLifeVault = false;
  int _vaultRequest = 0;
  int _lifeDataRevision = 0;

  bool get _vaultLocked =>
      _lifeVault['enabled'] == true && _lifeVault['locked'] == true;

  bool get _inLifeWorkspace =>
      const {'finance', 'finance_tools', 'research_finance', 'growth'}.contains(_workspaceKey) ||
      (_workspaceKey == null && _section == AppSection.growth);

  void _applyLifeVault(JsonMap status, {bool reloadHome = true}) {
    final wasLocked = _vaultLocked;
    final nowLocked = status['enabled'] == true && status['locked'] == true;
    final newlyEnabled =
        status['enabled'] == true && _lifeVault['enabled'] != true;
    setState(() {
      _lifeVault = status;
      if (!wasLocked && nowLocked) {
        _lifeDataRevision++;
        _reviewRevision++;
        _tasks = [];
        _moduleRequests.clear();
        _projects = const [];
        _papers = const [];
        _advisorItems = const [];
        _literature = const [];
        _activeLiteratureId = null;
        _readerInitialPage = null;
        _activeResearchProjectId = null;
        _literatureWorkspaceOpen = false;
        _workspaceParent.clear();
        _workspaceFocusId = null;
        _researchProgressSnapshot = {};
        _financeToolsData = {};
        _snapshot = null;
        _notifications = [];
        _notificationsOpen = false;
      }
    });
    if (newlyEnabled || (!wasLocked && nowLocked)) {
      final path = jsonText(jsonMap(_session['storage'])['data_dir']);
      if (path.isNotEmpty) {
        ReaderDraftStore(path, userId: _draftUserId).clearAll();
      }
    }
    if (status['enabled'] == true && !nowLocked) {
      _lifeVaultPoll ??= Timer.periodic(const Duration(seconds: 15), (_) {
        if (!_switchingArchive && !_lockingLifeVault) {
          unawaited(_refreshLifeVault());
        }
      });
    } else {
      _lifeVaultPoll?.cancel();
      _lifeVaultPoll = null;
    }
    final reloadSection = !wasLocked && nowLocked && !_inLifeWorkspace;
    if (reloadSection) unawaited(_loadSection(_section));
    if (reloadHome &&
        wasLocked != nowLocked &&
        !(reloadSection && _section == AppSection.home)) {
      unawaited(_loadHome());
    }
  }

  Future<void> _refreshLifeVault() async {
    final epoch = _archiveEpoch;
    final request = ++_vaultRequest;
    JsonMap status;
    try {
      status = await _bridge.request('life_vault/status', {});
    } catch (_) {
      // Older bridges may lack this endpoint. Keep any established protection.
      status = _lifeVault;
    }
    if (mounted &&
        epoch == _archiveEpoch &&
        request == _vaultRequest &&
        !_lockingLifeVault) {
      if (status.isEmpty && _lifeVault.isNotEmpty) return;
      _applyLifeVault(status, reloadHome: !_switchingArchive && _archiveReady);
    }
  }

  void _onLifeVaultLocked() {
    if (!mounted || _switchingArchive) return;
    _vaultRequest++;
    _applyLifeVault({
      ..._lifeVault,
      'enabled': true,
      'locked': true,
      'unlocked': false,
    });
  }

  Future<void> _lockLifeVault() async {
    if (_lockingLifeVault || _switchingArchive || _vaultLocked) return;
    final epoch = _archiveEpoch;
    setState(() => _lockingLifeVault = true);
    _vaultRequest++;
    try {
      final status = await _bridge.request('life_vault/lock');
      if (mounted && epoch == _archiveEpoch) {
        _applyLifeVault({
          ..._lifeVault,
          ...status,
          'locked': true,
          'unlocked': false,
        });
      }
    } finally {
      if (mounted) setState(() => _lockingLifeVault = false);
    }
  }

  Future<void> _openLifeVaultUnlock() async {
    if (_inLifeWorkspace) return;
    await showDialog<void>(
      context: context,
      barrierDismissible: false,
      builder: (context) => Dialog(
        child: AppLockScreen(
          bridge: _bridge,
          onBackHome: () {
            Navigator.pop(context);
            unawaited(_selectSection(AppSection.home));
          },
          onUnlocked: () async {
            Navigator.pop(context);
            await _refreshLifeVault();
          },
        ),
      ),
    );
  }

  String? _workspaceFocusId, _searchedTaskId, _planWorkflow;
  JsonMap _session = {};
  int? _readerInitialPage;
  bool _switchingArchive = false;
  bool _archiveReady = false;
  bool _authenticatedArchive = false;
  bool _securitySessionExpired = false;
  String? _securityToken;
  String? _securityUserId;
  String? get _draftUserId => _securityUserId;
  Timer? _securityPoll;
  Set<String> _securityRoles = {};
  bool _securityMfaEnabled = false;
  String _securityPage = '账号与安全';
  Future<List<Map<String, dynamic>>>? _securityDevices;

  Future<Map<String, dynamic>> _securityRequest(
    String route,
    Map<String, dynamic> params,
  ) {
    return _bridge.request(route, {
      ...params,
      if (_securityToken != null) 'auth_token': _securityToken,
    });
  }

  Future<void> _openSecuritySession(String token) async {
    try {
      final identity = await _bridge.request('auth/current', {
        'auth_token': token,
      });
      if (!mounted) return;
      setState(() {
        _securityToken = token;
        _securityUserId = identity['user_id'] as String?;
        _bridge.authenticatedToken = token;
        _archiveEpoch++;
        _securityRoles = (identity['roles'] as List).cast<String>().toSet();
        _securityMfaEnabled = identity['mfa_enabled'] == true;
        _securityDevices = _securityRequest(
          'auth/sessions',
          {},
        ).then(securityRows);
      });
      if (hasBusinessAccess(_securityRoles)) {
        await _refreshLifeVault();
        if (mounted && _securityToken == token) await _loadHome();
      }
      if (!mounted || _securityToken != token) return;
      _securityPoll?.cancel();
      _securityPoll = Timer.periodic(const Duration(minutes: 1), (_) async {
        try {
          await _bridge.request('auth/current', {'auth_token': token});
        } catch (_) {
          if (mounted && _securityToken == token) {
            _closeSecuritySession(expired: true);
          }
        }
      });
    } catch (_) {
      if (mounted) setState(() => _securitySessionExpired = true);
    }
  }

  void _closeSecuritySession({bool expired = false}) {
    _securityPoll?.cancel();
    _securityPoll = null;
    setState(() {
      _securityToken = null;
      _securityUserId = null;
      _bridge.authenticatedToken = null;
      _archiveEpoch++;
      _lifeVaultPoll?.cancel();
      _lifeVaultPoll = null;
      _lifeVault = {};
      _snapshot = null;
      _tasks = [];
      _projects = [];
      _papers = [];
      _advisorItems = [];
      _literature = [];
      _notifications = [];
      _researchProgressSnapshot = {};
      _financeToolsData = {};
      _settings = {};
      _defaultAiProvider = null;
      _aiResult = null;
      _section = AppSection.home;
      _workspaceKey = null;
      _workspaceFocusId = null;
      _workspaceParent.clear();
      _activeResearchProjectId = null;
      _activeLiteratureId = null;
      _literatureWorkspaceOpen = false;
      _notificationsOpen = false;
      _moduleRequests.clear();
      _securityDevices = null;
      _securitySessionExpired = expired;
      _securityPage = '账号与安全';
    });
  }

  Future<void> _signOutSecuritySession() async {
    try {
      await _securityRequest('auth/logout', {});
    } catch (error) {
      if (mounted) _showError(error);
    } finally {
      if (mounted) _closeSecuritySession();
    }
  }

  Future<void> _useOfflineArchive() async {
    try {
      await _bridge.request('auth/offline_enter');
      if (mounted) await _initializeArchive();
    } catch (error) {
      if (mounted) _showError(error);
    }
  }

  Future<void> _rotateSecurityMfa() async {
    try {
      final proof = await _bridge.onReauthRequired?.call('auth/mfa_rotate');
      if (proof == null || !mounted) return;
      final result = await _securityRequest('auth/mfa_rotate', {
        'reauth_token': proof,
      });
      if (!mounted) return;
      await showDialog<void>(
        context: context,
        builder: (context) => AlertDialog(
          title: const Text('保存验证器密钥和恢复码'),
          content: SelectableText(
            [
              result['manual_key'],
              ...(result['recovery_codes'] as List),
            ].join('\n'),
          ),
          actions: [
            TextButton(
              onPressed: () => Navigator.pop(context),
              child: const Text('完成'),
            ),
          ],
        ),
      );
    } catch (error) {
      if (mounted) _showError(error);
    }
  }

  Future<void> _updateSecurityMfa() async {
    try {
      if (_securityMfaEnabled) {
        final reauth = await showDialog<String>(
          context: context,
          builder: (_) => ReauthDialog(
            request: _securityRequest,
            actionScope: 'mfa_disable',
            mfa: true,
          ),
        );
        if (reauth == null || !mounted) return;
        await _securityRequest('auth/mfa_disable', {'reauth_token': reauth});
        if (mounted) setState(() => _securityMfaEnabled = false);
        return;
      }
      final setup = await _securityRequest('auth/mfa_setup', {});
      if (!mounted) return;
      final code = await showDialog<String>(
        context: context,
        builder: (_) => MfaSetupDialog(
          uri: setup['uri'] as String,
          manualKey: setup['manual_key'] as String,
        ),
      );
      if (code == null || !mounted) return;
      final result = await _securityRequest('auth/mfa_verify', {'code': code});
      if (!mounted) return;
      setState(() => _securityMfaEnabled = true);
      final codes = (result['recovery_codes'] as List).cast<String>();
      await showDialog<void>(
        context: context,
        builder: (context) => AlertDialog(
          title: const Text('保存一次性恢复码'),
          content: SelectableText(
            codes.join('\n'),
            style: const TextStyle(fontFamily: 'monospace'),
          ),
          actions: [
            TextButton(
              onPressed: () => Navigator.pop(context),
              child: const Text('完成'),
            ),
          ],
        ),
      );
    } catch (error) {
      if (mounted) _showError(error);
    }
  }

  Widget _buildAuthenticatedArchive() {
    if (_securityToken == null) {
      return AuthLoginPage(
        request: _bridge.request,
        onSignedIn: _openSecuritySession,
        expired: _securitySessionExpired,
        onOffline: _session['offline_available'] == true
            ? _useOfflineArchive
            : null,
      );
    }
    final destinations = securityDestinations(_securityRoles);
    final page = switch (_securityPage) {
      '项目协作' when destinations.contains('项目协作') => CollaborationWorkbench(
        key: ValueKey(_securityToken),
        request: _securityRequest,
        reauthenticate: _bridge.onReauthRequired,
      ),
      '学生在读文献' when destinations.contains('学生在读文献') => StudentReadingL3Page(
        key: ValueKey(_securityToken),
        loadProjects: () async =>
            securityRows(await _securityRequest('collab/reading_projects', {})),
        loadReading: (projectId, studentId) async =>
            securityRows(await _bridge.studentReadingL3(projectId, studentId)),
      ),
      '组织成员' => OrgMembersPage(
        request: _securityRequest,
        canManage: _securityRoles.intersection({
          'admin',
          'subject_lead',
        }).isNotEmpty,
        isAdmin: _securityRoles.contains('admin'),
        showProjectLiterature: _securityRoles.intersection({
          'advisor',
          'subject_lead',
        }).isNotEmpty,
        mfa: _securityMfaEnabled,
      ),
      '工作台' when hasBusinessAccess(_securityRoles) => _buildWorkspace(context),
      '发布与运维' => const Center(child: Text('发布与运维 · 待开放')),
      '安全审计' => SecurityAuditPage(
        request: _securityRequest,
        mfa: _securityMfaEnabled,
      ),
      '账号管理' => AdminAccountsPage(request: _securityRequest),
      _ => FutureBuilder<List<Map<String, dynamic>>>(
        future: _securityDevices,
        builder: (context, snapshot) {
          if (snapshot.hasError) return const RestrictedAccessView();
          if (!snapshot.hasData) {
            return const Center(child: CircularProgressIndicator());
          }
          return ListView(
            children: [
              Card(
                child: ListTile(
                  title: const Text('双重验证'),
                  subtitle: Text(_securityMfaEnabled ? '已启用' : '未启用'),
                  trailing: TextButton(
                    onPressed: _updateSecurityMfa,
                    child: Text(_securityMfaEnabled ? '停用' : '启用'),
                  ),
                ),
              ),
              if (_securityMfaEnabled)
                ListTile(
                  title: const Text('更换验证器 / 重新生成恢复码'),
                  onTap: _rotateSecurityMfa,
                ),
              DeviceSessionsSection(
                devices: snapshot.data!,
                onRevoke: (id) async {
                  try {
                    await _securityRequest('auth/revoke_session', {
                      'session_id': id,
                    });
                    if (!mounted) return;
                    if (snapshot.data!.any(
                      (row) => row['id'] == id && row['is_current'] == true,
                    )) {
                      _closeSecuritySession(expired: true);
                    } else {
                      setState(
                        () => _securityDevices = _securityRequest(
                          'auth/sessions',
                          {},
                        ).then(securityRows),
                      );
                    }
                  } catch (error) {
                    if (mounted) _showError(error);
                  }
                },
              ),
            ],
          );
        },
      ),
    };
    return Scaffold(
      appBar: AppBar(
        title: Text(_securityPage),
        actions: [
          TextButton(
            onPressed: _signOutSecuritySession,
            child: const Text('退出登录'),
          ),
        ],
      ),
      body: Row(
        children: [
          SizedBox(
            width: 180,
            child: ListView(
              children: [
                for (final destination in destinations)
                  ListTile(
                    title: Text(destination),
                    selected: _securityPage == destination,
                    onTap: () async {
                      if (!await _allowReviewLeave() || !mounted) return;
                      setState(() => _securityPage = destination);
                    },
                  ),
              ],
            ),
          ),
          const VerticalDivider(width: 1),
          Expanded(child: page),
        ],
      ),
    );
  }

  int _financeEntryRequest = 0;
  int _literatureJobRevision = 0;
  int _archiveEpoch = 0;

  @override
  void initState() {
    super.initState();
    _bridge = widget.bridge ?? FullBridgeClient();
    _bridge.onLifeVaultLocked = _onLifeVaultLocked;
    _bridge.onReauthRequired = (scope) => showDialog<String>(
      context: context,
      builder: (_) => ReauthDialog(
        request: _securityRequest,
        actionScope: scope,
        mfa: _securityMfaEnabled,
      ),
    );
    unawaited(_initializeArchive());
  }

  Future<void> _initializeArchive() async {
    setState(() => _loading = true);
    try {
      final session = await _bridge.request('session/current');
      if (!mounted) return;
      _session = session;
      if (session['auth_mode'] == 'authenticated') {
        setState(() {
          _authenticatedArchive = true;
          _loading = false;
        });
        return;
      }
      await _refreshLifeVault();
      if (!mounted) return;
      setState(() {
        _authenticatedArchive = false;
        _archiveReady = true;
      });
      unawaited(updateArchiveWindowTitle(session));
      await _loadHome();
      await _loadSettings();
    } catch (error) {
      if (mounted) {
        setState(() {
          _error = '$error';
          _loading = false;
          _archiveReady = false;
        });
      }
      return;
    }
    unawaited(
      _bridge.request('start_reminders').catchError((Object error) {
        if (mounted) _showError(error);
        return <String, dynamic>{};
      }),
    );
  }

  @override
  void dispose() {
    _securityPoll?.cancel();
    _lifeVaultPoll?.cancel();
    _bridge.onReauthRequired = null;
    _bridge.onLifeVaultLocked = null;
    unawaited(_bridge.dispose());
    super.dispose();
  }

  List<JsonMap> _listResult(dynamic result) {
    if (result is List) return jsonMaps(result);
    if (result is Map && result['value'] is List) {
      return jsonMaps(result['value']);
    }
    return <JsonMap>[];
  }

  List<JsonMap> _notifications = [];
  JsonMap? _defaultAiProvider;

  Future<List<JsonMap>> _listItems(String method) async {
    final result = await _bridge.request(method);
    return (result['items'] as List? ?? []).map(jsonMap).toList();
  }

  Future<void> _loadAiProviders() async {
    final epoch = _archiveEpoch;
    JsonMap? provider;
    try {
      final items = await _listItems('ai_providers/list');
      for (final item in items) {
        if (item['is_default'] == true && item['is_enabled'] == true) {
          provider = item;
          break;
        }
      }
    } catch (_) {
      // Provider settings report storage errors when opened.
    }
    if (mounted && epoch == _archiveEpoch) {
      setState(() => _defaultAiProvider = provider);
    }
  }

  Future<void> _loadNotifications() async {
    final epoch = _archiveEpoch;
    final revision = _lifeDataRevision;
    try {
      final items = await _listItems('notifications/list');
      if (mounted && epoch == _archiveEpoch && revision == _lifeDataRevision) {
        setState(() => _notifications = items);
      }
    } catch (_) {
      // The notification center can retry independently of the home snapshot.
    }
  }

  final _notificationTapGroup = Object();
  bool _notificationsOpen = false;

  void _openNotifications() {
    if (_notificationsOpen) {
      _closeNotifications();
    } else {
      setState(() => _notificationsOpen = true);
    }
  }

  void _closeNotifications() {
    if (!_notificationsOpen) return;
    setState(() => _notificationsOpen = false);
    unawaited(_loadNotifications());
  }

  Future<void> _followNotification(JsonMap item) async {
    _closeNotifications();
    final module = switch (item['entity_type']) {
      'task' => 'tasks',
      'calendar_event' => 'calendar',
      'paper_deadline' => 'papers',
      'advisor_item' => 'advisor',
      _ => 'home',
    };
    await _selectWorkspace(module, focusId: jsonText(item['entity_id']));
  }

  Future<void> _openAiSettings() async {
    await showAiProviderSettings(context, _bridge);
    if (mounted) await _loadAiProviders();
  }

  Future<JsonMap> _readerAi(
    String scope,
    String task,
    String id,
    String? text, {
    required bool confirmed,
  }) {
    final instruction = switch (task) {
      'terminology' => '解释关键术语',
      'context' => '梳理论证脉络',
      'research' => '给出科研启发',
      _ => '解读主要内容',
    };
    final scopeLabel = switch (scope) {
      'selection' => '选区',
      'page' => '当前页',
      _ => '文献摘要',
    };
    return _bridge.request('ai_request', {
      'feature_type': 'paper_analysis',
      'prompt_text': task.startsWith('custom:')
          ? task.substring('custom:'.length)
          : '请根据所选$scopeLabel$instruction。',
      'confirmed': confirmed,
      'context_items': [
        {
          'entity_type': 'literature',
          'entity_id': id,
          'title': scopeLabel,
          'content': text ?? '',
        },
      ],
    });
  }

  Future<void> _loadHome() async {
    final epoch = _archiveEpoch;
    final revision = _lifeDataRevision;
    bool isCurrent() =>
        mounted && epoch == _archiveEpoch && revision == _lifeDataRevision;
    if (mounted) setState(() => _loading = true);
    try {
      final result = await _bridge.request('home_snapshot');
      if (!isCurrent()) return;
      unawaited(_loadNotifications());
      unawaited(_loadAiProviders());
      setState(() {
        _snapshot = HomeSnapshot.fromJson(result);
        if (jsonMap(result['user_profile']).isNotEmpty) {
          _session = {..._session, 'user': jsonMap(result['user_profile'])};
        }
        _error = null;
        _loading = false;
      });
    } catch (error) {
      if (!isCurrent()) return;
      setState(() {
        _error = error.toString();
        _loading = false;
      });
    }
  }

  Future<void> _loadSection(AppSection section) async {
    if (section == AppSection.home) {
      await _loadHome();
      return;
    }
    if (!mounted) return;
    final request = Object();
    setState(() => _moduleRequests[section] = request);
    bool isCurrent() => mounted && _moduleRequests[section] == request;
    try {
      switch (section) {
        case AppSection.plan:
          final result = await _bridge.request('list_tasks');
          if (!isCurrent()) return;
          _tasks = _listResult(result);
        case AppSection.progress:
          final snapshot = jsonMap(
            await _bridge.request('research_progress_snapshot', {'limit': 200}),
          );
          if (!isCurrent()) return;
          _researchProgressSnapshot = snapshot;
          _projects = jsonMaps(snapshot['projects']);
          if (_activeResearchProjectId == null ||
              !_projects.any(
                (project) =>
                    jsonText(project['id']) == _activeResearchProjectId,
              )) {
            _activeResearchProjectId = _projects.isEmpty
                ? null
                : jsonText(_projects.first['id']);
          }
        case AppSection.results:
          final result = await _bridge.request('list_papers', {'limit': 200});
          if (!isCurrent()) return;
          _papers = _listResult(result);
        case AppSection.advisor:
          final result = await _bridge.request('list_advisor_items', {
            'limit': 200,
          });
          if (!isCurrent()) return;
          _advisorItems = _listResult(result);
        case AppSection.growth:
          break; // DailyReviewPage owns its versioned workspace and draft.
        case AppSection.preferences:
          final settings = await _bridge.request('settings_snapshot');
          if (!isCurrent()) return;
          JsonMap baseline;
          try {
            baseline = await _bridge.request('version/baseline');
          } catch (_) {
            baseline = const {};
          }
          if (isCurrent()) _versionBaseline = baseline;
          if (!isCurrent()) return;
          _settings = settings;
          widget.onAppearance?.call(_settings);
        case AppSection.ai:
        case AppSection.home:
          break;
      }
    } catch (error) {
      if (isCurrent() && _section == section) _showError(error);
    } finally {
      if (isCurrent()) setState(() => _moduleRequests.remove(section));
    }
  }

  Future<void> _selectSection(AppSection section) async {
    if (_switchingArchive) return;
    if (!await _allowReviewLeave() || !mounted) return;
    setState(() {
      _section = section;
      _searchedTaskId = null;
      _planWorkflow = null;
      _workspaceParent.clear();
      _workspaceKey = null;
      _workspaceFocusId = null;
    });
    unawaited(_loadSection(section));
  }

  Future<bool> _allowReviewLeave() async =>
      await _dailyReviewKey.currentState?.confirmLeave() ?? true;

  Future<void> _selectWorkspace(String key, {String? focusId}) async {
    if (_switchingArchive) return;
    if (!await _allowReviewLeave() || !mounted) return;
    setState(() {
      if (key == _workspaceKey && focusId == _workspaceFocusId) return;
      if (const {
        'assets',
        'finance_tools',
        'jobs',
        'literature',
      }.contains(key)) {
        _workspaceParent.add((
          _workspaceKey,
          _workspaceFocusId,
          _literatureWorkspaceOpen,
        ));
      } else {
        _workspaceParent.clear();
      }
      if (_workspaceKey == 'finance') _financeEntryRequest = 0;
      _literatureWorkspaceOpen = false;
      _workspaceKey = key;
      _workspaceFocusId = focusId;
    });
  }

  String get _workspaceBackLabel {
    final parent = _workspaceParent.lastOrNull?.$1;
    final label = switch (parent) {
      'assets' => '科研资产管理',
      'literature' => '文献库与证据',
      'finance' => '个人财务',
      'research_finance' => '课题组财务',
      'finance_tools' => '日常财务工具',
      null => sectionLabels[_section],
      _ => workspaceLabels[parent],
    };
    return label == null ? '返回' : '返回$label';
  }

  void _returnFromWorkspace() {
    if (_switchingArchive) return;
    final child = _workspaceKey;
    setState(() {
      final parent = _workspaceParent.isEmpty
          ? (null, null, false)
          : _workspaceParent.removeLast();
      _workspaceKey = parent.$1;
      _workspaceFocusId = parent.$2;
      _literatureWorkspaceOpen = parent.$3;
    });
    if (child == 'assets' && _workspaceKey == null) {
      unawaited(_loadSection(_section));
    } else if (child == 'finance_tools') {
      unawaited(_loadHome());
    }
  }

  void _openJobs() => _selectWorkspace('jobs');

  Future<void> _openDailyReview(String date) async {
    if (!await _allowReviewLeave() || !mounted) return;
    setState(() {
      _dailyReviewDate = date;
      _section = AppSection.growth;
      _workspaceParent.clear();
      _workspaceKey = null;
      _workspaceFocusId = null;
    });
  }

  void _reviewChanged() {
    if (!mounted) return;
    setState(() => _reviewRevision++);
    unawaited(_loadHome());
  }

  Widget _reviewPanel(String module, {String? projectId}) => ReviewSyncPanel(
    bridge: _bridge,
    module: module,
    projectId: projectId,
    revision: _reviewRevision,
    locked: _vaultLocked,
    onOpenReview: _openDailyReview,
  );

  Future<void> _openLiteratureWorkspace({
    String? literatureId,
    int? page,
    JsonMap? selectedItem,
  }) async {
    final epoch = _archiveEpoch;
    final revision = _lifeDataRevision;
    bool isCurrent() =>
        mounted && epoch == _archiveEpoch && revision == _lifeDataRevision;
    setState(() => _literatureWorkspaceOpen = true);
    try {
      final result = await _bridge.request('list_literature', {'limit': 200});
      final literature = [..._listResult(result)];
      if (!isCurrent()) return;
      setState(() {
        if (!_vaultLocked &&
            selectedItem != null &&
            !literature.any((row) => row['id'] == literatureId)) {
          literature.add(selectedItem);
        }
        _literature = literature;
        final selected = literature.any((row) => row['id'] == literatureId);
        _activeLiteratureId = selected
            ? literatureId
            : literature.isEmpty
            ? null
            : jsonText(literature.first['id']);
        _readerInitialPage = selected ? page : null;
      });
    } catch (error) {
      if (!isCurrent()) return;
      setState(() => _literatureWorkspaceOpen = false);
      _showError(error);
    }
  }

  void _closeLiteratureWorkspace() {
    setState(() => _literatureWorkspaceOpen = false);
  }

  Future<void> _saveLiteratureAnnotation(
    String selectedText,
    String note,
    int pageIndex,
    JsonMap anchor,
    String annotationType,
    String colorHex,
    List<String> tags,
  ) async {
    final literatureId = _activeLiteratureId;
    if (literatureId == null || selectedText.trim().isEmpty) return;
    await _bridge.request('create_literature_annotation', {
      'literature_id': literatureId,
      'annotation_type': annotationType,
      'page_index': pageIndex,
      'scope': 'global',
      'project_id': null,
      'selected_text': selectedText,
      'comment_text': note,
      'color_hex': colorHex,
      'tags': tags,
      'anchor': anchor,
    });
    if (mounted) {
      showAppToast(context, '批注已保存');
    }
  }

  Future<void> _saveLiteratureNote(
    String title,
    String note,
    String? selectedText,
    int pageIndex,
    String? noteId,
  ) async {
    final literatureId = _activeLiteratureId;
    if (literatureId == null || note.trim().isEmpty) return;
    await _bridge.request('save_literature_note', {
      'literature_id': literatureId,
      'title': title.trim().isEmpty ? '阅读笔记' : title.trim(),
      'markdown_text': note,
      'note_type': 'excerpt',
      'project_id': null,
      'plain_text': selectedText == null || selectedText.isEmpty
          ? null
          : '$selectedText\n\n$note',
      'note_id': noteId,
    });
  }

  Future<void> _deleteLiteratureAnnotation(String annotationId) async {
    await _bridge.request('delete_literature_annotation', {
      'annotation_id': annotationId,
    });
  }

  Future<JsonMap> _openLiteratureDocument(
    String literatureId,
    String? projectId,
  ) async {
    return jsonMap(
      await _bridge.request('open_literature_document', {
        'literature_id': literatureId,
        'project_id': projectId,
      }),
    );
  }

  Future<void> _saveLiteratureReaderState(
    String literatureId,
    int pageIndex,
    double zoomFactor,
    String readingMode,
    String? sessionId,
    String? projectId,
  ) async {
    await _bridge.request('save_literature_reader_state', {
      'literature_id': literatureId,
      'page_index': pageIndex,
      'zoom_factor': zoomFactor,
      'reading_mode': readingMode,
      'session_id': sessionId,
      'project_id': projectId,
    });
  }

  Future<List<JsonMap>> _loadLiteratureAnnotations(
    String literatureId,
    String? projectId,
  ) async {
    return _listResult(
      await _bridge.request('list_literature_annotations', {
        'literature_id': literatureId,
        'project_id': projectId,
      }),
    );
  }

  Future<List<JsonMap>> _loadLiteratureNotes(
    String literatureId,
    String? projectId,
  ) async {
    return _listResult(
      await _bridge.request('list_literature_notes', {
        'literature_id': literatureId,
        'project_id': projectId,
      }),
    );
  }

  Future<void> _linkLiteratureProject(
    String literatureId,
    String projectId,
  ) async {
    await _bridge.request('link_literature_project', {
      'literature_id': literatureId,
      'project_id': projectId,
    });
    if (mounted) {
      showAppToast(context, '项目关联已保存');
    }
  }

  Future<String> _translateLiterature(
    String literatureId,
    String selectedText,
  ) async {
    if (_translationRequestPending) {
      throw StateError('已有翻译或连接测试正在进行，请等待完成后再试');
    }
    // Keep this guard in the shell: opening another document resets reader state.
    _translationRequestPending = true;
    try {
      final settings = await _bridge.request('translation_settings/get');
      if (!mounted) return '';
      if (settings['has_appid'] != true || settings['has_secret'] != true) {
        throw StateError('请先在“设置与偏好 → 翻译 API”中配置百度翻译');
      }
      if (!await confirmBaiduTranslation(
            context,
            _bridge,
            settings: settings,
          ) ||
          !mounted) {
        return '';
      }
      final result = await _bridge.request('literature_translate', {
        'literature_id': literatureId,
        'selected_text': selectedText,
        'confirmed': true,
      });
      final response = jsonText(result['response_text']);
      if (response.isEmpty) {
        throw StateError(jsonText(result['error_message'], '翻译服务未返回内容'));
      }
      return response;
    } finally {
      _translationRequestPending = false;
    }
  }

  Future<void> _openTranslationSettings() async {
    if (_translationRequestPending) {
      _showError(StateError('已有翻译或连接测试正在进行，请等待完成后再试'));
      return;
    }
    _translationRequestPending = true;
    try {
      await showTranslationSettings(context, _bridge);
    } finally {
      _translationRequestPending = false;
    }
  }

  Future<void> _handleLiteratureSurface(String surface) async {
    if (surface == 'progress') {
      _closeLiteratureWorkspace();
      return;
    }
    final project = _activeResearchProjectId == null
        ? null
        : _projects.cast<JsonMap?>().firstWhere(
            (item) => jsonText(item?['id']) == _activeResearchProjectId,
            orElse: () => null,
          );
    if (project != null) await _showProjectDetail(project);
  }

  Future<void> _run(
    Future<void> Function() action,
    String? success, {
    VoidCallback? onUndo,
  }) async {
    try {
      await action();
      if (mounted && success != null) {
        showAppToast(context, success, onUndo: onUndo);
      }
    } catch (error) {
      _showError(error);
    }
  }

  void _showError(Object error) {
    if (!mounted) return;
    final feedback = formatFriendlyError(error);
    showAppToast(
      context,
      feedback.summary,
      detail: feedback.detail,
      isError: true,
    );
  }

  Future<void> _createTask({
    DateTime? initialDate,
    bool recurring = false,
  }) async {
    final values = await _showForm(
      title: '新增计划',
      actionLabel: '创建计划',
      fields: const [
        _FieldSpec(
          'plan_type',
          '计划类型',
          kind: _FieldKind.segmented,
          options: [
            _FieldChoice('task', '任务型计划'),
            _FieldChoice('recurring', '周期计划'),
          ],
        ),
        _FieldSpec('title', '计划名称', required: true, hint: '例如：完成实验数据整理'),
        _FieldSpec(
          'due_at',
          '截止时间',
          hint: '请选择截止日期和时间',
          kind: _FieldKind.dateTime,
        ),
        _FieldSpec(
          'recurrence_frequency',
          '周期',
          kind: _FieldKind.select,
          options: [
            _FieldChoice('daily', '每天'),
            _FieldChoice('weekly', '每周'),
            _FieldChoice('weekdays', '工作日'),
          ],
        ),
        _FieldSpec(
          'priority',
          '重要程度',
          kind: _FieldKind.select,
          options: [
            _FieldChoice('high', '高优先级'),
            _FieldChoice('medium', '普通优先级'),
            _FieldChoice('low', '低优先级'),
          ],
        ),
        _FieldSpec('description', '完成标准', multiline: true),
      ],
      initial: {
        'plan_type': recurring ? 'recurring' : 'task',
        'priority': 'medium',
        if (recurring) 'recurrence_frequency': 'daily',
        if (initialDate != null)
          'due_at': DateTime(
            initialDate.year,
            initialDate.month,
            initialDate.day,
            18,
          ).toUtc().toIso8601String(),
      },
    );
    if (values == null || jsonText(values['title']).isEmpty) return;
    final planType = jsonText(values['plan_type'], 'task');
    values.remove('plan_type');
    if (planType != 'recurring') {
      values['recurrence_frequency'] = '';
    }
    await _run(() async {
      await _bridge.request('create_task', values);
      await _loadHome();
      if (_section == AppSection.plan) await _loadSection(_section);
    }, '计划已创建');
  }

  Future<void> _createRecurringTask() async {
    await _createTask(recurring: true);
  }

  Future<void> _completeTask(JsonMap task) async {
    await _run(
      () async {
        await _bridge.request('complete_task', {
          'task_id': task['id'],
          'summary': 'Flutter 计划完成',
        });
        await _loadHome();
        if (_section == AppSection.plan) await _loadSection(_section);
      },
      '计划已完成',
      onUndo: () => unawaited(_reopenTask(task)),
    );
  }

  Future<void> _reopenTask(JsonMap task) async {
    await _run(() async {
      await _bridge.request('reopen_task', {'task_id': task['id']});
      await _loadHome();
      if (_section == AppSection.plan) await _loadSection(AppSection.plan);
    }, '已撤销完成');
  }

  Future<void> _postponeTask(JsonMap task) async {
    final values = await _showForm(
      title: '调整计划时间',
      actionLabel: '保存时间',
      fields: const [
        _FieldSpec(
          'new_due_at',
          '新的截止时间',
          hint: '请选择新的截止日期和时间',
          kind: _FieldKind.dateTime,
        ),
      ],
      initial: {'new_due_at': _tomorrowAtSix()},
    );
    if (values == null || jsonText(values['new_due_at']).isEmpty) return;
    await _run(() async {
      await _bridge.request('postpone_task', {
        'task_id': task['id'],
        'new_due_at': values['new_due_at'],
        'reason': 'Flutter 调整计划时间',
      });
      await _loadHome();
      if (_section == AppSection.plan) await _loadSection(_section);
    }, '计划时间已调整');
  }

  Future<void> _editTask(JsonMap task) async {
    final values = await _showForm(
      title: '编辑计划',
      actionLabel: '保存计划',
      fields: const [
        _FieldSpec('title', '计划名称', required: true),
        _FieldSpec(
          'due_at',
          '截止时间',
          hint: '请选择截止日期和时间',
          kind: _FieldKind.dateTime,
        ),
        _FieldSpec('description', '完成标准', multiline: true),
        _FieldSpec(
          'priority',
          '重要程度',
          kind: _FieldKind.select,
          options: [
            _FieldChoice('high', '高优先级'),
            _FieldChoice('medium', '普通优先级'),
            _FieldChoice('low', '低优先级'),
          ],
        ),
        _FieldSpec(
          'risk_level',
          '风险等级',
          kind: _FieldKind.select,
          options: [
            _FieldChoice('normal', '普通'),
            _FieldChoice('warning', '关注'),
            _FieldChoice('high', '高风险'),
          ],
        ),
        _FieldSpec(
          'status_code',
          '状态',
          kind: _FieldKind.select,
          options: [
            _FieldChoice('not_started', '未开始'),
            _FieldChoice('in_progress', '进行中'),
            _FieldChoice('completed', '已完成'),
            _FieldChoice('failed', '未完成'),
          ],
        ),
      ],
      initial: {
        'title': taskTitle(task),
        'due_at': jsonText(task['due_at']),
        'description': jsonText(task['description']),
        'priority': jsonText(task['priority'], 'medium'),
        'risk_level': jsonText(task['risk_level'], 'normal'),
        'status_code': jsonText(task['status_code'], 'not_started'),
      },
    );
    if (values == null) return;
    await _run(() async {
      await _bridge.request('update_task', {'task_id': task['id'], ...values});
      await _loadHome();
      await _loadSection(AppSection.plan);
    }, '计划已保存');
  }

  Future<void> _deleteTask(JsonMap task) async {
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (dialogContext) => AlertDialog(
        title: const Text('删除计划？'),
        content: Text('确定删除“${taskTitle(task)}”吗？删除后它将从计划视图中隐藏。'),
        actions: [
          TextButton(
            onPressed: () => Navigator.of(dialogContext).pop(false),
            child: const Text('取消'),
          ),
          FilledButton(
            onPressed: () => Navigator.of(dialogContext).pop(true),
            style: FilledButton.styleFrom(
              backgroundColor: AppPalette.of(context).danger,
            ),
            child: const Text('删除'),
          ),
        ],
      ),
    );
    if (confirmed != true) return;
    await _run(() async {
      await _bridge.request('delete_task', {'task_id': task['id']});
      await _loadHome();
      await _loadSection(AppSection.plan);
    }, '计划已删除');
  }

  Future<void> _failTask(JsonMap task) async {
    final values = await _showForm(
      title: '标记未完成',
      actionLabel: '确认',
      fields: const [_FieldSpec('reason', '原因', multiline: true)],
    );
    if (values == null) return;
    await _run(() async {
      await _bridge.request('mark_task_failed', {
        'task_id': task['id'],
        'reason': values['reason'],
      });
      await _loadHome();
      await _loadSection(AppSection.plan);
    }, '计划已记录为未完成');
  }

  Future<void> _createProject() async {
    final values = await _showForm(
      title: '新建科研项目',
      actionLabel: '创建项目',
      fields: const [
        _FieldSpec('name', '项目名称', required: true),
        _FieldSpec('idea', '研究想法', multiline: true),
        _FieldSpec('scientific_questions', '科学问题', multiline: true),
        _FieldSpec('objectives', '研究目标', multiline: true),
        _FieldSpec('technical_route', '技术路线', multiline: true),
      ],
    );
    if (values == null || jsonText(values['name']).isEmpty) return;
    await _run(() async {
      await _bridge.request('create_project', values);
      await _loadSection(AppSection.progress);
    }, '科研项目已创建');
  }

  Future<void> _editProject(JsonMap project) async {
    final values = await _showForm(
      title: '编辑科研项目',
      actionLabel: '保存项目',
      fields: const [
        _FieldSpec('name', '项目名称', required: true),
        _FieldSpec('research_idea', '研究想法', multiline: true),
        _FieldSpec('scientific_questions', '科学问题', multiline: true),
        _FieldSpec('objectives', '研究目标', multiline: true),
        _FieldSpec('technical_route', '技术路线', multiline: true),
        _FieldSpec(
          'status',
          '项目状态',
          kind: _FieldKind.select,
          options: [
            _FieldChoice('planning', '规划中'),
            _FieldChoice('active', '推进中'),
            _FieldChoice('completed', '已完成'),
            _FieldChoice('paused', '暂停'),
          ],
        ),
        _FieldSpec('stage_achievements', '阶段成果', multiline: true),
      ],
      initial: {
        'name': jsonText(project['name']),
        'research_idea': jsonText(project['research_idea']),
        'scientific_questions': jsonText(project['scientific_questions']),
        'objectives': jsonText(project['objectives']),
        'technical_route': jsonText(project['technical_route']),
        'status': jsonText(project['status'], 'planning'),
        'stage_achievements': jsonText(project['stage_achievements']),
      },
    );
    if (values == null) return;
    await _run(() async {
      await _bridge.request('update_project', {
        'project_id': project['id'],
        'changes': values,
      });
      await _loadSection(AppSection.progress);
    }, '科研项目已保存');
  }

  Future<void> _createExperiment(JsonMap project) async {
    final values = await _showForm(
      title: '记录实验',
      actionLabel: '保存实验',
      fields: const [
        _FieldSpec('name', '实验名称', required: true),
        _FieldSpec(
          'status',
          '状态',
          kind: _FieldKind.select,
          options: [
            _FieldChoice('planned', '计划中'),
            _FieldChoice('running', '进行中'),
            _FieldChoice('completed', '已完成'),
            _FieldChoice('failed', '失败'),
          ],
        ),
        _FieldSpec('result_summary', '结果摘要', multiline: true),
      ],
      initial: const {'status': 'planned'},
    );
    if (values == null || jsonText(values['name']).isEmpty) return;
    await _run(() async {
      await _bridge.request('create_experiment', {
        'project_id': project['id'],
        ...values,
      });
      await _loadSection(AppSection.progress);
    }, '实验记录已保存');
  }

  Future<void> _createAsset(JsonMap project) =>
      _selectWorkspace('assets', focusId: jsonText(project['id']));

  Future<void> _openLibrary() => _selectWorkspace('literature');

  Future<void> _showProjectDetail(JsonMap project) async {
    try {
      final detail = await _bridge.request('project_detail', {
        'project_id': project['id'],
      });
      if (!mounted) return;
      await showDialog<void>(
        context: context,
        builder: (_) => _ProjectDetailDialog(project: project, detail: detail),
      );
    } catch (error) {
      _showError(error);
    }
  }

  Future<void> _createPaper() async {
    final values = await _showForm(
      title: '新建成果',
      actionLabel: '创建成果',
      fields: const [
        _FieldSpec('title', '成果标题', required: true),
        _FieldSpec('working_title', '工作标题'),
        _FieldSpec('target_journal', '目标期刊/会议'),
      ],
    );
    if (values == null || jsonText(values['title']).isEmpty) return;
    await _run(() async {
      await _bridge.request('create_paper', values);
      await _loadSection(AppSection.results);
    }, '成果条目已创建');
  }

  Future<void> _editPaper(JsonMap paper) async {
    final values = await _showForm(
      title: '编辑成果',
      actionLabel: '保存成果',
      fields: const [
        _FieldSpec('title', '成果标题', required: true),
        _FieldSpec('working_title', '工作标题'),
        _FieldSpec('target_journal', '目标期刊/会议'),
        _FieldSpec('alternative_journals', '备选期刊'),
        _FieldSpec('notes', '备注', multiline: true),
      ],
      initial: {
        'title': jsonText(paper['title']),
        'working_title': jsonText(paper['working_title']),
        'target_journal': jsonText(paper['target_journal']),
        'alternative_journals': jsonText(paper['alternative_journals']),
        'notes': jsonText(paper['notes']),
      },
    );
    if (values == null) return;
    await _run(() async {
      await _bridge.request('update_paper', {
        'paper_id': paper['id'],
        'changes': values,
      });
      await _loadSection(AppSection.results);
    }, '成果已保存');
  }

  Future<void> _changePaperStatus(JsonMap paper) async {
    final values = await _showForm(
      title: '更新成果状态',
      actionLabel: '更新状态',
      fields: const [
        _FieldSpec(
          'new_status',
          '新状态',
          kind: _FieldKind.select,
          options: [
            _FieldChoice('draft', '草稿'),
            _FieldChoice('writing', '撰写中'),
            _FieldChoice('submitted', '已投稿'),
            _FieldChoice('revision', '返修中'),
            _FieldChoice('accepted', '已接收'),
            _FieldChoice('published', '已发表'),
          ],
        ),
        _FieldSpec('note', '状态说明', multiline: true),
      ],
      initial: {'new_status': jsonText(paper['lifecycle_status'], 'draft')},
    );
    if (values == null) return;
    await _run(() async {
      await _bridge.request('change_paper_status', {
        'paper_id': paper['id'],
        ...values,
      });
      await _loadSection(AppSection.results);
    }, '成果状态已更新');
  }

  Future<void> _showPaperDetail(JsonMap paper) async {
    try {
      final detail = await _bridge.request('paper_detail', {
        'paper_id': paper['id'],
      });
      if (!mounted) return;
      await showDialog<void>(
        context: context,
        builder: (_) =>
            _PaperDetailDialog(paper: paper, detail: detail, bridge: _bridge),
      );
    } catch (error) {
      _showError(error);
    }
  }

  Future<void> _createAdvisorItem() async {
    final types = _listResult(await _bridge.request('list_advisor_item_types'));
    final defaultType = types.isEmpty
        ? 'task_assignment'
        : jsonText(types.first['code'], 'task_assignment');
    final values = await _showForm(
      title: '新增导师事项',
      actionLabel: '创建事项',
      fields: [
        const _FieldSpec('title', '事项标题', required: true),
        const _FieldSpec('advisor_name', '导师姓名'),
        _FieldSpec(
          'item_type_code',
          '事项类型',
          kind: _FieldKind.select,
          options: [
            for (final type in types)
              _FieldChoice(jsonText(type['code']), jsonText(type['name'])),
          ],
        ),
        const _FieldSpec('source_channel', '来源渠道'),
        const _FieldSpec('report_at', '汇报时间'),
        const _FieldSpec('context_text', '上下文', multiline: true),
      ],
      initial: {'item_type_code': defaultType},
    );
    if (values == null || jsonText(values['title']).isEmpty) return;
    await _run(() async {
      await _bridge.request('create_advisor_item', values);
      await _loadSection(AppSection.advisor);
      await _loadHome();
    }, '导师事项已创建');
  }

  Future<void> _editAdvisorItem(JsonMap item) async {
    final values = await _showForm(
      title: '编辑导师事项',
      actionLabel: '保存事项',
      fields: const [
        _FieldSpec('title', '事项标题', required: true),
        _FieldSpec('advisor_name', '导师姓名'),
        _FieldSpec(
          'status',
          '状态',
          kind: _FieldKind.select,
          options: [
            _FieldChoice('open', '待处理'),
            _FieldChoice('waiting_reply', '待回复'),
            _FieldChoice('completed', '已完成'),
          ],
        ),
        _FieldSpec(
          'reply_status',
          '回复状态',
          kind: _FieldKind.select,
          options: [
            _FieldChoice('pending', '待回复'),
            _FieldChoice('replied', '已回复'),
            _FieldChoice('no_reply_needed', '无需回复'),
          ],
        ),
        _FieldSpec('report_at', '汇报时间'),
        _FieldSpec('context_text', '上下文', multiline: true),
      ],
      initial: {
        'title': jsonText(item['title']),
        'advisor_name': jsonText(item['advisor_name']),
        'status': jsonText(item['status'], 'open'),
        'reply_status': jsonText(item['reply_status']),
        'report_at': jsonText(item['report_at']),
        'context_text': jsonText(item['context_text']),
      },
    );
    if (values == null) return;
    await _run(() async {
      await _bridge.request('update_advisor_item', {
        'advisor_item_id': item['id'],
        'changes': values,
      });
      await _loadSection(AppSection.advisor);
      await _loadHome();
    }, '导师事项已保存');
  }

  Future<void> _addCommunication(JsonMap item) async {
    final values = await _showForm(
      title: '记录导师沟通',
      actionLabel: '保存沟通',
      fields: const [
        _FieldSpec(
          'direction',
          '方向',
          kind: _FieldKind.segmented,
          options: [
            _FieldChoice('outgoing', '我方发送'),
            _FieldChoice('incoming', '导师反馈'),
          ],
        ),
        _FieldSpec(
          'channel',
          '渠道',
          kind: _FieldKind.select,
          options: [
            _FieldChoice('微信', '微信'),
            _FieldChoice('邮件', '邮件'),
            _FieldChoice('当面', '当面'),
            _FieldChoice('语音/会议', '语音/会议'),
          ],
        ),
        _FieldSpec('content', '沟通内容', multiline: true),
      ],
      initial: {'direction': 'outgoing', 'channel': '微信'},
    );
    if (values == null || jsonText(values['content']).isEmpty) return;
    await _run(() async {
      await _bridge.request('add_advisor_communication', {
        'advisor_item_id': item['id'],
        ...values,
      });
      await _loadSection(AppSection.advisor);
    }, '沟通记录已添加');
  }

  Future<void> _showAdvisorDetail(JsonMap item) async {
    try {
      final detail = await _bridge.request('advisor_detail', {
        'advisor_item_id': item['id'],
      });
      if (!mounted) return;
      await showDialog<void>(
        context: context,
        builder: (_) => _AdvisorDetailDialog(
          item: item,
          detail: detail,
          bridge: _bridge,
          onCommunication: () => _addCommunication(item),
        ),
      );
    } catch (error) {
      _showError(error);
    }
  }

  Future<void> _addGrowthGoal() async {
    final values = await _showForm(
      title: '新增成长目标',
      actionLabel: '创建目标',
      fields: const [
        _FieldSpec('title', '目标名称', required: true),
        _FieldSpec('dimension', '成长维度', hint: '科研能力 / 身心状态 / 表达协作'),
        _FieldSpec('horizon', '时间跨度', hint: '近期 / 中期 / 长期'),
        _FieldSpec('target_date', '目标日期'),
        _FieldSpec('success_metric', '成功标准', multiline: true),
        _FieldSpec('next_action', '下一步行动'),
      ],
      initial: {'dimension': '科研能力', 'horizon': '近期'},
    );
    if (values == null || jsonText(values['title']).isEmpty) return;
    await _run(() async {
      await _bridge.request('add_growth_goal', values);
      await _loadSection(AppSection.growth);
    }, '成长目标已创建');
  }

  Future<void> _checkIn() async {
    final values = await _showForm(
      title: '今日状态记录',
      actionLabel: '保存记录',
      fields: const [
        _FieldSpec(
          'mental',
          '精神状态',
          kind: _FieldKind.rating,
          options: [
            _FieldChoice('1', '1'),
            _FieldChoice('2', '2'),
            _FieldChoice('3', '3'),
            _FieldChoice('4', '4'),
            _FieldChoice('5', '5'),
          ],
        ),
        _FieldSpec(
          'physical',
          '身体状态',
          kind: _FieldKind.rating,
          options: [
            _FieldChoice('1', '1'),
            _FieldChoice('2', '2'),
            _FieldChoice('3', '3'),
            _FieldChoice('4', '4'),
            _FieldChoice('5', '5'),
          ],
        ),
        _FieldSpec(
          'sleep',
          '睡眠状态',
          kind: _FieldKind.rating,
          options: [
            _FieldChoice('1', '1'),
            _FieldChoice('2', '2'),
            _FieldChoice('3', '3'),
            _FieldChoice('4', '4'),
            _FieldChoice('5', '5'),
          ],
        ),
        _FieldSpec('exercised', '是否运动', kind: _FieldKind.toggle),
        _FieldSpec('notes', '备注', multiline: true),
      ],
      initial: {
        'mental': '3',
        'physical': '3',
        'sleep': '3',
        'exercised': 'false',
      },
    );
    if (values == null) return;
    await _run(() async {
      await _bridge.request('upsert_daily_state', {
        'mental': int.tryParse(jsonText(values['mental'])) ?? 3,
        'physical': int.tryParse(jsonText(values['physical'])) ?? 3,
        'sleep': int.tryParse(jsonText(values['sleep'])) ?? 3,
        'exercised': jsonText(values['exercised']).toLowerCase() == 'true',
        'notes': values['notes'],
      });
      await _loadSection(AppSection.growth);
    }, '今日状态已记录');
  }

  Future<void> _showGrowthGoals() async {
    try {
      final snapshot = await _bridge.request('growth_snapshot');
      if (!mounted) return;
      final create = await showDialog<bool>(
        context: context,
        builder: (c) => AlertDialog(
          title: const Text('成长目标'),
          content: SizedBox(
            width: 580,
            height: 360,
            child: jsonMaps(snapshot['goals']).isEmpty
                ? const Center(child: Text('还没有成长目标'))
                : ListView(
                    children: [
                      for (final goal in jsonMaps(snapshot['goals']))
                        ListTile(
                          title: Text(recordTitle(goal)),
                          subtitle: Text(
                            jsonText(
                              goal['next_action'],
                              jsonText(goal['success_metric']),
                            ),
                          ),
                        ),
                    ],
                  ),
          ),
          actions: [
            TextButton(
              onPressed: () => Navigator.pop(c),
              child: const Text('关闭'),
            ),
            FilledButton(
              onPressed: () => Navigator.pop(c, true),
              child: const Text('新增目标'),
            ),
          ],
        ),
      );
      if (create == true && mounted) {
        await _addGrowthGoal();
        if (mounted) await _showGrowthGoals();
      }
    } catch (error) {
      _showError(error);
    }
  }

  Future<void> _loadSettings() async => _loadSection(AppSection.preferences);

  Future<void> _editPersonalInfo() async {
    final result = await showDialog<JsonMap>(
      context: context,
      barrierDismissible: false,
      builder: (_) =>
          PersonalInfoDialog(user: jsonMap(_session['user']), bridge: _bridge),
    );
    if (result == null || !mounted) return;
    setState(() => _session = {..._session, 'user': result});
    await _loadHome();
  }

  Future<void> _switchArchive(JsonMap target) async {
    if (_switchingArchive || !await _allowReviewLeave() || !mounted) return;
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (c) => AlertDialog(
        title: Text('切换到${archiveLabel(target)}存档？'),
        content: SizedBox(
          width: 520,
          child: SingleChildScrollView(
            child: Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  jsonText(target['name']),
                  style: const TextStyle(
                    fontSize: 18,
                    fontWeight: FontWeight.w700,
                  ),
                ),
                const SizedBox(height: 10),
                SelectableText(jsonText(target['data_dir'])),
                const SizedBox(height: 16),
                const Text('将关闭当前模块、停止当前存档的后台提醒并返回首页。已有数据不会删除或复制。'),
                if (target['kind'] != 'formal')
                  const Padding(
                    padding: EdgeInsets.only(top: 12),
                    child: Text('测试存档仅本次使用，正常重启会回到正式存档。'),
                  ),
              ],
            ),
          ),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(c, false),
            child: const Text('取消'),
          ),
          FilledButton(
            onPressed: () => Navigator.pop(c, true),
            child: const Text('确认切换'),
          ),
        ],
      ),
    );
    if (confirmed != true || !mounted || _lockingLifeVault) return;
    if (_bridge.isBusy) throw FullBridgeException('仍有操作正在保存，请等待完成后再切换存档。');
    setState(() => _switchingArchive = true);
    try {
      JsonMap session;
      try {
        session = await _bridge.request('profiles/open', {
          'profile_id': target['profile_id'],
          'expected_profile_id': jsonMap(_session['storage'])['profile_id'],
          'confirmed': true,
        });
      } catch (error) {
        // A timeout may occur after the switch committed. Reconcile identity
        // before displaying either archive, never keep a misleading old badge.
        try {
          session = await _bridge.request('session/current');
        } catch (_) {
          if (mounted) {
            setState(() {
              _archiveReady = false;
              _error = '无法确认当前存档，请重新连接。';
            });
          }
          rethrow;
        }
        if (jsonMap(session['storage'])['profile_id'] != target['profile_id']) {
          rethrow;
        }
      }
      if (!mounted) return;
      setState(() {
        _archiveEpoch++;
        _authenticatedArchive = session['auth_mode'] == 'authenticated';
        _lifeVault = const {};
        _lifeVaultPoll?.cancel();
        _lifeVaultPoll = null;
        _financeToolsData = {};
        _notificationsOpen = false;
        _session = session;
        _snapshot = null;
        _section = AppSection.home;
        _workspaceParent.clear();
        _workspaceKey = null;
        _workspaceFocusId = null;
        _tasks = [];
        _projects = [];
        _researchProgressSnapshot = {};
        _activeResearchProjectId = null;
        _literatureWorkspaceOpen = false;
        _literature = [];
        _activeLiteratureId = null;
        _papers = [];
        _advisorItems = [];
        _dailyReviewDate = null;
        _reviewRevision = 0;
        _settings = {};
        _versionBaseline = const {};
        _notifications = [];
        _defaultAiProvider = null;
        _aiResult = null;
        _aiBusy = false;
        _translationRequestPending = false;
        _moduleRequests.clear();
        _error = null;
      });
      if (_authenticatedArchive) return;
      unawaited(updateArchiveWindowTitle(session));
      await _refreshLifeVault();
      if (!mounted) return;
      await _loadHome();
      await _bridge.request('start_reminders');
    } finally {
      if (mounted) setState(() => _switchingArchive = false);
    }
  }

  Future<void> _saveSetting(String key, dynamic value) async {
    await _run(
      () async {
        await _bridge.request('set_setting', {'key': key, 'value': value});
        await _loadSettings();
        await _loadHome();
      },
      const {'appearance.theme', 'appearance.density'}.contains(key)
          ? null
          : '设置已保存',
    );
  }

  Future<void> _configureHomeCards() async {
    final snapshot = _snapshot;
    if (snapshot == null) return;
    var configureCountdown = false;
    await showDialog<void>(
      context: context,
      barrierDismissible: false,
      builder: (_) => HomeCardSettingsDialog(
        keys: snapshot.homeCards,
        onSave: (keys) async {
          await _bridge.request('save_home_card_keys', {'keys': keys});
          configureCountdown =
              keys.contains('countdown') &&
              !snapshot.showHomeCard('countdown') &&
              snapshot.customCountdowns.isEmpty;
          await _loadHome();
        },
      ),
    );
    if (mounted && configureCountdown) await _editCountdown();
  }

  Future<void> _editCountdown([JsonMap? item]) async {
    final saved = await showDialog<bool>(
      context: context,
      barrierDismissible: false,
      builder: (_) => CountdownEditDialog(bridge: _bridge, item: item),
    );
    if (saved == true && mounted) await _loadHome();
  }

  Future<void> _manageCountdowns() => showDialog<void>(
    context: context,
    barrierDismissible: false,
    builder: (_) =>
        CountdownManagerDialog(bridge: _bridge, onChanged: _loadHome),
  );

  Future<void> _search() async {
    try {
      final selected = await showDialog<JsonMap>(
        context: context,
        builder: (_) => CommandPaletteDialog(bridge: _bridge),
      );
      if (selected != null && mounted) {
        final id = jsonText(selected['entity_id']);
        switch (selected['entity_type']) {
          case 'command':
            switch (id) {
              case 'plan':
                await _createTask();
              case 'finance':
                setState(() => _financeEntryRequest++);
                await _selectWorkspace('finance');
              case 'theme':
                await _saveSetting(
                  'appearance.theme',
                  _settings['appearance.theme'] == 'dark' ? 'light' : 'dark',
                );
              case 'research':
                await _selectSection(AppSection.progress);
              case 'literature':
                await _selectWorkspace('literature');
              case 'backup':
                await _bridge.request('workbench/jobs/start', {
                  'kind': 'backup/create',
                  'params': <String, dynamic>{},
                });
            }
          case 'task':
            await _selectSection(AppSection.plan);
            if (mounted &&
                _section == AppSection.plan &&
                _workspaceKey == null) {
              setState(() => _searchedTaskId = id);
            }
          case 'research_project':
          case 'research_asset':
            final asset = selected['entity_type'] == 'research_asset'
                ? await _bridge.request('workbench/assets/detail', {
                    'asset_id': id,
                  })
                : null;
            _activeResearchProjectId = asset == null
                ? id
                : jsonText(jsonMap(asset['asset'])['project_id']);
            await _selectSection(AppSection.progress);
          case 'paper':
            await _selectSection(AppSection.results);
            if (mounted &&
                _section == AppSection.results &&
                _workspaceKey == null) {
              await _showPaperDetail({'id': id, 'title': selected['title']});
            }
          case 'advisor_item':
            await _selectSection(AppSection.advisor);
            if (mounted &&
                _section == AppSection.advisor &&
                _workspaceKey == null) {
              await _showAdvisorDetail({'id': id, 'title': selected['title']});
            }
          case 'review_record':
            final record = await _bridge.request('review_search_target', {
              'review_id': id,
            });
            if (mounted) {
              await _openDailyReview(jsonText(record['period_start']));
            }
          case 'literature_item':
            await _selectWorkspace('literature');
            if (mounted && _workspaceKey == 'literature') {
              await _openLiteratureWorkspace(literatureId: id);
            }
          case 'transaction':
            await _selectWorkspace('finance', focusId: id);
          case 'calendar_event':
            await _selectWorkspace('calendar', focusId: id);
          default:
            await _selectWorkspace('data', focusId: id);
        }
      }
    } catch (error) {
      _showError(error);
    }
  }

  Future<void> _runAi(String prompt, bool confirmed) async {
    if (prompt.trim().isEmpty) return;
    final epoch = _archiveEpoch;
    setState(() {
      _aiBusy = true;
      _aiResult = null;
    });
    try {
      final contexts = <JsonMap>[
        ...?_snapshot?.todayTasks
            .take(5)
            .map(
              (task) => {
                'entity_type': 'task',
                'entity_id': task['id'],
                'title': taskTitle(task),
                'content': recordDescription(task, fallback: taskDue(task)),
              },
            ),
        ..._projects
            .take(3)
            .map(
              (project) => {
                'entity_type': 'project',
                'entity_id': project['id'],
                'title': recordTitle(project),
                'content': recordDescription(project),
              },
            ),
      ];
      final result = await _bridge.request('ai_request', {
        'feature_type': 'research_advice',
        'prompt_text': prompt,
        'context_items': contexts,
        'confirmed': confirmed,
      });
      if (mounted && epoch == _archiveEpoch) {
        setState(() => _aiResult = aiResultText(result, confirmed: confirmed));
      }
    } catch (error) {
      if (mounted && epoch == _archiveEpoch) {
        setState(() => _aiResult = error.toString());
      }
    } finally {
      if (mounted && epoch == _archiveEpoch) {
        setState(() => _aiBusy = false);
      }
    }
  }

  String _tomorrowAtSix() {
    return tomorrowEveningIso();
  }

  Widget _content() {
    if (_vaultLocked && _inLifeWorkspace) {
      return AppLockScreen(
        bridge: _bridge,
        onUnlocked: _refreshLifeVault,
        onBackHome: () => _selectSection(AppSection.home),
      );
    }
    switch (_workspaceKey) {
      case 'assets':
        return AssetManagerPage(
          bridge: _bridge,
          projects: _projects,
          projectId: _workspaceFocusId,
          onBack: _returnFromWorkspace,
          backLabel: _workspaceBackLabel,
          onOpenJobs: _openJobs,
        );
      case 'finance_tools':
        return PersonalFinancePage(
          bridge: _bridge,
          data: _financeToolsData,
          onBack: _returnFromWorkspace,
          backLabel: _workspaceBackLabel,
        );
      case 'jobs':
        return WorkbenchJobsPage(
          bridge: _bridge,
          onBack: _returnFromWorkspace,
          backLabel: _workspaceBackLabel,
        );
    }
    if (_workspaceKey == 'literature') {
      return LiteratureLibraryPage(
        bridge: _bridge,
        jobRevision: _literatureJobRevision,
        onBack: _returnFromWorkspace,
        backLabel: _workspaceBackLabel,
        onOpenJobs: _openJobs,
        projects: _projects,
        onRead: (item, page) => _openLiteratureWorkspace(
          literatureId: jsonText(item['id']),
          page: page,
          selectedItem: item,
        ),
      );
    }
    if (_workspaceKey == 'research_finance') {
      return ResearchFinancePage(bridge: _bridge);
    }
    if (_workspaceKey == 'finance') {
      return FinancePage(
        bridge: _bridge,
        focusId: _workspaceFocusId,
        entryRequest: _financeEntryRequest,
        onOpenJobs: _openJobs,
        onOpenTools: (data) {
          _financeToolsData = data;
          _selectWorkspace('finance_tools');
        },
        onChanged: _loadHome,
        reviewPanel: _reviewPanel('finance'),
      );
    }
    if (_workspaceKey != null) {
      return WorkflowWorkbench(
        bridge: _bridge,
        section: _workspaceKey!,
        focusId: _workspaceFocusId,
        onSelect: _selectWorkspace,
        onOpenLiterature: (id) async {
          await _openLiteratureWorkspace(literatureId: id);
        },
      );
    }
    if (_section == AppSection.home) {
      return RevisedHomePage(
        snapshot: _snapshot,
        error: _error,
        onRetry: _initializeArchive,
        onCreateTask: _createTask,
        onCompleteTask: _completeTask,
        onReopenTask: _reopenTask,
        onPostponeTask: _postponeTask,
        onSelectSection: _selectSection,
        onConfigureCards: _configureHomeCards,
        onAddCountdown: () => _editCountdown(),
        onManageCountdowns: _manageCountdowns,
        onEditCountdown: _editCountdown,
      );
    }
    if (_section == AppSection.growth) {
      return DailyReviewPage(
        key: _dailyReviewKey,
        bridge: _bridge,
        initialDate: _dailyReviewDate,
        onChanged: _reviewChanged,
        onCheckIn: _checkIn,
        onGrowthGoals: _showGrowthGoals,
        onLegacyReviews: () => _selectWorkspace('growth'),
      );
    }
    switch (_section) {
      case AppSection.plan:
        final matchedTask = _tasks
            .where((task) => task['id'] == _searchedTaskId)
            .firstOrNull;
        final plan = ResearchPlanPage(
          tasks: _tasks,
          reviewPanel: _reviewPanel('plan'),
          onCreateTask: _createTask,
          onCreateRecurring: _createRecurringTask,
          onCreateOnDay: (day) => _createTask(initialDate: day),
          onEdit: _editTask,
          onComplete: _completeTask,
          onReopen: _reopenTask,
          onPostpone: _postponeTask,
          onBatch: (action, tasks) {
            final ids = tasks.map((task) => jsonText(task['id'])).toList();
            final epoch = _archiveEpoch;
            return _run(
              () async {
                await _bridge.request(
                  action == 'postpone'
                      ? 'tasks/batch_shift_day'
                      : 'tasks/batch',
                  {'action': action, 'task_ids': ids},
                );
                await _loadSection(AppSection.plan);
                await _loadHome();
              },
              switch (action) {
                'complete' => '已完成所选 ${tasks.length} 条计划',
                'postpone' => '已顺延所选 ${tasks.length} 条计划',
                'delete' => '已删除所选 ${tasks.length} 条计划',
                _ => '批量操作已保存',
              },
              onUndo: action == 'delete'
                  ? () {
                      if (epoch != _archiveEpoch) return;
                      unawaited(
                        _run(() async {
                          for (final id in ids) {
                            await _bridge.request('workflow_execute', {
                              'action': 'restore_deleted_item',
                              'values': {'item_key': 'direct:task:$id'},
                            });
                          }
                          await _loadSection(AppSection.plan);
                          await _loadHome();
                        }, '已恢复所选 ${ids.length} 条计划'),
                      );
                    }
                  : null,
            );
          },
          onRescheduleToDay: (task, day) => _run(() async {
            final current = planTaskDate(task);
            final due = DateTime(
              day.year,
              day.month,
              day.day,
              current?.hour ?? 18,
              current?.minute ?? 0,
            );
            await _bridge.request('postpone_task', {
              'task_id': task['id'],
              'new_due_at': due.toUtc().toIso8601String(),
              'reason': '日历拖动改期',
            });
            await _loadSection(AppSection.plan);
            await _loadHome();
          }, '计划日期已更新'),
          onFail: _failTask,
          onDelete: _deleteTask,
        );
        return Column(
          children: [
            Wrap(
              spacing: 8,
              children: [
                for (final (key, label) in [
                  (null, '计划视图'),
                  ('calendar', '独立日程'),
                ])
                  ChoiceChip(
                    label: Text(label),
                    selected: _planWorkflow == key,
                    onSelected: (_) {
                      setState(() => _planWorkflow = key);
                      if (key == null) unawaited(_loadSection(AppSection.plan));
                    },
                  ),
              ],
            ),
            if (matchedTask != null)
              ListTile(
                title: Text(taskTitle(matchedTask)),
                subtitle: const Text('搜索结果'),
                onTap: () => _editTask(matchedTask),
                trailing: IconButton(
                  tooltip: '关闭搜索结果',
                  onPressed: () => setState(() => _searchedTaskId = null),
                  icon: const Icon(Icons.close),
                ),
              ),
            Expanded(
              child: _planWorkflow == null
                  ? plan
                  : WorkflowWorkbench(
                      key: ValueKey(_planWorkflow),
                      bridge: _bridge,
                      section: _planWorkflow!,
                      onSelect: _selectWorkspace,
                      onOpenLiterature: (id) async {
                        await _openLiteratureWorkspace(literatureId: id);
                      },
                    ),
            ),
          ],
        );
      case AppSection.progress:
        return ResearchProgressPage(
          onProjectSecurity: (project, level) => _run(() async {
            await _bridge.request('workbench/research/project_security', {
              'project_id': project['id'],
              'default_confidentiality_level': level,
            });
            await _loadSection(AppSection.progress);
          }, '项目默认保密级别已更新'),
          onSubmissionCheck: (project) => showSubmissionCheck(
            context,
            _bridge,
            jsonText(project['id']),
            onFix: (item) => Navigator.of(context).push<void>(
              MaterialPageRoute(
                builder: (_) => AssetManagerPage(
                  bridge: _bridge,
                  projects: _projects,
                  projectId: jsonText(project['id']),
                  initialFix: item,
                  onBack: () => Navigator.of(context).pop(),
                ),
              ),
            ),
          ),
          projects: _projects,
          reviewPanel: _reviewPanel(
            'research',
            projectId: _activeResearchProjectId,
          ),
          activities: jsonMaps(_researchProgressSnapshot['activities']),
          relationCounts: jsonMap(_researchProgressSnapshot['relation_counts']),
          activeProjectId: _activeResearchProjectId,
          onSelectProject: (project) {
            setState(() => _activeResearchProjectId = jsonText(project['id']));
          },
          onCreate: _createProject,
          onEdit: _editProject,
          onSelectStage: (project, stage, status) => _run(() async {
            await _bridge.request('workbench/research/stages', {
              'project_id': project['id'],
              'stage': stage,
              'status': status,
            });
            await _loadSection(AppSection.progress);
          }, '项目阶段已更新'),
          onDetail: _showProjectDetail,
          onExperiment: _createExperiment,
          onAsset: _createAsset,
          onRecordReading: _openLibrary,
        );
      case AppSection.results:
        return _ResultsPage(
          papers: _papers,
          onCreate: _createPaper,
          onEdit: _editPaper,
          onStatus: _changePaperStatus,
          onDetail: _showPaperDetail,
        );
      case AppSection.advisor:
        return _AdvisorPage(
          items: _advisorItems,
          onCreate: _createAdvisorItem,
          onEdit: _editAdvisorItem,
          onCommunicate: _addCommunication,
          onDetail: _showAdvisorDetail,
        );
      case AppSection.growth:
        return const SizedBox.shrink();
      case AppSection.preferences:
        return _PreferencesPage(
          lifeVault: Column(
            children: [
              LifeVaultSettingsCard(
                bridge: _bridge,
                status: _lifeVault,
                onChanged: _refreshLifeVault,
                onLock: _lockLifeVault,
              ),
              if (_securityToken != null)
                LifeSyncConsentPanel(request: _bridge.request),
            ],
          ),
          archiveData: Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              ArchiveDataCard(
                bridge: _bridge,
                onAssets: () => _selectWorkspace('assets'),
                onLiterature: _openLibrary,
              ),
              if (_securityToken != null) ...[
                SelectiveMigrationPanel(request: _bridge.request),
                if (_securityRoles.contains('admin'))
                  LifeBackupDrillPanel(
                    request: _bridge.request,
                    domain: 'research_server',
                  ),
                LifeBackupDrillPanel(
                  request: _bridge.request,
                  domain: 'research_local',
                ),
                LifeBackupDrillPanel(request: _bridge.request),
              ],
            ],
          ),
          archiveSettings: ArchiveSettingsCard(
            session: _session,
            bridge: _bridge,
            onSwitch: _switchArchive,
            onEditUser: _editPersonalInfo,
          ),
          settings: _settings,
          versionBaseline: _versionBaseline,
          onAppearanceChanged: _saveSetting,
          onSave: _saveSetting,
          onTranslationSettings: _openTranslationSettings,
          onAiSettings: _openAiSettings,
        );
      case AppSection.ai:
        return _AiPage(
          onRun: _runAi,
          result: _aiResult,
          busy: _aiBusy,
          onSettings: _openAiSettings,
          provider: _defaultAiProvider,
          networkEnabled: _settings['privacy.ai_network_enabled'] == true,
        );
      case AppSection.home:
        return const SizedBox.shrink();
    }
  }

  @override
  Widget build(BuildContext context) {
    if (_authenticatedArchive) return _buildAuthenticatedArchive();
    if (!_archiveReady) {
      return Scaffold(
        body: Center(
          child: _loading
              ? const Column(
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    CircularProgressIndicator(),
                    SizedBox(height: 12),
                    Text('正在核对存档身份…'),
                  ],
                )
              : _PythonRecovery(
                  error: _error ?? '无法确认当前存档',
                  onRetry: _initializeArchive,
                  onSave: _bridge.setPythonOverride,
                ),
        ),
      );
    }
    return CallbackShortcuts(
      bindings: {
        const SingleActivator(LogicalKeyboardKey.keyK, control: true): _search,
        const SingleActivator(LogicalKeyboardKey.f5): () {
          final focusContext = FocusManager.instance.primaryFocus?.context;
          if (focusContext?.widget is EditableText ||
              focusContext?.findAncestorWidgetOfExactType<EditableText>() !=
                  null) {
            return;
          }
          if (_workspaceKey != null || _literatureWorkspaceOpen) {
            setState(() => _workspaceRefresh++);
          } else {
            _loadSection(_section);
            if (_section == AppSection.growth) {
              _dailyReviewKey.currentState?.refresh();
            }
          }
        },
        const SingleActivator(LogicalKeyboardKey.arrowLeft, alt: true): () {
          if (_literatureWorkspaceOpen) {
            _closeLiteratureWorkspace();
          } else if (_workspaceKey != null) {
            _returnFromWorkspace();
          }
        },
        const SingleActivator(LogicalKeyboardKey.keyN, control: true):
            _createTask,
        const SingleActivator(LogicalKeyboardKey.keyS, control: true): () {
          if (_section == AppSection.growth && _workspaceKey == null) {
            _dailyReviewKey.currentState?.saveCurrent();
          }
        },
        for (final (index, key) in const [
          LogicalKeyboardKey.digit1,
          LogicalKeyboardKey.digit2,
          LogicalKeyboardKey.digit3,
          LogicalKeyboardKey.digit4,
          LogicalKeyboardKey.digit5,
          LogicalKeyboardKey.digit6,
          LogicalKeyboardKey.digit7,
          LogicalKeyboardKey.digit8,
        ].indexed)
          SingleActivator(key, control: true): () => _selectSection(
            const [
              AppSection.home,
              AppSection.plan,
              AppSection.progress,
              AppSection.results,
              AppSection.advisor,
              AppSection.ai,
              AppSection.growth,
              AppSection.preferences,
            ][index],
          ),
      },
      child: Focus(
        autofocus: true,
        child: Stack(
          children: [
            Column(
              children: [
                Expanded(
                  child: KeyedSubtree(
                    key: ValueKey((_archiveEpoch, _workspaceRefresh)),
                    child: _buildWorkspace(context),
                  ),
                ),
              ],
            ),
            if (!_switchingArchive)
              Positioned(
                right: 20,
                bottom: 18,
                child: FloatingJobTracker(
                  key: ValueKey(_archiveEpoch),
                  bridge: _bridge,
                  onOpenJobs: _openJobs,
                  onCompleted: (job) {
                    if (const {
                      'reader/import_pdfs',
                      'reader/index',
                    }.contains(job['kind'])) {
                      setState(() => _literatureJobRevision++);
                    }
                  },
                ),
              ),
            if (_notificationsOpen && !_switchingArchive)
              Positioned(
                top: 56,
                right: 16,
                width: 440,
                child: TapRegion(
                  groupId: _notificationTapGroup,
                  onTapOutside: (_) => _closeNotifications(),
                  child: _NotificationCenter(
                    bridge: _bridge,
                    initialItems: _notifications,
                    onClose: _closeNotifications,
                    onOpen: _followNotification,
                  ),
                ),
              ),
            if (_switchingArchive)
              const Positioned.fill(
                child: AbsorbPointer(
                  child: ColoredBox(
                    color: Color(0xCCFFFFFF),
                    child: Center(
                      child: Column(
                        mainAxisSize: MainAxisSize.min,
                        children: [
                          CircularProgressIndicator(),
                          SizedBox(height: 16),
                          Text('正在安全切换存档…'),
                        ],
                      ),
                    ),
                  ),
                ),
              ),
          ],
        ),
      ),
    );
  }

  Widget _buildWorkspace(BuildContext context) {
    if (_literatureWorkspaceOpen) {
      return LiteratureReaderPage(
        archiveBadge: ArchiveBanner(session: _session),
        initialPageIndex: _readerInitialPage,
        initialPanelWidth: (_settings['reader.panel_width'] as num?)
            ?.toDouble(),
        onPanelWidthChanged: (width) =>
            _saveSetting('reader.panel_width', width.clamp(320, 720)),
        archivePath: jsonText(jsonMap(_session['storage'])['data_dir']),
        draftUserId: _draftUserId,
        allowDraftJournal: () =>
            _lifeVault['enabled'] != true &&
            !_lockingLifeVault &&
            !_switchingArchive,
        onWorkbench: (action, values) =>
            _bridge.request('workbench/$action', values),
        onSaveNoteWithSource: (literatureId, _, values) async {
          final result = await _bridge.request('save_literature_note', {
            ...values,
            'literature_id': literatureId,
            'project_id': null,
          });
          return jsonText(result['note_id']);
        },
        literature: _literature,
        activeLiteratureId: _activeLiteratureId,
        projectId: _activeResearchProjectId,
        projects: _projects,
        onBack: _closeLiteratureWorkspace,
        onSelectLiterature: (item) {
          setState(() {
            _activeLiteratureId = jsonText(item['id']);
            _readerInitialPage = null;
          });
        },
        onResearchSurface: _handleLiteratureSurface,
        onOpenDocument: _openLiteratureDocument,
        onSaveReaderState: _saveLiteratureReaderState,
        onLoadAnnotations: _loadLiteratureAnnotations,
        onSaveAnnotation: _saveLiteratureAnnotation,
        onDeleteAnnotation: _deleteLiteratureAnnotation,
        onLoadNotes: _loadLiteratureNotes,
        onSaveNote: _saveLiteratureNote,
        onLinkProject: _linkLiteratureProject,
        onTranslate: _translateLiterature,
        onAiAssist: (scope, task, id, text) =>
            _readerAi(scope, task, id, text, confirmed: true),
        onAiPreview: (scope, task, id, text) =>
            _readerAi(scope, task, id, text, confirmed: false),
        onAiSettings: _openAiSettings,
      );
    }
    return Scaffold(
      backgroundColor: AppPalette.of(context).canvas,
      body: LayoutBuilder(
        builder: (context, constraints) => Row(
          children: [
            HomeProjectTree(
              windowWidth: constraints.maxWidth,
              activeWorkspace: _workspaceKey,
              active: _section,
              onSelect: _selectSection,
              onWorkspace: _selectWorkspace,
            ),
            Expanded(
              child: Column(
                children: [
                  Container(
                    color: AppPalette.of(context).surface,
                    padding: const EdgeInsets.symmetric(
                      horizontal: 16,
                      vertical: 8,
                    ),
                    child: Row(
                      children: [
                        TextButton.icon(
                          onPressed: _search,
                          icon: const Icon(Icons.search),
                          label: const Text('搜索 / 命令 (Ctrl+K)'),
                        ),
                        const Spacer(),
                        Flexible(
                          child: ConstrainedBox(
                            constraints: const BoxConstraints(maxWidth: 220),
                            child: ArchiveBanner(session: _session),
                          ),
                        ),
                        const SizedBox(width: 8),
                        if (_lifeVault['enabled'] == true)
                          LifeVaultLockPill(
                            locked: _vaultLocked,
                            onPressed: _switchingArchive || _lockingLifeVault
                                ? null
                                : () => _vaultLocked
                                      ? _openLifeVaultUnlock()
                                      : _run(_lockLifeVault, null),
                          ),
                        TapRegion(
                          groupId: _notificationTapGroup,
                          child: IconButton(
                            tooltip: '应用内通知',
                            onPressed: _openNotifications,
                            icon: Badge.count(
                              count: _notifications
                                  .where((item) => item['is_due'] == true)
                                  .length,
                              isLabelVisible: _notifications.any(
                                (item) => item['is_due'] == true,
                              ),
                              child: const Icon(Icons.notifications_outlined),
                            ),
                          ),
                        ),
                        PopupMenuButton<String>(
                          tooltip: '全部业务功能',
                          onSelected: _selectWorkspace,
                          itemBuilder: (_) => workspaceLabels.entries
                              .map(
                                (e) => PopupMenuItem(
                                  value: e.key,
                                  child: Text(e.value),
                                ),
                              )
                              .toList(),
                          child: const Padding(
                            padding: EdgeInsets.all(8),
                            child: Row(
                              children: [
                                Icon(Icons.apps),
                                SizedBox(width: 6),
                                Text('全部功能'),
                              ],
                            ),
                          ),
                        ),
                        const SizedBox(width: 12),
                        FilledButton.icon(
                          onPressed: _createTask,
                          icon: const Icon(Icons.add),
                          label: const Text('新增计划'),
                        ),
                      ],
                    ),
                  ),
                  if (_moduleLoading || _loading)
                    const LinearProgressIndicator(minHeight: 2),
                  Expanded(
                    child: Align(
                      alignment: Alignment.topCenter,
                      child: ConstrainedBox(
                        constraints: const BoxConstraints(maxWidth: 1440),
                        child: SizedBox.expand(child: _content()),
                      ),
                    ),
                  ),
                ],
              ),
            ),
          ],
        ),
      ),
    );
  }
}

enum _FieldKind { text, dateTime, select, segmented, rating, toggle }

class _FieldChoice {
  const _FieldChoice(this.value, this.label);

  final String value;
  final String label;
}

class _FieldSpec {
  const _FieldSpec(
    this.key,
    this.label, {
    this.hint,
    this.multiline = false,
    this.required = false,
    this.kind = _FieldKind.text,
    this.options = const <_FieldChoice>[],
  });

  final String key;
  final String label;
  final String? hint;
  final bool multiline;
  final bool required;
  final _FieldKind kind;
  final List<_FieldChoice> options;
}

DateTime? _parseFormDateTime(String value) {
  final parsed = DateTime.tryParse(value);
  return parsed?.toLocal();
}

String _twoDigits(int value) => value.toString().padLeft(2, '0');

String _formatFormDateTime(String value) {
  final parsed = _parseFormDateTime(value);
  if (parsed == null) return '';
  return '${parsed.year}-${_twoDigits(parsed.month)}-${_twoDigits(parsed.day)} '
      '${_twoDigits(parsed.hour)}:${_twoDigits(parsed.minute)}';
}

String _formatFormDate(DateTime value) =>
    '${value.year}/${value.month}/${value.day}';

String _formatFormTime(DateTime value) =>
    '${value.hour}:${_twoDigits(value.minute)}';

String _toFormIso(DateTime value) => value.toUtc().toIso8601String();

Future<JsonMap?> _showFormDialog({
  required BuildContext context,
  required String title,
  required String actionLabel,
  required List<_FieldSpec> fields,
  JsonMap initial = const <String, dynamic>{},
}) => showDialog<JsonMap>(
  context: context,
  builder: (_) => _FormDialogWidget(
    title: title,
    actionLabel: actionLabel,
    fields: fields,
    initial: initial,
  ),
);

class _FormDialogWidget extends StatefulWidget {
  const _FormDialogWidget({
    required this.title,
    required this.actionLabel,
    required this.fields,
    required this.initial,
  });

  final String title, actionLabel;
  final List<_FieldSpec> fields;
  final JsonMap initial;

  @override
  State<_FormDialogWidget> createState() => _FormDialogWidgetState();
}

class _FormDialogWidgetState extends State<_FormDialogWidget> {
  final Map<String, String?> _fieldErrors = {};
  late final Map<String, FocusNode> _focusNodes = {
    for (final field in fields) field.key: FocusNode(),
  };

  bool _isVisible(_FieldSpec field) =>
      field.key != 'recurrence_frequency' || values['plan_type'] == 'recurring';

  List<_FieldSpec> get fields => widget.fields;
  JsonMap get initial => widget.initial;
  late final values = <String, String>{
    for (final field in fields) field.key: jsonText(initial[field.key]),
  };
  late final controllers = <String, TextEditingController>{
    for (final field in fields)
      field.key: TextEditingController(
        text: field.kind == _FieldKind.dateTime
            ? _formatFormDateTime(values[field.key] ?? '')
            : values[field.key],
      ),
  };
  late final dateFields = fields
      .where((field) => field.kind == _FieldKind.dateTime)
      .toList();
  late final _dueField = dateFields.isEmpty ? null : dateFields.first;
  var datePickerExpanded = false;
  late var calendarMonth = _initialMonth();

  DateTime _initialMonth() {
    final dueField = _dueField;
    final initialDue = dueField == null
        ? null
        : _parseFormDateTime(values[dueField.key] ?? '');
    return initialDue == null
        ? DateTime.now()
        : DateTime(initialDue.year, initialDue.month);
  }

  @override
  void dispose() {
    for (final controller in controllers.values) {
      controller.dispose();
    }
    for (final node in _focusNodes.values) {
      node.dispose();
    }
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final dueField = _dueField;
    final dialogContext = context;
    final setDialogState = setState;
    DateTime? currentDue() {
      if (dueField == null) return null;
      return _parseFormDateTime(values[dueField.key] ?? '');
    }

    void setDue(DateTime value) {
      if (dueField == null) return;
      values[dueField.key] = _toFormIso(value);
      controllers[dueField.key]!.text = _formatFormDateTime(
        values[dueField.key]!,
      );
    }

    void selectDate(DateTime date) {
      final current = currentDue();
      final updated = DateTime(
        date.year,
        date.month,
        date.day,
        current?.hour ?? 18,
        current?.minute ?? 0,
      );
      setDialogState(() {
        setDue(updated);
        calendarMonth = DateTime(date.year, date.month);
      });
    }

    Widget buildCalendarPopover() {
      final firstDay = DateTime(calendarMonth.year, calendarMonth.month, 1);
      final leadingDays = firstDay.weekday - 1;
      final daysInMonth = DateTime(
        calendarMonth.year,
        calendarMonth.month + 1,
        0,
      ).day;
      final cellCount = ((leadingDays + daysInMonth + 6) ~/ 7) * 7;
      final selected = currentDue();
      const weekdays = ['一', '二', '三', '四', '五', '六', '日'];
      return Container(
        margin: const EdgeInsets.only(top: 6),
        padding: const EdgeInsets.fromLTRB(12, 10, 12, 11),
        decoration: BoxDecoration(
          color: AppPalette.of(context).surface,
          border: Border.all(color: AppPalette.of(context).line),
          borderRadius: BorderRadius.circular(8),
          boxShadow: const [
            BoxShadow(
              color: Color(0x14000000),
              blurRadius: 12,
              offset: Offset(0, 4),
            ),
          ],
        ),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            Row(
              children: [
                Text(
                  '${calendarMonth.year} 年 ${calendarMonth.month} 月',
                  style: TextStyle(
                    color: AppPalette.of(context).ink,
                    fontSize: 14,
                    fontWeight: FontWeight.w700,
                  ),
                ),
                const Spacer(),
                IconButton(
                  onPressed: () => setDialogState(() {
                    calendarMonth = DateTime(
                      calendarMonth.year,
                      calendarMonth.month - 1,
                    );
                  }),
                  icon: Icon(
                    Icons.keyboard_arrow_up_rounded,
                    size: 18,
                    color: AppPalette.of(context).accent,
                  ),
                  visualDensity: VisualDensity.compact,
                  padding: EdgeInsets.zero,
                  constraints: const BoxConstraints(
                    minWidth: 28,
                    minHeight: 28,
                  ),
                  tooltip: '上个月',
                ),
                IconButton(
                  onPressed: () => setDialogState(() {
                    calendarMonth = DateTime(
                      calendarMonth.year,
                      calendarMonth.month + 1,
                    );
                  }),
                  icon: Icon(
                    Icons.keyboard_arrow_down_rounded,
                    size: 18,
                    color: AppPalette.of(context).accent,
                  ),
                  visualDensity: VisualDensity.compact,
                  padding: EdgeInsets.zero,
                  constraints: const BoxConstraints(
                    minWidth: 28,
                    minHeight: 28,
                  ),
                  tooltip: '下个月',
                ),
              ],
            ),
            const SizedBox(height: 5),
            Row(
              children: [
                for (final weekday in weekdays)
                  Expanded(
                    child: Center(
                      child: Text(
                        weekday,
                        style: TextStyle(
                          color: AppPalette.of(context).muted,
                          fontSize: 13,
                          fontWeight: FontWeight.w700,
                        ),
                      ),
                    ),
                  ),
              ],
            ),
            const SizedBox(height: 4),
            GridView.builder(
              shrinkWrap: true,
              physics: const NeverScrollableScrollPhysics(),
              itemCount: cellCount,
              gridDelegate: const SliverGridDelegateWithFixedCrossAxisCount(
                crossAxisCount: 7,
                mainAxisExtent: 30,
              ),
              itemBuilder: (context, index) {
                final date = firstDay.add(Duration(days: index - leadingDays));
                final inMonth = date.month == calendarMonth.month;
                final selectedDay =
                    selected != null &&
                    date.year == selected.year &&
                    date.month == selected.month &&
                    date.day == selected.day;
                return Center(
                  child: InkWell(
                    onTap: inMonth ? () => selectDate(date) : null,
                    borderRadius: BorderRadius.circular(16),
                    child: Container(
                      width: 28,
                      height: 28,
                      alignment: Alignment.center,
                      decoration: BoxDecoration(
                        color: selectedDay
                            ? AppPalette.of(context).accent
                            : Colors.transparent,
                        borderRadius: BorderRadius.circular(16),
                      ),
                      child: Text(
                        '${date.day}',
                        style: TextStyle(
                          color: selectedDay
                              ? AppPalette.of(context).surface
                              : inMonth
                              ? AppPalette.of(context).ink
                              : AppPalette.of(context).muted,
                          fontSize: 14,
                          fontWeight: selectedDay
                              ? FontWeight.w700
                              : FontWeight.w500,
                        ),
                      ),
                    ),
                  ),
                );
              },
            ),
          ],
        ),
      );
    }

    Widget buildDateField() {
      final due = currentDue();
      return Expanded(
        flex: 3,
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Material(
              color: Colors.transparent,
              child: InkWell(
                onTap: () => setDialogState(
                  () => datePickerExpanded = !datePickerExpanded,
                ),
                borderRadius: BorderRadius.circular(4),
                child: InputDecorator(
                  isFocused: datePickerExpanded,
                  decoration: InputDecoration(
                    labelText: '截止日期',
                    floatingLabelBehavior: FloatingLabelBehavior.always,

                    suffixIcon: Icon(
                      Icons.calendar_month_outlined,
                      color: datePickerExpanded
                          ? AppPalette.of(context).accent
                          : AppPalette.of(context).muted,
                      size: 19,
                    ),
                    suffixIconConstraints: const BoxConstraints(
                      minWidth: 42,
                      minHeight: 42,
                    ),
                  ),
                  child: Text(
                    due == null ? '请选择截止日期' : _formatFormDate(due),
                    style: TextStyle(
                      color: due == null
                          ? AppPalette.of(context).muted
                          : AppPalette.of(context).ink,
                      fontSize: 13,
                      fontWeight: FontWeight.w500,
                    ),
                  ),
                ),
              ),
            ),
            if (datePickerExpanded) buildCalendarPopover(),
          ],
        ),
      );
    }

    Widget buildTimeField() {
      final due = currentDue();
      final selectedMinutes = due == null ? null : due.hour * 60 + due.minute;
      final options = List<int>.generate(48, (index) => index * 30);
      if (selectedMinutes != null && !options.contains(selectedMinutes)) {
        options.add(selectedMinutes);
        options.sort();
      }
      return Expanded(
        flex: 2,
        child: PopupMenuButton<int>(
          tooltip: '选择截止时间',
          offset: const Offset(0, 56),
          onSelected: (minutes) {
            final base = currentDue() ?? DateTime.now();
            setDialogState(() {
              setDue(
                DateTime(
                  base.year,
                  base.month,
                  base.day,
                  minutes ~/ 60,
                  minutes % 60,
                ),
              );
              calendarMonth = DateTime(base.year, base.month);
            });
          },
          itemBuilder: (context) => [
            for (final minutes in options)
              PopupMenuItem<int>(
                value: minutes,
                child: Text(
                  '${minutes ~/ 60}:${_twoDigits(minutes % 60)}',
                  style: TextStyle(
                    color: minutes == selectedMinutes
                        ? AppPalette.of(context).accent
                        : AppPalette.of(context).ink,
                    fontWeight: minutes == selectedMinutes
                        ? FontWeight.w700
                        : FontWeight.w400,
                  ),
                ),
              ),
          ],
          child: InputDecorator(
            decoration: InputDecoration(
              labelText: '截止时间',
              floatingLabelBehavior: FloatingLabelBehavior.always,

              suffixIcon: Icon(
                Icons.keyboard_arrow_down_rounded,
                color: AppPalette.of(context).muted,
                size: 20,
              ),
              suffixIconConstraints: BoxConstraints(
                minWidth: 42,
                minHeight: 42,
              ),
            ),
            child: Text(
              due == null ? '请选择时间' : _formatFormTime(due),
              style: TextStyle(
                color: due == null
                    ? AppPalette.of(context).muted
                    : AppPalette.of(context).ink,
                fontSize: 13,
                fontWeight: FontWeight.w500,
              ),
            ),
          ),
        ),
      );
    }

    Widget buildDeadlineField() {
      if (dueField == null) return const SizedBox.shrink();
      return Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          buildDateField(),
          const SizedBox(width: 12),
          buildTimeField(),
        ],
      );
    }

    Widget buildSegmentedField(_FieldSpec field) {
      final selected = (values[field.key] ?? '').isEmpty
          ? field.options.first.value
          : values[field.key]!;
      return Container(
        height: 52,
        decoration: BoxDecoration(
          color: AppPalette.of(context).surface,
          border: Border.all(color: AppPalette.of(context).line),
          borderRadius: BorderRadius.circular(4),
        ),
        child: Row(
          children: [
            for (var index = 0; index < field.options.length; index++)
              Expanded(
                child: InkWell(
                  focusNode: index == 0 ? _focusNodes[field.key] : null,
                  onTap: () => setDialogState(() {
                    final next = field.options[index].value;
                    values[field.key] = next;
                    _fieldErrors.remove(field.key);
                    if (field.key == 'plan_type' &&
                        next == 'recurring' &&
                        (values['recurrence_frequency'] ?? '').isEmpty) {
                      values['recurrence_frequency'] = 'daily';
                    }
                    if (field.key == 'plan_type' && next == 'task') {
                      values['recurrence_frequency'] = '';
                    }
                  }),
                  child: Container(
                    decoration: BoxDecoration(
                      color: selected == field.options[index].value
                          ? AppPalette.of(context).accentSoft
                          : Colors.transparent,
                      border: selected == field.options[index].value
                          ? Border.all(color: AppPalette.of(context).accent)
                          : null,
                      borderRadius: BorderRadius.circular(4),
                    ),
                    alignment: Alignment.center,
                    child: Text(
                      field.options[index].label,
                      style: TextStyle(
                        color: selected == field.options[index].value
                            ? AppPalette.of(context).accent
                            : AppPalette.of(context).ink,
                        fontSize: 13,
                        fontWeight: FontWeight.w700,
                      ),
                    ),
                  ),
                ),
              ),
          ],
        ),
      );
    }

    Widget buildField(_FieldSpec field) {
      if (field.kind == _FieldKind.toggle) {
        final enabled = values[field.key] == 'true';
        return SwitchListTile(
          title: Text(field.label),
          subtitle: Text(enabled ? '是' : '否'),
          value: enabled,
          onChanged: (value) =>
              setDialogState(() => values[field.key] = value.toString()),
        );
      }
      if (field.kind == _FieldKind.segmented ||
          field.kind == _FieldKind.rating) {
        return Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Text(
              field.label,
              style: TextStyle(
                color: AppPalette.of(context).ink,
                fontSize: 13,
                fontWeight: FontWeight.w700,
              ),
            ),
            const SizedBox(height: 7),
            buildSegmentedField(field),
            if (_fieldErrors[field.key] case final String error)
              Text(
                error,
                style: TextStyle(color: Theme.of(context).colorScheme.error),
              ),
          ],
        );
      }
      if (field.kind == _FieldKind.select) {
        final current = values[field.key] ?? '';
        final options = [
          ...field.options,
          if (current.isNotEmpty &&
              !field.options.any((option) => option.value == current))
            _FieldChoice(current, current),
        ];
        final selected = current.isEmpty ? null : current;
        return DropdownButtonFormField<String>(
          value: selected,
          focusNode: _focusNodes[field.key],
          decoration: InputDecoration(
            labelText: field.label,
            hintText: field.hint,
            errorText: _fieldErrors[field.key],
          ),
          items: options
              .map(
                (option) => DropdownMenuItem<String>(
                  value: option.value,
                  child: Text(option.label),
                ),
              )
              .toList(),
          onChanged: (value) => setState(() {
            values[field.key] = value ?? '';
            _fieldErrors.remove(field.key);
          }),
        );
      }

      return TextField(
        controller: controllers[field.key],
        focusNode: _focusNodes[field.key],
        onChanged: (_) {
          if (_fieldErrors.containsKey(field.key)) {
            setState(() => _fieldErrors.remove(field.key));
          }
        },
        minLines: field.multiline ? 3 : 1,
        maxLines: field.multiline ? 5 : 1,
        decoration: InputDecoration(
          labelText: field.label,
          hintText: field.hint,
          errorText: _fieldErrors[field.key],
        ),
      );
    }

    final children = <Widget>[];
    var deadlineAdded = false;
    for (final field in fields) {
      if (field.kind == _FieldKind.dateTime) {
        if (!deadlineAdded) {
          children.add(
            Padding(
              padding: const EdgeInsets.only(bottom: 12),
              child: buildDeadlineField(),
            ),
          );
          deadlineAdded = true;
        }
        continue;
      }
      if (!_isVisible(field)) {
        continue;
      }
      children.add(
        Padding(
          padding: const EdgeInsets.only(bottom: 12),
          child: buildField(field),
        ),
      );
    }

    void submit() {
      final output = <String, dynamic>{
        for (final field in fields)
          field.key: field.kind == _FieldKind.text
              ? controllers[field.key]!.text.trim()
              : (values[field.key] ?? '').trim(),
      };
      final invalid = fields
          .where(
            (field) =>
                field.required && _isVisible(field) && output[field.key] == '',
          )
          .toList();
      if (invalid.isNotEmpty) {
        setState(() {
          _fieldErrors.clear();
          for (final field in invalid) {
            _fieldErrors[field.key] = '请填写${field.label}';
          }
        });
        _focusNodes[invalid.first.key]!.requestFocus();
        return;
      }
      output.remove('plan_type');
      if (values.containsKey('plan_type') &&
          values['plan_type'] != 'recurring') {
        output['recurrence_frequency'] = '';
      }
      Navigator.of(dialogContext).pop(output);
    }

    return CallbackShortcuts(
      bindings: {
        const SingleActivator(LogicalKeyboardKey.enter, control: true): submit,
        const SingleActivator(LogicalKeyboardKey.escape): () =>
            Navigator.of(context).pop(),
      },
      child: Focus(
        autofocus: true,
        child: AlertDialog(
          title: Text(widget.title),
          content: SizedBox(
            width: dateFields.isEmpty ? 560 : 760,
            child: SingleChildScrollView(
              child: Column(
                mainAxisSize: MainAxisSize.min,
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: children,
              ),
            ),
          ),
          actions: [
            TextButton(
              onPressed: () => Navigator.of(dialogContext).pop(),
              child: const Text('取消'),
            ),
            FilledButton(onPressed: submit, child: Text(widget.actionLabel)),
          ],
        ),
      ),
    );
  }
}

extension on _FullAppShellState {
  Future<JsonMap?> _showForm({
    required String title,
    required String actionLabel,
    required List<_FieldSpec> fields,
    JsonMap initial = const <String, dynamic>{},
  }) {
    return _showFormDialog(
      context: context,
      title: title,
      actionLabel: actionLabel,
      fields: fields,
      initial: initial,
    );
  }
}

class _ModuleFrame extends StatelessWidget {
  const _ModuleFrame({
    required this.title,
    required this.subtitle,
    required this.child,
    this.action,
  });

  final String title;
  final String subtitle;
  final Widget child;
  final Widget? action;

  @override
  Widget build(BuildContext context) {
    return LayoutBuilder(
      builder: (context, constraints) => SingleChildScrollView(
        padding: EdgeInsets.fromLTRB(
          constraints.maxWidth < 900 ? 20 : 32,
          26,
          constraints.maxWidth < 900 ? 20 : 32,
          40,
        ),
        child: Center(
          child: ConstrainedBox(
            constraints: const BoxConstraints(maxWidth: 1440),
            child: SizedBox(
              width: double.infinity,
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Row(
                    children: [
                      Expanded(
                        child: Text(
                          title,
                          style: AppText.page.copyWith(
                            color: AppPalette.of(context).ink,
                          ),
                        ),
                      ),
                      if (action case final value?) value,
                    ],
                  ),
                  const SizedBox(height: 7),
                  Text(
                    subtitle,
                    style: TextStyle(
                      color: AppPalette.of(context).muted,
                      fontSize: 13,
                    ),
                  ),
                  const SizedBox(height: 24),
                  child,
                ],
              ),
            ),
          ),
        ),
      ),
    );
  }
}

class _ResultsPage extends StatelessWidget {
  const _ResultsPage({
    required this.papers,
    required this.onCreate,
    required this.onEdit,
    required this.onStatus,
    required this.onDetail,
  });

  final List<JsonMap> papers;
  final VoidCallback onCreate;
  final ValueChanged<JsonMap> onEdit;
  final ValueChanged<JsonMap> onStatus;
  final ValueChanged<JsonMap> onDetail;

  @override
  Widget build(BuildContext context) {
    return _ModuleFrame(
      title: '成果管理',
      subtitle: '论文与其他成果以生命周期管理，持续记录模块进度和节点。',
      action: FilledButton.icon(
        onPressed: onCreate,
        icon: const Icon(Icons.add_rounded),
        label: const Text('新建成果'),
      ),
      child: papers.isEmpty
          ? const _ModuleEmpty(
              icon: Icons.article_outlined,
              text: '还没有成果条目，先记录一个工作标题。',
            )
          : _ResponsiveGrid(
              children: papers
                  .map(
                    (paper) => _RecordCard(
                      onOpen: () => onDetail(paper),
                      accent: AppPalette.of(context).warning,
                      icon: Icons.article_rounded,
                      title: recordTitle(paper, fallback: '未命名成果'),
                      subtitle:
                          '${paperStatuses[jsonText(paper['lifecycle_status'], 'draft')] ?? paper['lifecycle_status']} · ${jsonText(paper['target_journal'], '未设置目标期刊')}',
                      body: jsonText(paper['working_title'], '暂无工作标题'),
                      footer: _ProgressTag(
                        value: jsonDouble(paper['progress_percent']) / 100,
                        label:
                            '模块进度 ${jsonText(paper['progress_percent'], '0')}%',
                      ),
                      actions: [
                        IconButton(
                          tooltip: '详情',
                          onPressed: () => onDetail(paper),
                          icon: Icon(
                            Icons.open_in_new_rounded,
                            color: AppPalette.of(context).accent,
                          ),
                        ),
                        IconButton(
                          tooltip: '更新状态',
                          onPressed: () => onStatus(paper),
                          icon: Icon(
                            Icons.flag_outlined,
                            color: AppPalette.of(context).warning,
                          ),
                        ),
                        IconButton(
                          tooltip: '编辑',
                          onPressed: () => onEdit(paper),
                          icon: Icon(
                            Icons.edit_outlined,
                            color: AppPalette.of(context).muted,
                          ),
                        ),
                      ],
                    ),
                  )
                  .toList(),
            ),
    );
  }
}

class _AdvisorPage extends StatelessWidget {
  const _AdvisorPage({
    required this.items,
    required this.onCreate,
    required this.onEdit,
    required this.onCommunicate,
    required this.onDetail,
  });

  final List<JsonMap> items;
  final VoidCallback onCreate;
  final ValueChanged<JsonMap> onEdit;
  final ValueChanged<JsonMap> onCommunicate;
  final ValueChanged<JsonMap> onDetail;

  @override
  Widget build(BuildContext context) {
    return _ModuleFrame(
      title: '导师',
      subtitle: '把导师交办、待回复事项和沟通证据放在同一条上下文里。',
      action: FilledButton.icon(
        onPressed: onCreate,
        icon: const Icon(Icons.add_rounded),
        label: const Text('新增事项'),
      ),
      child: items.isEmpty
          ? const _ModuleEmpty(
              icon: Icons.people_alt_outlined,
              text: '还没有导师事项，记录下一次沟通或待办。',
            )
          : _ResponsiveGrid(
              children: items
                  .map(
                    (item) => _RecordCard(
                      onOpen: () => onDetail(item),
                      accent: AppPalette.of(context).danger,
                      icon: Icons.person_outline_rounded,
                      title: recordTitle(item, fallback: '未命名导师事项'),
                      subtitle:
                          '${jsonText(item['type_name'], '事项')} · ${jsonText(item['advisor_name'], '未填写导师')}',
                      body: recordDescription(item, fallback: '暂无上下文说明'),
                      footer: _Tag(
                        text:
                            advisorStatuses[jsonText(item['status'], 'open')] ??
                            jsonText(item['status']),
                        color: AppPalette.of(context).dangerSoft,
                        foreground: AppPalette.of(context).danger,
                      ),
                      actions: [
                        IconButton(
                          tooltip: '详情',
                          onPressed: () => onDetail(item),
                          icon: Icon(
                            Icons.open_in_new_rounded,
                            color: AppPalette.of(context).accent,
                          ),
                        ),
                        IconButton(
                          tooltip: '记录沟通',
                          onPressed: () => onCommunicate(item),
                          icon: Icon(
                            Icons.forum_outlined,
                            color: AppPalette.of(context).danger,
                          ),
                        ),
                        IconButton(
                          tooltip: '编辑',
                          onPressed: () => onEdit(item),
                          icon: Icon(
                            Icons.edit_outlined,
                            color: AppPalette.of(context).muted,
                          ),
                        ),
                      ],
                    ),
                  )
                  .toList(),
            ),
    );
  }
}

class _PreferencesPage extends StatelessWidget {
  const _PreferencesPage({
    required this.archiveSettings,
    required this.versionBaseline,
    required this.archiveData,
    required this.lifeVault,
    required this.onAppearanceChanged,
    required this.settings,
    required this.onSave,
    required this.onTranslationSettings,
    required this.onAiSettings,
  });
  final JsonMap settings;
  final Widget archiveSettings, archiveData, lifeVault;
  final JsonMap versionBaseline;
  final Future<void> Function(String, dynamic) onAppearanceChanged;
  final Future<void> Function(String, dynamic) onSave;
  final Future<void> Function() onTranslationSettings;
  final Future<void> Function() onAiSettings;
  @override
  Widget build(BuildContext context) => _ModuleFrame(
    title: '设置与偏好',
    subtitle: '管理服务连接与工作台偏好。',
    child: Column(
      children: [
        archiveSettings,
        archiveData,
        lifeVault,
        const SizedBox(height: 16),
        VersionBaselineCard(baseline: versionBaseline),
        const SizedBox(height: 16),
        _PreferenceCard(
          title: '翻译 API',
          subtitle: '百度通用文本翻译 · 密钥在本机加密保存',
          child: Wrap(
            spacing: 16,
            runSpacing: 12,
            crossAxisAlignment: WrapCrossAlignment.center,
            children: [
              Text(
                '用于文献选区和当前页翻译',
                style: TextStyle(
                  fontSize: 15,
                  color: AppPalette.of(context).ink,
                ),
              ),
              FilledButton.icon(
                onPressed: onTranslationSettings,
                icon: const Icon(Icons.translate),
                label: const Text('配置百度翻译'),
              ),
            ],
          ),
        ),
        const SizedBox(height: 16),
        _PreferenceCard(
          title: 'AI 模型配置',
          subtitle: '管理服务商、模型和本机加密密钥。',
          child: FilledButton(
            onPressed: onAiSettings,
            child: const Text('配置 AI 模型'),
          ),
        ),
        const SizedBox(height: 16),
        _PreferenceCard(
          title: '提醒与隐私',
          subtitle: '网络服务仅在你主动确认后调用。',
          child: Material(
            color: Colors.transparent,
            child: Column(
              children: [
                SwitchListTile.adaptive(
                  title: const Text('启用提醒偏好'),
                  value: settings['notifications.enabled'] == true,
                  onChanged: (value) => onSave('notifications.enabled', value),
                ),
                SwitchListTile.adaptive(
                  title: const Text('允许 AI 网络调用'),
                  value: settings['privacy.ai_network_enabled'] == true,
                  onChanged: (value) =>
                      onSave('privacy.ai_network_enabled', value),
                ),
              ],
            ),
          ),
        ),
        const SizedBox(height: 16),
        _PreferenceCard(
          title: '界面与阅读',
          subtitle: '主题与间距',
          child: Wrap(
            spacing: 16,
            runSpacing: 8,
            children: [
              SegmentedButton<String>(
                segments: const [
                  ButtonSegment(value: 'light', label: Text('浅色')),
                  ButtonSegment(value: 'dark', label: Text('深色')),
                ],
                selected: {
                  settings['appearance.theme'] == 'dark' ? 'dark' : 'light',
                },
                onSelectionChanged: (value) =>
                    onAppearanceChanged('appearance.theme', value.single),
              ),
              SegmentedButton<String>(
                segments: const [
                  ButtonSegment(value: 'comfortable', label: Text('舒适')),
                  ButtonSegment(value: 'compact', label: Text('紧凑')),
                ],
                selected: {
                  settings['appearance.density'] == 'compact'
                      ? 'compact'
                      : 'comfortable',
                },
                onSelectionChanged: (value) =>
                    onAppearanceChanged('appearance.density', value.single),
              ),
            ],
          ),
        ),
      ],
    ),
  );
}

class _AiPage extends StatefulWidget {
  const _AiPage({
    required this.onRun,
    required this.result,
    required this.busy,
    required this.onSettings,
    required this.provider,
    required this.networkEnabled,
  });

  final Future<void> Function(String prompt, bool confirmed) onRun;
  final String? result;
  final bool busy;
  final Future<void> Function() onSettings;
  final JsonMap? provider;
  final bool networkEnabled;

  @override
  State<_AiPage> createState() => _AiPageState();
}

class _AiPageState extends State<_AiPage> {
  final _controller = TextEditingController();

  @override
  void dispose() {
    _controller.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    return _ModuleFrame(
      title: 'AI助手',
      subtitle: '先预览经过脱敏的请求，再由你确认是否调用；AI 不自动修改正式业务数据。',
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Wrap(
            spacing: 12,
            runSpacing: 8,
            crossAxisAlignment: WrapCrossAlignment.center,
            children: [
              Chip(
                label: Text(
                  widget.provider == null
                      ? '请配置默认 AI 模型'
                      : '默认模型：${jsonText(widget.provider!['name'])}${widget.provider!['has_api_key'] == true ? '' : ' · 缺少 API Key'}',
                ),
              ),
              Chip(
                label: Text(
                  widget.networkEnabled ? '已允许 AI 网络调用' : 'AI 网络调用已关闭',
                ),
              ),
              OutlinedButton(
                onPressed: widget.onSettings,
                child: const Text('配置 AI 模型'),
              ),
            ],
          ),
          const SizedBox(height: 12),
          _PreferenceCard(
            title: '研究协助',
            subtitle: '可以让 AI 帮你拆解计划、梳理研究问题或准备导师沟通。',
            child: Column(
              children: [
                TextField(
                  controller: _controller,
                  minLines: 5,
                  maxLines: 8,
                  decoration: const InputDecoration(
                    hintText: '例如：请帮我把当前项目拆成三步可执行计划。',
                  ),
                ),
                const SizedBox(height: 12),
                Row(
                  children: [
                    OutlinedButton.icon(
                      onPressed: widget.busy
                          ? null
                          : () => widget.onRun(_controller.text, false),
                      icon: const Icon(Icons.visibility_outlined),
                      label: const Text('预览请求'),
                    ),
                    const SizedBox(width: 10),
                    FilledButton.icon(
                      onPressed: widget.busy
                          ? null
                          : () => widget.onRun(_controller.text, true),
                      icon: const Icon(Icons.send_rounded),
                      label: const Text('确认调用'),
                    ),
                    if (widget.busy) ...[
                      const SizedBox(width: 14),
                      const SizedBox(
                        width: 18,
                        height: 18,
                        child: CircularProgressIndicator(strokeWidth: 2),
                      ),
                    ],
                  ],
                ),
              ],
            ),
          ),
          if (widget.result != null) ...[
            const SizedBox(height: 14),
            _PreferenceCard(
              title: '结果',
              subtitle: '来自现有 AI Service 的返回或错误状态。',
              child: SelectableText(
                widget.result!,
                style: TextStyle(
                  color: AppPalette.of(context).ink,
                  height: 1.55,
                ),
              ),
            ),
          ],
        ],
      ),
    );
  }
}

class _RecordCard extends StatelessWidget {
  const _RecordCard({
    required this.accent,
    required this.onOpen,
    required this.icon,
    required this.title,
    required this.subtitle,
    required this.body,
    required this.footer,
    required this.actions,
  });

  final Color accent;
  final VoidCallback onOpen;
  final IconData icon;
  final String title;
  final String subtitle;
  final String body;
  final Widget footer;
  final List<Widget> actions;

  @override
  Widget build(BuildContext context) {
    return Card(
      elevation: 0,
      color: AppPalette.of(context).surface,
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(AppRadius.card),
        side: BorderSide(color: AppPalette.of(context).line),
      ),
      clipBehavior: Clip.antiAlias,
      child: InkWell(
        mouseCursor: SystemMouseCursors.click,
        onDoubleTap: onOpen,
        child: Padding(
          padding: const EdgeInsets.fromLTRB(18, 17, 12, 12),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Row(
                children: [
                  Container(
                    width: 36,
                    height: 36,
                    decoration: BoxDecoration(
                      color: accent.withAlpha(25),
                      borderRadius: BorderRadius.circular(12),
                    ),
                    child: Icon(icon, color: accent, size: 20),
                  ),
                  const SizedBox(width: 11),
                  Expanded(
                    child: Text(
                      title,
                      maxLines: 2,
                      overflow: TextOverflow.ellipsis,
                      style: AppText.section.copyWith(
                        color: AppPalette.of(context).ink,
                      ),
                    ),
                  ),
                ],
              ),
              const SizedBox(height: 10),
              Text(
                subtitle,
                maxLines: 2,
                overflow: TextOverflow.ellipsis,
                style: TextStyle(
                  color: AppPalette.of(context).muted,
                  fontSize: 14,
                ),
              ),
              const SizedBox(height: 10),
              Text(
                body,
                maxLines: 3,
                overflow: TextOverflow.ellipsis,
                style: TextStyle(
                  color: AppPalette.of(context).ink,
                  fontSize: 13,
                  height: 1.45,
                ),
              ),
              const Spacer(),
              const SizedBox(height: 12),
              Row(
                children: [
                  Expanded(child: footer),
                  ...actions,
                ],
              ),
            ],
          ),
        ),
      ),
    );
  }
}

class _ResponsiveGrid extends StatelessWidget {
  const _ResponsiveGrid({required this.children});

  final List<Widget> children;

  @override
  Widget build(BuildContext context) {
    return LayoutBuilder(
      builder: (context, constraints) {
        final count = constraints.maxWidth > 1000
            ? 3
            : constraints.maxWidth > 650
            ? 2
            : 1;
        return GridView.count(
          crossAxisCount: count,
          shrinkWrap: true,
          physics: const NeverScrollableScrollPhysics(),
          mainAxisSpacing: 14,
          crossAxisSpacing: 14,
          childAspectRatio: count == 1 ? 2.2 : 1.25,
          children: children,
        );
      },
    );
  }
}

class _Tag extends StatelessWidget {
  const _Tag({
    required this.text,
    required this.color,
    required this.foreground,
  });

  final String text;
  final Color color;
  final Color foreground;

  @override
  Widget build(BuildContext context) => Container(
    padding: const EdgeInsets.symmetric(horizontal: 9, vertical: 5),
    decoration: BoxDecoration(
      color: color,
      borderRadius: BorderRadius.circular(8),
    ),
    child: Text(
      text,
      style: TextStyle(
        color: foreground,
        fontSize: 13,
        fontWeight: FontWeight.w700,
      ),
    ),
  );
}

class _ProgressTag extends StatelessWidget {
  const _ProgressTag({required this.value, required this.label});

  final double value;
  final String label;

  @override
  Widget build(BuildContext context) => Row(
    children: [
      Expanded(
        child: ClipRRect(
          borderRadius: BorderRadius.circular(5),
          child: LinearProgressIndicator(
            value: value.clamp(0, 1),
            minHeight: 6,
            backgroundColor: AppPalette.of(context).accentSoft,
            color: AppPalette.of(context).accent,
          ),
        ),
      ),
      const SizedBox(width: 8),
      Text(
        label,
        style: TextStyle(color: AppPalette.of(context).muted, fontSize: 13),
      ),
    ],
  );
}

class _PreferenceCard extends StatelessWidget {
  const _PreferenceCard({
    required this.title,
    required this.subtitle,
    required this.child,
  });

  final String title;
  final String subtitle;
  final Widget child;

  @override
  Widget build(BuildContext context) => Container(
    width: double.infinity,
    padding: const EdgeInsets.all(20),
    decoration: BoxDecoration(
      color: AppPalette.of(context).surface,
      borderRadius: BorderRadius.circular(AppRadius.card),
      border: Border.all(color: AppPalette.of(context).line),
    ),
    child: Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Text(
          title,
          style: TextStyle(
            fontSize: 16,
            fontWeight: FontWeight.w700,
            color: AppPalette.of(context).ink,
          ),
        ),
        const SizedBox(height: 5),
        Text(
          subtitle,
          style: TextStyle(color: AppPalette.of(context).muted, fontSize: 14),
        ),
        const SizedBox(height: 16),
        child,
      ],
    ),
  );
}

class _ModuleEmpty extends StatelessWidget {
  const _ModuleEmpty({required this.icon, required this.text});

  final IconData icon;
  final String text;

  @override
  Widget build(BuildContext context) => Container(
    width: double.infinity,
    padding: const EdgeInsets.symmetric(vertical: 56, horizontal: 20),
    decoration: BoxDecoration(
      color: AppPalette.of(context).surface,
      borderRadius: BorderRadius.circular(AppRadius.card),
      border: Border.all(color: AppPalette.of(context).line),
    ),
    child: Column(
      children: [
        Icon(icon, color: AppPalette.of(context).muted, size: 34),
        const SizedBox(height: 12),
        Text(
          text,
          textAlign: TextAlign.center,
          style: TextStyle(color: AppPalette.of(context).muted, fontSize: 13),
        ),
      ],
    ),
  );
}

class _ProjectDetailDialog extends StatelessWidget {
  const _ProjectDetailDialog({required this.project, required this.detail});

  final JsonMap project;
  final JsonMap detail;

  @override
  Widget build(BuildContext context) => _DetailDialog(
    title: recordTitle(project, fallback: '科研项目详情'),
    children: [
      _DetailSection(
        title: '实验记录',
        items: jsonMaps(detail['experiments']),
        empty: '暂无实验记录',
      ),
      _DetailSection(
        title: '科研资产',
        items: jsonMaps(detail['assets']),
        empty: '暂无科研资产',
      ),
    ],
  );
}

class _PaperDetailDialog extends StatelessWidget {
  const _PaperDetailDialog({
    required this.paper,
    required this.detail,
    required this.bridge,
  });

  final JsonMap paper, detail;
  final FullBridgeClient bridge;

  @override
  Widget build(BuildContext context) => _InteractiveDetail(
    title: recordTitle(paper, fallback: '成果详情'),
    bridge: bridge,
    section: 'papers',
    data: detail,
    reload: () => bridge.request('paper_detail', {'paper_id': paper['id']}),
    content: (data, action) => [
      Wrap(
        children: [
          action('新增论文节点', 'add_paper_deadline', paper),
          action('记录投稿轮次', 'record_submission_round', paper),
          action('更新写作模块', 'update_paper_module', paper),
        ],
      ),
      _DetailSection(
        title: '论文模块',
        items: jsonMaps(data['modules']),
        empty: '暂无模块',
      ),
      _DetailSection(
        title: '截止节点',
        items: jsonMaps(data['deadlines']),
        empty: '暂无截止节点',
      ),
      for (final deadline in jsonMaps(data['deadlines']))
        if (deadline['status'] != 'completed')
          action(
            '完成：${recordTitle(deadline)}',
            'complete_paper_deadline',
            deadline,
          ),
      _DetailSection(
        title: '投稿轮次',
        items: [
          for (final round in jsonMaps(data['rounds']))
            {
              ...round,
              'title':
                  '第 ${jsonText(round['round_number'])} 轮 · ${jsonText(round['journal_name'])}',
            },
        ],
        empty: '暂无投稿记录',
      ),
      _DetailSection(
        title: '状态历史',
        items: jsonMaps(data['history']),
        empty: '暂无状态变化',
      ),
    ],
  );
}

class _AdvisorDetailDialog extends StatelessWidget {
  const _AdvisorDetailDialog({
    required this.item,
    required this.detail,
    required this.bridge,
    required this.onCommunication,
  });

  final JsonMap item, detail;
  final FullBridgeClient bridge;
  final Future<void> Function() onCommunication;

  @override
  Widget build(BuildContext context) => _InteractiveDetail(
    title: recordTitle(item, fallback: '导师事项详情'),
    bridge: bridge,
    section: 'advisor',
    data: detail,
    reload: () =>
        bridge.request('advisor_detail', {'advisor_item_id': item['id']}),
    extraAction: onCommunication,
    content: (data, action) => [
      Wrap(
        children: [
          action('转为计划', 'advisor_to_task', item),
          action('关联项目', 'link_advisor_project', item),
          action('关联论文', 'link_advisor_paper', item),
        ],
      ),
      _DetailSection(
        title: '沟通记录',
        items: jsonMaps(data['communications']),
        empty: '暂无沟通记录',
      ),
      _DetailSection(
        title: '关联计划',
        items: jsonMaps(jsonMap(data['links'])['tasks']),
        empty: '暂无关联计划',
      ),
      _DetailSection(
        title: '关联项目',
        items: jsonMaps(jsonMap(data['links'])['projects']),
        empty: '暂无关联项目',
      ),
      _DetailSection(
        title: '关联论文',
        items: jsonMaps(jsonMap(data['links'])['papers']),
        empty: '暂无关联论文',
      ),
    ],
  );
}

class _InteractiveDetail extends StatefulWidget {
  const _InteractiveDetail({
    required this.title,
    required this.bridge,
    required this.section,
    required this.data,
    required this.reload,
    required this.content,
    this.extraAction,
  });

  final String title, section;
  final FullBridgeClient bridge;
  final JsonMap data;
  final Future<JsonMap> Function() reload;
  final Future<void> Function()? extraAction;
  final List<Widget> Function(JsonMap, Widget Function(String, String, JsonMap))
  content;

  @override
  State<_InteractiveDetail> createState() => _InteractiveDetailState();
}

class _InteractiveDetailState extends State<_InteractiveDetail> {
  late JsonMap data = widget.data;
  String? error;
  bool busy = false;

  Future<void> run(Future<void> Function() operation) async {
    setState(() {
      busy = true;
      error = null;
    });
    try {
      await operation();
      final updated = await widget.reload();
      if (mounted) setState(() => data = updated);
    } catch (failure) {
      if (mounted) setState(() => error = failure.toString());
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  Widget action(String label, String key, JsonMap record) => TextButton(
    onPressed: busy
        ? null
        : () => run(() async {
            final snapshot = await widget.bridge.request('workflow_snapshot', {
              'section': widget.section,
            });
            final definition = jsonMap(snapshot['definition']);
            final operation = jsonMaps(
              definition['actions'],
            ).firstWhere((entry) => entry['key'] == key);
            if (!mounted) return;
            await showDialog<bool>(
              context: context,
              builder: (_) => WorkflowForm(
                bridge: widget.bridge,
                operation: operation,
                data: jsonMap(snapshot['data']),
                record: {'id': record['id']},
              ),
            );
          }),
    child: Text(label),
  );

  @override
  Widget build(BuildContext context) => _DetailDialog(
    title: widget.title,
    children: [
      if (error != null) Text(error!),
      if (widget.extraAction != null)
        TextButton(
          onPressed: busy ? null : () => run(widget.extraAction!),
          child: const Text('记录沟通'),
        ),
      ...widget.content(data, action),
    ],
  );
}

class _DetailDialog extends StatelessWidget {
  const _DetailDialog({required this.title, required this.children});

  final String title;
  final List<Widget> children;

  @override
  Widget build(BuildContext context) => AlertDialog(
    title: Text(title),
    content: SizedBox(
      width: 600,
      child: SingleChildScrollView(
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: children,
        ),
      ),
    ),
    actions: [
      TextButton(
        onPressed: () => Navigator.of(context).pop(),
        child: const Text('关闭'),
      ),
    ],
  );
}

class _DetailSection extends StatelessWidget {
  const _DetailSection({
    required this.title,
    required this.items,
    required this.empty,
  });

  final String title;
  final List<JsonMap> items;
  final String empty;

  @override
  Widget build(BuildContext context) {
    return Padding(
      padding: const EdgeInsets.only(bottom: 18),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            title,
            style: TextStyle(
              fontWeight: FontWeight.w700,
              color: AppPalette.of(context).ink,
            ),
          ),
          const SizedBox(height: 8),
          if (items.isEmpty)
            Text(
              empty,
              style: TextStyle(
                color: AppPalette.of(context).muted,
                fontSize: 14,
              ),
            )
          else
            ...items
                .take(12)
                .map(
                  (item) => Padding(
                    padding: const EdgeInsets.only(bottom: 7),
                    child: Container(
                      width: double.infinity,
                      padding: const EdgeInsets.all(10),
                      decoration: BoxDecoration(
                        color: AppPalette.of(context).canvas,
                        borderRadius: BorderRadius.circular(10),
                      ),
                      child: Text(
                        '${recordTitle(item)}\n${recordDescription(item)}',
                        style: TextStyle(
                          color: AppPalette.of(context).ink,
                          fontSize: 14,
                          height: 1.4,
                        ),
                      ),
                    ),
                  ),
                ),
        ],
      ),
    );
  }
}

class CommandPaletteDialog extends StatefulWidget {
  const CommandPaletteDialog({super.key, required this.bridge});
  final FullBridgeClient bridge;
  @override
  State<CommandPaletteDialog> createState() => _CommandPaletteDialogState();
}

class _CommandPaletteDialogState extends State<CommandPaletteDialog> {
  static const _commands = {
    'plan': '新建计划',
    'finance': '记一笔',
    'theme': '切换深色/浅色主题',
    'research': '打开科研进展',
    'literature': '打开文献库',
    'backup': '创建存档备份',
  };
  static const _types = {
    'command': ('命令', Icons.terminal),
    'task': ('计划', Icons.assignment_outlined),
    'project': ('科研项目', Icons.biotech_outlined),
    'research_project': ('科研项目', Icons.biotech_outlined),
    'result': ('成果', Icons.folder_outlined),
    'paper': ('文献', Icons.menu_book_outlined),
    'literature_item': ('文献', Icons.menu_book_outlined),
    'advisor_item': ('导师事项', Icons.person_outline),
    'review_record': ('复盘', Icons.edit_note),
    'daily_review': ('复盘', Icons.edit_note),
    'transaction': ('财务流水', Icons.receipt_long),
  };
  int _active = -1;

  String _query = '';
  String? _error;
  Timer? _timer;
  List<JsonMap> _results = [];
  int _revision = 0;

  List<JsonMap> get _items => [
    for (final entry in _commands.entries)
      if (entry.value.toLowerCase().contains(_query))
        {
          'entity_type': 'command',
          'entity_id': entry.key,
          'title': entry.value,
        },
    ..._results,
  ];

  void _filter(String value) {
    _timer?.cancel();
    final revision = ++_revision;
    setState(() {
      _active = -1;
      _query = value.trim().toLowerCase();
      _error = null;
      _results = [];
    });
    if (_query.isEmpty) return;
    _timer = Timer(const Duration(milliseconds: 200), () async {
      try {
        final result = await widget.bridge.request('search', {
          'query': value.trim(),
          'limit': 30,
        });
        if (mounted && revision == _revision) {
          setState(
            () => _results = jsonMaps(result['items'] ?? result['value']),
          );
        }
      } catch (error) {
        if (mounted && revision == _revision) setState(() => _error = '$error');
      }
    });
  }

  @override
  void dispose() {
    _timer?.cancel();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final groups = <(String, IconData), List<JsonMap>>{};
    for (final item in _items) {
      final type = jsonText(item['entity_type']);
      final group = _types[type] ?? (type.isEmpty ? '其他' : type, Icons.search);
      (groups[group] ??= []).add(item);
    }
    final items = groups.values.expand((group) => group).toList();
    void activate() {
      if (items.isNotEmpty) {
        Navigator.pop(context, items[_active < 0 ? 0 : _active]);
      }
    }

    void move(int delta) {
      if (items.isEmpty) return;
      setState(
        () => _active = _active < 0
            ? (delta > 0 ? 0 : items.length - 1)
            : (_active + delta).clamp(0, items.length - 1),
      );
    }

    var index = 0;
    Widget row(JsonMap item, IconData icon, bool selected) => Builder(
      builder: (context) {
        if (selected) {
          WidgetsBinding.instance.addPostFrameCallback((_) {
            if (context.mounted) {
              Scrollable.ensureVisible(
                context,
                alignmentPolicy: ScrollPositionAlignmentPolicy.explicit,
                alignment: .5,
              );
            }
          });
        }
        return ListTile(
          leading: Icon(icon),
          title: Text(recordTitle(item)),
          selected: selected,
          selectedTileColor: AppPalette.of(context).accentSoft,
          onTap: () => Navigator.pop(context, item),
        );
      },
    );
    return AlertDialog(
      title: const Text('搜索 / 命令'),
      content: SizedBox(
        width: 520,
        height: 350,
        child: Column(
          children: [
            CallbackShortcuts(
              bindings: {
                const SingleActivator(LogicalKeyboardKey.enter): activate,
                const SingleActivator(LogicalKeyboardKey.numpadEnter): activate,
                const SingleActivator(LogicalKeyboardKey.arrowDown): () =>
                    move(1),
                const SingleActivator(LogicalKeyboardKey.arrowUp): () =>
                    move(-1),
              },
              child: TextField(
                autofocus: true,
                decoration: const InputDecoration(labelText: '搜索内容或命令'),
                onChanged: _filter,
                onSubmitted: (_) => activate(),
              ),
            ),
            if (items.isEmpty && _error == null)
              const Padding(
                padding: EdgeInsets.all(16),
                child: Text('没有找到匹配内容或命令'),
              ),
            if (_error != null) Text(_error!),
            Expanded(
              child: SingleChildScrollView(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.stretch,
                  children: [
                    for (final entry in groups.entries) ...[
                      Padding(
                        padding: const EdgeInsets.fromLTRB(16, 12, 16, 4),
                        child: Text(
                          entry.key.$1,
                          style: Theme.of(context).textTheme.labelLarge,
                        ),
                      ),
                      for (final item in entry.value)
                        row(item, entry.key.$2, index++ == _active),
                    ],
                  ],
                ),
              ),
            ),
          ],
        ),
      ),
    );
  }
}

class _NotificationCenter extends StatefulWidget {
  const _NotificationCenter({
    required this.bridge,
    required this.initialItems,
    required this.onClose,
    required this.onOpen,
  });
  final FullBridgeClient bridge;
  final List<JsonMap> initialItems;
  final VoidCallback onClose;
  final ValueChanged<JsonMap> onOpen;

  @override
  State<_NotificationCenter> createState() => _NotificationCenterState();
}

class _NotificationCenterState extends State<_NotificationCenter> {
  late List<JsonMap> items = widget.initialItems;
  bool busy = false;
  String? error;

  @override
  void initState() {
    super.initState();
    update();
  }

  Future<void> update([JsonMap? item]) async {
    setState(() {
      busy = true;
      error = null;
    });
    try {
      if (item != null) {
        await widget.bridge.request('notifications/dismiss', {
          'reminder_id': item['reminder_id'],
        });
        if (mounted) {
          setState(
            () => items = items
                .where((row) => row['reminder_id'] != item['reminder_id'])
                .toList(),
          );
        }
      } else {
        final result = await widget.bridge.request('notifications/list');
        if (mounted) {
          setState(
            () =>
                items = (result['items'] as List? ?? []).map(jsonMap).toList(),
          );
        }
      }
    } catch (e) {
      if (mounted) setState(() => error = e.toString());
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  @override
  Widget build(BuildContext context) => Card(
    elevation: 8,
    child: Padding(
      padding: const EdgeInsets.all(16),
      child: Column(
        mainAxisSize: MainAxisSize.min,
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Text('应用内通知', style: Theme.of(context).textTheme.titleLarge),
          const SizedBox(height: 12),
          ConstrainedBox(
            constraints: BoxConstraints(
              maxHeight: MediaQuery.sizeOf(context).height * .65,
            ),
            child: SingleChildScrollView(
              child: Column(
                mainAxisSize: MainAxisSize.min,
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  if (busy) const LinearProgressIndicator(),
                  if (error != null) Text(error!),
                  if (!busy && items.isEmpty) const Text('暂无提醒'),
                  for (final item in items)
                    Card(
                      child: ListTile(
                        title: Text(jsonText(item['title'])),
                        subtitle: Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: [
                            Text(
                              "${item['is_due'] == true ? '已到期' : '即将到期'} · ${localDateTimeLabel(item['remind_at'])}",
                            ),
                            if (jsonText(item['body']).isNotEmpty)
                              Text(jsonText(item['body'])),
                            if (item['status'] == 'failed')
                              const Text('系统通知发送失败'),
                            Wrap(
                              spacing: 8,
                              children: [
                                TextButton(
                                  onPressed: busy ? null : () => update(item),
                                  child: const Text('知道了 / 关闭提醒'),
                                ),
                                TextButton(
                                  onPressed: busy
                                      ? null
                                      : () => widget.onOpen(item),
                                  child: const Text('前往对应模块'),
                                ),
                              ],
                            ),
                          ],
                        ),
                      ),
                    ),
                ],
              ),
            ),
          ),
          OverflowBar(
            children: [
              if (error != null)
                TextButton(
                  onPressed: busy ? null : () => update(),
                  child: const Text('重试'),
                ),
              TextButton(onPressed: widget.onClose, child: const Text('关闭')),
            ],
          ),
        ],
      ),
    ),
  );
}

class _PythonRecovery extends StatefulWidget {
  const _PythonRecovery({
    required this.error,
    required this.onRetry,
    required this.onSave,
  });
  final String error;
  final Future<void> Function() onRetry;
  final Future<void> Function(String) onSave;
  @override
  State<_PythonRecovery> createState() => _PythonRecoveryState();
}

class _PythonRecoveryState extends State<_PythonRecovery> {
  final _path = TextEditingController();
  String? _error;
  bool _busy = false;

  @override
  void dispose() {
    _path.dispose();
    super.dispose();
  }

  Future<void> _browse() async {
    if (!Platform.isWindows) return;
    try {
      final result = await Process.run('powershell.exe', [
        '-NoProfile',
        '-STA',
        '-Command',
        r"""
Add-Type -AssemblyName System.Windows.Forms
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$dialog = New-Object System.Windows.Forms.OpenFileDialog
$dialog.Filter = 'Python (python.exe)|python.exe'
if ($dialog.ShowDialog() -eq 'OK') { [Console]::WriteLine($dialog.FileName) }
""",
      ], stdoutEncoding: utf8);
      if (!mounted) return;
      if (result.exitCode != 0) throw StateError('文件浏览器无法打开');
      final path = result.stdout.toString().trim();
      if (path.isNotEmpty) _path.text = path;
    } catch (_) {
      if (mounted) setState(() => _error = '请手动输入 Python 的完整路径。');
    }
  }

  Future<void> _save() async {
    setState(() {
      _busy = true;
      _error = null;
    });
    try {
      await widget.onSave(_path.text);
      await widget.onRetry();
    } catch (error) {
      if (mounted) setState(() => _error = '$error');
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  @override
  Widget build(BuildContext context) => SizedBox(
    width: 560,
    child: Card(
      child: Padding(
        padding: const EdgeInsets.all(20),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text(
              '选择 Python 解释器',
              style: Theme.of(context).textTheme.titleLarge,
            ),
            const Text('工作台无法启动本地后端或连接存档。可指定已安装的 Python 解释器，或重新连接。'),
            const SizedBox(height: 12),
            TextField(
              controller: _path,
              decoration: InputDecoration(
                labelText: 'Python 路径',
                errorText: _error,
              ),
            ),
            Wrap(
              spacing: 8,
              children: [
                if (Platform.isWindows)
                  TextButton(
                    onPressed: _busy ? null : _browse,
                    child: const Text('浏览选择 python.exe'),
                  ),
                FilledButton(
                  onPressed: _busy ? null : _save,
                  child: const Text('保存并重试'),
                ),
                TextButton(
                  onPressed: _busy ? null : widget.onRetry,
                  child: const Text('重新连接'),
                ),
                TextButton(
                  onPressed: () =>
                      Clipboard.setData(ClipboardData(text: widget.error)),
                  child: const Text('复制诊断信息'),
                ),
              ],
            ),
          ],
        ),
      ),
    ),
  );
}
