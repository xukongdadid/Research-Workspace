import 'design_tokens.dart';
import 'app_feedback.dart';
import 'dart:async';
import 'dart:convert';
import 'package:flutter/material.dart';
import 'full_bridge_client.dart';
import 'models.dart';
import 'workbench_widgets.dart';

Future<JsonMap?> runWorkbenchJob(
  BuildContext context,
  FullBridgeClient bridge,
  String kind,
  JsonMap params,
) async {
  final started = await bridge.request('workbench/jobs/start', {
    'kind': kind,
    'params': params,
  });
  if (!context.mounted) return null;
  return showDialog<JsonMap>(
    context: context,
    barrierDismissible: false,
    builder: (_) =>
        _JobProgress(bridge: bridge, jobId: jsonText(started['job_id'])),
  );
}

class _JobProgress extends StatefulWidget {
  const _JobProgress({required this.bridge, required this.jobId});
  final FullBridgeClient bridge;
  final String jobId;
  @override
  State<_JobProgress> createState() => _JobProgressState();
}

class _JobProgressState extends State<_JobProgress> {
  Timer? _timer;
  JsonMap _job = {};
  String? _error;
  bool _polling = false;
  @override
  void initState() {
    super.initState();
    _poll();
    _timer = Timer.periodic(const Duration(milliseconds: 500), (_) => _poll());
  }

  @override
  void dispose() {
    _timer?.cancel();
    super.dispose();
  }

  Future<void> _poll() async {
    if (_polling) return;
    _polling = true;
    try {
      final result = await widget.bridge.request('workbench/jobs/list', {
        'job_id': widget.jobId,
      });
      if (!mounted) return;
      final job = jsonMaps(result['items']).first;
      if (job['status'] == 'completed') {
        _timer?.cancel();
        Navigator.pop(
          context,
          jsonMap(jsonDecode(jsonText(job['result_json'], '{}'))),
        );
      } else {
        setState(() => _job = job);
        if (['failed', 'cancelled', 'interrupted'].contains(job['status'])) {
          _timer?.cancel();
          setState(() => _error = jsonText(job['message']));
        }
      }
    } catch (error) {
      if (mounted) setState(() => _error = '$error');
    } finally {
      _polling = false;
    }
  }

  @override
  Widget build(BuildContext context) => AlertDialog(
    title: const Text('正在处理'),
    content: SizedBox(
      width: 420,
      child: Column(
        mainAxisSize: MainAxisSize.min,
        children: [
          if (_error == null)
            LinearProgressIndicator(
              value: (_job['total'] as int? ?? 0) > 0
                  ? (_job['progress'] as int) / (_job['total'] as int)
                  : null,
            ),
          const SizedBox(height: 14),
          Text(_error ?? jsonText(_job['message'], '任务准备中…')),
        ],
      ),
    ),
    actions: [
      TextButton(
        onPressed: () async {
          await widget.bridge.request('workbench/jobs/cancel', {
            'job_id': widget.jobId,
          });
          if (context.mounted) Navigator.pop(context);
        },
        child: Text(_error == null ? '取消任务' : '关闭'),
      ),
    ],
  );
}

class WorkbenchJobsPage extends StatefulWidget {
  const WorkbenchJobsPage({
    super.key,
    required this.bridge,
    this.onBack,
    this.backLabel = '返回',
  });
  final VoidCallback? onBack;
  final String backLabel;

  final FullBridgeClient bridge;
  @override
  State<WorkbenchJobsPage> createState() => _WorkbenchJobsPageState();
}

class _WorkbenchJobsPageState extends State<WorkbenchJobsPage> {
  Timer? _timer;
  List<JsonMap> _jobs = [];
  JsonMap _backup = {};
  String? _error;
  bool _loading = false;
  Future<JsonMap> _call(String action, [JsonMap values = const {}]) =>
      widget.bridge.request('workbench/$action', values);
  @override
  void initState() {
    super.initState();
    _load();
    _timer = Timer.periodic(const Duration(seconds: 2), (_) => _load());
  }

  @override
  void dispose() {
    _timer?.cancel();
    super.dispose();
  }

  Future<void> _load() async {
    if (_loading) return;
    _loading = true;
    try {
      final jobs = await _call('jobs/list');
      final backup = await _call('backup/settings');
      if (mounted) {
        setState(() {
          _jobs = jsonMaps(jobs['items']);
          _backup = backup;
          _error = null;
        });
      }
    } catch (error) {
      if (mounted) setState(() => _error = '$error');
    } finally {
      _loading = false;
    }
  }

  Future<void> _settings() async {
    final values = await workbenchForm(context, '定期备份', [
      InputSpec(
        'enabled',
        '自动备份',
        value: _backup['enabled'] == true ? 'yes' : 'no',
        options: const {'yes': '启用', 'no': '停用'},
      ),
      InputSpec(
        'interval',
        '间隔（小时）',
        value: _backup['interval_hours'] ?? 24,
        number: true,
      ),
      InputSpec(
        'retain',
        '保留自动备份份数',
        value: _backup['retain'] ?? 7,
        number: true,
      ),
    ]);
    if (values == null) return;
    try {
      await _call('backup/settings', {
        'enabled': values['enabled'] == 'yes',
        'interval_hours': int.parse(values['interval']),
        'retain': int.parse(values['retain']),
      });
      await _load();
    } catch (error) {
      if (mounted) setState(() => _error = '$error');
    }
  }

  Future<void> _start(String kind, JsonMap params) async {
    try {
      await _call('jobs/start', {'kind': kind, 'params': params});
      await _load();
    } catch (error) {
      if (mounted) setState(() => _error = '$error');
    }
  }

  String _result(JsonMap job) {
    if (job['result_json'] == null) return jsonText(job['message']);
    final value = jsonDecode(jsonText(job['result_json']));
    if (value is! Map) return '$value';
    final result = Map<String, dynamic>.from(value);
    if (result['path'] != null) {
      return '文件：${result['path']}\n${(result['warnings'] as List? ?? []).join('\n')}';
    }
    if (result['items'] is List) {
      return (result['items'] as List)
          .map(
            (e) =>
                '${e['path'] ?? e['asset_id'] ?? ''}：${e['error'] ?? e['status'] ?? '完成'}',
          )
          .join('\n');
    }
    if (result['message'] != null) {
      return '${result['message']}\n检查文件数：${result['files_checked']}';
    }
    if (result['pages'] != null) {
      return '已处理 ${result['pages']} 页 · ${result['status'] == 'no_text_layer' ? '没有文本层，尚未建立全文索引' : '索引完成'}';
    }
    return '任务完成';
  }

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: widget.onBack == null
        ? AppBar(title: const Text('后台任务与数据保护'))
        : null,
    body: Column(
      children: [
        if (widget.onBack != null)
          WorkspaceHeader(
            title: '后台任务',
            onBack: widget.onBack,
            backLabel: widget.backLabel,
          ),
        Expanded(
          child: ListView(
            padding: const EdgeInsets.all(20),
            children: [
              Text('备份与恢复', style: Theme.of(context).textTheme.titleLarge),
              const SizedBox(height: 8),
              Text(
                '自动备份：${_backup['enabled'] == true ? '已启用' : '未启用'} · 每 ${_backup['interval_hours'] ?? 24} 小时 · 保留 ${_backup['retain'] ?? 7} 份',
              ),
              Text(jsonText(_backup['schedule_note'])),
              Text('覆盖：${(_backup['coverage'] as List? ?? []).join('、')}'),
              Text('不包含：${(_backup['exclusions'] as List? ?? []).join('、')}'),
              Wrap(
                spacing: 10,
                children: [
                  TextButton(onPressed: _settings, child: const Text('备份设置')),
                  FilledButton(
                    onPressed: () => _start('backup/create', {}),
                    child: const Text('立即备份'),
                  ),
                  TextButton(
                    onPressed: () async {
                      final paths = await chooseFiles(
                        widget.bridge,
                        filter: '备份 (*.zip)',
                      );
                      if (paths.length == 1) {
                        await _start('backup/drill', {'path': paths.single});
                      }
                    },
                    child: const Text('选择备份做恢复演练'),
                  ),
                ],
              ),
              const Divider(height: 30),
              Text('任务进度', style: Theme.of(context).textTheme.titleLarge),
              if (_error != null)
                SelectableText(
                  _error!,
                  style: TextStyle(color: AppPalette.of(context).danger),
                ),
              if (_jobs.isEmpty)
                const Padding(
                  padding: EdgeInsets.all(24),
                  child: Text('暂无后台任务'),
                ),
              for (final job in _jobs)
                Card(
                  child: Padding(
                    padding: const EdgeInsets.all(14),
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Row(
                          children: [
                            Expanded(
                              child: Text(
                                '${const {'reader/full_translate': '文献翻译', 'reader/index': '全文索引', 'reader/import_pdfs': 'PDF 导入', 'reader/export_pdf': '批注 PDF 导出', 'research/export_package': '科研材料包', 'assets/import': '科研资产导入', 'assets/verify': '文件校验', 'backup/create': '存档备份', 'backup/drill': '恢复演练', 'finance/import_preview': '账单预览'}[job['kind']] ?? job['kind']} · ${const {'queued': '等待中', 'running': '处理中', 'completed': '已完成', 'failed': '失败', 'cancelled': '已取消', 'interrupted': '已中断', 'paused': '已暂停', 'partial': '部分完成', 'expired': '已失效'}[job['status']] ?? job['status']}',
                              ),
                            ),
                            if (['running', 'queued'].contains(job['status']))
                              TextButton(
                                onPressed: () async {
                                  await _call('jobs/cancel', {
                                    'job_id': job['id'],
                                  });
                                  await _load();
                                },
                                child: const Text('取消'),
                              ),
                          ],
                        ),
                        if (['running', 'queued'].contains(job['status']))
                          LinearProgressIndicator(
                            value: (job['total'] as int? ?? 0) > 0
                                ? (job['progress'] as int) /
                                      (job['total'] as int)
                                : null,
                          ),
                        const SizedBox(height: 8),
                        SelectableText(_result(job)),
                      ],
                    ),
                  ),
                ),
            ],
          ),
        ),
      ],
    ),
  );
}

class FloatingJobTracker extends StatefulWidget {
  const FloatingJobTracker({
    super.key,
    required this.bridge,
    this.onCompleted,
    this.kinds,
    this.onOpenJobs,
  });
  final ValueChanged<JsonMap>? onCompleted;
  final Set<String>? kinds;
  final VoidCallback? onOpenJobs;
  final FullBridgeClient bridge;

  @override
  State<FloatingJobTracker> createState() => _FloatingJobTrackerState();
}

class _FloatingJobTrackerState extends State<FloatingJobTracker> {
  Timer? _timer;
  bool _polling = false;
  final _jobs = <String, JsonMap>{};
  final _dismissed = <String>{};
  final _dismissTimers = <String, Timer>{};

  void _dismiss(String id) {
    _dismissTimers.remove(id)?.cancel();
    setState(() {
      _dismissed.add(id);
      _jobs.remove(id);
    });
  }

  bool _active(JsonMap job) => ['queued', 'running'].contains(job['status']);

  @override
  void initState() {
    super.initState();
    _timer = Timer.periodic(const Duration(milliseconds: 750), (_) => _poll());
  }

  Future<void> _poll() async {
    if (_polling) return;
    _polling = true;
    try {
      final response = await widget.bridge.request('workbench/jobs/list');
      if (!mounted) return;
      final updates = <String, JsonMap>{};
      for (final job in jsonMaps(response['items'])) {
        if (widget.kinds != null && !widget.kinds!.contains(job['kind'])) {
          continue;
        }
        final id = jsonText(job['id']);
        if (id.isEmpty || _dismissed.contains(id)) continue;
        if (_jobs.containsKey(id) ||
            _active(job) ||
            widget.bridge.startedJobIds.contains(id)) {
          updates[id] = job;
          if (job['status'] == 'completed' &&
              _jobs[id]?['status'] != 'completed') {
            _dismissTimers[id] = Timer(
              const Duration(seconds: 4),
              () => _dismiss(id),
            );
            widget.onCompleted?.call(job);
          }
        }
      }
      if (updates.isNotEmpty) setState(() => _jobs.addAll(updates));
    } catch (_) {
      // A disconnected bridge can recover on the next poll.
    } finally {
      _polling = false;
    }
  }

  @override
  void dispose() {
    _timer?.cancel();
    for (final timer in _dismissTimers.values) {
      timer.cancel();
    }
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    if (_jobs.isEmpty) return const SizedBox.shrink();
    final job = _jobs.values.where(_active).firstOrNull ?? _jobs.values.last;
    final id = jsonText(job['id']);
    final jobLabel = jsonText(
      job['title'],
      const {
            'reader/full_translate': '文献翻译',
            'reader/index': '全文索引',
            'reader/import_pdfs': 'PDF 导入',
            'reader/export_pdf': '批注 PDF 导出',
            'research/export_package': '科研材料包',
            'assets/import': '科研资产导入',
            'assets/verify': '文件校验',
            'backup/create': '存档备份',
            'backup/drill': '恢复演练',
            'finance/import_preview': '账单预览',
          }[job['kind']] ??
          jsonText(job['kind'], '后台任务'),
    );
    final total = (job['total'] as num?) ?? 0;
    final done = (job['progress'] as num?) ?? 0;
    final percent = job['status'] == 'completed'
        ? 100
        : total > 0
        ? (done / total * 100).clamp(0, 100).round()
        : 0;
    final status =
        const {
          'queued': '等待中',
          'running': '处理中',
          'completed': '已完成',
          'failed': '失败',
          'cancelled': '已取消',
          'interrupted': '已中断',
          'paused': '已暂停',
          'partial': '部分完成',
          'expired': '已失效',
        }[job['status']] ??
        '后台任务';
    return Material(
      elevation: 6,
      borderRadius: BorderRadius.circular(24),
      color: Theme.of(context).colorScheme.surfaceContainerHigh,
      child: Padding(
        padding: const EdgeInsets.symmetric(horizontal: 12),
        child: Row(
          mainAxisSize: MainAxisSize.min,
          children: [
            Tooltip(
              message: jsonText(job['message'], jsonText(job['kind'])),
              child: Column(
                mainAxisSize: MainAxisSize.min,
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(
                    '$jobLabel · $percent%',
                    style: AppText.metric.copyWith(fontSize: 14),
                  ),
                  Text(
                    '$status · $percent%',
                    style: Theme.of(context).textTheme.labelSmall,
                  ),
                ],
              ),
            ),
            if (_active(job))
              TextButton(
                onPressed: () async {
                  try {
                    await widget.bridge.request('workbench/jobs/cancel', {
                      'job_id': id,
                    });
                    await _poll();
                  } catch (error) {
                    if (context.mounted) {
                      showAppToast(context, '$error', isError: true);
                    }
                  }
                },
                child: const Text('取消'),
              )
            else
              IconButton(
                tooltip: '关闭进度',
                icon: const Icon(Icons.close),
                onPressed: () => _dismiss(id),
              ),
            TextButton(
              onPressed:
                  widget.onOpenJobs ??
                  () => Navigator.of(context).push(
                    MaterialPageRoute(
                      builder: (_) => WorkbenchJobsPage(bridge: widget.bridge),
                    ),
                  ),
              child: const Text('任务列表'),
            ),
          ],
        ),
      ),
    );
  }
}
