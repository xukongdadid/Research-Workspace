import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter/rendering.dart';
import 'package:flutter/services.dart';

import 'models.dart';
import 'workbench_components.dart';

typedef ReaderRequest = Future<JsonMap> Function(String action, JsonMap params);

const translationStates = <String, (String, AppTone)>{
  'pending_confirmation': ('待确认', AppTone.warning),
  'queued': ('排队中', AppTone.info),
  'parsing': ('解析中', AppTone.info),
  'translating': ('翻译中', AppTone.info),
  'paused': ('已暂停', AppTone.warning),
  'partial': ('部分完成', AppTone.warning),
  'completed': ('已完成', AppTone.success),
  'failed': ('失败', AppTone.danger),
  'cancelled': ('已取消', AppTone.neutral),
  'expired': ('已失效', AppTone.neutral),
};

const _scopes = {
  'selection': '选区',
  'page': '当前页',
  'page_range': '页码范围',
  'full': '全文',
};
const _options = {
  'captions': '图注',
  'tables': '表格',
  'references': '参考文献',
  'headers_footers': '页眉页脚',
};

int _number(Object? value) => int.tryParse('$value') ?? 0;

class ReaderTranslationPane extends StatefulWidget {
  const ReaderTranslationPane({
    super.key,
    required this.request,
    required this.literatureId,
    required this.page,
    required this.pageCount,
    required this.textStatus,
    required this.confidential,
    required this.onView,
    this.selection,
    this.task,
    required this.onTask,
  });

  final ReaderRequest request;
  final String literatureId, textStatus;
  final int page, pageCount;
  final bool confidential;
  final String? selection;
  final JsonMap? task;
  final ValueChanged<JsonMap> onTask;
  final VoidCallback onView;

  @override
  State<ReaderTranslationPane> createState() => _ReaderTranslationPaneState();
}

class _ReaderTranslationPaneState extends State<ReaderTranslationPane> {
  String scope = 'page', target = 'zh', provider = 'baidu';
  final from = TextEditingController(text: '1');
  final to = TextEditingController(text: '1');
  final options = <String, bool>{};
  JsonMap? quota;
  bool busy = false;
  String? error;

  @override
  void initState() {
    super.initState();
    if (widget.selection?.trim().isNotEmpty == true) scope = 'selection';
    if (widget.confidential) provider = 'internal';
    unawaited(_quota());
  }

  Future<void> _quota() async {
    try {
      final value = await widget.request('reader/translation_quota', {});
      if (mounted) setState(() => quota = value);
    } catch (_) {
      // Preparation also returns quota when the connection is available.
    }
  }

  @override
  void dispose() {
    from.dispose();
    to.dispose();
    super.dispose();
  }

  Future<void> _action(Future<void> Function() operation) async {
    setState(() {
      busy = true;
      error = null;
    });
    try {
      await operation();
    } catch (exception) {
      if (mounted) setState(() => error = exception.toString());
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  Future<void> _prepare() => _action(() async {
    final request = widget.request;
    final prepared = await request('reader/translation_prepare', {
      'literature_id': widget.literatureId,
      'scope_type': scope,
      'page_from': scope == 'page_range' ? _number(from.text) : widget.page,
      'page_to': scope == 'page_range' ? _number(to.text) : widget.page,
      'include_options': options,
      'target_lang': target,
      'provider': provider,
      if (scope == 'selection') 'selection_text': widget.selection,
    });
    final taskParams = {'task_id': prepared['id']};
    if (!mounted) {
      await request('reader/translation_cancel', taskParams);
      return;
    }
    setState(() => quota = {...?quota, ...prepared});
    final exceeds = prepared['quota_exceeded'] == true;
    final outbound = prepared['requires_outbound_confirmation'] == true;
    final rows = {
      '范围': _scopes[scope],
      '页数':
          '${_number(prepared['page_to']) - _number(prepared['page_from']) + 1}',
      '段落数': '${prepared['total_segments']}',
      '字符量': '${prepared['total_chars']}',
      '目标语言': target == 'zh' ? '中文' : 'English',
      '服务提供方': provider == 'baidu' ? '百度翻译' : '内部服务',
    };
    final accept = await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        title: const Text('确认翻译'),
        content: SizedBox(
          width: 560,
          child: SingleChildScrollView(
            child: Column(
              mainAxisSize: MainAxisSize.min,
              children: [
                Table(
                  children: [
                    for (final row in rows.entries)
                      TableRow(
                        children: [
                          Padding(
                            padding: const EdgeInsets.all(6),
                            child: Text(row.key),
                          ),
                          Padding(
                            padding: const EdgeInsets.all(6),
                            child: Text(row.value ?? ''),
                          ),
                        ],
                      ),
                  ],
                ),
                AppBanner(
                  exceeds
                      ? '本月翻译额度不足'
                      : outbound
                      ? '文本将外发至百度翻译，可能计费。请核对本月额度。'
                      : '使用内部服务翻译。',
                  tone: exceeds || outbound ? AppTone.warning : AppTone.info,
                  action: outbound ? const Icon(Icons.public) : null,
                ),
                Text(
                  '本月额度 ${prepared['used_chars']} / ${prepared['monthly_limit_chars']} 字符',
                ),
              ],
            ),
          ),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(context, false),
            child: const Text('取消'),
          ),
          FilledButton(
            onPressed: exceeds ? null : () => Navigator.pop(context, true),
            child: const Text('确认并翻译'),
          ),
        ],
      ),
    );
    if (!mounted || accept != true) {
      await request('reader/translation_cancel', taskParams);
      return;
    }
    final JsonMap task;
    try {
      task = await request('reader/translation_start', {
        ...taskParams,
        'confirmed': true,
      });
    } catch (_) {
      try {
        await request('reader/translation_cancel', taskParams);
      } catch (_) {
        // Keep the original start failure visible.
      }
      rethrow;
    }
    if (task['status'] == 'pending_confirmation') {
      await request('reader/translation_cancel', taskParams);
      throw StateError(jsonText(task['error_message']));
    }
    if (mounted) widget.onTask(task);
  });

  @override
  Widget build(BuildContext context) {
    final invalidPdf = const {
      'no_text',
      'encrypted',
      'corrupted',
    }.contains(widget.textStatus);
    final invalidRange =
        scope == 'page_range' &&
        (_number(from.text) < 1 ||
            _number(to.text) < _number(from.text) ||
            _number(to.text) > widget.pageCount);
    final confidentialBlocked = widget.confidential && provider == 'baidu';
    final internalAvailable = quota?['internal_available'] == true;
    final internalBlocked = provider == 'internal' && !internalAvailable;
    final task = widget.task;
    final state = jsonText(task?['status']);
    final running = const {'queued', 'parsing', 'translating'}.contains(state);
    final invalidSelection =
        scope == 'selection' && widget.selection?.trim().isNotEmpty != true;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        SingleChildScrollView(
          scrollDirection: Axis.horizontal,
          child: SegmentedButton<String>(
            showSelectedIcon: false,
            segments: [
              for (final entry in _scopes.entries)
                ButtonSegment(
                  value: entry.key,
                  label: Text(entry.value),
                  enabled:
                      (entry.key != 'full' || widget.textStatus != 'no_text') &&
                      (entry.key != 'selection' ||
                          widget.selection?.trim().isNotEmpty == true),
                ),
            ],
            selected: {scope},
            onSelectionChanged: (value) => setState(() => scope = value.first),
          ),
        ),
        if (scope == 'page_range')
          Row(
            children: [
              for (final (controller, label) in [(from, '起始页'), (to, '结束页')])
                Expanded(
                  child: TextField(
                    controller: controller,
                    keyboardType: TextInputType.number,
                    inputFormatters: [FilteringTextInputFormatter.digitsOnly],
                    decoration: InputDecoration(labelText: label),
                    onChanged: (_) => setState(() {}),
                  ),
                ),
            ],
          ),
        if (invalidRange) Text('请输入 1–${widget.pageCount} 内的有效页码范围'),
        Wrap(
          children: [
            for (final option in _options.entries)
              FilterChip(
                label: Text(option.value),
                selected: options[option.key] ?? false,
                onSelected: (value) =>
                    setState(() => options[option.key] = value),
              ),
          ],
        ),
        DropdownButton<String>(
          value: target,
          isExpanded: true,
          items: const [
            DropdownMenuItem(value: 'zh', child: Text('中文')),
            DropdownMenuItem(value: 'en', child: Text('English')),
          ],
          onChanged: (value) => setState(() => target = value!),
        ),
        DropdownButton<String>(
          value: provider,
          isExpanded: true,
          items: const [
            DropdownMenuItem(value: 'baidu', child: Text('百度翻译')),
            DropdownMenuItem(value: 'internal', child: Text('内部服务')),
          ],
          onChanged: (value) => setState(() => provider = value!),
        ),
        if (quota != null)
          Text(
            '本月额度 ${quota!['used_chars']} / ${quota!['monthly_limit_chars']} 字符',
          ),
        if (confidentialBlocked)
          const AppBanner('机密文献禁止外发至外部翻译服务，仅允许内部翻译服务', tone: AppTone.warning),
        if (internalBlocked && quota != null)
          const AppBanner('内部翻译服务暂未配置，请联系管理员', tone: AppTone.warning),
        if (invalidPdf)
          const AppBanner('当前 PDF 无法提取可翻译文本', tone: AppTone.warning),
        FilledButton(
          onPressed:
              busy ||
                  running ||
                  invalidPdf ||
                  invalidRange ||
                  invalidSelection ||
                  confidentialBlocked ||
                  internalBlocked
              ? null
              : _prepare,
          child: const Text('开始翻译'),
        ),
        if (error != null) AppBanner(error!, tone: AppTone.danger),
        if (task != null)
          AppTaskCard(
            task: task,
            onView: widget.onView,
            onAction: busy
                ? null
                : (action) {
                    unawaited(
                      _action(() async {
                        final updated = await widget.request(
                          'reader/translation_$action',
                          {'task_id': task['id']},
                        );
                        if (mounted) widget.onTask(updated);
                      }),
                    );
                  },
          ),
      ],
    );
  }
}

class AppTaskCard extends StatelessWidget {
  const AppTaskCard({
    super.key,
    required this.task,
    this.onAction,
    required this.onView,
  });
  final JsonMap task;
  final ValueChanged<String>? onAction;
  final VoidCallback onView;

  @override
  Widget build(BuildContext context) {
    final state = jsonText(task['status']);
    final (label, tone) = translationStates[state] ?? ('未知', AppTone.neutral);
    final done = _number(task['completed_segments']),
        total = _number(task['total_segments']);
    final actions = <String, String>{
      if (const {'queued', 'parsing', 'translating'}.contains(state))
        'pause': '暂停',
      if (state == 'paused') 'resume': '继续翻译',
      if (const {
        'queued',
        'parsing',
        'translating',
        'paused',
        'pending_confirmation',
      }.contains(state))
        'cancel': '取消任务',
      if (const {'partial', 'failed', 'cancelled'}.contains(state))
        'retry': '重试失败段落',
    };
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(12),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            AppStatusChip(label, tone: tone),
            const SizedBox(height: 8),
            LinearProgressIndicator(
              value: total == 0 ? 0 : (done / total).clamp(0, 1).toDouble(),
            ),
            Text('$done / $total 段'),
            if (task['error_code'] == 'needs_check')
              const AppBanner('部分请求未收到响应，请在重试前核对服务商费用', tone: AppTone.warning),
            if (jsonText(task['error_message']).isNotEmpty)
              AppBanner(jsonText(task['error_message']), tone: AppTone.warning),
            Wrap(
              children: [
                for (final action in actions.entries)
                  TextButton(
                    onPressed: onAction == null
                        ? null
                        : () => onAction!(action.key),
                    child: Text(action.value),
                  ),
                TextButton(onPressed: onView, child: const Text('查看对照')),
              ],
            ),
          ],
        ),
      ),
    );
  }
}

class ReaderTranslatedView extends StatefulWidget {
  const ReaderTranslatedView({
    super.key,
    required this.view,
    required this.page,
    this.translationOnly = false,
    this.zoom = 1,
    required this.onJump,
    required this.onPageScroll,
    required this.onContinue,
    required this.onReport,
    required this.onNote,
  });
  final JsonMap? view;
  final int page;
  final bool translationOnly;
  final double zoom;
  final void Function(int page, JsonMap? block) onJump;
  final ValueChanged<int> onPageScroll;
  final VoidCallback onContinue;
  final ValueChanged<JsonMap> onReport;
  final void Function(JsonMap segment, bool translated) onNote;

  @override
  State<ReaderTranslatedView> createState() => _ReaderTranslatedViewState();
}

class _ReaderTranslatedViewState extends State<ReaderTranslatedView> {
  bool sync = true;
  final scroll = ScrollController();
  final pageKeys = <int, GlobalKey>{};
  int? _scrolledPage;
  bool _syncingFromSource = false;

  bool _syncUserScroll(ScrollEndNotification notification) {
    if (!sync ||
        _syncingFromSource ||
        !scroll.hasClients ||
        notification.depth != 0) {
      return false;
    }
    var current = pageKeys.keys.firstOrNull;
    for (final entry in pageKeys.entries) {
      final render = entry.value.currentContext?.findRenderObject();
      final viewport = RenderAbstractViewport.maybeOf(render);
      if (render == null || viewport == null) continue;
      if (viewport.getOffsetToReveal(render, 0).offset <= scroll.offset + 24) {
        current = entry.key;
      }
    }
    if (current != null && current != widget.page) {
      final page = current;
      WidgetsBinding.instance.addPostFrameCallback((_) {
        if (!mounted || !sync) return;
        _scrolledPage = page;
        widget.onPageScroll(page);
      });
    }
    return false;
  }

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addPostFrameCallback((_) => _syncPage());
  }

  @override
  void didUpdateWidget(covariant ReaderTranslatedView oldWidget) {
    super.didUpdateWidget(oldWidget);
    if ((sync || widget.translationOnly) &&
        (oldWidget.page != widget.page || oldWidget.view != widget.view) &&
        widget.page != _scrolledPage) {
      WidgetsBinding.instance.addPostFrameCallback((_) => _syncPage());
    }
    _scrolledPage = null;
  }

  void _syncPage() {
    final target = pageKeys[widget.page]?.currentContext;
    if (target == null || !mounted) return;
    _syncingFromSource = true;
    unawaited(
      Scrollable.ensureVisible(
        target,
      ).whenComplete(() => _syncingFromSource = false),
    );
  }

  @override
  void dispose() {
    scroll.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final pairs = (widget.view?['pairs'] as List? ?? const []).cast<JsonMap>();
    final pages = <int, List<JsonMap>>{
      for (final page in (widget.view?['pages'] as List? ?? const []))
        _number((page as JsonMap)['page_index']) + 1: [],
    };
    for (final pair in pairs) {
      final item = (pair['block'] ?? pair['segment']) as JsonMap?;
      if (item != null) {
        (pages[_number(item['page_index']) + 1] ??= []).add(pair);
      }
    }
    return Column(
      children: [
        SwitchListTile(
          dense: true,
          title: const Text('同步滚动'),
          value: sync,
          subtitle: sync && pages.containsKey(widget.page)
              ? Text('按页同步：第 ${widget.page} 页已同步')
              : null,
          onChanged: (value) {
            setState(() => sync = value);
            if (value) _syncPage();
          },
        ),
        Expanded(
          child: pages.isEmpty
              ? Center(
                  child: TextButton(
                    onPressed: widget.onContinue,
                    child: const Text('继续翻译'),
                  ),
                )
              : NotificationListener<ScrollEndNotification>(
                  onNotification: _syncUserScroll,
                  child: SingleChildScrollView(
                    controller: scroll,
                    child: Column(
                      children: [
                        for (final entry in pages.entries)
                          Column(
                            key: pageKeys.putIfAbsent(entry.key, GlobalKey.new),
                            crossAxisAlignment: CrossAxisAlignment.stretch,
                            children: [
                              Padding(
                                padding: const EdgeInsets.all(10),
                                child: Text('第 ${entry.key} 页'),
                              ),
                              for (final pair in entry.value)
                                for (final segment in _segments(pair))
                                  _card(
                                    pair['block'] as JsonMap?,
                                    segment,
                                    entry.key,
                                  ),
                            ],
                          ),
                      ],
                    ),
                  ),
                ),
        ),
      ],
    );
  }

  List<JsonMap?> _segments(JsonMap pair) {
    final segments = (pair['segments'] as List?)?.cast<JsonMap>();
    if (segments != null && segments.isNotEmpty) return segments;
    if (pair['covered_by_merged_segment'] == true) return const [];
    return [pair['segment'] as JsonMap?];
  }

  Widget _card(JsonMap? block, JsonMap? segment, int page) {
    final text = jsonText(segment?['translated_text']);
    final section = jsonText(block?['section_path']);
    return Card(
      child: InkWell(
        onTap: () => widget.onJump(page, block),
        child: Padding(
          padding: const EdgeInsets.all(12),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              if (section.isNotEmpty) Text(section),
              if (text.isEmpty)
                CustomPaint(
                  foregroundPainter: _GapOutline(
                    Theme.of(context).colorScheme.outlineVariant,
                  ),
                  child: Padding(
                    padding: const EdgeInsets.symmetric(horizontal: 8),
                    child: Row(
                      children: [
                        const Expanded(child: Text('未翻译')),
                        TextButton(
                          onPressed: widget.onContinue,
                          child: const Text('继续翻译'),
                        ),
                      ],
                    ),
                  ),
                )
              else ...[
                Wrap(
                  spacing: 6,
                  children: [
                    AppBadge.machineTranslation,
                    AppStatusChip(
                      jsonText(segment?['alignment_type'], 'unmatched'),
                    ),
                    if (segment?['alignment_status'] == 'uncertain')
                      const AppBadge(
                        '需核对',
                        tone: AppTone.warning,
                        icon: Icons.warning_amber,
                      ),
                  ],
                ),
                SelectableText(
                  text,
                  style: TextStyle(fontSize: 15 * widget.zoom, height: 1.7),
                ),
                Text(
                  [
                    segment!['provider'],
                    segment['target_lang'],
                    segment['engine_version'],
                    if (segment['updated_at'] != null) segment['updated_at'],
                    if (segment['is_manual_edited'] == 1 ||
                        segment['is_manual_edited'] == true)
                      '人工编辑',
                  ].join(' · '),
                ),
                Wrap(
                  children: [
                    TextButton(
                      onPressed: () =>
                          Clipboard.setData(ClipboardData(text: text)),
                      child: const Text('复制'),
                    ),
                    TextButton(
                      onPressed: () => widget.onJump(page, block),
                      child: const Text('查看原文'),
                    ),
                    TextButton(
                      onPressed: () => widget.onReport(segment),
                      child: const Text('报告错译'),
                    ),
                    TextButton(
                      onPressed: () => widget.onNote(segment, true),
                      child: const Text('从译文记笔记'),
                    ),
                    TextButton(
                      onPressed: () => widget.onNote(segment, false),
                      child: const Text('从原文记笔记'),
                    ),
                  ],
                ),
              ],
            ],
          ),
        ),
      ),
    );
  }
}

class _GapOutline extends CustomPainter {
  const _GapOutline(this.color);
  final Color color;

  @override
  void paint(Canvas canvas, Size size) {
    final outline = Path()
      ..addRRect(
        RRect.fromRectAndRadius(Offset.zero & size, const Radius.circular(8)),
      );
    final paint = Paint()
      ..color = color
      ..style = PaintingStyle.stroke;
    for (final edge in outline.computeMetrics()) {
      for (double i = 0; i < edge.length; i += 8) {
        canvas.drawPath(
          edge.extractPath(i, (i + 4).clamp(0, edge.length)),
          paint,
        );
      }
    }
  }

  @override
  bool shouldRepaint(_GapOutline oldDelegate) => oldDelegate.color != color;
}
