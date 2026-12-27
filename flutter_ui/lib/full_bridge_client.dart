import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:math';

class FullBridgeException implements Exception {
  FullBridgeException(this.message);

  final String message;

  @override
  String toString() => message;
}

typedef BridgeResponseTimeout =
    Future<Map<String, dynamic>> Function(
      Future<Map<String, dynamic>> response,
      Duration timeout,
      Map<String, dynamic> Function() onTimeout,
    );

class FullBridgeClient {
  FullBridgeClient({
    this.requestTimeout = const Duration(seconds: 120),
    this.processStarter,
    this.responseTimeout,
    this.environment = const {},
  });
  final Duration requestTimeout;
  final BridgeResponseTimeout? responseTimeout;
  final Future<Process> Function()? processStarter;
  final Map<String, String> environment;
  Future<void> _sending = Future<void>.value();
  Future<void>? _starting;
  bool _disposed = false;
  Process? _process;
  StreamSubscription<String>? _stdoutSubscription;
  StreamSubscription<String>? _stderrSubscription;
  final Map<int, Completer<Map<String, dynamic>>> _pending = {};
  int _nextRequestId = 1;
  final Map<String, String> _retryOperationIds = {};
  String? _archiveToken;
  String? _pinnedDataDir;

  void Function()? onLifeVaultLocked;

  final Set<String> startedJobIds = {};

  bool get isRunning => _process != null;
  bool get isBusy => _pending.isNotEmpty;

  Future<void> start() async {
    if (_disposed) throw FullBridgeException('连接已关闭');
    if (isRunning) return;
    if (_starting != null) return _starting!;
    final starting = _startProcess();
    _starting = starting;
    try {
      await starting;
    } finally {
      _starting = null;
    }
  }

  Future<void> _startProcess() async {
    final bundled = File(
      '${File(Platform.resolvedExecutable).parent.path}'
      '${Platform.pathSeparator}backend${Platform.pathSeparator}DWSBackend.exe',
    );
    final root = processStarter != null
        ? Directory.current.path
        : bundled.existsSync()
        ? bundled.parent.path
        : _findProjectRoot();
    final executable = bundled.existsSync() ? bundled.path : _findPython(root);
    final process =
        await (processStarter?.call() ??
            Process.start(
              executable,
              bundled.existsSync()
                  ? const []
                  : ['-u', 'scripts/flutter_full_bridge.py'],
              workingDirectory: root,
              environment: {
                ...environment,
                if (_pinnedDataDir != null)
                  'YOUTH_RESEARCH_PINNED_PROFILE': _pinnedDataDir!,
                if (_archiveToken != null)
                  'YOUTH_RESEARCH_SESSION_TOKEN': _archiveToken!,
              },
              runInShell: false,
            ));
    if (_disposed) {
      process.kill();
      return;
    }
    _process = process;
    _stdoutSubscription = process.stdout
        .transform(utf8.decoder)
        .transform(const LineSplitter())
        .listen(
          _handleResponse,
          onError: (Object error) => _failPending('后端数据读取失败：$error'),
        );
    _stderrSubscription = process.stderr
        .transform(utf8.decoder)
        .listen(stderr.write);
    unawaited(
      process.exitCode.then((_) async {
        if (identical(_process, process)) await _closeProcess();
      }),
    );
  }

  String? _authenticatedToken;
  String? get authenticatedToken => _authenticatedToken;
  set authenticatedToken(String? value) {
    if (_authenticatedToken != value) {
      _retryOperationIds.clear();
      startedJobIds.clear();
      _authenticatedToken = value;
    }
  }

  Future<String?> Function(String actionScope)? onReauthRequired;

  String? _exportScope(String method, Map<String, dynamic> params) {
    final route = method.replaceFirst(RegExp(r'^workbench/'), '');
    final action = route == 'jobs/start' ? params['kind'] : route;
    if (method == 'workflow_execute' && params['action'] == 'export_module') {
      return method;
    }
    if (action is String &&
        const {
          'profiles/backup',
          'life_sync/set_consent',
          'migration/execute',
          'migration/report',
          'research/export_package',
          'export_finance',
          'reader/bibliography',
          'reader/export_notes',
          'reader/export_pdf',
          'data/export_portable_bundle',
          'audit/logs_export',
          'content/literature_export',
        }.contains(action)) {
      return action;
    }
    return null;
  }

  Future<Map<String, dynamic>> studentReadingL3(
    String projectId,
    String studentId,
  ) => request('collab/student_reading_l3', {
    'project_id': projectId,
    'student_id': studentId,
  });

  static Object? _canonicalize(Object? value) {
    if (value is Map<String, dynamic>) {
      final keys = value.keys.toList()..sort();
      return {for (final key in keys) key: _canonicalize(value[key])};
    }
    if (value is List) return value.map(_canonicalize).toList();
    return value;
  }

  Future<Map<String, dynamic>> request(
    String method, [
    Map<String, dynamic> params = const <String, dynamic>{},
  ]) async {
    final token = authenticatedToken;
    if (token != null &&
        !method.startsWith('auth/') &&
        method != 'session/current') {
      params = {'auth_token': token, ...params};
      final scope = _exportScope(method, params);
      final reauthenticate = onReauthRequired;
      if (scope != null &&
          reauthenticate != null &&
          !params.containsKey('reauth_token')) {
        final proof = await reauthenticate(scope);
        if (proof == null || authenticatedToken != token) {
          throw FullBridgeException('导出已取消');
        }
        params['reauth_token'] = proof;
      }
    }
    await start();
    final archiveToken = _archiveToken;
    final sensitive =
        method.startsWith('auth/') ||
        method.startsWith('admin/') ||
        method.startsWith('org/') ||
        method.startsWith('audit/') ||
        method.startsWith('life_sync/') ||
        method.startsWith('ops/') ||
        method.startsWith('migration/') ||
        (params.containsKey('reauth_token') &&
            method != 'collab/project_handover');
    final fingerprint = sensitive || method == 'ai_providers/save'
        ? null
        : jsonEncode([
            archiveToken,
            method,
            _canonicalize(
              Map<String, dynamic>.of(params)
                ..remove('auth_token')
                ..remove('reauth_token'),
            ),
          ]);
    String newOperationId() =>
        '${DateTime.now().microsecondsSinceEpoch}-${Random.secure().nextInt(1 << 32)}';
    final operationId = sensitive
        ? newOperationId()
        : fingerprint == null
        ? null
        : _retryOperationIds.putIfAbsent(fingerprint, newOperationId);
    final process = _process;
    if (process == null) throw FullBridgeException('Python 业务桥接未启动');
    final id = _nextRequestId++;
    final completer = Completer<Map<String, dynamic>>();
    _pending[id] = completer;
    final timeout = switch (method) {
      'choose_path' => const Duration(minutes: 10),
      'ai_request'
          when params['confirmed'] == true &&
              requestTimeout < const Duration(seconds: 315) =>
        const Duration(seconds: 315),
      _ => requestTimeout,
    };
    Map<String, dynamic> onTimeout() =>
        throw FullBridgeException('操作等待超时，可能已执行。请刷新确认结果后再重试。');
    final responseFuture =
        responseTimeout?.call(completer.future, timeout, onTimeout) ??
        completer.future.timeout(timeout, onTimeout: onTimeout);
    // IOSink rejects writes while a previous flush is still binding its stream.
    // Serialize only transport writes, not the responses (which may be slow).
    _sending = _sending.then((_) async {
      if (_disposed ||
          !identical(_process, process) ||
          !_pending.containsKey(id)) {
        return;
      }
      try {
        process.stdin.writeln(
          jsonEncode(<String, dynamic>{
            'id': id,
            'method': method,
            'params': {
              ...params,
              if (operationId != null) '_operation_id': operationId,
              if (method == 'workbench/jobs/start') 'operation_id': operationId,
              if (archiveToken != null) '_archive_token': archiveToken,
            },
          }),
        );
        await process.stdin.flush();
      } catch (error) {
        final pending = _pending.remove(id);
        if (pending != null && !pending.isCompleted) {
          pending.completeError(FullBridgeException('无法发送请求：$error'));
        }
      }
    });
    late final Map<String, dynamic> response;
    try {
      response = await responseFuture;
    } finally {
      _pending.remove(id);
    }
    _retryOperationIds.remove(fingerprint);
    if (response['ok'] != true) {
      final error = response['error'];
      if (error is Map && error['type'] == 'LifeVaultLockedError') {
        onLifeVaultLocked?.call();
      }
      final message = error is Map ? error['message'] : error.toString();
      throw FullBridgeException(message?.toString() ?? 'Python 桥接调用失败');
    }
    final result = response['result'];
    if (method == 'workbench/jobs/start' &&
        result is Map &&
        result['job_id'] is String) {
      startedJobIds.add(result['job_id'] as String);
    }
    if (const {
          'workbench/reader/translation_start',
          'workbench/reader/translation_resume',
          'workbench/reader/translation_retry',
        }.contains(method) &&
        result is Map &&
        result['id'] is String &&
        const {'queued', 'translating'}.contains(result['status'])) {
      startedJobIds.add(result['id'] as String);
    }
    if (const {
      'session/current',
      'profiles/open',
      'auth/offline',
      'auth/offline_enter',
    }.contains(method)) {
      if (result is! Map ||
          result['storage'] is! Map ||
          result['session_token'] is! String) {
        throw FullBridgeException('无法确认存档身份，已停止连接。');
      }
      if (_archiveToken != null && _archiveToken != result['session_token']) {
        _retryOperationIds.clear();
        startedJobIds.clear();
      }
      _archiveToken = result['session_token'] as String;
      _pinnedDataDir = (result['storage'] as Map)['data_dir'] as String;
    }
    return result is Map
        ? Map<String, dynamic>.from(result)
        : <String, dynamic>{'value': result};
  }

  Future<void> dispose() async {
    _disposed = true;
    await _starting;
    _process?.kill();
    await _closeProcess();
  }

  void _handleResponse(String line) {
    if (line.trim().isEmpty) return;
    try {
      final response = Map<String, dynamic>.from(jsonDecode(line) as Map);
      final id = response['id'];
      if (id is int) _pending.remove(id)?.complete(response);
    } catch (error) {
      stderr.writeln('Invalid bridge response: $error');
      _failPending('后端返回了无效数据，请刷新确认操作结果。');
    }
  }

  Future<void> _closeProcess() async {
    _process = null;
    await _stdoutSubscription?.cancel();
    await _stderrSubscription?.cancel();
    _stdoutSubscription = null;
    _stderrSubscription = null;
    _failPending('Python 业务桥接已退出，请刷新重新连接。');
  }

  void _failPending(String message) {
    for (final completer in _pending.values) {
      if (!completer.isCompleted) {
        completer.completeError(FullBridgeException(message));
      }
    }
    _pending.clear();
  }

  String _findProjectRoot() {
    final configured =
        environment['YOUTH_RESEARCH_PROJECT_ROOT'] ??
        Platform.environment['YOUTH_RESEARCH_PROJECT_ROOT'];
    if (configured != null &&
        File('$configured/scripts/flutter_full_bridge.py').existsSync()) {
      return configured;
    }
    final candidates = <Directory>[
      Directory.current,
      File(Platform.resolvedExecutable).parent,
    ];
    var cursor = candidates.last;
    for (var index = 0; index < 8; index++) {
      final parent = cursor.parent;
      if (parent.path == cursor.path) break;
      candidates.add(parent);
      cursor = parent;
    }
    for (final candidate in candidates) {
      if (File(
        '${candidate.path}${Platform.pathSeparator}scripts${Platform.pathSeparator}flutter_full_bridge.py',
      ).existsSync()) {
        return candidate.path;
      }
    }
    throw FullBridgeException('找不到项目内 scripts/flutter_full_bridge.py');
  }

  File get _pythonOverrideFile => File(
    '${File(Platform.resolvedExecutable).parent.path}'
    '${Platform.pathSeparator}dws-python-path.txt',
  );

  Future<void> setPythonOverride(String path) async {
    final selected = File(path.trim());
    if (!selected.isAbsolute || !await selected.exists()) {
      throw FullBridgeException('请输入有效的 Python 解释器绝对路径。');
    }
    await _pythonOverrideFile.writeAsString(selected.path, flush: true);
    _process?.kill();
    await _closeProcess();
  }

  String? _readPythonOverride() {
    try {
      final path = _pythonOverrideFile.readAsStringSync().trim();
      return File(path).existsSync() ? path : null;
    } on FileSystemException {
      return null;
    }
  }

  String _findPython(String root) => discoverPython(
    root,
    override:
        _readPythonOverride() ??
        environment['YOUTH_RESEARCH_PYTHON'] ??
        Platform.environment['YOUTH_RESEARCH_PYTHON'],
    path: environment['PATH'] ?? Platform.environment['PATH'] ?? '',
    windows: Platform.isWindows,
    exists: (path) => File(path).existsSync(),
  );
}

String discoverPython(
  String root, {
  required String? override,
  required String path,
  required bool windows,
  required bool Function(String) exists,
}) {
  final separator = windows ? String.fromCharCode(92) : '/';
  final executable = windows ? 'python.exe' : 'python';
  final candidates = [
    if (override != null && override.trim().isNotEmpty) override.trim(),
    [root, '.venv', windows ? 'Scripts' : 'bin', executable].join(separator),
    for (final segment in path.split(windows ? ';' : ':'))
      if (segment.trim().isNotEmpty)
        '${segment.trim().replaceAll('"', '')}$separator$executable',
  ];
  for (final candidate in candidates) {
    final normalized = candidate
        .replaceAll(String.fromCharCode(92), '/')
        .toLowerCase();
    if (windows && normalized.endsWith('/microsoft/windowsapps/python.exe')) {
      continue;
    }
    if (exists(candidate)) return candidate;
  }
  throw FullBridgeException('找不到 Python，请配置 YOUTH_RESEARCH_PYTHON 或创建项目虚拟环境。');
}
