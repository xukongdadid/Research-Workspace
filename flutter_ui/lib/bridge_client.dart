import 'dart:async';
import 'dart:convert';
import 'dart:io';

class BridgeException implements Exception {
  BridgeException(this.message);

  final String message;

  @override
  String toString() => message;
}

class BridgeClient {
  Process? _process;
  StreamSubscription<String>? _stdoutSubscription;
  StreamSubscription<String>? _stderrSubscription;
  final Map<int, Completer<Map<String, dynamic>>> _pending = {};
  int _nextRequestId = 1;
  String? _projectRoot;

  bool get isRunning => _process != null;

  Future<void> start() async {
    if (isRunning) return;
    final root = _findProjectRoot();
    final python = _findPython(root);
    final process = await Process.start(
      python,
      ['-u', 'scripts/flutter_bridge.py'],
      workingDirectory: root,
      runInShell: false,
    );
    _projectRoot = root;
    _process = process;
    _stdoutSubscription = process.stdout
        .transform(utf8.decoder)
        .transform(const LineSplitter())
        .listen(_handleResponse);
    _stderrSubscription = process.stderr.transform(utf8.decoder).listen((
      message,
    ) {
      stderr.write(message);
    });
    unawaited(process.exitCode.then((_) => _closeProcess()));
  }

  Future<Map<String, dynamic>> request(
    String method, [
    Map<String, dynamic> params = const <String, dynamic>{},
  ]) async {
    await start();
    final process = _process;
    if (process == null) throw BridgeException('Python 业务桥接未启动');
    final id = _nextRequestId++;
    final completer = Completer<Map<String, dynamic>>();
    _pending[id] = completer;
    process.stdin.writeln(
      jsonEncode(<String, dynamic>{
        'id': id,
        'method': method,
        'params': params,
      }),
    );
    await process.stdin.flush();
    final response = await completer.future;
    if (response['ok'] != true) {
      final error = response['error'];
      final message = error is Map ? error['message'] : error.toString();
      throw BridgeException(message?.toString() ?? 'Python 桥接调用失败');
    }
    return Map<String, dynamic>.from(response['result'] as Map);
  }

  Future<void> dispose() async {
    final process = _process;
    if (process != null) {
      process.kill();
    }
    await _closeProcess();
  }

  void _handleResponse(String line) {
    if (line.trim().isEmpty) return;
    try {
      final response = Map<String, dynamic>.from(jsonDecode(line) as Map);
      final id = response['id'];
      if (id is int) {
        final completer = _pending.remove(id);
        completer?.complete(response);
      }
    } catch (error) {
      stderr.writeln('Invalid bridge response: $error');
    }
  }

  Future<void> _closeProcess() async {
    _process = null;
    await _stdoutSubscription?.cancel();
    await _stderrSubscription?.cancel();
    _stdoutSubscription = null;
    _stderrSubscription = null;
    for (final completer in _pending.values) {
      if (!completer.isCompleted) {
        completer.completeError(BridgeException('Python 业务桥接已退出'));
      }
    }
    _pending.clear();
  }

  String _findProjectRoot() {
    final configured = Platform.environment['YOUTH_RESEARCH_PROJECT_ROOT'];
    if (configured != null &&
        File('$configured/scripts/flutter_bridge.py').existsSync()) {
      return configured;
    }
    final candidates = <Directory>[
      Directory.current,
      Directory(Directory.current.parent.path),
    ];
    for (final candidate in candidates) {
      if (File(
        '${candidate.path}${Platform.pathSeparator}scripts${Platform.pathSeparator}flutter_bridge.py',
      ).existsSync()) {
        return candidate.path;
      }
    }
    throw BridgeException('找不到项目内 scripts/flutter_bridge.py');
  }

  String _findPython(String root) {
    final candidates = <String>[
      '$root${Platform.pathSeparator}.venv${Platform.pathSeparator}Scripts${Platform.pathSeparator}python.exe',
      '$root${Platform.pathSeparator}.venv${Platform.pathSeparator}bin${Platform.pathSeparator}python',
      'python',
    ];
    for (final candidate in candidates) {
      if (candidate == 'python' || File(candidate).existsSync()) {
        return candidate;
      }
    }
    throw BridgeException('找不到项目 Python 虚拟环境');
  }
}
