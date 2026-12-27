import 'app_feedback.dart';
import 'dart:async';

import 'dart:io';
import 'dart:convert';
import 'dart:math' as math;
import 'dart:ui' show AppExitResponse;

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'reader_pdf_overlays.dart';
import 'reader_pdf_viewer.dart';

import 'app.dart';
import 'ai_settings.dart';
import 'models.dart';
import 'markdown_note_view.dart';
export 'markdown_note_view.dart';
import 'reader_draft_store.dart';
import 'reader_translation_pane.dart';
import 'workbench_components.dart';
import 'workbench_widgets.dart' show workbenchForm, InputSpec;

enum _ReaderTool { note, annotation, translation, relation, assistant }

enum _MarkupKind { highlight, underline, squiggly }

enum _AssistantScope { selection, page, document }

enum _AssistantTask { interpretation, terminology, context, research }

class LiteratureReaderPage extends StatefulWidget {
  const LiteratureReaderPage({
    super.key,
    required this.literature,
    required this.activeLiteratureId,
    required this.projectId,
    required this.projects,
    required this.onBack,
    required this.onSelectLiterature,
    required this.onResearchSurface,
    required this.onOpenDocument,
    required this.onSaveReaderState,
    required this.onLoadAnnotations,
    required this.onSaveAnnotation,
    required this.onDeleteAnnotation,
    required this.onLoadNotes,
    required this.onSaveNote,
    required this.onLinkProject,
    this.onAiAssist,
    this.onAiPreview,
    this.onAiSettings,
    required this.onTranslate,
    this.onTranslationSettings,
    this.archivePath,
    this.draftUserId,
    this.allowDraftJournal,
    this.onWorkbench,
    this.onSaveNoteWithSource,
    this.initialPageIndex,
    this.initialPanelWidth,
    this.archiveBadge,
    this.onPanelWidthChanged,
    this.pdfBackend,
  });

  final ReaderPdfBackend? pdfBackend;
  final bool Function()? allowDraftJournal;

  final List<JsonMap> literature;
  final String? activeLiteratureId;
  final String? projectId;
  final List<JsonMap> projects;
  final VoidCallback onBack;
  final ValueChanged<JsonMap> onSelectLiterature;
  final ValueChanged<String> onResearchSurface;
  final Future<JsonMap> Function(String literatureId, String? projectId)
  onOpenDocument;
  final Future<void> Function(
    String literatureId,
    int pageIndex,
    double zoomFactor,
    String readingMode,
    String? sessionId,
    String? projectId,
  )
  onSaveReaderState;
  final Future<List<JsonMap>> Function(String literatureId, String? projectId)
  onLoadAnnotations;
  final Future<void> Function(
    String selectedText,
    String note,
    int pageIndex,
    JsonMap anchor,
    String annotationType,
    String colorHex,
    List<String> tags,
  )
  onSaveAnnotation;
  final Future<void> Function(String annotationId) onDeleteAnnotation;
  final Future<List<JsonMap>> Function(String literatureId, String? projectId)
  onLoadNotes;
  final Future<void> Function(
    String title,
    String note,
    String? selectedText,
    int pageIndex,
    String? noteId,
  )
  onSaveNote;
  final Future<void> Function(String literatureId, String projectId)
  onLinkProject;
  final Future<String> Function(String literatureId, String selectedText)
  onTranslate;
  final Future<JsonMap> Function(
    String scope,
    String task,
    String literatureId,
    String? selectedText,
  )?
  onAiAssist;
  final Future<JsonMap> Function(
    String scope,
    String task,
    String literatureId,
    String? selectedText,
  )?
  onAiPreview;
  final Future<void> Function()? onAiSettings;

  final Future<void> Function()? onTranslationSettings;
  final String? archivePath;
  final String? draftUserId;
  final int? initialPageIndex;
  final double? initialPanelWidth;
  final Widget? archiveBadge;
  final ValueChanged<double>? onPanelWidthChanged;
  final Future<JsonMap> Function(String action, JsonMap params)? onWorkbench;
  final Future<String> Function(
    String literatureId,
    String? projectId,
    JsonMap values,
  )?
  onSaveNoteWithSource;

  @override
  State<LiteratureReaderPage> createState() => _LiteratureReaderPageState();
}

class _LiteratureReaderPageState extends State<LiteratureReaderPage> {
  final _searchController = TextEditingController();
  final _librarySearchFocus = FocusNode();
  final _noteController = TextEditingController();
  final _pdfController = ReaderPdfController();
  Timer? _selectionToolbarTimer;
  bool _libraryExpanded = false;
  bool _outlineExpanded = false;
  String _annotationFilter = 'all', _annotationColor = '';
  String? _activeAnnotation;
  ReaderMarkup? _readerFocus;
  JsonMap? _focusBlock;

  void _highlightReaderFocus(
    int page,
    List<JsonMap> rects, {
    bool normalized = false,
  }) {
    if (page < 1 || page > _pageSizes.length) return;
    final size = _pageSizes[page - 1];
    _readerFocus = rects.isEmpty
        ? null
        : ReaderMarkup(
            page,
            ReaderMarkupKind.highlight,
            rects
                .map(
                  (rect) => ReaderPdfGeometry.focus(
                    _storedRect(rect),
                    size,
                    normalized: normalized,
                  ),
                )
                .toList(),
            AppPalette.of(context).accent,
            .35,
            1,
          );
    _refreshPdfOverlays();
  }

  Rect _storedRect(JsonMap rect) => Rect.fromLTRB(
    jsonDouble(rect['left']),
    jsonDouble(rect['top']),
    jsonDouble(rect['right']),
    jsonDouble(rect['bottom']),
  );

  void _refreshPdfOverlays() {
    _pdfController.overlays.value = [
      for (final entries in _renderedAnnotations.values) ...entries,
      ..._noteMarkers.keys,
      if (_readerFocus case final focus?) focus,
    ];
  }

  Future<void> _shareReaderItem(String type, JsonMap entry) async {
    final project = widget.projectId;
    final request = widget.onWorkbench;
    if (project == null || request == null) return;
    final target = widget.projects
        .where((row) => row['id'] == project)
        .firstOrNull;
    if (!await AppConfirmDialog.show(
          context,
          title: '共享到项目',
          message: '将此记录共享到「${jsonText(target?['name'], project)}」？',
          confirmLabel: '确认共享',
        ) ||
        !mounted) {
      return;
    }
    try {
      await request('reader/set_visibility', {
        'entity_type': type,
        'entity_id': entry['id'],
        'visibility_level': 'L2',
        'project_id': project,
        'confirmed': true,
      });
      await _reloadReaderData();
    } catch (error) {
      if (mounted) {
        ScaffoldMessenger.of(
          context,
        ).showSnackBar(SnackBar(content: Text('$error')));
      }
    }
  }

  void _jumpAnnotation(JsonMap entry) {
    setState(() => _activeAnnotation = jsonText(entry['id']));
    final page = (int.tryParse(jsonText(entry['page_index'])) ?? 0) + 1;
    _jump(page);
    if (entry['anchor_status'] != 'needs_repair') {
      _highlightReaderFocus(page, jsonMaps(entry['normalized_rects']));
    }
  }

  Future<void> _repairEntry(JsonMap entry) async {
    final request = widget.onWorkbench;
    if (request == null) return;
    if (_selectedLines.isEmpty || _selectedText?.trim().isNotEmpty != true) {
      _jumpAnnotation(entry);
      ScaffoldMessenger.of(
        context,
      ).showSnackBar(const SnackBar(content: Text('请在原文重新选中文字，再点击重新定位')));
      return;
    }
    try {
      await request('reader/repair_annotation', {
        'literature_id': widget.activeLiteratureId,
        'annotation_id': entry['id'],
        'page_index': _selectedLines.first.pageNumber - 1,
        'selected_text': _selectedText,
        'anchor': _anchorPayload(_selectedLines),
      });
      await _reloadReaderData();
    } catch (error) {
      if (mounted) {
        ScaffoldMessenger.of(
          context,
        ).showSnackBar(SnackBar(content: Text('$error')));
      }
    }
  }

  Widget _filteredAnnotations() {
    const filters = {
      'all': '全部',
      'highlight': '高亮',
      'underline': '下划线',
      'squiggly': '波浪线',
      'text_box': '文字批注',
      'needs_repair': '待修复',
    };
    final visible = _annotations.reversed.where((row) {
      final kind = jsonText(row['annotation_type']);
      return (_annotationFilter == 'all' ||
              _annotationFilter == kind ||
              (_annotationFilter == 'text_box' && kind == 'text_note') ||
              (_annotationFilter == 'needs_repair' &&
                  row['anchor_status'] == 'needs_repair')) &&
          (_annotationColor.isEmpty ||
              _annotationColor == jsonText(row['color_hex']));
    }).toList();
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Wrap(
          spacing: 4,
          children: [
            for (final filter in filters.entries)
              FilterChip(
                label: Text(filter.value),
                selected: _annotationFilter == filter.key,
                onSelected: (_) =>
                    setState(() => _annotationFilter = filter.key),
              ),
          ],
        ),
        Wrap(
          spacing: 4,
          children: [
            for (final color
                in _annotations
                    .map((row) => jsonText(row['color_hex']))
                    .where((c) => c.isNotEmpty)
                    .toSet())
              FilterChip(
                label: Text(color),
                avatar: CircleAvatar(
                  backgroundColor: _colorFromHex(color, Colors.grey),
                ),
                selected: _annotationColor == color,
                onSelected: (value) =>
                    setState(() => _annotationColor = value ? color : ''),
              ),
          ],
        ),
        if (visible.isEmpty) const _PanelEmpty(text: '暂无符合条件的批注'),
        for (final repair in [true, false])
          for (final entry in visible.where(
            (row) => (row['anchor_status'] == 'needs_repair') == repair,
          ))
            _AnnotationListItem(
              entry: entry,
              deleting: _deletingAnnotationIds.contains(jsonText(entry['id'])),
              active: _activeAnnotation == entry['id'],
              onJump: () => _jumpAnnotation(entry),
              onRepair: repair ? () => _repairEntry(entry) : null,
              onShare: widget.projectId != null && widget.onWorkbench != null
                  ? () => _shareReaderItem('annotation', entry)
                  : null,
              onDelete: () => _deleteAnnotation(entry),
            ),
      ],
    );
  }

  bool _singlePage = false;
  String _viewMode = 'original';
  double _split = .5;
  JsonMap? _structure, _translationTask, _bilingual;
  Timer? _translationPoll;
  bool _polling = false;
  final _pageJump = TextEditingController(text: '1');

  String get _textStatus => jsonText(
    _structure?['text_layer_status'] ?? activeLiterature?['text_layer_status'],
    'unknown',
  );

  int get _effectivePageCount => math.max(
    _pageCount,
    int.tryParse(jsonText(_structure?['page_count'])) ?? 0,
  );

  void _jump(int page, {bool remember = true}) {
    final count = _effectivePageCount;
    if (count == 0) return;
    final target = page.clamp(1, count);
    _pageJump.text = '$target';
    setState(() {
      if (remember && target - 1 != _pageIndex) _pageHistory.add(_pageIndex);
      _pageIndex = target - 1;
    });
    if (_viewMode != 'translation') _pdfController.jumpToPage(target);
    _persistReaderState();
  }

  void _changeZoom(double delta) {
    final zoom = (_zoomFactor + delta).clamp(.5, 3).toDouble();
    if (_viewMode == 'translation') {
      setState(() => _zoomFactor = zoom);
      _persistReaderState();
    } else {
      _pdfController.setZoom(zoom);
    }
  }

  void _toggleOutline() => setState(() {
    _outlineExpanded = !_outlineExpanded;
    if (_outlineExpanded) _libraryExpanded = false;
  });

  Future<void> _inspect(String id, int generation) async {
    final request = widget.onWorkbench;
    if (request == null) return;
    try {
      final structure = await request('reader/structure_inspect', {
        'literature_id': id,
      });
      if (!mounted || generation != _documentGeneration) return;
      setState(() => _structure = structure);
      await _refreshTranslation();
    } catch (_) {
      // The PDF viewer independently handles file-load errors.
    }
  }

  Future<void> _refreshTranslation({bool poll = false}) async {
    final request = widget.onWorkbench;
    final id = widget.activeLiteratureId;
    if (request == null || id == null || _polling) return;
    final generation = _documentGeneration;
    final currentTask = _translationTask?['id'];
    _polling = true;
    try {
      if (poll && currentTask != null) {
        final status = await request('reader/translation_status', {
          'task_id': currentTask,
        });
        if (!mounted ||
            generation != _documentGeneration ||
            currentTask != _translationTask?['id']) {
          return;
        }
        final shown = _bilingual?['task'] as JsonMap?;
        if (shown?['id'] == currentTask &&
            const [
              'status',
              'completed_segments',
              'failed_segments',
              'updated_at',
            ].every((key) => status[key] == shown?[key])) {
          return;
        }
      }
      final view = await request('reader/translation_view', {
        'literature_id': id,
        if (currentTask != null) 'task_id': currentTask,
      });
      if (!mounted ||
          generation != _documentGeneration ||
          currentTask != _translationTask?['id']) {
        return;
      }
      setState(() {
        _bilingual = view;
        _translationTask = view['task'] as JsonMap?;
      });
      if (_translationTask != null) _ensureTranslationPoll();
    } catch (_) {
      // The translation panel surfaces user-initiated action failures.
    } finally {
      _polling = false;
    }
  }

  void _trackTask(JsonMap task) {
    setState(() => _translationTask = task);
    _ensureTranslationPoll();
    unawaited(_refreshTranslation());
  }

  void _ensureTranslationPoll() {
    _translationPoll ??= Timer.periodic(const Duration(seconds: 1), (_) {
      if (const {
            'queued',
            'parsing',
            'translating',
          }.contains(_translationTask?['status']) ||
          jsonDouble(_bilingual?['in_flight_segments']) > 0) {
        unawaited(_refreshTranslation(poll: true));
      }
    });
  }

  Iterable<Widget> _outlineNodes(
    List<ReaderOutlineNode> nodes, [
    int depth = 0,
  ]) sync* {
    for (final node in nodes) {
      final page = node.pageNumber;
      yield ListTile(
        dense: true,
        contentPadding: EdgeInsets.only(
          left: 12 + math.min(depth, 6) * 12,
          right: 8,
        ),
        selected: page == _pageIndex + 1,
        title: Text(node.title),
        onTap: page == null ? null : () => _jump(page),
      );
      yield* _outlineNodes(node.children, depth + 1);
    }
  }

  Widget _outline() {
    final headings = (_structure?['blocks'] as List? ?? const [])
        .cast<JsonMap>()
        .where((block) => block['block_type'] == 'heading')
        .toList();
    int? current;
    for (var i = 0; i < headings.length; i++) {
      if ((headings[i]['page_index'] as int? ?? 0) <= _pageIndex) current = i;
    }
    return SizedBox(
      width: 200,
      child: ListView(
        children: [
          const ListTile(title: Text('目录')),
          if (headings.isEmpty)
            ListenableBuilder(
              listenable: _pdfController,
              builder: (context, _) {
                final outline = _pdfController.outline;
                if (outline.isEmpty) {
                  return ListTile(
                    title: Text(
                      '暂无目录或 PDF 书签',
                      style: TextStyle(
                        color: Theme.of(context).colorScheme.onSurfaceVariant,
                      ),
                    ),
                  );
                }
                return Column(children: _outlineNodes(outline).toList());
              },
            ),
          for (var i = 0; i < headings.length; i++)
            ListTile(
              dense: true,
              selected: current == i,
              title: Text(jsonText(headings[i]['source_text'])),
              onTap: () => _jump((headings[i]['page_index'] as int? ?? 0) + 1),
            ),
        ],
      ),
    );
  }

  Future<void> _reportTranslation(JsonMap segment) async {
    final values = await workbenchForm(context, '报告错译', [
      const InputSpec('reason_type', '原因', value: '错译'),
      const InputSpec('comment_text', '说明', required: false),
    ]);
    if (values == null || !mounted) return;
    try {
      await widget.onWorkbench?.call('reader/translation_report', {
        ...values,
        'segment_id': segment['id'],
      });
      if (mounted) {
        ScaffoldMessenger.of(
          context,
        ).showSnackBar(const SnackBar(content: Text('已保存错译报告')));
      }
    } catch (error) {
      if (mounted) {
        ScaffoldMessenger.of(
          context,
        ).showSnackBar(SnackBar(content: Text('$error')));
      }
    }
  }

  Future<void> _translationNote(JsonMap segment, bool translated) async {
    final save = widget.onSaveNoteWithSource;
    final id = widget.activeLiteratureId;
    if (save == null || id == null) return;
    final quote = jsonText(
      segment[translated ? 'translated_text' : 'source_text'],
    );
    final values =
        await workbenchForm(context, translated ? '从译文记笔记' : '从原文记笔记', [
          const InputSpec('title', '标题', value: '阅读笔记'),
          InputSpec('markdown_text', '笔记', value: quote),
        ]);
    if (values == null || !mounted || widget.activeLiteratureId != id) return;
    try {
      await save(id, widget.projectId, {
        ...values,
        'source_type': translated ? 'translation' : 'original',
        'source': {
          'page_index': segment['page_index'],
          'translation_segment_id': segment['id'],
        },
      });
      if (mounted) await _reloadReaderData();
    } catch (error) {
      if (mounted) {
        ScaffoldMessenger.of(
          context,
        ).showSnackBar(SnackBar(content: Text('$error')));
      }
    }
  }

  void _highlightStructureBlock() {
    final block = _focusBlock;
    if (block == null) return;
    final page = (block['page_index'] as int? ?? 0) + 1;
    try {
      _highlightReaderFocus(
        page,
        jsonMaps(jsonDecode(jsonText(block['normalized_rects_json'], '[]'))),
        normalized: true,
      );
    } on FormatException {
      // The source page remains available when geometry could not be parsed.
    }
  }

  Widget _readerViews(Widget original) {
    final translated = ReaderTranslatedView(
      view: _bilingual,
      translationOnly: _viewMode == 'translation',
      zoom: _viewMode == 'translation' ? _zoomFactor : 1,
      page: _pageIndex + 1,
      onPageScroll: (page) {
        if ((_viewMode == 'split' || _viewMode == 'translation') &&
            page != _pageIndex + 1) {
          _jump(page);
        }
      },
      onJump: (page, block) {
        if (_viewMode == 'translation') setState(() => _viewMode = 'split');
        _jump(page);
        _focusBlock = block;
        _highlightStructureBlock();
      },
      onContinue: () => setState(() => _activeTool = _ReaderTool.translation),
      onReport: _reportTranslation,
      onNote: _translationNote,
    );
    if (_viewMode == 'original') return original;
    if (_viewMode == 'translation') return translated;
    if (MediaQuery.sizeOf(context).width < 1120) {
      return Column(
        key: const Key('reader-stacked'),
        children: [
          Expanded(child: original),
          const Divider(height: 1),
          Expanded(child: translated),
        ],
      );
    }
    return LayoutBuilder(
      builder: (context, constraints) => Row(
        key: const Key('reader-split'),
        children: [
          SizedBox(width: (constraints.maxWidth - 8) * _split, child: original),
          MouseRegion(
            cursor: SystemMouseCursors.resizeColumn,
            child: GestureDetector(
              behavior: HitTestBehavior.opaque,
              onHorizontalDragUpdate: (event) => setState(() {
                _split = (_split + event.delta.dx / constraints.maxWidth).clamp(
                  .3,
                  .7,
                );
              }),
              child: Container(
                width: 8,
                color: AppPalette.of(context).surfaceAlt,
              ),
            ),
          ),
          Expanded(child: translated),
        ],
      ),
    );
  }

  _ReaderTool? _activeTool;
  String _filter = 'all';
  String _query = '';
  String? _selectedText;
  Rect? _selectionRegion;
  List<ReaderTextLine> _selectedLines = <ReaderTextLine>[];
  bool _selectionToolbarVisible = false;
  Color _highlightColor = const Color(0xFFF2C94C);
  Color _underlineColor = const Color(0xFF4F7FFF);
  Color _squigglyColor = const Color(0xFFE66B77);
  double _highlightOpacity = .8;
  double _underlineThickness = 2;
  double _squigglyThickness = 2;
  _MarkupKind _annotationSettingsKind = _MarkupKind.highlight;
  _AssistantScope _assistantScope = _AssistantScope.selection;
  final _assistantPrompt = TextEditingController();
  final Map<String, List<({String prompt, String reply})>> _conversations = {};
  bool _assistantFloating = false;
  Offset _assistantOffset = const Offset(80, 24);
  Size _assistantSize = const Size(430, 500);
  bool get _floatingAssistant =>
      _assistantFloating && _activeTool == _ReaderTool.assistant;
  static const _assistantPresets = [
    (_AssistantTask.interpretation, '内容解读', '解释核心观点与句间逻辑'),
    (_AssistantTask.terminology, '术语解释', '说明专业概念及常见用法'),
    (_AssistantTask.context, '上下文关联', '联系当前页面与全文脉络'),
    (_AssistantTask.research, '研究启示', '提炼可延伸的研究切入点'),
  ];
  _AssistantTask _assistantTask = _AssistantTask.interpretation;
  int _pageIndex = 0;
  int _pageCount = 0;
  double _zoomFactor = 1;
  String _readingMode = 'fit_width';
  bool _fittingPage = false;
  bool _changingFit = false;
  String? _sessionId;
  String? _documentPath;
  String? _documentError;
  bool _documentLoading = false;
  bool _saving = false;
  String _savedNoteText = '';
  ReaderDraftStore? _draftStore;
  AppLifecycleListener? _lifecycle;
  Timer? _draftTimer;
  String? _draftLiteratureId;
  String? _draftProjectId;
  String _draftKey = 'new';
  String _draftStatus = '草稿就绪';
  bool _restoringDraft = false;
  bool _draftReady = false;
  int _documentGeneration = 0;
  JsonMap _document = {};
  JsonMap? _noteSource;
  final List<int> _pageHistory = [];
  late double _preferredPanelWidth = widget.initialPanelWidth ?? 390;
  double get _maxPanelWidth =>
      math.min(720, MediaQuery.sizeOf(context).width * .6);
  double get _panelWidth =>
      _preferredPanelWidth.clamp(math.min(320, _maxPanelWidth), _maxPanelWidth);

  JsonMap _draftPayload() => {
    'text': _noteController.text,
    'saved_text': _savedNoteText,
    'note_id': _activeNoteId,
    'title': _activeNoteTitle,
    'selected_text': _selectedText,
    'page_index': _pageIndex,
    'source': _noteSource,
  };

  bool get _canJournalDraft => widget.allowDraftJournal?.call() ?? true;

  void _journalDraft() {
    if (!_canJournalDraft) return;
    if (!_draftReady ||
        _restoringDraft ||
        _draftLiteratureId == null ||
        _draftStore == null) {
      return;
    }
    _draftStore!.save(
      _draftLiteratureId!,
      _draftProjectId,
      _draftKey,
      _draftPayload(),
    );
    _draftStore!.save(_draftLiteratureId!, _draftProjectId, '_active', {
      'key': _draftKey,
    });
  }

  void _draftChanged() {
    if (_restoringDraft || !_draftReady) return;
    try {
      _journalDraft();
      if (mounted) {
        setState(
          () => _draftStatus = _draftStore == null || !_canJournalDraft
              ? '等待保存草稿'
              : '草稿已保存在本机',
        );
      }
    } catch (error) {
      if (mounted) setState(() => _draftStatus = '本地草稿保存失败：$error');
    }
    _draftTimer?.cancel();
    _draftTimer = Timer(
      const Duration(milliseconds: 600),
      () => unawaited(_flushDraft()),
    );
  }

  Future<bool> _flushDraft() async {
    _draftTimer?.cancel();
    if (!_draftReady || _draftLiteratureId == null || _restoringDraft) {
      return true;
    }
    final id = _draftLiteratureId!;
    final project = _draftProjectId;
    final key = _draftKey;
    final payload = _draftPayload();
    try {
      _journalDraft();
      JsonMap? result;
      if (widget.onWorkbench != null) {
        result = await widget.onWorkbench!('reader/draft', {
          'literature_id': id,
          'project_id': project,
          'note_id': _activeNoteId,
          'payload': payload,
        });
      }
      if (mounted &&
          id == _draftLiteratureId &&
          key == _draftKey &&
          payload['text'] == _noteController.text) {
        setState(() {
          _draftStatus = result?['persisted'] == false ? '私密草稿仅保留在当前会话' : '已同步';
        });
      }
      return true;
    } catch (error) {
      if (mounted) setState(() => _draftStatus = '草稿未同步：$error');
      return false;
    }
  }

  Future<void> _restoreDraft({String? key}) async {
    if (_draftLiteratureId == null) return;
    final id = _draftLiteratureId!;
    final project = _draftProjectId;
    final active = _canJournalDraft
        ? _draftStore?.read(id, project, '_active')
        : null;
    _draftKey = key ?? jsonText(jsonMap(active?['payload'])['key'], 'new');
    JsonMap? payload;
    final local = _canJournalDraft
        ? _draftStore?.read(id, project, _draftKey)
        : null;
    if (local != null) payload = jsonMap(local['payload']);
    if (payload == null && widget.onWorkbench != null) {
      final result = await widget.onWorkbench!('reader/draft', {
        'literature_id': id,
        'project_id': project,
        'note_id': _draftKey == 'new' || _draftKey.startsWith('new-')
            ? null
            : _draftKey,
      });
      if (result['payload'] != null) payload = jsonMap(result['payload']);
    }
    if (!mounted || id != _draftLiteratureId || project != _draftProjectId) {
      return;
    }
    _draftReady = true;
    if (payload == null) return;
    _restoringDraft = true;
    setState(() {
      _noteController.text = jsonText(payload!['text']);
      _savedNoteText = jsonText(payload['saved_text']);
      _activeNoteId = payload['note_id'] as String?;
      _activeNoteTitle = jsonText(payload['title'], '阅读笔记');
      _selectedText = payload['selected_text'] as String?;
      _noteSource = payload['source'] == null
          ? null
          : jsonMap(payload['source']);
      if (_noteController.text.isNotEmpty) _activeTool = _ReaderTool.note;
      _draftStatus = '已恢复草稿';
    });
    _restoringDraft = false;
  }

  Future<void> _leaveReader(VoidCallback leave) async {
    if (_saving) return;
    if (_draftStore != null && await _flushDraft()) {
      if (mounted) leave();
      return;
    }
    if (!mounted) return;
    if (_noteController.text != _savedNoteText) {
      final choice = await showDialog<String>(
        context: context,
        builder: (c) => AlertDialog(
          title: const Text('还有未保存的笔记'),
          content: const Text('离开阅读器前，请保存笔记或确认放弃本次修改。'),
          actions: [
            TextButton(
              onPressed: () => Navigator.pop(c),
              child: const Text('继续编辑'),
            ),
            TextButton(
              onPressed: () => Navigator.pop(c, 'discard'),
              child: const Text('放弃修改'),
            ),
            FilledButton(
              onPressed: () => Navigator.pop(c, 'save'),
              child: const Text('保存并离开'),
            ),
          ],
        ),
      );
      if (!mounted || choice == null) return;
      if (choice == 'save') {
        await _saveNote();
        if (!mounted || _noteController.text != _savedNoteText) return;
      }
    }
    if (mounted) leave();
  }

  bool _translationLoading = false;
  String _translation = '';
  String _translationSource = '';
  int _translationRequestId = 0;
  String? _activeNoteId;
  List<JsonMap> _annotations = <JsonMap>[];
  List<JsonMap> _notes = <JsonMap>[];
  final Map<String, List<ReaderOverlay>> _renderedAnnotations = {};
  String _activeNoteTitle = '阅读笔记';
  final Set<String> _deletingAnnotationIds = <String>{};
  Set<String> _linkedProjectIds = <String>{};

  JsonMap? get activeLiterature {
    for (final item in widget.literature) {
      if (jsonText(item['id']) == widget.activeLiteratureId) return item;
    }
    return widget.literature.isEmpty ? null : widget.literature.first;
  }

  List<JsonMap> get filteredLiterature {
    final query = _query.trim().toLowerCase();
    return widget.literature.where((item) {
      final status = jsonText(
        item['reading_state_code'],
        jsonText(item['read_status']),
      );
      final statusOk =
          _filter == 'all' ||
          (_filter == 'queued' && (status == 'queued' || status == 'inbox')) ||
          (_filter == 'reading' && status == 'reading') ||
          (_filter == 'read' && status == 'read');
      final haystack =
          '${recordTitle(item)} ${jsonText(item['authors'])} ${jsonText(item['keywords'])}'
              .toLowerCase();
      return statusOk && (query.isEmpty || haystack.contains(query));
    }).toList();
  }

  @override
  void initState() {
    super.initState();
    if (widget.archivePath?.isNotEmpty == true) {
      _draftStore = ReaderDraftStore(
        widget.archivePath!,
        userId: widget.draftUserId,
      );
    }
    _noteController.addListener(_draftChanged);
    _lifecycle = AppLifecycleListener(
      onExitRequested: () async =>
          await _flushDraft() ? AppExitResponse.exit : AppExitResponse.cancel,
    );
    WidgetsBinding.instance.addPostFrameCallback((_) => _openCurrent());
  }

  @override
  void didUpdateWidget(covariant LiteratureReaderPage oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (oldWidget.activeLiteratureId != widget.activeLiteratureId ||
        oldWidget.projectId != widget.projectId) {
      unawaited(_openCurrent());
    }
  }

  @override
  void dispose() {
    _assistantPrompt.dispose();
    try {
      if (_canJournalDraft) _journalDraft();
    } catch (_) {
      /* The visible save status already reports disk failures. */
    }
    _draftTimer?.cancel();
    _noteController.removeListener(_draftChanged);
    _lifecycle?.dispose();
    _persistReaderState();
    _selectionToolbarTimer?.cancel();
    _searchController.dispose();
    _translationPoll?.cancel();
    _pageJump.dispose();
    _librarySearchFocus.dispose();
    _noteController.dispose();
    _pdfController.dispose();
    super.dispose();
  }

  Future<void> _openCurrent() async {
    final generation = ++_documentGeneration;
    if (_draftLiteratureId != null && !await _flushDraft()) return;
    if (!mounted || generation != _documentGeneration) return;
    final item = activeLiterature;
    final literatureId = jsonText(item?['id']);
    if (literatureId.isEmpty) return;
    _draftReady = false;
    _document = {};
    _draftLiteratureId = literatureId;
    _draftProjectId = widget.projectId;
    _restoringDraft = true;
    setState(() {
      _noteSource = null;
      _structure = null;
      _translationTask = null;
      _bilingual = null;
      _viewMode = 'original';
      _pageHistory.clear();
      _pageSizes = [];
      _readerFocus = null;
      _focusBlock = null;
      _activeAnnotation = null;
      _noteMarkers.clear();
      _documentLoading = true;
      _documentError = null;
      _documentPath = null;
      _selectedText = null;
      _selectionRegion = null;
      _selectedLines = <ReaderTextLine>[];
      _selectionToolbarVisible = false;
      _activeTool = null;
      _activeNoteId = null;
      _noteController.clear();
      _savedNoteText = '';
      _annotations = const [];
      _notes = const [];
      _renderedAnnotations.clear();
      _refreshPdfOverlays();
      _activeNoteTitle = '阅读笔记';
      _translation = '';
      _translationSource = '';
      _translationRequestId++;
      _translationLoading = false;
      _pageCount = 0;
    });
    _restoringDraft = false;
    unawaited(_inspect(literatureId, generation));
    try {
      final state = await widget.onOpenDocument(literatureId, widget.projectId);
      final annotations = await widget.onLoadAnnotations(
        literatureId,
        widget.projectId,
      );
      final notes = await widget.onLoadNotes(literatureId, widget.projectId);
      if (!mounted || generation != _documentGeneration) return;
      setState(() {
        _document = state;
        _documentPath = jsonText(state['path']);
        _sessionId = jsonText(state['session_id']);
        _pageIndex =
            widget.initialPageIndex ??
            int.tryParse(jsonText(state['page_index'])) ??
            0;
        _zoomFactor = jsonDouble(
          state['zoom_factor'],
          1,
        ).clamp(.5, 3).toDouble();
        final mode = jsonText(state['reading_mode'], 'fit_width');
        _singlePage =
            mode.endsWith(':single') ||
            mode == 'fit_page' ||
            mode == 'custom_page';
        _readingMode = mode.split(':').first;
        _pageJump.text = '${_pageIndex + 1}';
        _fittingPage =
            _readingMode == 'fit_page' || _readingMode == 'custom_page';
        _annotations = annotations;
        _notes = notes;
        _linkedProjectIds = jsonText(
          activeLiterature?['project_ids'],
        ).split(',').where((value) => value.isNotEmpty).toSet();
        _documentLoading = false;
      });
      await _restoreDraft();
      WidgetsBinding.instance.addPostFrameCallback((_) {
        if (mounted && generation == _documentGeneration) {
          _applyPersistedAnnotations();
        }
      });
    } catch (error) {
      if (!mounted || generation != _documentGeneration) return;
      setState(() {
        _documentLoading = false;
        _documentError = error.toString();
      });
      await _restoreDraft();
    }
  }

  Future<void> _reloadReaderData() async {
    final literatureId = jsonText(activeLiterature?['id']);
    if (literatureId.isEmpty) return;
    final generation = _documentGeneration;
    final annotations = await widget.onLoadAnnotations(
      literatureId,
      widget.projectId,
    );
    final notes = await widget.onLoadNotes(literatureId, widget.projectId);
    if (mounted && generation == _documentGeneration) {
      setState(() {
        _annotations = annotations;
        _notes = notes;
      });
      _applyPersistedAnnotations();
      _syncNoteMarkers();
    }
  }

  void _persistReaderState() {
    final literatureId = _draftLiteratureId ?? '';
    if (literatureId.isEmpty || _documentPath == null) return;
    unawaited(
      widget.onSaveReaderState(
        literatureId,
        _pageIndex,
        _zoomFactor,
        _singlePage ? '$_readingMode:single' : '$_readingMode:continuous',
        _sessionId,
        widget.projectId,
      ),
    );
  }

  void _setPageFit(bool fitPage) {
    final page = _viewMode != 'translation' && _pdfController.pageNumber > 0
        ? _pdfController.pageNumber
        : _pageIndex + 1;
    _selectionToolbarTimer?.cancel();
    setState(() {
      _changingFit = _viewMode != 'translation';
      _fittingPage = fitPage;
      _singlePage = fitPage;
      _readingMode = fitPage ? 'fit_page' : 'fit_width';
      _zoomFactor = 1;
      _selectionToolbarVisible = false;
    });
    if (_viewMode == 'translation') {
      _persistReaderState();
      return;
    }
    _pdfController.clearSelection();
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (!mounted || _viewMode == 'translation') {
        _changingFit = false;
        return;
      }
      _pdfController.setZoom(1);
      _pdfController.jumpToPage(page);
      _changingFit = false;
      _persistReaderState();
    });
  }

  void _selectLiterature(JsonMap item) {
    _persistReaderState();
    unawaited(_leaveReader(() => widget.onSelectLiterature(item)));
  }

  void _handleSelection(
    String? text,
    Rect? region,
    List<ReaderTextLine> lines,
  ) {
    _selectionToolbarTimer?.cancel();
    final value = text?.trim();
    if (value == null || value.isEmpty || region == null) {
      final preserveForOpenTool =
          _selectedText != null &&
          (_activeTool == _ReaderTool.note ||
              _activeTool == _ReaderTool.translation ||
              _activeTool == _ReaderTool.assistant);
      setState(() {
        _selectionRegion = null;
        _selectionToolbarVisible = false;
        if (!preserveForOpenTool) {
          _selectedText = null;
          _selectedLines = <ReaderTextLine>[];
        }
      });
      return;
    }
    setState(() {
      _selectedText = value;
      _selectionRegion = region;
      _selectedLines = lines;
      _selectionToolbarVisible = false;
    });
    _selectionToolbarTimer = Timer(const Duration(milliseconds: 90), () {
      if (!mounted || _selectedText != value) return;
      setState(() {
        _selectionToolbarVisible = true;
      });
    });
  }

  Future<void> _copySelection() async {
    final selected = _selectedText;
    if (selected == null || selected.isEmpty) return;
    await Clipboard.setData(ClipboardData(text: selected));
    if (!mounted) return;
    showAppToast(context, '已复制选中文字');
  }

  Future<void> _applyMarkup(_MarkupKind kind) async {
    if (_saving) return;
    final selected = _selectedText;
    final selectedLines = List<ReaderTextLine>.of(_selectedLines);
    if (selected == null || selected.isEmpty || selectedLines.isEmpty) {
      showAppToast(context, '未能获取选区位置，请重新选择文字后添加批注。', isError: true);
      return;
    }
    final color = _markupColor(kind);
    final opacity = kind == _MarkupKind.highlight ? _highlightOpacity : 1.0;
    final thickness = switch (kind) {
      _MarkupKind.highlight => 1.0,
      _MarkupKind.underline => _underlineThickness,
      _MarkupKind.squiggly => _squigglyThickness,
    };
    setState(() => _saving = true);
    try {
      await widget.onSaveAnnotation(
        selected,
        '',
        selectedLines.first.pageNumber - 1,
        _anchorPayload(selectedLines),
        kind.name,
        _colorHex(color),
        <String>[
          'style:opacity:${opacity.toStringAsFixed(2)}',
          'style:thickness:${thickness.toStringAsFixed(1)}',
        ],
      );
      await _reloadReaderData();
      if (mounted) {
        setState(() {
          _selectedText = null;
          _selectionRegion = null;
          _selectedLines = <ReaderTextLine>[];
          _selectionToolbarVisible = false;
        });
        _pdfController.clearSelection();
      }
    } catch (error) {
      if (mounted) {
        showAppToast(context, '批注保存失败：$error', isError: true);
      }
    } finally {
      if (mounted) setState(() => _saving = false);
    }
  }

  Future<void> _saveNote() async {
    if (_saving || _noteController.text.trim().isEmpty) return;
    setState(() => _saving = true);
    try {
      final text = _noteController.text;
      final source =
          _noteSource ??
          <String, dynamic>{
            'file_id': _document['file_id'],
            'file_checksum': _document['file_checksum'],
            'page_index': _pageIndex,
            'quote': _selectedText,
            'anchor': _anchorPayload(),
          };
      final id = widget.onSaveNoteWithSource == null
          ? null
          : await widget.onSaveNoteWithSource!(
              _draftLiteratureId!,
              _draftProjectId,
              {
                'title': _activeNoteTitle,
                'markdown_text': text,
                'note_id': _activeNoteId,
                'note_type': 'excerpt',
                'source': source,
              },
            );
      if (widget.onSaveNoteWithSource == null) {
        await widget.onSaveNote(
          _activeNoteTitle,
          text,
          _selectedText,
          _pageIndex,
          _activeNoteId,
        );
      }
      await _reloadReaderData();
      if (mounted) {
        setState(() {
          _savedNoteText = text;
          _activeNoteId = id ?? _activeNoteId;
          if (_activeNoteId != null) {
            if (_canJournalDraft) {
              _draftStore?.save(
                _draftLiteratureId!,
                _draftProjectId,
                _draftKey,
                _draftPayload(),
              );
            }
            _draftKey = _activeNoteId!;
          }
          _noteSource = source;
          _draftStatus = '笔记已保存，可继续编辑';
        });
        await _flushDraft();
      }
    } catch (error) {
      if (mounted) {
        showAppToast(context, '保存笔记失败：$error', isError: true);
      }
    } finally {
      if (mounted) setState(() => _saving = false);
    }
  }

  Future<void> _openNote(JsonMap note) async {
    if (_saving || !await _flushDraft() || !mounted) return;
    _restoringDraft = true;
    final body = jsonText(note['markdown_text']);
    final plain = jsonText(note['plain_text']);
    final suffix = '\n\n$body';
    final quote = plain.endsWith(suffix)
        ? plain.substring(0, plain.length - suffix.length).trim()
        : '';
    setState(() {
      _activeTool = _ReaderTool.note;
      _activeNoteId = jsonText(note['id']);
      _draftKey = _activeNoteId!;
      _noteSource = note['source'] == null ? null : jsonMap(note['source']);
      _activeNoteTitle = jsonText(note['title'], '阅读笔记');
      _noteController.text = jsonText(note['markdown_text']);
      _savedNoteText = _noteController.text;
      _noteController.selection = TextSelection.collapsed(
        offset: _noteController.text.length,
      );
      _selectedText =
          _noteSource?['quote'] as String? ?? (quote.isEmpty ? null : quote);
      _selectionRegion = null;
      _selectedLines = <ReaderTextLine>[];
      _selectionToolbarVisible = false;
    });
    _restoringDraft = false;
    await _restoreDraft(key: _draftKey);
    _pdfController.clearSelection();
  }

  Future<void> _startNewNote() async {
    if (_saving || !await _flushDraft() || !mounted) return;
    _restoringDraft = true;
    setState(() {
      _activeNoteId = null;
      _noteSource = null;
      _draftKey = 'new-${DateTime.now().microsecondsSinceEpoch}';
      _activeNoteTitle = '阅读笔记';
      _noteController.clear();
      _savedNoteText = '';
      _selectedText = null;
      _selectionRegion = null;
      _selectedLines = <ReaderTextLine>[];
      _selectionToolbarVisible = false;
    });
    _restoringDraft = false;
    _journalDraft();
    _pdfController.clearSelection();
  }

  void _removeAnnotationFromView(String annotationId) {
    _renderedAnnotations.remove(annotationId);
    _refreshPdfOverlays();
    setState(() {
      _annotations.removeWhere(
        (entry) => jsonText(entry['id']) == annotationId,
      );
    });
  }

  Future<void> _deleteAnnotation(JsonMap annotation) async {
    final annotationId = jsonText(annotation['id']);
    if (annotationId.isEmpty || _deletingAnnotationIds.contains(annotationId)) {
      return;
    }
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (dialogContext) => AlertDialog(
        title: const Text('删除批注'),
        content: const Text('删除后，该批注及 PDF 中对应标记将一并移除。'),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(dialogContext, false),
            child: const Text('取消'),
          ),
          FilledButton(
            onPressed: () => Navigator.pop(dialogContext, true),
            style: FilledButton.styleFrom(
              backgroundColor: AppPalette.of(context).danger,
            ),
            child: const Text('删除'),
          ),
        ],
      ),
    );
    if (confirmed != true || !mounted) return;
    setState(() => _deletingAnnotationIds.add(annotationId));
    try {
      await widget.onDeleteAnnotation(annotationId);
      if (!mounted) return;
      _removeAnnotationFromView(annotationId);
    } catch (error) {
      if (mounted) {
        showAppToast(context, '删除批注失败：$error', isError: true);
      }
    } finally {
      if (mounted) {
        setState(() => _deletingAnnotationIds.remove(annotationId));
      }
    }
  }

  JsonMap _anchorPayload([List<ReaderTextLine>? lines]) {
    final selectedLines = lines ?? _selectedLines;
    return {
      'anchor_status': 'active',
      if (selectedLines.isNotEmpty)
        'normalized_rects': [
          ...selectedLines.map(
            (line) => {
              'left': line.bounds.left,
              'top': line.bounds.top,
              'right': line.bounds.right,
              'bottom': line.bounds.bottom,
              'page_number': line.pageNumber,
            },
          ),
        ],
    };
  }

  bool _placingTextBox = false;
  bool _textBoxDialogOpen = false;

  void _placeTextBox(int page, Offset position, Offset screenPosition) {
    if (_placingTextBox) {
      unawaited(_editTextBox(page, position, screenPosition: screenPosition));
    }
  }

  Future<void> _editTextBox(
    int page,
    Offset position, {
    ReaderTextBox? existing,
    JsonMap? entry,
    Offset? screenPosition,
  }) async {
    if (_textBoxDialogOpen || page < 1 || page > _pageSizes.length) {
      return;
    }
    final size = _pageSizes[page - 1];
    final generation = _documentGeneration;
    final text = TextEditingController(text: existing?.text);
    var fontSize = existing?.fontSize.toInt() ?? 13;
    if (![11, 13, 15, 18].contains(fontSize)) fontSize = 13;
    var foreground = existing?.textColor ?? const Color(0xFF202536);
    if (!const [
      Color(0xFF202536),
      Color(0xFFAD2530),
      Color(0xFF1745A4),
      Color(0xFF216845),
      Color(0xFF6E398B),
    ].contains(foreground)) {
      foreground = const Color(0xFF202536);
    }
    var background = existing?.backgroundColor ?? Colors.transparent;
    if (!const [
      Colors.transparent,
      Color(0xFFFFF8D6),
      Color(0xFFE2F1FF),
      Color(0xFFF4E8FF),
      Colors.white,
    ].contains(background)) {
      background = Colors.transparent;
    }
    var bold = existing?.isBold ?? false;
    _textBoxDialogOpen = true;
    try {
      final action = await showDialog<String>(
        context: context,
        builder: (dialogContext) => StatefulBuilder(
          builder: (context, update) => AlertDialog(
            alignment: screenPosition == null
                ? null
                : Alignment(
                    (2 * screenPosition.dx / MediaQuery.sizeOf(context).width -
                            1)
                        .clamp(-.85, .85),
                    (2 * screenPosition.dy / MediaQuery.sizeOf(context).height -
                            1)
                        .clamp(-.85, .85),
                  ),
            title: const Text('文字批注'),
            content: SizedBox(
              width: 340,
              child: SingleChildScrollView(
                child: Column(
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    TextField(controller: text, autofocus: true, maxLines: 4),
                    DropdownButtonFormField<int>(
                      initialValue: fontSize,
                      decoration: const InputDecoration(labelText: '字号'),
                      items: [
                        for (final value in [11, 13, 15, 18])
                          DropdownMenuItem(value: value, child: Text('$value')),
                      ],
                      onChanged: (value) => update(() => fontSize = value!),
                    ),
                    DropdownButtonFormField<Color>(
                      initialValue: foreground,
                      decoration: const InputDecoration(labelText: '文字颜色'),
                      items: [
                        for (final (color, label) in const [
                          (Color(0xFF202536), '黑色'),
                          (Color(0xFFAD2530), '红色'),
                          (Color(0xFF1745A4), '蓝色'),
                          (Color(0xFF216845), '绿色'),
                          (Color(0xFF6E398B), '紫色'),
                        ])
                          DropdownMenuItem(
                            value: color,
                            child: Text(label, style: TextStyle(color: color)),
                          ),
                      ],
                      onChanged: (value) => update(() => foreground = value!),
                    ),
                    DropdownButtonFormField<Color>(
                      initialValue: background,
                      decoration: const InputDecoration(labelText: '背景底色'),
                      items: [
                        for (final (color, label) in const [
                          (Colors.transparent, '无底色'),
                          (Color(0xFFFFF8D6), '暖黄便签'),
                          (Color(0xFFE2F1FF), '浅蓝'),
                          (Color(0xFFF4E8FF), '淡紫'),
                          (Colors.white, '白底边框'),
                        ])
                          DropdownMenuItem(value: color, child: Text(label)),
                      ],
                      onChanged: (value) => update(() => background = value!),
                    ),
                    SwitchListTile(
                      title: const Text('加粗'),
                      value: bold,
                      onChanged: (value) => update(() => bold = value),
                    ),
                  ],
                ),
              ),
            ),
            actions: [
              TextButton(
                onPressed: () => Navigator.pop(dialogContext),
                child: const Text('取消'),
              ),
              if (entry != null)
                TextButton(
                  onPressed: () => Navigator.pop(dialogContext, 'delete'),
                  child: const Text('删除'),
                ),
              FilledButton(
                onPressed: () => Navigator.pop(dialogContext, 'save'),
                child: Text(existing == null ? '添加' : '保存修改'),
              ),
            ],
          ),
        ),
      );
      if (!mounted || generation != _documentGeneration) return;
      if (action == 'delete' && entry != null) {
        await _deleteAnnotation(entry);
        return;
      }
      if (action != 'save' ||
          generation != _documentGeneration ||
          text.text.trim().isEmpty) {
        return;
      }
      final width = math.min(180.0, size.width);
      final height = math.min(90.0, size.height);
      final x = position.dx.clamp(0.0, size.width - width);
      final y = position.dy.clamp(0.0, size.height - height);
      await widget.onSaveAnnotation(
        '',
        text.text.trim(),
        page - 1,
        {
          'normalized_rects': [
            {
              'left': x,
              'top': y,
              'right': x + width,
              'bottom': y + height,
              'page_number': page,
            },
          ],
        },
        'text_box',
        _colorHex(foreground),
        [
          'style:font_size:$fontSize',
          'style:bg:${background == Colors.transparent ? "none" : _colorHex(background)}',
          'style:bold:${bold ? 1 : 0}',
          if (background == Colors.white) 'style:border:#CBD1D9',
        ],
      );
      if (!mounted || generation != _documentGeneration) return;
      if (entry != null) {
        final annotationId = jsonText(entry['id']);
        await widget.onDeleteAnnotation(annotationId);
        if (!mounted || generation != _documentGeneration) return;
        _removeAnnotationFromView(annotationId);
      }
      setState(() => _placingTextBox = false);
      await _reloadReaderData();
    } catch (error) {
      if (mounted) {
        showAppToast(context, '$error', isError: true);
      }
    } finally {
      _textBoxDialogOpen = false;
      Future<void>.delayed(const Duration(milliseconds: 300), text.dispose);
    }
  }

  List<Size> _pageSizes = [];
  final Map<ReaderNoteMarker, JsonMap> _noteMarkers = {};
  bool _showingNoteMarker = false;

  void _syncNoteMarkers() {
    if (_pageSizes.isEmpty) return;
    _noteMarkers.clear();
    final pageOffsets = <int, int>{};
    for (final note in _notes) {
      final source = note['source'];
      if (source is! Map) continue;
      final page = int.tryParse(jsonText(source['page_index']));
      if (page == null || page < 0 || page >= _pageSizes.length) continue;
      final size = _pageSizes[page];
      final anchor = source['anchor'];
      final rects = anchor is Map
          ? jsonMaps(anchor['normalized_rects'])
          : <JsonMap>[];
      final rect = rects
          .where(
            (rect) =>
                int.tryParse(jsonText(rect['page_number'])) == page + 1 ||
                rect['page_number'] == null,
          )
          .firstOrNull;
      final slot = pageOffsets.update(
        page,
        (count) => count + 1,
        ifAbsent: () => 0,
      );
      final x = rect == null ? size.width - 44 : jsonDouble(rect['right']) + 6;
      final y = rect == null ? 24.0 + 32 * slot : jsonDouble(rect['top']);
      final marker = ReaderNoteMarker(
        page + 1,
        Offset(
          x.clamp(0.0, math.max(0.0, size.width - 32)).toDouble(),
          y.clamp(0.0, math.max(0.0, size.height - 32)).toDouble(),
        ),
        AppPalette.of(context).accent,
      );
      _noteMarkers[marker] = note;
    }
    _refreshPdfOverlays();
  }

  Future<void> _showNoteMarker(ReaderOverlay marker) async {
    if (marker is ReaderTextBox) {
      final entry = _annotations
          .where(
            (row) =>
                _renderedAnnotations[jsonText(row['id'])]?.contains(marker) ==
                true,
          )
          .firstOrNull;
      if (entry != null && !_textBoxDialogOpen) {
        await _editTextBox(
          marker.pageNumber,
          marker.position,
          existing: marker,
          entry: entry,
        );
      }
      return;
    }
    final note = _noteMarkers[marker];
    if (note == null || _showingNoteMarker) return;
    _showingNoteMarker = true;
    final source = note['source'];
    final quote = source is Map ? jsonText(source['quote']) : '';
    try {
      final edit = await showDialog<bool>(
        context: context,
        builder: (dialogContext) => AlertDialog(
          title: Text(jsonText(note['title'], '阅读笔记')),
          content: SizedBox(
            width: 320,
            child: SingleChildScrollView(
              child: Column(
                mainAxisSize: MainAxisSize.min,
                children: [
                  if (quote.isNotEmpty) _QuoteBox(text: quote),
                  MarkdownNoteView(jsonText(note['markdown_text'])),
                ],
              ),
            ),
          ),
          actions: [
            TextButton(
              onPressed: () => Navigator.pop(dialogContext),
              child: const Text('关闭'),
            ),
            FilledButton(
              onPressed: () => Navigator.pop(dialogContext, true),
              child: const Text('定位编辑'),
            ),
          ],
        ),
      );
      if (mounted && edit == true) {
        setState(() => _activeTool = _ReaderTool.note);
        await _openNote(note);
      }
    } finally {
      _showingNoteMarker = false;
    }
  }

  void _applyPersistedAnnotations() {
    _renderedAnnotations.clear();
    for (final annotation in _annotations) {
      if (annotation['anchor_status'] == 'needs_repair') continue;
      final annotationId = jsonText(annotation['id']);
      if (annotationId.isEmpty) continue;
      final rects = jsonMaps(annotation['normalized_rects']);
      if (rects.isEmpty) continue;
      final fallbackPage =
          int.tryParse(jsonText(annotation['page_index'])) ?? 0;
      final lines = rects.map((rect) {
        final pageNumber =
            int.tryParse(jsonText(rect['page_number'])) ?? fallbackPage + 1;
        return ReaderTextLine(
          Rect.fromLTRB(
            jsonDouble(rect['left']),
            jsonDouble(rect['top']),
            jsonDouble(rect['right']),
            jsonDouble(rect['bottom']),
          ),
          '',
          pageNumber,
        );
      }).toList();
      if (lines.isNotEmpty) {
        if (annotation['annotation_type'] == 'text_box') {
          final line = lines.first;
          final styles = <String, String>{};
          final tags = annotation['tags'];
          if (tags is List) {
            for (final tag in tags.whereType<String>()) {
              final parts = tag.split(':');
              if (parts.length == 3 && parts.first == 'style') {
                styles[parts[1]] = parts[2];
              }
            }
          }
          final box = ReaderTextBox(
            pageNumber: line.pageNumber,
            position: line.bounds.topLeft,
            size: line.bounds.size,
            text: jsonText(annotation['comment_text']),
            fontSize: double.tryParse(styles['font_size'] ?? '') ?? 13,
            textColor: _colorFromHex(
              jsonText(annotation['color_hex']),
              Colors.black,
            ),
            backgroundColor: _colorFromHex(
              styles['bg'] ?? '',
              Colors.transparent,
            ),
            borderColor: _colorFromHex(
              styles['border'] ?? '',
              Colors.transparent,
            ),
            isBold: styles['bold'] == '1',
          );
          _renderedAnnotations[annotationId] = [box];
          continue;
        }
        final kind = _markupKindFromText(
          jsonText(annotation['annotation_type'], 'highlight'),
        );
        _renderedAnnotations[annotationId] = _addMarkupAnnotations(
          kind: kind,
          lines: lines,
          color: _colorFromHex(
            jsonText(annotation['color_hex']),
            _markupColor(kind),
          ),
          opacity: _annotationTagDouble(annotation, 'opacity', 1),
          thickness: _annotationTagDouble(annotation, 'thickness', 1),
        );
      }
    }
    _refreshPdfOverlays();
  }

  List<ReaderOverlay> _addMarkupAnnotations({
    required _MarkupKind kind,
    required List<ReaderTextLine> lines,
    required Color color,
    required double opacity,
    required double thickness,
  }) {
    final pages = <int, List<Rect>>{};
    for (final line in lines) {
      if (!line.bounds.isEmpty && line.bounds.isFinite) {
        pages.putIfAbsent(line.pageNumber, () => []).add(line.bounds);
      }
    }
    return [
      for (final entry in pages.entries)
        ReaderMarkup(
          entry.key,
          ReaderMarkupKind.values.byName(kind.name),
          entry.value,
          color,
          opacity,
          thickness,
        ),
    ];
  }

  Color _markupColor(_MarkupKind kind) => switch (kind) {
    _MarkupKind.highlight => _highlightColor,
    _MarkupKind.underline => _underlineColor,
    _MarkupKind.squiggly => _squigglyColor,
  };

  void _setMarkupColor(_MarkupKind kind, Color color) {
    setState(() {
      switch (kind) {
        case _MarkupKind.highlight:
          _highlightColor = color;
        case _MarkupKind.underline:
          _underlineColor = color;
        case _MarkupKind.squiggly:
          _squigglyColor = color;
      }
    });
  }

  bool _aiRunning = false;
  String? _aiResult;
  String? _aiResultLiterature;

  Future<void> _assist(bool confirmed) async {
    final callback = confirmed ? widget.onAiAssist : widget.onAiPreview;
    final id = jsonText(activeLiterature?['id']);
    final scope = _assistantScope;
    if (_aiRunning) return;
    final prompt = _assistantPrompt.text.trim();
    final task = prompt.isEmpty ? _assistantTask.name : 'custom:$prompt';
    final generation = _documentGeneration;
    final selected = switch (scope) {
      _AssistantScope.selection => _selectedText,
      _AssistantScope.page => (await _pdfController.getPageText(
        _pageIndex + 1,
      )).trim(),
      _AssistantScope.document => jsonText(activeLiterature?['abstract']),
    };
    if (!mounted || generation != _documentGeneration || _aiRunning) return;
    if (callback == null || (selected ?? '').trim().isEmpty) {
      setState(() {
        _aiResultLiterature = id;
        _aiResult = callback == null
            ? '请先配置并启用 AI 模型。'
            : '请先选择文字，或打开含有可提取文字的 PDF 页面。';
      });
      return;
    }
    setState(() {
      _aiRunning = true;
      _aiResultLiterature = id;
      _aiResult = null;
    });
    try {
      if (confirmed) {
        final preview = await widget.onAiPreview?.call(
          scope.name,
          task,
          id,
          selected,
        );
        if (!mounted) return;
        var approved = false;
        final consent = await showDialog<bool>(
          context: context,
          builder: (dialogContext) => StatefulBuilder(
            builder: (_, setDialogState) => AlertDialog(
              title: const Text('确认 AI 解读'),
              content: SizedBox(
                width: 480,
                child: SingleChildScrollView(
                  child: Column(
                    mainAxisSize: MainAxisSize.min,
                    children: [
                      if (preview != null)
                        SelectableText(aiResultText(preview, confirmed: false)),
                      CheckboxListTile(
                        title: const Text('允许向当前 AI 服务发送这次请求'),
                        value: approved,
                        onChanged: (value) =>
                            setDialogState(() => approved = value == true),
                      ),
                    ],
                  ),
                ),
              ),
              actions: [
                TextButton(
                  onPressed: () => Navigator.pop(dialogContext),
                  child: const Text('取消'),
                ),
                FilledButton(
                  onPressed: approved
                      ? () => Navigator.pop(dialogContext, true)
                      : null,
                  child: const Text('确认解读'),
                ),
              ],
            ),
          ),
        );
        if (!mounted || consent != true) return;
      }
      final result = await callback(scope.name, task, id, selected);
      if (mounted) {
        setState(() {
          final reply = aiResultText(result, confirmed: confirmed);
          if (confirmed) {
            (_conversations[id] ??= []).add((
              prompt: prompt.isEmpty
                  ? _assistantPresets
                        .firstWhere((preset) => preset.$1 == _assistantTask)
                        .$2
                  : prompt,
              reply: reply,
            ));
            if (_assistantPrompt.text.trim() == prompt) {
              _assistantPrompt.clear();
            }
          } else {
            _aiResult = reply;
          }
        });
      }
    } catch (error) {
      if (mounted) setState(() => _aiResult = error.toString());
    } finally {
      if (mounted) setState(() => _aiRunning = false);
    }
  }

  Future<void> _pickAssistantPrompt() async {
    final preset = await showModalBottomSheet<_AssistantTask>(
      context: context,
      builder: (sheetContext) => SafeArea(
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            for (final (task, label, description) in _assistantPresets)
              ListTile(
                title: Text(label),
                subtitle: Text(description),
                onTap: () => Navigator.pop(sheetContext, task),
              ),
          ],
        ),
      ),
    );
    if (!mounted || preset == null) return;
    setState(() {
      _assistantTask = preset;
      _assistantPrompt.text = _assistantPresets
          .firstWhere((entry) => entry.$1 == preset)
          .$3;
    });
  }

  Widget _assistantChat({required bool floating}) {
    final id = jsonText(activeLiterature?['id']);
    final messages = _conversations[id] ?? [];
    return Material(
      color: AppPalette.of(context).surface,
      elevation: floating ? 10 : 0,
      child: Column(
        children: [
          GestureDetector(
            behavior: HitTestBehavior.opaque,
            onPanUpdate: floating
                ? (details) => setState(() => _assistantOffset += details.delta)
                : null,
            child: Row(
              children: [
                const SizedBox(width: 12),
                const Expanded(child: Text('AI文献助手')),
                IconButton(
                  tooltip: floating ? '停靠右侧' : '悬浮窗',
                  onPressed: () =>
                      setState(() => _assistantFloating = !floating),
                  icon: Icon(floating ? Icons.dock : Icons.open_in_new),
                ),
                IconButton(
                  tooltip: '关闭面板',
                  onPressed: () => setState(() => _activeTool = null),
                  icon: const Icon(Icons.close),
                ),
              ],
            ),
          ),
          const Divider(height: 1),
          Expanded(
            child: ListView(
              padding: const EdgeInsets.all(12),
              children: [
                for (final message in messages) ...[
                  Align(
                    alignment: Alignment.centerRight,
                    child: Container(
                      margin: const EdgeInsets.only(bottom: 8),
                      padding: const EdgeInsets.symmetric(
                        horizontal: 12,
                        vertical: 8,
                      ),
                      decoration: BoxDecoration(
                        color: AppPalette.of(context).accentSoft,
                        borderRadius: BorderRadius.circular(14),
                      ),
                      child: Text(message.prompt),
                    ),
                  ),
                  MarkdownNoteView(message.reply),
                  Wrap(
                    children: [
                      TextButton(
                        onPressed: () => Clipboard.setData(
                          ClipboardData(text: message.reply),
                        ),
                        child: const Text('复制'),
                      ),
                      TextButton(
                        onPressed: () async {
                          await _startNewNote();
                          if (!mounted) return;
                          _noteController.text = message.reply;
                          setState(() => _activeTool = _ReaderTool.note);
                        },
                        child: const Text('写入笔记'),
                      ),
                    ],
                  ),
                ],
                if (_aiResult != null && _aiResultLiterature == id)
                  SelectableText(_aiResult!),
              ],
            ),
          ),
          if (_aiRunning) const LinearProgressIndicator(),
          Padding(
            padding: const EdgeInsets.all(8),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                SegmentedButton<_AssistantScope>(
                  segments: const [
                    ButtonSegment(
                      value: _AssistantScope.selection,
                      label: Text('选中内容'),
                    ),
                    ButtonSegment(
                      value: _AssistantScope.page,
                      label: Text('当前页面'),
                    ),
                    ButtonSegment(
                      value: _AssistantScope.document,
                      label: Text('文献摘要'),
                    ),
                  ],
                  selected: {_assistantScope},
                  showSelectedIcon: false,
                  onSelectionChanged: (selected) =>
                      setState(() => _assistantScope = selected.single),
                  style: SegmentedButton.styleFrom(
                    padding: const EdgeInsets.symmetric(
                      horizontal: AppSpace.sm,
                    ),
                    shape: RoundedRectangleBorder(
                      borderRadius: BorderRadius.circular(AppRadius.control),
                    ),
                  ),
                ),
                CallbackShortcuts(
                  bindings: {
                    const SingleActivator(
                      LogicalKeyboardKey.enter,
                      control: true,
                    ): () =>
                        _assist(true),
                  },
                  child: TextField(
                    controller: _assistantPrompt,
                    minLines: 1,
                    maxLines: 3,
                    decoration: InputDecoration(
                      hintText: '输入你的问题',
                      border: OutlineInputBorder(
                        borderRadius: BorderRadius.circular(18),
                      ),
                    ),
                  ),
                ),
                Wrap(
                  crossAxisAlignment: WrapCrossAlignment.center,
                  children: [
                    TextButton(
                      onPressed: _pickAssistantPrompt,
                      child: const Text('预设提示词'),
                    ),
                    IconButton(
                      tooltip: '预览提示词',
                      onPressed: _aiRunning ? null : () => _assist(false),
                      icon: const Icon(Icons.privacy_tip_outlined),
                    ),
                    IconButton(
                      tooltip: '发送',
                      onPressed: _aiRunning ? null : () => _assist(true),
                      icon: const Icon(Icons.send),
                    ),
                    if (widget.onAiSettings != null)
                      IconButton(
                        tooltip: '配置 AI 模型',
                        onPressed: widget.onAiSettings,
                        icon: const Icon(Icons.settings_outlined),
                      ),
                    if (Platform.isWindows)
                      IconButton(
                        tooltip: '打开 DeepSeek 网页版',
                        onPressed: () async {
                          final selected = _selectedText;
                          if (selected != null && selected.trim().isNotEmpty) {
                            await Clipboard.setData(
                              ClipboardData(text: selected),
                            );
                          }
                          try {
                            await Process.start('explorer.exe', [
                              'https://chat.deepseek.com',
                            ]);
                          } on ProcessException catch (error) {
                            if (mounted) {
                              showAppToast(
                                context,
                                error.message,
                                isError: true,
                              );
                            }
                          }
                        },
                        icon: const Icon(Icons.language),
                      ),
                    if (floating)
                      GestureDetector(
                        onPanUpdate: (details) => setState(
                          () => _assistantSize = Size(
                            _assistantSize.width + details.delta.dx,
                            _assistantSize.height + details.delta.dy,
                          ),
                        ),
                        child: const Padding(
                          padding: EdgeInsets.all(8),
                          child: Icon(Icons.open_in_full, size: 16),
                        ),
                      ),
                  ],
                ),
              ],
            ),
          ),
        ],
      ),
    );
  }

  Widget _floatingChat() => LayoutBuilder(
    builder: (context, bounds) {
      final width = _assistantSize.width.clamp(
        math.min(300.0, bounds.maxWidth),
        bounds.maxWidth,
      );
      final height = _assistantSize.height.clamp(
        math.min(300.0, bounds.maxHeight),
        bounds.maxHeight,
      );
      return Stack(
        children: [
          Positioned(
            left: _assistantOffset.dx.clamp(0.0, bounds.maxWidth - width),
            top: _assistantOffset.dy.clamp(0.0, bounds.maxHeight - height),
            width: width.toDouble(),
            height: height.toDouble(),
            child: _assistantChat(floating: true),
          ),
        ],
      );
    },
  );

  Future<void> _translateSelection({bool currentPage = false}) async {
    final generation = _documentGeneration;
    final selected = currentPage
        ? (await _pdfController.getPageText(_pageIndex + 1)).trim()
        : _selectedText;
    if (!mounted || generation != _documentGeneration) return;
    if (currentPage && (selected == null || selected.isEmpty)) {
      setState(() => _translation = '当前页未提取到文字。扫描版 PDF 需要先进行 OCR。');
      return;
    }
    if (selected == null || selected.isEmpty || _translationLoading) return;
    final literatureId = jsonText(activeLiterature?['id']);
    final requestId = ++_translationRequestId;
    setState(() {
      _translationLoading = true;
      _translationSource = selected;
      _translation = '';
    });
    try {
      final result = await widget.onTranslate(literatureId, selected);
      if (mounted && requestId == _translationRequestId && result.isNotEmpty) {
        setState(() => _translation = result);
      }
    } catch (error) {
      if (mounted && requestId == _translationRequestId) {
        setState(() => _translation = '翻译失败：$error');
      }
    } finally {
      if (mounted && requestId == _translationRequestId) {
        setState(() => _translationLoading = false);
      }
    }
  }

  void _openSelectionTool(_ReaderTool tool) {
    setState(() {
      _activeTool = tool;
      _selectionToolbarVisible = false;
      if (tool == _ReaderTool.assistant) {
        _assistantScope = _AssistantScope.selection;
      }
    });
    if (tool == _ReaderTool.translation && widget.onWorkbench == null) {
      unawaited(_translateSelection());
    }
  }

  void _toggleReaderTool(_ReaderTool tool) {
    final opening = _activeTool != tool;
    setState(() {
      _activeTool = opening ? tool : null;
      if (opening &&
          tool == _ReaderTool.assistant &&
          (_selectedText == null || _selectedText!.isEmpty)) {
        _assistantScope = _AssistantScope.page;
      }
    });
    if (opening &&
        tool == _ReaderTool.translation &&
        widget.onWorkbench == null) {
      unawaited(_translateSelection());
    }
  }

  void _openLibrarySearch() {
    setState(() {
      _libraryExpanded = true;
      _outlineExpanded = false;
    });
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (mounted) _librarySearchFocus.requestFocus();
    });
  }

  Future<void> _readerMenu(String action) async {
    try {
      if (action == 'drafts') {
        final entries =
            (_canJournalDraft
                ? _draftStore?.list(_draftLiteratureId!, _draftProjectId)
                : null) ??
            [];
        final selected = await showDialog<JsonMap>(
          context: context,
          builder: (context) => SimpleDialog(
            title: const Text('恢复阅读草稿'),
            children: entries
                .map(
                  (entry) => SimpleDialogOption(
                    onPressed: () => Navigator.pop(context, entry),
                    child: Text(
                      '${jsonMap(entry['payload'])['title']} · ${entry['updated_at']}\n${jsonText(jsonMap(entry['payload'])['text']).characters.take(80)}',
                    ),
                  ),
                )
                .toList(),
          ),
        );
        if (selected != null && await _flushDraft()) {
          await _restoreDraft(key: jsonText(selected['key']));
        }
        return;
      }
      if (widget.onWorkbench == null) return;
      if (action == 'repair') {
        if (_selectedLines.isEmpty || _selectedText == null) {
          throw StateError('请先在当前 PDF 中选择要重新定位的文字');
        }
        final values = await workbenchForm(context, '用当前选区修复批注', [
          InputSpec(
            'annotation_id',
            '批注',
            options: {
              for (final row in _annotations)
                jsonText(
                  row['id'],
                ): '${row['page_index']} · ${jsonText(row['selected_text']).characters.take(60)}',
            },
          ),
        ]);
        if (values != null) {
          await widget.onWorkbench!('reader/repair_annotation', {
            'literature_id': _draftLiteratureId,
            'annotation_id': values['annotation_id'],
            'page_index': _selectedLines.first.pageNumber - 1,
            'selected_text': _selectedText,
            'anchor': _anchorPayload(_selectedLines),
          });
          await _reloadReaderData();
        }
      } else if (action == 'bookmark') {
        await widget.onWorkbench!('reader/bookmarks', {
          'literature_id': _draftLiteratureId,
          'page_index': _pageIndex,
        });
      } else if (action == 'bookmarks') {
        final result = await widget.onWorkbench!('reader/bookmarks', {
          'literature_id': _draftLiteratureId,
        });
        if (!mounted) return;
        final page = await showDialog<int>(
          context: context,
          builder: (context) => SimpleDialog(
            title: const Text('本文书签'),
            children: jsonMaps(result['items'])
                .map(
                  (row) => SimpleDialogOption(
                    onPressed: () => Navigator.pop(context, row['page_index']),
                    child: Text(jsonText(row['label'])),
                  ),
                )
                .toList(),
          ),
        );
        if (page != null) _jump(page + 1);
      } else if (action == 'template') {
        final result = await widget.onWorkbench!('reader/templates', {});
        if (!mounted) return;
        final template = await showDialog<JsonMap>(
          context: context,
          builder: (context) => SimpleDialog(
            title: const Text('插入阅读模板'),
            children: jsonMaps(result['items'])
                .map(
                  (row) => SimpleDialogOption(
                    onPressed: () => Navigator.pop(context, row),
                    child: Text(jsonText(row['name'])),
                  ),
                )
                .toList(),
          ),
        );
        if (template != null) {
          final fields = jsonDecode(jsonText(template['fields_json'])) as List;
          _noteController.text +=
              '\n${fields.map((field) => '## $field\n\n').join()}';
          setState(() => _activeTool = _ReaderTool.note);
        }
      } else if (action == 'export_notes' || action == 'export_pdf') {
        final result = await widget.onWorkbench!(
          'reader/$action',
          action == 'export_notes'
              ? {
                  'literature_ids': [_draftLiteratureId],
                }
              : {
                  'literature_id': _draftLiteratureId,
                  'project_id': _draftProjectId,
                },
        );
        if (mounted) {
          showAppToast(
            context,
            '已导出：${result['path']}${result['skipped'] == null ? '' : '\n跳过 ${result['skipped']} 条待修复批注'}',
          );
        }
      }
    } catch (error) {
      if (mounted) {
        showAppToast(context, '操作失败：$error', isError: true);
      }
    }
  }

  Future<void> _topAction(String action) async {
    final path = _documentPath;
    switch (action) {
      case 'folder':
        if (path != null) {
          await Process.start('explorer.exe', ['/select,"$path"']);
        }
      case 'path':
        if (path != null) await Clipboard.setData(ClipboardData(text: path));
      case 'library':
        _openLibrarySearch();
      case 'outline':
        _toggleOutline();
      default:
        await _readerMenu(action);
    }
  }

  @override
  Widget build(BuildContext context) {
    final item = activeLiterature;
    final palette = AppPalette.of(context);
    return Scaffold(
      backgroundColor: palette.canvas,
      body: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          _ReaderTopBar(
            archiveBadge: widget.archiveBadge,
            onBack: () => _leaveReader(widget.onBack),
            onResearchSurface: (surface) =>
                _leaveReader(() => widget.onResearchSurface(surface)),
            title: item == null ? '文献阅读' : recordTitle(item),
            status: _saving ? '保存中' : _draftStatus,
            hasPath: _documentPath != null,
            onAction: _topAction,
            navigation: [
              IconButton(
                tooltip: '文字批注',
                isSelected: _placingTextBox,
                onPressed: () =>
                    setState(() => _placingTextBox = !_placingTextBox),
                icon: const Icon(Icons.text_fields),
              ),
              IconButton(
                tooltip: '返回上一个阅读位置',
                onPressed: _pageHistory.isEmpty
                    ? null
                    : () {
                        final page = _pageHistory.removeLast();
                        _jump(page + 1, remember: false);
                      },
                icon: const Icon(Icons.history),
              ),
              IconButton(
                tooltip: '上一页',
                onPressed: _pageIndex > 0 ? () => _jump(_pageIndex) : null,
                icon: const Icon(Icons.chevron_left),
              ),
              SizedBox(
                width: 48,
                child: TextField(
                  key: const Key('reader-page-jump'),
                  controller: _pageJump,
                  textAlign: TextAlign.center,
                  keyboardType: TextInputType.number,
                  decoration: const InputDecoration(
                    isDense: true,
                    border: InputBorder.none,
                  ),
                  onSubmitted: (value) =>
                      _jump(int.tryParse(value) ?? _pageIndex + 1),
                ),
              ),
              Text('/ ${_effectivePageCount == 0 ? "-" : _effectivePageCount}'),
              IconButton(
                tooltip: '目录',
                onPressed: _toggleOutline,
                isSelected: _outlineExpanded,
                icon: const Icon(Icons.list_alt),
              ),
              TextButton(
                onPressed: () {
                  setState(() => _singlePage = !_singlePage);
                  _persistReaderState();
                },
                child: Text(_singlePage ? '单页' : '连续滚动'),
              ),
              if (widget.onWorkbench != null)
                SegmentedButton<String>(
                  showSelectedIcon: false,
                  segments: const [
                    ButtonSegment(value: 'original', label: Text('原文')),
                    ButtonSegment(value: 'translation', label: Text('译文')),
                    ButtonSegment(value: 'split', label: Text('对照')),
                  ],
                  selected: {_viewMode},
                  onSelectionChanged: (value) {
                    setState(() => _viewMode = value.first);
                    unawaited(_refreshTranslation());
                  },
                ),
              IconButton(
                tooltip: '下一页',
                onPressed: _pageIndex + 1 < _effectivePageCount
                    ? () => _jump(_pageIndex + 2)
                    : null,
                icon: const Icon(Icons.chevron_right),
              ),
            ],
            zoom: [
              IconButton(
                tooltip: '缩小',
                onPressed: () => _changeZoom(-.1),
                icon: const Icon(Icons.remove),
              ),
              Text('${(_zoomFactor * 100).round()}%'),
              IconButton(
                tooltip: '放大',
                onPressed: () => _changeZoom(.1),
                icon: const Icon(Icons.add),
              ),
              TextButton(
                onPressed: () => _setPageFit(!_fittingPage),
                style: TextButton.styleFrom(
                  foregroundColor: _fittingPage ? palette.accent : palette.ink,
                  backgroundColor: _fittingPage ? palette.accentSoft : null,
                ),
                child: Text(_fittingPage ? '适页' : '适宽'),
              ),
            ],
            search: IconButton(
              tooltip: '文内搜索',
              onPressed: () async {
                final query = await showDialog<String>(
                  context: context,
                  builder: (_) => const _LiteratureSearchDialog(),
                );
                if (mounted && query != null && query.isNotEmpty) {
                  _pdfController.searchText(query);
                }
              },
              icon: const Icon(Icons.search),
            ),
            optionalTools: [
              for (final (action, label, icon) in const [
                ('bookmarks', '书签', Icons.bookmark_outline),
                ('drafts', '恢复草稿', Icons.restore),
                ('template', '阅读模板', Icons.description_outlined),
              ])
                IconButton(
                  tooltip: label,
                  onPressed: () => _readerMenu(action),
                  icon: Icon(icon),
                ),
              IconButton(
                tooltip: '回到摘录',
                onPressed: _noteSource == null
                    ? null
                    : () => _jump(
                        (int.tryParse(jsonText(_noteSource!['page_index'])) ??
                                0) +
                            1,
                      ),
                icon: const Icon(Icons.format_quote),
              ),
            ],
          ),
          if (item != null && _placingTextBox)
            const Align(
              alignment: Alignment.center,
              child: Chip(
                visualDensity: VisualDensity.compact,
                label: Text('已进入文字批注放置模式：点击 PDF 任意位置敲字贴入'),
              ),
            ),
          Expanded(
            child: item == null
                ? _ReaderEmpty(onBack: () => _leaveReader(widget.onBack))
                : Stack(
                    children: [
                      Row(
                        children: [
                          _LibraryRail(
                            expanded: _libraryExpanded,
                            items: filteredLiterature,
                            activeId: widget.activeLiteratureId,
                            queryController: _searchController,
                            searchFocusNode: _librarySearchFocus,
                            filter: _filter,
                            onToggle: () => setState(() {
                              _libraryExpanded = !_libraryExpanded;
                              if (_libraryExpanded) _outlineExpanded = false;
                            }),
                            onSearch: (value) => setState(() => _query = value),
                            onFilter: (value) =>
                                setState(() => _filter = value),
                            onSelect: _selectLiterature,
                          ),
                          if (_outlineExpanded) _outline(),
                          Expanded(
                            child: _readerViews(
                              _ReaderCanvas(
                                textStatus: _textStatus,
                                singlePage: _singlePage,
                                onRelocate: () async {
                                  final values = await workbenchForm(
                                    context,
                                    '重新定位文件',
                                    [const InputSpec('path', 'PDF 文件路径')],
                                  );
                                  if (values == null || !mounted) return;
                                  try {
                                    await widget.onWorkbench
                                        ?.call('reader/relocate', {
                                          ...values,
                                          'literature_id':
                                              widget.activeLiteratureId,
                                        });
                                    await _openCurrent();
                                  } catch (error) {
                                    if (context.mounted) {
                                      ScaffoldMessenger.of(
                                        context,
                                      ).showSnackBar(
                                        SnackBar(content: Text('$error')),
                                      );
                                    }
                                  }
                                },
                                path: _documentPath,
                                loading: _documentLoading,
                                error:
                                    _structure?['file_missing_record'] == true
                                    ? null
                                    : _documentError,
                                controller: _pdfController,
                                backend: widget.pdfBackend,
                                placingTextBox: _placingTextBox,
                                pageIndex: _pageIndex,
                                zoomFactor: _zoomFactor,
                                onPdfTap: _placeTextBox,
                                selectionRegion: _selectionRegion,
                                selectedText: _selectedText,
                                selectionToolbarVisible:
                                    _selectionToolbarVisible,
                                highlightColor: _highlightColor,
                                underlineColor: _underlineColor,
                                squigglyColor: _squigglyColor,
                                onAnnotationSelected: _showNoteMarker,
                                onDocumentLoaded: (sizes) {
                                  setState(() {
                                    _pageSizes = sizes;
                                    _pageCount = sizes.length;
                                  });
                                  WidgetsBinding.instance.addPostFrameCallback((
                                    _,
                                  ) {
                                    if (mounted &&
                                        identical(_pageSizes, sizes)) {
                                      _applyPersistedAnnotations();
                                      _syncNoteMarkers();
                                      _highlightStructureBlock();
                                    }
                                  });
                                },
                                onPageChanged: (value) {
                                  if (value != _pageIndex) {
                                    _pageHistory.add(_pageIndex);
                                  }
                                  setState(() {
                                    if (value != _pageIndex) {
                                      _selectedText = '';
                                      _selectedLines = const [];
                                      _selectionRegion = null;
                                    }
                                    _pageIndex = value;
                                    _pageJump.text = '${value + 1}';
                                    _selectionToolbarVisible = false;
                                  });
                                  _persistReaderState();
                                },
                                onZoomChanged: (value) {
                                  setState(() {
                                    _zoomFactor = value;
                                    if (!_changingFit) {
                                      _readingMode = value == 1
                                          ? (_fittingPage
                                                ? 'fit_page'
                                                : 'fit_width')
                                          : (_fittingPage
                                                ? 'custom_page'
                                                : 'custom');
                                    }
                                    _selectionToolbarVisible = false;
                                  });
                                  _persistReaderState();
                                },
                                onSelectionChanged: _handleSelection,
                                onLoadFailed: (message) =>
                                    setState(() => _documentError = message),
                                onCopy: _copySelection,
                                onMarkup: (kind) =>
                                    unawaited(_applyMarkup(kind)),
                                onQuickTool: _openSelectionTool,
                              ),
                            ),
                          ),
                          SizedBox(
                            width: _activeTool == null || _floatingAssistant
                                ? 62
                                : _panelWidth,
                          ),
                        ],
                      ),
                      Positioned(
                        top: 0,
                        right: 0,
                        bottom: 0,
                        child: _ReaderToolRail(
                          panelWidth: _panelWidth,
                          annotationList: _filteredAnnotations(),
                          onShareNote:
                              widget.projectId != null &&
                                  widget.onWorkbench != null
                              ? (entry) => _shareReaderItem('note', entry)
                              : null,
                          fullTranslation: widget.onWorkbench == null
                              ? null
                              : ReaderTranslationPane(
                                  key: ValueKey(widget.activeLiteratureId),
                                  request: widget.onWorkbench!,
                                  literatureId: jsonText(item['id']),
                                  page: _pageIndex + 1,
                                  pageCount: _effectivePageCount,
                                  textStatus: _textStatus,
                                  confidential:
                                      item['confidentiality_level'] ==
                                      'confidential',
                                  selection: _selectedText,
                                  task: _translationTask,
                                  onTask: _trackTask,
                                  onView: () {
                                    setState(() {
                                      _viewMode = 'split';
                                      _activeTool = null;
                                    });
                                    unawaited(_refreshTranslation());
                                  },
                                ),
                          activeTool: _floatingAssistant ? null : _activeTool,
                          selectedText: _selectedText,
                          activeNoteId: _activeNoteId,
                          noteController: _noteController,
                          saving: _saving,
                          annotations: _annotations,
                          notes: _notes,
                          projects: widget.projects,
                          linkedProjectIds: _linkedProjectIds,
                          translation: _translation,
                          translationSource: _translationSource,
                          translationLoading: _translationLoading,
                          annotationSettingsKind: _annotationSettingsKind,
                          highlightColor: _highlightColor,
                          underlineColor: _underlineColor,
                          squigglyColor: _squigglyColor,
                          highlightOpacity: _highlightOpacity,
                          underlineThickness: _underlineThickness,
                          squigglyThickness: _squigglyThickness,
                          onTool: _toggleReaderTool,
                          onClose: () => setState(() => _activeTool = null),
                          onSaveNote: _saveNote,
                          onOpenNote: _openNote,
                          onStartNewNote: _startNewNote,
                          onDeleteAnnotation: _deleteAnnotation,
                          deletingAnnotationIds: _deletingAnnotationIds,
                          onTranslate: _translateSelection,
                          onTranslatePage: () =>
                              _translateSelection(currentPage: true),
                          onTranslationSettings: widget.onTranslationSettings,
                          onAnnotationKind: (kind) =>
                              setState(() => _annotationSettingsKind = kind),
                          onAnnotationColor: _setMarkupColor,
                          onHighlightOpacity: (value) =>
                              setState(() => _highlightOpacity = value),
                          onUnderlineThickness: (value) =>
                              setState(() => _underlineThickness = value),
                          onSquigglyThickness: (value) =>
                              setState(() => _squigglyThickness = value),
                          assistantActions: _assistantChat(floating: false),
                          textBoxAction: FilterChip(
                            label: const Text('文字批注'),
                            selected: _placingTextBox,
                            onSelected: (value) =>
                                setState(() => _placingTextBox = value),
                          ),
                          onLinkProject: (projectId) async {
                            await widget.onLinkProject(
                              jsonText(item['id']),
                              projectId,
                            );
                            if (mounted) {
                              setState(() => _linkedProjectIds.add(projectId));
                            }
                            await _reloadReaderData();
                          },
                        ),
                      ),
                      if (_floatingAssistant)
                        Positioned.fill(child: _floatingChat()),
                      if (_activeTool != null && !_floatingAssistant)
                        Positioned(
                          top: 0,
                          bottom: 0,
                          right: _panelWidth - 7,
                          child: Semantics(
                            key: const Key('reader-panel-resize'),
                            label: '调整笔记面板宽度',
                            child: MouseRegion(
                              cursor: SystemMouseCursors.resizeColumn,
                              child: GestureDetector(
                                onHorizontalDragUpdate: (details) => setState(
                                  () {
                                    _preferredPanelWidth =
                                        (_panelWidth - details.delta.dx).clamp(
                                          math.min(320, _maxPanelWidth),
                                          _maxPanelWidth,
                                        );
                                  },
                                ),
                                onHorizontalDragEnd: (_) => widget
                                    .onPanelWidthChanged
                                    ?.call(_panelWidth),
                                child: Container(
                                  width: 10,
                                  color: Colors.transparent,
                                ),
                              ),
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
}

class _ReaderTopBar extends StatelessWidget {
  const _ReaderTopBar({
    required this.onBack,
    this.archiveBadge,
    required this.onResearchSurface,
    required this.title,
    required this.status,
    required this.hasPath,
    required this.navigation,
    required this.zoom,
    required this.search,
    required this.optionalTools,
    required this.onAction,
  });

  final VoidCallback onBack;
  final Widget? archiveBadge;
  final ValueChanged<String> onResearchSurface;
  final String title;
  final String status;
  final bool hasPath;
  final List<Widget> navigation, zoom;
  final Widget search;
  final List<IconButton> optionalTools;
  Widget _separator(BuildContext context) => SizedBox(
    height: 22,
    child: VerticalDivider(
      width: 14,
      thickness: 1,
      color: AppPalette.of(context).line,
    ),
  );

  void _selectAction(String action) {
    if (action.startsWith('tool:')) {
      optionalTools[int.parse(action.substring(5))].onPressed?.call();
    } else {
      onAction(action);
    }
  }

  final ValueChanged<String> onAction;

  @override
  Widget build(BuildContext context) => Material(
    color: AppPalette.of(context).surface,
    child: Container(
      key: const ValueKey('reader-top-bar'),
      width: double.infinity,
      height: 54,
      foregroundDecoration: BoxDecoration(
        border: Border(bottom: BorderSide(color: AppPalette.of(context).line)),
      ),
      child: LayoutBuilder(
        builder: (context, constraints) {
          final narrow = constraints.maxWidth < 1180;
          final titleLimit = (constraints.maxWidth * .14).clamp(100.0, 260.0);
          return SingleChildScrollView(
            scrollDirection: Axis.horizontal,
            child: IconButtonTheme(
              data: IconButtonThemeData(
                style: IconButton.styleFrom(
                  minimumSize: const Size(36, 36),
                  padding: const EdgeInsets.all(AppSpace.xs),
                  tapTargetSize: MaterialTapTargetSize.shrinkWrap,
                ),
              ),
              child: Row(
                children: [
                  IconButton(
                    tooltip: '返回科研进展',
                    onPressed: onBack,
                    icon: const Icon(Icons.arrow_back),
                  ),
                  ConstrainedBox(
                    constraints: BoxConstraints(
                      minWidth: 100,
                      maxWidth: titleLimit,
                    ),
                    child: Tooltip(
                      message: title,
                      child: Text(
                        title,
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                      ),
                    ),
                  ),
                  _separator(context),
                  AppMenuButton<String>(
                    label: '科研关联',
                    style: OutlinedButton.styleFrom(
                      foregroundColor: AppPalette.of(context).ink,
                      iconColor: AppPalette.of(context).ink,
                    ),
                    icon: Icons.keyboard_arrow_down,
                    onSelected: onResearchSurface,
                    itemBuilder: (_) => const [
                      PopupMenuItem(value: 'progress', child: Text('科研进展')),
                      PopupMenuItem(value: 'asset', child: Text('科研资产管理')),
                      PopupMenuItem(value: 'relation', child: Text('研究关系')),
                    ],
                  ),
                  _separator(context),
                  ...navigation,
                  _separator(context),
                  ...zoom,
                  _separator(context),
                  search,
                  if (!narrow) ...optionalTools,
                  _separator(context),
                  ConstrainedBox(
                    constraints: const BoxConstraints(maxWidth: 100),
                    child: Tooltip(
                      message: status,
                      child: Text(
                        status,
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                        style: const TextStyle(fontSize: 12),
                      ),
                    ),
                  ),
                  if (archiveBadge != null) ...[
                    const SizedBox(width: 10),
                    ConstrainedBox(
                      constraints: const BoxConstraints(maxWidth: 190),
                      child: archiveBadge,
                    ),
                  ],
                  _separator(context),
                  const SizedBox(width: 4),
                  PopupMenuButton<String>(
                    tooltip: '更多',
                    onSelected: _selectAction,
                    itemBuilder: (_) => [
                      if (narrow)
                        for (final (index, tool) in optionalTools.indexed)
                          PopupMenuItem(
                            value: 'tool:$index',
                            enabled: tool.onPressed != null,
                            child: Text(tool.tooltip!),
                          ),
                      PopupMenuItem(
                        value: 'folder',
                        enabled: hasPath,
                        child: const Text('打开 PDF 文件夹'),
                      ),
                      PopupMenuItem(
                        value: 'path',
                        enabled: hasPath,
                        child: const Text('复制 PDF 路径'),
                      ),
                      const PopupMenuItem(
                        value: 'export_notes',
                        child: Text('导出 Markdown'),
                      ),
                      const PopupMenuItem(
                        value: 'export_pdf',
                        child: Text('导出带批注 PDF'),
                      ),
                      const PopupMenuItem(
                        value: 'repair',
                        child: Text('修复批注定位'),
                      ),
                      const PopupMenuItem(
                        value: 'outline',
                        child: Text('PDF 目录'),
                      ),
                      const PopupMenuItem(
                        value: 'bookmark',
                        child: Text('添加当前页书签'),
                      ),
                      const PopupMenuItem(
                        value: 'library',
                        child: Text('搜索文献'),
                      ),
                    ],
                  ),
                ],
              ),
            ),
          );
        },
      ),
    ),
  );
}

class _LibraryRail extends StatelessWidget {
  const _LibraryRail({
    required this.expanded,
    required this.items,
    required this.activeId,
    required this.queryController,
    required this.searchFocusNode,
    required this.filter,
    required this.onToggle,
    required this.onSearch,
    required this.onFilter,
    required this.onSelect,
  });
  final bool expanded;
  final List<JsonMap> items;
  final String? activeId;
  final TextEditingController queryController;
  final FocusNode searchFocusNode;
  final String filter;
  final VoidCallback onToggle;
  final ValueChanged<String> onSearch;
  final ValueChanged<String> onFilter;
  final ValueChanged<JsonMap> onSelect;

  @override
  Widget build(BuildContext context) => AnimatedContainer(
    duration: const Duration(milliseconds: 180),
    width: expanded ? 280 : 76,
    decoration: BoxDecoration(
      color: AppPalette.of(context).surface,
      border: Border(right: BorderSide(color: AppPalette.of(context).line)),
    ),
    child: expanded
        ? Padding(
            padding: const EdgeInsets.fromLTRB(20, 22, 18, 18),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Row(
                  children: [
                    Text(
                      '文献库',
                      style: TextStyle(
                        fontSize: 17,
                        fontWeight: FontWeight.w700,
                        color: AppPalette.of(context).ink,
                      ),
                    ),
                    const Spacer(),
                    IconButton(
                      onPressed: onToggle,
                      tooltip: '收起文献库',
                      icon: Icon(
                        Icons.keyboard_double_arrow_left_rounded,
                        color: AppPalette.of(context).muted,
                      ),
                    ),
                  ],
                ),
                const SizedBox(height: 12),
                TextField(
                  focusNode: searchFocusNode,
                  controller: queryController,
                  onChanged: onSearch,
                  decoration: InputDecoration(
                    hintText: '搜索文献标题、作者或关键词',
                    prefixIcon: Icon(
                      Icons.search_rounded,
                      color: AppPalette.of(context).muted,
                      size: 20,
                    ),
                    isDense: true,
                    filled: true,
                    fillColor: AppPalette.of(context).surfaceAlt,
                    border: OutlineInputBorder(
                      borderRadius: BorderRadius.circular(10),
                      borderSide: BorderSide(
                        color: AppPalette.of(context).border,
                      ),
                    ),
                    enabledBorder: OutlineInputBorder(
                      borderRadius: BorderRadius.circular(10),
                      borderSide: BorderSide(
                        color: AppPalette.of(context).border,
                      ),
                    ),
                  ),
                ),
                const SizedBox(height: 12),
                Wrap(
                  spacing: 5,
                  children: [
                    _FilterChip(
                      label: '全部',
                      value: 'all',
                      active: filter == 'all',
                      onTap: onFilter,
                    ),
                    _FilterChip(
                      label: '待读',
                      value: 'queued',
                      active: filter == 'queued',
                      onTap: onFilter,
                    ),
                    _FilterChip(
                      label: '阅读中',
                      value: 'reading',
                      active: filter == 'reading',
                      onTap: onFilter,
                    ),
                    _FilterChip(
                      label: '已完成',
                      value: 'read',
                      active: filter == 'read',
                      onTap: onFilter,
                    ),
                  ],
                ),
                const SizedBox(height: 17),
                Text(
                  '最近文献',
                  style: TextStyle(
                    color: AppPalette.of(context).muted,
                    fontSize: 14,
                    fontWeight: FontWeight.w700,
                  ),
                ),
                const SizedBox(height: 6),
                Expanded(
                  child: items.isEmpty
                      ? Center(
                          child: Text(
                            '暂无匹配文献',
                            style: TextStyle(
                              color: AppPalette.of(context).muted,
                              fontSize: 14,
                            ),
                          ),
                        )
                      : ListView.separated(
                          itemCount: items.length,
                          separatorBuilder: (_, __) => Divider(
                            height: 1,
                            color: AppPalette.of(context).line,
                          ),
                          itemBuilder: (_, index) => _LibraryItem(
                            item: items[index],
                            active: jsonText(items[index]['id']) == activeId,
                            onTap: () => onSelect(items[index]),
                          ),
                        ),
                ),
                const SizedBox(height: 12),
                Text(
                  '共 ${items.length} 篇文献',
                  style: TextStyle(
                    color: AppPalette.of(context).muted,
                    fontSize: 14,
                  ),
                ),
              ],
            ),
          )
        : Column(
            children: [
              const SizedBox(height: 22),
              Text(
                '文献库',
                style: TextStyle(
                  color: AppPalette.of(context).ink,
                  fontWeight: FontWeight.w700,
                  fontSize: 14,
                ),
              ),
              const SizedBox(height: 14),
              IconButton(
                onPressed: onToggle,
                tooltip: '展开文献库',
                icon: Icon(
                  Icons.keyboard_double_arrow_right_rounded,
                  color: AppPalette.of(context).muted,
                ),
              ),
              Divider(height: 30, color: AppPalette.of(context).line),
              Icon(
                Icons.menu_book_rounded,
                color: AppPalette.of(context).accent,
                size: 24,
              ),
              const SizedBox(height: 18),
              ...items
                  .take(4)
                  .map(
                    (item) => Padding(
                      padding: const EdgeInsets.only(bottom: 13),
                      child: Icon(
                        Icons.description_outlined,
                        color: jsonText(item['id']) == activeId
                            ? AppPalette.of(context).accent
                            : AppPalette.of(context).muted,
                        size: 21,
                      ),
                    ),
                  ),
            ],
          ),
  );
}

class _LibraryItem extends StatelessWidget {
  const _LibraryItem({
    required this.item,
    required this.active,
    required this.onTap,
  });
  final JsonMap item;
  final bool active;
  final VoidCallback onTap;
  @override
  Widget build(BuildContext context) {
    final status = jsonText(
      item['reading_state_name'],
      jsonText(item['read_status'], '待读'),
    );
    return InkWell(
      onTap: onTap,
      child: Container(
        padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 11),
        decoration: BoxDecoration(
          color: active
              ? AppPalette.of(context).accentSoft
              : Colors.transparent,
          borderRadius: BorderRadius.circular(10),
        ),
        child: Row(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Icon(
              Icons.description_outlined,
              color: active
                  ? AppPalette.of(context).accentOnSoft
                  : AppPalette.of(context).muted,
              size: 21,
            ),
            const SizedBox(width: 9),
            Expanded(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(
                    recordTitle(item, fallback: '未命名文献'),
                    maxLines: 2,
                    overflow: TextOverflow.ellipsis,
                    style: TextStyle(
                      color: AppPalette.of(context).ink,
                      fontSize: 14,
                      fontWeight: active ? FontWeight.w700 : FontWeight.w600,
                    ),
                  ),
                  const SizedBox(height: 4),
                  Text(
                    '${jsonText(item['authors'], '作者未设置')} · ${jsonText(item['publication_year'], '年份未设置')}',
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                    style: TextStyle(
                      color: AppPalette.of(context).muted,
                      fontSize: 13,
                    ),
                  ),
                  const SizedBox(height: 5),
                  Text(
                    status,
                    style: TextStyle(
                      color: status == '阅读中' || status == '已读'
                          ? AppPalette.of(context).success
                          : AppPalette.of(context).warning,
                      fontSize: 13,
                      fontWeight: FontWeight.w700,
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

class _ReaderCanvas extends StatelessWidget {
  const _ReaderCanvas({
    required this.textStatus,
    required this.singlePage,
    required this.onRelocate,
    required this.path,
    required this.loading,
    required this.error,
    required this.controller,
    required this.backend,
    required this.placingTextBox,
    required this.pageIndex,
    required this.zoomFactor,
    required this.onPdfTap,
    required this.selectionRegion,
    required this.selectedText,
    required this.selectionToolbarVisible,
    required this.highlightColor,
    required this.underlineColor,
    required this.squigglyColor,
    required this.onDocumentLoaded,
    required this.onAnnotationSelected,
    required this.onPageChanged,
    required this.onZoomChanged,
    required this.onSelectionChanged,
    required this.onLoadFailed,
    required this.onCopy,
    required this.onMarkup,
    required this.onQuickTool,
  });
  final String textStatus;
  final bool singlePage;
  final VoidCallback onRelocate;
  final String? path;
  final bool loading;
  final String? error;
  final ReaderPdfController controller;
  final ReaderPdfBackend? backend;
  final bool placingTextBox;
  final int pageIndex;
  final double zoomFactor;
  final ReaderPageTap onPdfTap;
  final Rect? selectionRegion;
  final String? selectedText;
  final bool selectionToolbarVisible;
  final Color highlightColor;
  final Color underlineColor;
  final Color squigglyColor;
  final ValueChanged<List<Size>> onDocumentLoaded;
  final ValueChanged<ReaderOverlay> onAnnotationSelected;
  final ValueChanged<int> onPageChanged;
  final ValueChanged<double> onZoomChanged;
  final ReaderSelectionChanged onSelectionChanged;
  final ValueChanged<String> onLoadFailed;
  final VoidCallback onCopy;
  final ValueChanged<_MarkupKind> onMarkup;
  final ValueChanged<_ReaderTool> onQuickTool;

  @override
  Widget build(BuildContext context) {
    if (textStatus == 'corrupted' || textStatus == 'encrypted') {
      return Center(
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            AppStateView.error(
              message: textStatus == 'encrypted'
                  ? 'PDF 已加密，请先导入已解密的文件'
                  : 'PDF 损坏或文件不可访问',
            ),
            if (textStatus == 'corrupted')
              TextButton(onPressed: onRelocate, child: const Text('重新定位文件')),
          ],
        ),
      );
    }
    return Column(
      children: [
        if (textStatus == 'no_text' || textStatus == 'font_issue')
          AppBanner(
            textStatus == 'no_text'
                ? 'PDF 无文本层，可继续阅读和记笔记。扫描件可先进行 OCR。'
                : 'PDF 字体映射异常，请核对提取文本。',
            tone: AppTone.warning,
          ),
        Expanded(child: _canvas()),
      ],
    );
  }

  Widget _canvas() => LayoutBuilder(
    builder: (context, constraints) {
      final toolbarWidth = constraints.maxWidth >= 454
          ? 430.0
          : (constraints.maxWidth - 24).clamp(260, 430).toDouble();
      final region = selectionRegion;
      final toolbarLeft = region == null
          ? 12.0
          : (region.center.dx - toolbarWidth / 2)
                .clamp(12.0, constraints.maxWidth - toolbarWidth - 12.0)
                .toDouble();
      final preferredTop = region == null
          ? 12.0
          : region.top >= 62
          ? region.top - 56
          : region.bottom + 10;
      final toolbarTop = preferredTop
          .clamp(8.0, constraints.maxHeight - 54.0)
          .toDouble();
      return Stack(
        children: [
          if (loading)
            const Center(child: CircularProgressIndicator())
          else if (error != null)
            Center(
              child: Text(
                error!,
                style: TextStyle(color: AppPalette.of(context).danger),
              ),
            )
          else if (path == null || path!.isEmpty)
            Center(
              child: Text(
                '当前文献尚未关联 PDF，请从文献库导入 PDF',
                style: TextStyle(color: AppPalette.of(context).muted),
              ),
            )
          else
            Positioned.fill(
              child: ReaderPdfSurface(
                key: ValueKey(path),
                path: path!,
                backend: backend,
                controller: controller,
                layout: singlePage
                    ? ReaderPdfLayout.single
                    : ReaderPdfLayout.continuous,
                initialPageNumber: pageIndex + 1,
                initialZoomLevel: zoomFactor,
                placingTextBox: placingTextBox,
                onPageTap: onPdfTap,
                onOverlaySelected: onAnnotationSelected,
                onDocumentLoaded: onDocumentLoaded,
                onPageChanged: onPageChanged,
                onZoomChanged: onZoomChanged,
                onSelectionChanged: onSelectionChanged,
                onLoadFailed: onLoadFailed,
              ),
            ),
          Positioned(
            top: 8,
            right: 8,
            child: ListenableBuilder(
              listenable: controller,
              builder: (context, _) {
                if (controller.searchQuery.isEmpty ||
                    error != null ||
                    loading) {
                  return const SizedBox.shrink();
                }
                return Material(
                  elevation: 3,
                  borderRadius: BorderRadius.circular(6),
                  child: Row(
                    mainAxisSize: MainAxisSize.min,
                    children: [
                      const SizedBox(width: 12),
                      Text(
                        controller.isSearching
                            ? '搜索中…'
                            : '${(controller.currentMatchIndex ?? -1) + 1} / ${controller.totalMatches}',
                      ),
                      IconButton(
                        tooltip: '上一个匹配',
                        onPressed: controller.totalMatches == 0
                            ? null
                            : controller.previousSearchMatch,
                        icon: const Icon(Icons.keyboard_arrow_up),
                      ),
                      IconButton(
                        tooltip: '下一个匹配',
                        onPressed: controller.totalMatches == 0
                            ? null
                            : controller.nextSearchMatch,
                        icon: const Icon(Icons.keyboard_arrow_down),
                      ),
                      IconButton(
                        tooltip: '关闭文内搜索',
                        onPressed: controller.clearSearch,
                        icon: const Icon(Icons.close),
                      ),
                    ],
                  ),
                );
              },
            ),
          ),
          if (selectionToolbarVisible &&
              selectedText != null &&
              selectedText!.isNotEmpty &&
              region != null)
            Positioned(
              left: toolbarLeft,
              top: toolbarTop,
              child: _SelectionToolbar(
                width: toolbarWidth,
                highlightColor: highlightColor,
                underlineColor: underlineColor,
                squigglyColor: squigglyColor,
                onCopy: onCopy,
                onMarkup: onMarkup,
                onTool: onQuickTool,
              ),
            ),
        ],
      );
    },
  );
}

class _ReaderToolRail extends StatelessWidget {
  const _ReaderToolRail({
    this.fullTranslation,
    required this.annotationList,
    this.onShareNote,
    required this.activeTool,
    this.panelWidth = 390,
    required this.selectedText,
    required this.activeNoteId,
    required this.noteController,
    required this.saving,
    required this.annotations,
    required this.notes,
    required this.projects,
    required this.linkedProjectIds,
    required this.translation,
    required this.translationSource,
    required this.translationLoading,
    required this.annotationSettingsKind,
    required this.highlightColor,
    required this.underlineColor,
    required this.squigglyColor,
    required this.highlightOpacity,
    required this.underlineThickness,
    required this.squigglyThickness,
    required this.onTool,
    required this.onClose,
    required this.onSaveNote,
    required this.onOpenNote,
    required this.onStartNewNote,
    required this.onDeleteAnnotation,
    required this.deletingAnnotationIds,
    required this.onTranslate,
    required this.onTranslatePage,
    required this.onTranslationSettings,
    required this.onAnnotationKind,
    required this.onAnnotationColor,
    required this.onHighlightOpacity,
    required this.onUnderlineThickness,
    required this.onSquigglyThickness,
    required this.assistantActions,
    required this.textBoxAction,
    required this.onLinkProject,
  });
  final Widget? fullTranslation;
  final Widget annotationList;
  final ValueChanged<JsonMap>? onShareNote;
  final double panelWidth;
  final _ReaderTool? activeTool;
  final String? selectedText;
  final String? activeNoteId;
  final TextEditingController noteController;
  final bool saving;
  final List<JsonMap> annotations;
  final List<JsonMap> notes;
  final List<JsonMap> projects;
  final Set<String> linkedProjectIds;
  final String translation;
  final String translationSource;
  final bool translationLoading;
  final _MarkupKind annotationSettingsKind;
  final Color highlightColor;
  final Color underlineColor;
  final Color squigglyColor;
  final double highlightOpacity;
  final double underlineThickness;
  final double squigglyThickness;
  final ValueChanged<_ReaderTool> onTool;
  final VoidCallback onClose;
  final Future<void> Function() onSaveNote;
  final ValueChanged<JsonMap> onOpenNote;
  final VoidCallback onStartNewNote;
  final ValueChanged<JsonMap> onDeleteAnnotation;
  final Set<String> deletingAnnotationIds;
  final Future<void> Function() onTranslate;
  final Future<void> Function() onTranslatePage;
  final Future<void> Function()? onTranslationSettings;
  final ValueChanged<_MarkupKind> onAnnotationKind;
  final void Function(_MarkupKind kind, Color color) onAnnotationColor;
  final ValueChanged<double> onHighlightOpacity;
  final ValueChanged<double> onUnderlineThickness;
  final ValueChanged<double> onSquigglyThickness;
  final Widget assistantActions;
  final Widget textBoxAction;
  final Future<void> Function(String projectId) onLinkProject;

  @override
  Widget build(BuildContext context) => SizedBox(
    width: activeTool == null ? 62 : panelWidth,
    child: Row(
      children: [
        if (activeTool != null)
          SizedBox(
            width: panelWidth - 62,
            child: activeTool == _ReaderTool.assistant
                ? assistantActions
                : _ToolPopover(
                    tool: activeTool!,
                    selectedText: selectedText,
                    activeNoteId: activeNoteId,
                    controller: noteController,
                    saving: saving,
                    annotations: annotations,
                    notes: notes,
                    projects: projects,
                    linkedProjectIds: linkedProjectIds,
                    translation: translation,
                    translationSource: translationSource,
                    translationLoading: translationLoading,
                    annotationSettingsKind: annotationSettingsKind,
                    textBoxAction: textBoxAction,
                    highlightColor: highlightColor,
                    underlineColor: underlineColor,
                    squigglyColor: squigglyColor,
                    highlightOpacity: highlightOpacity,
                    underlineThickness: underlineThickness,
                    squigglyThickness: squigglyThickness,
                    onClose: onClose,
                    onSaveNote: onSaveNote,
                    onOpenNote: onOpenNote,
                    onStartNewNote: onStartNewNote,
                    onDeleteAnnotation: onDeleteAnnotation,
                    deletingAnnotationIds: deletingAnnotationIds,
                    fullTranslation: fullTranslation,
                    annotationList: annotationList,
                    onShareNote: onShareNote,
                    onTranslate: onTranslate,
                    onTranslatePage: onTranslatePage,
                    onTranslationSettings: onTranslationSettings,
                    onAnnotationKind: onAnnotationKind,
                    onAnnotationColor: onAnnotationColor,
                    onHighlightOpacity: onHighlightOpacity,
                    onUnderlineThickness: onUnderlineThickness,
                    onSquigglyThickness: onSquigglyThickness,
                    onLinkProject: onLinkProject,
                  ),
          ),
        Container(
          width: 62,
          decoration: BoxDecoration(
            color: AppPalette.of(context).surface,
            border: Border(
              left: BorderSide(color: AppPalette.of(context).line),
            ),
          ),
          child: Column(
            children: [
              const Spacer(),
              _ToolButton(
                tool: _ReaderTool.note,
                active: activeTool == _ReaderTool.note,
                icon: Icons.edit_note_rounded,
                label: '笔记',
                onTap: onTool,
              ),
              _ToolButton(
                tool: _ReaderTool.annotation,
                active: activeTool == _ReaderTool.annotation,
                icon: Icons.highlight_rounded,
                label: '批注',
                onTap: onTool,
              ),
              _ToolButton(
                tool: _ReaderTool.translation,
                active: activeTool == _ReaderTool.translation,
                icon: Icons.translate_rounded,
                label: '翻译',
                onTap: onTool,
              ),
              _ToolButton(
                tool: _ReaderTool.relation,
                active: activeTool == _ReaderTool.relation,
                icon: Icons.link_rounded,
                label: '关联',
                onTap: onTool,
              ),
              const Spacer(),
              const Padding(
                padding: EdgeInsets.symmetric(horizontal: 12),
                child: Divider(height: 1),
              ),
              _ToolButton(
                tool: _ReaderTool.assistant,
                active: activeTool == _ReaderTool.assistant,
                icon: Icons.auto_awesome_rounded,
                label: 'AI文献助手',
                onTap: onTool,
              ),
              const SizedBox(height: 10),
            ],
          ),
        ),
      ],
    ),
  );
}

class _ToolPopover extends StatelessWidget {
  const _ToolPopover({
    this.fullTranslation,
    required this.annotationList,
    this.onShareNote,
    required this.tool,
    required this.selectedText,
    required this.activeNoteId,
    required this.controller,
    required this.saving,
    required this.annotations,
    required this.notes,
    required this.projects,
    required this.linkedProjectIds,
    required this.translation,
    required this.translationSource,
    required this.translationLoading,
    required this.annotationSettingsKind,
    required this.textBoxAction,
    required this.highlightColor,
    required this.underlineColor,
    required this.squigglyColor,
    required this.highlightOpacity,
    required this.underlineThickness,
    required this.squigglyThickness,
    required this.onClose,
    required this.onSaveNote,
    required this.onOpenNote,
    required this.onStartNewNote,
    required this.onDeleteAnnotation,
    required this.deletingAnnotationIds,
    required this.onTranslate,
    required this.onTranslatePage,
    required this.onTranslationSettings,
    required this.onAnnotationKind,
    required this.onAnnotationColor,
    required this.onHighlightOpacity,
    required this.onUnderlineThickness,
    required this.onSquigglyThickness,
    required this.onLinkProject,
  });
  final Widget? fullTranslation;
  final Widget annotationList;
  final ValueChanged<JsonMap>? onShareNote;
  final _ReaderTool tool;
  final String? selectedText;
  final String? activeNoteId;
  final TextEditingController controller;
  final bool saving;
  final List<JsonMap> annotations;
  final List<JsonMap> notes;
  final List<JsonMap> projects;
  final Set<String> linkedProjectIds;
  final String translation;
  final String translationSource;
  final bool translationLoading;
  final _MarkupKind annotationSettingsKind;
  final Widget textBoxAction;
  final Color highlightColor;
  final Color underlineColor;
  final Color squigglyColor;
  final double highlightOpacity;
  final double underlineThickness;
  final double squigglyThickness;
  final VoidCallback onClose;
  final Future<void> Function() onSaveNote;
  final ValueChanged<JsonMap> onOpenNote;
  final VoidCallback onStartNewNote;
  final ValueChanged<JsonMap> onDeleteAnnotation;
  final Set<String> deletingAnnotationIds;
  final Future<void> Function() onTranslate;
  final Future<void> Function() onTranslatePage;
  final Future<void> Function()? onTranslationSettings;
  final ValueChanged<_MarkupKind> onAnnotationKind;
  final void Function(_MarkupKind kind, Color color) onAnnotationColor;
  final ValueChanged<double> onHighlightOpacity;
  final ValueChanged<double> onUnderlineThickness;
  final ValueChanged<double> onSquigglyThickness;
  final Future<void> Function(String projectId) onLinkProject;

  @override
  Widget build(BuildContext context) {
    final title = switch (tool) {
      _ReaderTool.annotation => '批注',
      _ReaderTool.note => '笔记',
      _ReaderTool.translation => '翻译',
      _ReaderTool.relation => '关联科研项目',
      _ReaderTool.assistant => 'AI 文献助手',
    };
    final body = <Widget>[];
    if (tool == _ReaderTool.translation && fullTranslation != null) {
      body.add(fullTranslation!);
      if (onTranslationSettings != null) {
        body.add(
          TextButton(
            onPressed: onTranslationSettings,
            child: const Text('翻译设置'),
          ),
        );
      }
    } else if (tool == _ReaderTool.translation) {
      body.addAll([
        Row(
          children: [
            Expanded(
              child: Text(
                '百度翻译',
                style: TextStyle(
                  color: AppPalette.of(context).accent,
                  fontWeight: FontWeight.w700,
                ),
              ),
            ),
          ],
        ),
        Wrap(
          spacing: 8,
          runSpacing: 8,
          children: [
            FilledButton(
              onPressed: selectedText == null || translationLoading
                  ? null
                  : onTranslate,
              child: const Text('翻译选中文字'),
            ),
            OutlinedButton(
              onPressed: translationLoading ? null : onTranslatePage,
              child: const Text('翻译当前页'),
            ),
          ],
        ),
        const SizedBox(height: 12),
        Text(
          '原文',
          style: TextStyle(color: AppPalette.of(context).muted, fontSize: 14),
        ),
        const SizedBox(height: 6),
        _QuoteBox(
          expanded: true,
          text: translationSource.isNotEmpty
              ? translationSource
              : selectedText ?? '选中文字，或点击“翻译当前页”。',
        ),
        const SizedBox(height: 12),
        Text(
          '译文',
          style: TextStyle(color: AppPalette.of(context).muted, fontSize: 14),
        ),
        const SizedBox(height: 6),
        _QuoteBox(
          expanded: true,
          text: translationLoading
              ? '正在翻译…'
              : translation.isEmpty
              ? '翻译结果将在这里显示。'
              : translation,
        ),
        const SizedBox(height: 14),
        Align(
          alignment: Alignment.centerRight,
          child: OutlinedButton(
            onPressed: translation.isEmpty
                ? null
                : () => Clipboard.setData(ClipboardData(text: translation)),
            child: const Text('复制译文'),
          ),
        ),
      ]);
    } else if (tool == _ReaderTool.relation) {
      body.addAll([
        Text(
          '关联科研项目',
          style: TextStyle(color: AppPalette.of(context).muted, fontSize: 14),
        ),
        const SizedBox(height: 10),
        ...projects.map((project) {
          final id = jsonText(project['id']);
          final linked = linkedProjectIds.contains(id);
          return ListTile(
            contentPadding: EdgeInsets.zero,
            title: Text(
              recordTitle(project),
              maxLines: 2,
              overflow: TextOverflow.ellipsis,
              style: TextStyle(fontSize: 14, color: AppPalette.of(context).ink),
            ),
            trailing: linked
                ? Icon(
                    Icons.check_circle,
                    color: AppPalette.of(context).success,
                    size: 18,
                  )
                : TextButton(
                    onPressed: () => onLinkProject(id),
                    child: const Text('关联'),
                  ),
          );
        }),
      ]);
    } else if (tool == _ReaderTool.annotation) {
      body.add(textBoxAction);
      final activeColor = switch (annotationSettingsKind) {
        _MarkupKind.highlight => highlightColor,
        _MarkupKind.underline => underlineColor,
        _MarkupKind.squiggly => squigglyColor,
      };
      final thickness = switch (annotationSettingsKind) {
        _MarkupKind.highlight => 1.0,
        _MarkupKind.underline => underlineThickness,
        _MarkupKind.squiggly => squigglyThickness,
      };
      body.addAll([
        Text(
          '标记样式',
          style: TextStyle(color: AppPalette.of(context).muted, fontSize: 14),
        ),
        const SizedBox(height: 10),
        Row(
          children: [
            Expanded(
              child: _SettingChoice(
                label: '高亮',
                icon: Icons.highlight_rounded,
                active: annotationSettingsKind == _MarkupKind.highlight,
                onTap: () => onAnnotationKind(_MarkupKind.highlight),
              ),
            ),
            const SizedBox(width: 6),
            Expanded(
              child: _SettingChoice(
                label: '下划线',
                icon: Icons.format_underlined_rounded,
                active: annotationSettingsKind == _MarkupKind.underline,
                onTap: () => onAnnotationKind(_MarkupKind.underline),
              ),
            ),
            const SizedBox(width: 6),
            Expanded(
              child: _SettingChoice(
                label: '波浪线',
                icon: Icons.gesture_rounded,
                active: annotationSettingsKind == _MarkupKind.squiggly,
                onTap: () => onAnnotationKind(_MarkupKind.squiggly),
              ),
            ),
          ],
        ),
        const SizedBox(height: 18),
        const Text('颜色', style: TextStyle(color: kMuted, fontSize: 14)),
        const SizedBox(height: 10),
        Wrap(
          spacing: 10,
          runSpacing: 10,
          children:
              const <Color>[
                    Color(0xFFF2C94C),
                    Color(0xFF4F7FFF),
                    Color(0xFF46B99A),
                    Color(0xFF8B6EF5),
                    Color(0xFFE66B77),
                  ]
                  .map(
                    (color) => _SelectableColorDot(
                      color: color,
                      selected: color.toARGB32() == activeColor.toARGB32(),
                      onTap: () =>
                          onAnnotationColor(annotationSettingsKind, color),
                    ),
                  )
                  .toList(),
        ),
        const SizedBox(height: 18),
        Text(
          annotationSettingsKind == _MarkupKind.highlight ? '透明度' : '粗细',
          style: TextStyle(color: AppPalette.of(context).muted, fontSize: 14),
        ),
        const SizedBox(height: 10),
        Row(
          children: annotationSettingsKind == _MarkupKind.highlight
              ? <Widget>[
                  _ValueChoice(
                    label: '浅',
                    active: highlightOpacity == .55,
                    onTap: () => onHighlightOpacity(.55),
                  ),
                  _ValueChoice(
                    label: '中',
                    active: highlightOpacity == .8,
                    onTap: () => onHighlightOpacity(.8),
                  ),
                  _ValueChoice(
                    label: '深',
                    active: highlightOpacity == 1,
                    onTap: () => onHighlightOpacity(1),
                  ),
                ]
              : <Widget>[
                  _ValueChoice(
                    label: '细',
                    active: thickness == 1,
                    onTap: () => annotationSettingsKind == _MarkupKind.underline
                        ? onUnderlineThickness(1)
                        : onSquigglyThickness(1),
                  ),
                  _ValueChoice(
                    label: '标准',
                    active: thickness == 2,
                    onTap: () => annotationSettingsKind == _MarkupKind.underline
                        ? onUnderlineThickness(2)
                        : onSquigglyThickness(2),
                  ),
                  _ValueChoice(
                    label: '粗',
                    active: thickness == 3,
                    onTap: () => annotationSettingsKind == _MarkupKind.underline
                        ? onUnderlineThickness(3)
                        : onSquigglyThickness(3),
                  ),
                ],
        ),
        const SizedBox(height: 20),
        Text(
          '本文批注 ${annotations.length} 条',
          style: TextStyle(
            color: AppPalette.of(context).ink,
            fontSize: 13,
            fontWeight: FontWeight.w700,
          ),
        ),
        const SizedBox(height: 10),
        annotationList,
      ]);
    } else {
      final activeNote = notes
          .where((note) => note['id'] == activeNoteId)
          .firstOrNull;
      body.add(
        _VisibilityControl(
          entry: activeNote ?? const {},
          onShare: activeNote == null || onShareNote == null
              ? null
              : () => onShareNote!(activeNote),
        ),
      );
      body.addAll([
        ...[
          Row(
            children: [
              Expanded(
                child: Text(
                  activeNoteId != null ? '正在编辑已保存笔记' : '正在编辑草稿',
                  style: TextStyle(
                    color: AppPalette.of(context).accent,
                    fontSize: 14,
                    fontWeight: FontWeight.w700,
                  ),
                ),
              ),
              TextButton.icon(
                onPressed: saving ? null : onStartNewNote,
                icon: const Icon(Icons.add_rounded, size: 16),
                label: const Text('新建笔记'),
              ),
            ],
          ),
          const SizedBox(height: 8),
        ],
        if (selectedText != null) _QuoteBox(text: selectedText!),
        if (selectedText != null) const SizedBox(height: 12),
        _MarkdownNoteEditor(
          key: ValueKey(activeNoteId),
          controller: controller,
          saved: activeNoteId != null,
          saving: saving,
          onSave: onSaveNote,
        ),
        const SizedBox(height: 14),
        Text(
          '已有笔记 ${notes.length} 条',
          style: TextStyle(color: AppPalette.of(context).muted, fontSize: 14),
        ),
        if (notes.isNotEmpty) ...[
          const SizedBox(height: 8),
          ...notes.map(
            (entry) => _NoteListItem(
              entry: entry,
              active: jsonText(entry['id']) == activeNoteId,
              onTap: () => onOpenNote(entry),
              onShare: onShareNote == null ? null : () => onShareNote!(entry),
            ),
          ),
        ],
      ]);
    }
    return Container(
      margin: const EdgeInsets.symmetric(vertical: 18),
      decoration: BoxDecoration(
        color: AppPalette.of(context).surface,
        borderRadius: BorderRadius.circular(14),
        border: Border.all(color: AppPalette.of(context).line),
        boxShadow: const [
          BoxShadow(
            color: Color(0x11202536),
            blurRadius: 18,
            offset: Offset(0, 5),
          ),
        ],
      ),
      child: Column(
        children: [
          Padding(
            padding: const EdgeInsets.fromLTRB(16, 10, 8, 8),
            child: Row(
              children: [
                Text(
                  title,
                  style: TextStyle(
                    color: AppPalette.of(context).ink,
                    fontSize: 16,
                    fontWeight: FontWeight.w700,
                  ),
                ),
                const Spacer(),
                IconButton(
                  onPressed: onClose,
                  tooltip: '关闭面板',
                  icon: Icon(
                    Icons.close_rounded,
                    color: AppPalette.of(context).muted,
                    size: 18,
                  ),
                ),
              ],
            ),
          ),
          const Divider(height: 1),
          Expanded(
            child: SingleChildScrollView(
              padding: const EdgeInsets.fromLTRB(16, 16, 16, 20),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: body,
              ),
            ),
          ),
        ],
      ),
    );
  }
}

class _SelectionToolbar extends StatelessWidget {
  const _SelectionToolbar({
    required this.width,
    required this.highlightColor,
    required this.underlineColor,
    required this.squigglyColor,
    required this.onCopy,
    required this.onMarkup,
    required this.onTool,
  });
  final double width;
  final Color highlightColor;
  final Color underlineColor;
  final Color squigglyColor;
  final VoidCallback onCopy;
  final ValueChanged<_MarkupKind> onMarkup;
  final ValueChanged<_ReaderTool> onTool;
  @override
  Widget build(BuildContext context) => Material(
    elevation: 6,
    shadowColor: const Color(0x33202536),
    borderRadius: BorderRadius.circular(10),
    color: AppPalette.of(context).surface,
    child: Container(
      width: width,
      height: 48,
      decoration: BoxDecoration(
        borderRadius: BorderRadius.circular(10),
        border: Border.all(color: AppPalette.of(context).line),
      ),
      child: Row(
        children: [
          _SelectionIconAction(
            tooltip: '复制',
            icon: Icons.copy_all_rounded,
            color: AppPalette.of(context).muted,
            onTap: onCopy,
          ),
          const _ToolbarDivider(),
          _SelectionIconAction(
            tooltip: '高亮',
            icon: Icons.highlight_rounded,
            color: highlightColor,
            onTap: () => onMarkup(_MarkupKind.highlight),
          ),
          _SelectionIconAction(
            tooltip: '下划线',
            icon: Icons.format_underlined_rounded,
            color: underlineColor,
            onTap: () => onMarkup(_MarkupKind.underline),
          ),
          _SelectionIconAction(
            tooltip: '波浪线',
            icon: Icons.gesture_rounded,
            color: squigglyColor,
            onTap: () => onMarkup(_MarkupKind.squiggly),
          ),
          const _ToolbarDivider(),
          _SelectionTextAction(
            label: '笔记',
            icon: Icons.edit_note_rounded,
            onTap: () => onTool(_ReaderTool.note),
          ),
          _SelectionTextAction(
            label: '翻译',
            icon: Icons.translate_rounded,
            onTap: () => onTool(_ReaderTool.translation),
          ),
          const Spacer(),
          _SelectionTextAction(
            label: 'AI文献助手',
            icon: Icons.auto_awesome_rounded,
            color: AppPalette.of(context).accent,
            onTap: () => onTool(_ReaderTool.assistant),
          ),
          const SizedBox(width: 4),
        ],
      ),
    ),
  );
}

class _SelectionIconAction extends StatelessWidget {
  const _SelectionIconAction({
    required this.tooltip,
    required this.icon,
    required this.color,
    required this.onTap,
  });
  final String tooltip;
  final IconData icon;
  final Color? color;
  final VoidCallback onTap;
  @override
  Widget build(BuildContext context) => IconButton(
    onPressed: onTap,
    tooltip: tooltip,
    visualDensity: VisualDensity.compact,
    padding: const EdgeInsets.symmetric(horizontal: 7),
    constraints: const BoxConstraints(minWidth: 38, minHeight: 42),
    icon: Icon(icon, size: 19, color: color),
  );
}

class _SelectionTextAction extends StatelessWidget {
  const _SelectionTextAction({
    required this.label,
    required this.icon,
    required this.onTap,
    this.color,
  });
  final String label;
  final IconData icon;
  final Color? color;
  final VoidCallback onTap;
  @override
  Widget build(BuildContext context) => TextButton.icon(
    onPressed: onTap,
    icon: Icon(icon, size: 16),
    label: Text(label),
    style: TextButton.styleFrom(
      foregroundColor: color,
      padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 7),
      textStyle: const TextStyle(fontSize: 13, fontWeight: FontWeight.w700),
    ),
  );
}

class _ToolbarDivider extends StatelessWidget {
  const _ToolbarDivider();
  @override
  Widget build(BuildContext context) => Container(
    width: 1,
    height: 22,
    margin: const EdgeInsets.symmetric(horizontal: 2),
    color: AppPalette.of(context).line,
  );
}

class _ToolButton extends StatelessWidget {
  const _ToolButton({
    required this.tool,
    required this.active,
    required this.icon,
    required this.label,
    required this.onTap,
  });
  final _ReaderTool tool;
  final bool active;
  final IconData icon;
  final String label;
  final ValueChanged<_ReaderTool> onTap;
  @override
  Widget build(BuildContext context) => Padding(
    padding: const EdgeInsets.symmetric(vertical: 6),
    child: InkWell(
      onTap: () => onTap(tool),
      borderRadius: BorderRadius.circular(10),
      child: Container(
        width: 48,
        padding: const EdgeInsets.symmetric(vertical: 9),
        decoration: BoxDecoration(
          color: active
              ? AppPalette.of(context).accentSoft
              : Colors.transparent,
          borderRadius: BorderRadius.circular(10),
        ),
        child: Column(
          children: [
            Icon(
              icon,
              color: active
                  ? AppPalette.of(context).accentOnSoft
                  : AppPalette.of(context).muted,
              size: 22,
            ),
            const SizedBox(height: 4),
            Text(
              label,
              maxLines: 2,
              textAlign: TextAlign.center,
              overflow: TextOverflow.ellipsis,
              style: TextStyle(
                color: active
                    ? AppPalette.of(context).accentOnSoft
                    : AppPalette.of(context).muted,
                fontSize: 13,
                fontWeight: FontWeight.w700,
              ),
            ),
          ],
        ),
      ),
    ),
  );
}

class _FilterChip extends StatelessWidget {
  const _FilterChip({
    required this.label,
    required this.value,
    required this.active,
    required this.onTap,
  });
  final String label;
  final String value;
  final bool active;
  final ValueChanged<String> onTap;
  @override
  Widget build(BuildContext context) => InkWell(
    onTap: () => onTap(value),
    borderRadius: BorderRadius.circular(8),
    child: Container(
      padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 6),
      decoration: BoxDecoration(
        color: active
            ? AppPalette.of(context).accentSoft
            : AppPalette.of(context).surfaceAlt,
        borderRadius: BorderRadius.circular(8),
      ),
      child: Text(
        label,
        style: TextStyle(
          color: active
              ? AppPalette.of(context).accentOnSoft
              : AppPalette.of(context).muted,
          fontSize: 13,
          fontWeight: FontWeight.w700,
        ),
      ),
    ),
  );
}

class _MarkdownNoteEditor extends StatefulWidget {
  const _MarkdownNoteEditor({
    super.key,
    required this.controller,
    required this.saved,
    required this.saving,
    required this.onSave,
  });

  final TextEditingController controller;
  final bool saved;
  final bool saving;
  final VoidCallback onSave;

  @override
  State<_MarkdownNoteEditor> createState() => _MarkdownNoteEditorState();
}

class _MarkdownNoteEditorState extends State<_MarkdownNoteEditor> {
  late bool _editing = !widget.saved;

  void _insert(String before, String after) {
    final controller = widget.controller;
    final selection = controller.selection;
    final start = selection.isValid ? selection.start : controller.text.length;
    final end = selection.isValid ? selection.end : start;
    final value = before + controller.text.substring(start, end) + after;
    controller.value = TextEditingValue(
      text: controller.text.replaceRange(start, end, value),
      selection: TextSelection.collapsed(
        offset: start + value.length - after.length,
      ),
    );
  }

  @override
  Widget build(BuildContext context) => Column(
    crossAxisAlignment: CrossAxisAlignment.start,
    children: [
      SegmentedButton<bool>(
        segments: const [
          ButtonSegment(value: false, label: Text('预览')),
          ButtonSegment(value: true, label: Text('编辑')),
        ],
        selected: {_editing},
        onSelectionChanged: (value) => setState(() => _editing = value.single),
      ),
      const SizedBox(height: 8),
      if (_editing) ...[
        Wrap(
          children: [
            for (final (label, before, after) in const [
              ('H2', '## ', ''),
              ('B', '**', '**'),
              ('引用', '> ', ''),
              ('列表', '- ', ''),
              ('代码', '```\n', '\n```'),
            ])
              TextButton(
                onPressed: widget.saving ? null : () => _insert(before, after),
                child: Text(label),
              ),
          ],
        ),
        CallbackShortcuts(
          bindings: {
            const SingleActivator(LogicalKeyboardKey.enter, control: true): () {
              if (!widget.saving) widget.onSave();
            },
          },
          child: TextField(
            controller: widget.controller,
            readOnly: widget.saving,
            maxLines: 5,
            decoration: const InputDecoration(
              hintText: '写下你的想法、问题或要点…',
              border: OutlineInputBorder(),
            ),
          ),
        ),
        Align(
          alignment: Alignment.centerRight,
          child: FilledButton(
            onPressed: widget.saving ? null : widget.onSave,
            child: Text(
              widget.saving
                  ? '保存中…'
                  : widget.saved
                  ? '保存修改'
                  : '保存笔记',
            ),
          ),
        ),
      ] else
        MarkdownNoteView(widget.controller.text),
    ],
  );
}

class _QuoteBox extends StatelessWidget {
  const _QuoteBox({required this.text, this.expanded = false});
  final String text;
  final bool expanded;
  @override
  Widget build(BuildContext context) => Container(
    width: double.infinity,
    padding: const EdgeInsets.all(11),
    decoration: BoxDecoration(
      color: AppPalette.of(context).surfaceAlt,
      borderRadius: BorderRadius.circular(9),
      border: Border.all(color: AppPalette.of(context).line),
    ),
    child: expanded
        ? SelectableText(
            text,
            style: TextStyle(
              color: AppPalette.of(context).ink,
              fontSize: 14,
              height: 1.6,
            ),
          )
        : Text(
            text,
            maxLines: 5,
            overflow: TextOverflow.ellipsis,
            style: TextStyle(
              color: AppPalette.of(context).ink,
              fontSize: 14,
              height: 1.6,
            ),
          ),
  );
}

class _SettingChoice extends StatelessWidget {
  const _SettingChoice({
    required this.label,
    required this.icon,
    required this.active,
    required this.onTap,
  });
  final String label;
  final IconData icon;
  final bool active;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) => InkWell(
    onTap: onTap,
    borderRadius: BorderRadius.circular(9),
    child: Container(
      padding: const EdgeInsets.symmetric(horizontal: 9, vertical: 9),
      decoration: BoxDecoration(
        color: active
            ? AppPalette.of(context).accentSoft
            : AppPalette.of(context).surfaceAlt,
        borderRadius: BorderRadius.circular(9),
        border: Border.all(
          color: active
              ? AppPalette.of(context).accentOnSoft
              : AppPalette.of(context).line,
        ),
      ),
      child: Row(
        mainAxisSize: MainAxisSize.min,
        mainAxisAlignment: MainAxisAlignment.center,
        children: [
          Icon(
            icon,
            size: 16,
            color: active
                ? AppPalette.of(context).accentOnSoft
                : AppPalette.of(context).muted,
          ),
          const SizedBox(width: 5),
          Text(
            label,
            style: TextStyle(
              color: active
                  ? AppPalette.of(context).accentOnSoft
                  : AppPalette.of(context).ink,
              fontSize: 13,
              fontWeight: FontWeight.w700,
            ),
          ),
        ],
      ),
    ),
  );
}

class _ValueChoice extends StatelessWidget {
  const _ValueChoice({
    required this.label,
    required this.active,
    required this.onTap,
  });
  final String label;
  final bool active;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) => Expanded(
    child: Padding(
      padding: const EdgeInsets.only(right: 7),
      child: OutlinedButton(
        onPressed: onTap,
        style: OutlinedButton.styleFrom(
          foregroundColor: active
              ? AppPalette.of(context).accent
              : AppPalette.of(context).muted,
          backgroundColor: active
              ? AppPalette.of(context).accentSoft
              : AppPalette.of(context).surface,
          side: BorderSide(
            color: active
                ? AppPalette.of(context).accentOnSoft
                : AppPalette.of(context).line,
          ),
          padding: const EdgeInsets.symmetric(vertical: 8),
          minimumSize: Size.zero,
        ),
        child: Text(label, style: const TextStyle(fontSize: 13)),
      ),
    ),
  );
}

class _SelectableColorDot extends StatelessWidget {
  const _SelectableColorDot({
    required this.color,
    required this.selected,
    required this.onTap,
  });
  final Color color;
  final bool selected;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) => InkWell(
    onTap: onTap,
    customBorder: const CircleBorder(),
    child: AnimatedContainer(
      duration: const Duration(milliseconds: 140),
      width: 30,
      height: 30,
      padding: const EdgeInsets.all(4),
      decoration: BoxDecoration(
        color: AppPalette.of(context).surface,
        shape: BoxShape.circle,
        border: Border.all(
          color: selected
              ? AppPalette.of(context).ink
              : AppPalette.of(context).line,
          width: selected ? 2 : 1,
        ),
      ),
      child: DecoratedBox(
        decoration: BoxDecoration(color: color, shape: BoxShape.circle),
        child: selected
            ? Icon(
                Icons.check_rounded,
                color: AppPalette.of(context).surface,
                size: 14,
              )
            : null,
      ),
    ),
  );
}

class _PanelEmpty extends StatelessWidget {
  const _PanelEmpty({required this.text});
  final String text;
  @override
  Widget build(BuildContext context) => Container(
    width: double.infinity,
    padding: const EdgeInsets.all(12),
    decoration: BoxDecoration(
      color: AppPalette.of(context).surfaceAlt,
      borderRadius: BorderRadius.circular(9),
      border: Border.all(color: AppPalette.of(context).line),
    ),
    child: Text(
      text,
      style: TextStyle(
        color: AppPalette.of(context).muted,
        fontSize: 13,
        height: 1.5,
      ),
    ),
  );
}

class _AnnotationListItem extends StatelessWidget {
  const _AnnotationListItem({
    required this.entry,
    required this.deleting,
    required this.onDelete,
    required this.active,
    required this.onJump,
    this.onRepair,
    this.onShare,
  });
  final JsonMap entry;
  final bool deleting;
  final VoidCallback onDelete, onJump;
  final VoidCallback? onRepair, onShare;
  final bool active;

  @override
  Widget build(BuildContext context) {
    final repair = entry['anchor_status'] == 'needs_repair';
    final kind = _markupKindFromText(
      jsonText(entry['annotation_type'], 'highlight'),
    );
    final color = _colorFromHex(
      jsonText(entry['color_hex']),
      const Color(0xFFF2C94C),
    );
    final page = (int.tryParse(jsonText(entry['page_index'])) ?? 0) + 1;
    return GestureDetector(
      onTap: onJump,
      child: Container(
        width: double.infinity,
        margin: const EdgeInsets.only(bottom: 8),
        padding: const EdgeInsets.all(10),
        decoration: BoxDecoration(
          color: AppPalette.of(context).surfaceAlt,
          borderRadius: BorderRadius.circular(9),
          border: Border.all(
            color: active
                ? AppPalette.of(context).accent
                : AppPalette.of(context).line,
          ),
        ),
        child: Row(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Container(
              width: 4,
              height: 38,
              decoration: BoxDecoration(
                color: repair ? AppPalette.of(context).warning : color,
                borderRadius: BorderRadius.circular(4),
              ),
            ),
            const SizedBox(width: 9),
            Expanded(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(
                    '${entry['annotation_type'] == 'text_box' ? '文字批注' : _markupLabel(kind)} · 第 $page 页',
                    style: TextStyle(
                      color: AppPalette.of(context).muted,
                      fontSize: 13,
                      fontWeight: FontWeight.w700,
                    ),
                  ),
                  _VisibilityControl(entry: entry, onShare: onShare),
                  if (repair)
                    Wrap(
                      children: [
                        const AppStatusChip('待修复', tone: AppTone.warning),
                        TextButton(
                          onPressed: onRepair,
                          child: const Text('重新定位'),
                        ),
                      ],
                    ),
                  const SizedBox(height: 5),
                  Text(
                    jsonText(entry['selected_text'], '已保存标记'),
                    maxLines: 2,
                    overflow: TextOverflow.ellipsis,
                    style: TextStyle(
                      color: AppPalette.of(context).ink,
                      fontSize: 13,
                      height: 1.4,
                    ),
                  ),
                ],
              ),
            ),
            const SizedBox(width: 6),
            IconButton(
              onPressed: deleting ? null : onDelete,
              tooltip: '删除批注',
              visualDensity: VisualDensity.compact,
              icon: deleting
                  ? const SizedBox(
                      width: 16,
                      height: 16,
                      child: CircularProgressIndicator(strokeWidth: 2),
                    )
                  : Icon(
                      Icons.delete_outline_rounded,
                      color: AppPalette.of(context).danger,
                      size: 18,
                    ),
            ),
          ],
        ),
      ),
    );
  }
}

class _VisibilityControl extends StatelessWidget {
  const _VisibilityControl({required this.entry, this.onShare});
  final JsonMap entry;
  final VoidCallback? onShare;
  @override
  Widget build(BuildContext context) {
    if (entry['visibility_level'] == 'L2') {
      return const VisibilityLevelBadge.projectCollaboration();
    }
    return InkWell(
      onTap: onShare,
      child: const VisibilityLevelBadge.researchPrivate(),
    );
  }
}

class _NoteListItem extends StatelessWidget {
  const _NoteListItem({
    required this.entry,
    required this.active,
    required this.onTap,
    this.onShare,
  });
  final JsonMap entry;
  final bool active;
  final VoidCallback? onShare;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) => Padding(
    padding: const EdgeInsets.only(bottom: 7),
    child: Material(
      color: active
          ? AppPalette.of(context).accentSoft
          : AppPalette.of(context).surfaceAlt,
      borderRadius: BorderRadius.circular(9),
      child: InkWell(
        onTap: onTap,
        borderRadius: BorderRadius.circular(9),
        child: Container(
          width: double.infinity,
          padding: const EdgeInsets.fromLTRB(11, 9, 7, 9),
          decoration: BoxDecoration(
            borderRadius: BorderRadius.circular(9),
            border: Border.all(
              color: active
                  ? AppPalette.of(context).accentOnSoft
                  : AppPalette.of(context).line,
            ),
          ),
          child: Row(
            children: [
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(
                      jsonText(entry['title'], '阅读笔记'),
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                      style: TextStyle(
                        color: AppPalette.of(context).ink,
                        fontSize: 13,
                        fontWeight: FontWeight.w700,
                      ),
                    ),
                    _VisibilityControl(entry: entry, onShare: onShare),
                    const SizedBox(height: 4),
                    Text(
                      MarkdownNoteView.summary(
                        jsonText(entry['markdown_text'], '已保存内容'),
                      ),
                      maxLines: 2,
                      overflow: TextOverflow.ellipsis,
                      style: TextStyle(
                        color: AppPalette.of(context).muted,
                        fontSize: 13,
                        height: 1.35,
                      ),
                    ),
                  ],
                ),
              ),
              const SizedBox(width: 6),
              Icon(
                Icons.chevron_right_rounded,
                color: AppPalette.of(context).muted,
                size: 18,
              ),
            ],
          ),
        ),
      ),
    ),
  );
}

_MarkupKind _markupKindFromText(String value) => switch (value) {
  'underline' => _MarkupKind.underline,
  'squiggly' => _MarkupKind.squiggly,
  _ => _MarkupKind.highlight,
};

String _markupLabel(_MarkupKind kind) => switch (kind) {
  _MarkupKind.highlight => '高亮',
  _MarkupKind.underline => '下划线',
  _MarkupKind.squiggly => '波浪线',
};

String _colorHex(Color color) {
  final rgb = color.toARGB32() & 0x00FFFFFF;
  return '#${rgb.toRadixString(16).padLeft(6, '0').toUpperCase()}';
}

Color _colorFromHex(String value, Color fallback) {
  final normalized = value.trim().replaceFirst('#', '');
  final parsed = int.tryParse(normalized, radix: 16);
  if (parsed == null) return fallback;
  if (normalized.length == 6) return Color(0xFF000000 | parsed);
  if (normalized.length == 8) return Color(parsed);
  return fallback;
}

double _annotationTagDouble(JsonMap entry, String key, double fallback) {
  final tags = entry['tags'];
  if (tags is! Iterable) return fallback;
  final prefix = 'style:$key:';
  for (final rawTag in tags) {
    final tag = rawTag.toString();
    if (tag.startsWith(prefix)) {
      return double.tryParse(tag.substring(prefix.length)) ?? fallback;
    }
  }
  return fallback;
}

class _ReaderEmpty extends StatelessWidget {
  const _ReaderEmpty({required this.onBack});
  final VoidCallback onBack;
  @override
  Widget build(BuildContext context) => Center(
    child: Column(
      mainAxisSize: MainAxisSize.min,
      children: [
        Text(
          '文献库暂无可阅读内容',
          style: TextStyle(
            color: AppPalette.of(context).ink,
            fontSize: 18,
            fontWeight: FontWeight.w700,
          ),
        ),
        const SizedBox(height: 12),
        OutlinedButton(onPressed: onBack, child: const Text('返回科研进展')),
      ],
    ),
  );
}

class _LiteratureSearchDialog extends StatefulWidget {
  const _LiteratureSearchDialog();

  @override
  State<_LiteratureSearchDialog> createState() =>
      _LiteratureSearchDialogState();
}

class _LiteratureSearchDialogState extends State<_LiteratureSearchDialog> {
  final input = TextEditingController();

  @override
  void dispose() {
    input.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => AlertDialog(
    title: const Text('搜索文献正文'),
    content: TextField(controller: input, autofocus: true),
    actions: [
      TextButton(
        onPressed: () => Navigator.pop(context),
        child: const Text('取消'),
      ),
      FilledButton(
        onPressed: () => Navigator.pop(context, input.text.trim()),
        child: const Text('搜索'),
      ),
    ],
  );
}
