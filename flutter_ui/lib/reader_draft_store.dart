import 'dart:convert';
import 'dart:io';

/// A synchronous, atomically replaced journal protects the last keystroke even
/// when the window closes before the debounced database request completes.
class ReaderDraftStore {
  ReaderDraftStore(String archivePath, {String? userId})
    : directory = Directory(
        [
          archivePath,
          'settings',
          if (userId != null) ...['users', userId],
          'reader-drafts',
        ].join(Platform.pathSeparator),
      );

  final Directory directory;

  void clearAll() {
    if (!directory.existsSync()) return;
    for (final file
        in directory.listSync(followLinks: false).whereType<File>()) {
      if (file.path.endsWith('.json') || file.path.endsWith('.json.next')) {
        file.deleteSync();
      }
    }
  }

  File _file(String literatureId, String? projectId, String key) {
    final name = base64Url
        .encode(utf8.encode(jsonEncode([literatureId, projectId ?? '', key])))
        .replaceAll('=', '');
    return File('${directory.path}${Platform.pathSeparator}$name.json');
  }

  void save(
    String literatureId,
    String? projectId,
    String key,
    Map<String, dynamic> payload,
  ) {
    directory.createSync(recursive: true);
    final target = _file(literatureId, projectId, key);
    final temporary = File('${target.path}.next');
    temporary.writeAsStringSync(
      jsonEncode({
        'literature_id': literatureId,
        'project_id': projectId,
        'key': key,
        'updated_at': DateTime.now().toUtc().toIso8601String(),
        'payload': payload,
      }),
      flush: true,
    );
    temporary.renameSync(target.path);
  }

  Map<String, dynamic>? read(
    String literatureId,
    String? projectId,
    String key,
  ) {
    final target = _file(literatureId, projectId, key);
    for (final file in [File('${target.path}.next'), target]) {
      if (!file.existsSync()) continue;
      try {
        final value = jsonDecode(file.readAsStringSync());
        if (value is Map) return Map<String, dynamic>.from(value);
      } on FormatException {
        // A partially written journal never hides the last complete record.
      }
    }
    return null;
  }

  List<Map<String, dynamic>> list(String literatureId, String? projectId) {
    if (!directory.existsSync()) return [];
    final result = <Map<String, dynamic>>[];
    for (final entity in directory.listSync().whereType<File>()) {
      if (!entity.path.endsWith('.json')) continue;
      try {
        final row = Map<String, dynamic>.from(
          jsonDecode(entity.readAsStringSync()) as Map,
        );
        if (row['literature_id'] == literatureId &&
            row['project_id'] == projectId &&
            row['key'] != '_active') {
          result.add(row);
        }
      } on FormatException {
        continue;
      }
    }
    result.sort((a, b) => '${b['updated_at']}'.compareTo('${a['updated_at']}'));
    return result;
  }
}
