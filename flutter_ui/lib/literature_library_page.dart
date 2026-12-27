import 'dart:convert';
import 'package:flutter/material.dart';
import 'full_bridge_client.dart';
import 'models.dart';
import 'design_tokens.dart';
import 'workbench_widgets.dart';
import 'workbench_components.dart';
import 'workbench_jobs_page.dart';

class LiteratureLibraryPage extends StatefulWidget {
  const LiteratureLibraryPage({
    super.key,
    this.onBack,
    this.backLabel = '返回',
    this.onOpenJobs,
    required this.bridge,
    required this.projects,
    required this.onRead,
    this.jobRevision = 0,
  });
  final VoidCallback? onBack;
  final String backLabel;
  final VoidCallback? onOpenJobs;
  final FullBridgeClient bridge;
  final List<JsonMap> projects;
  final int jobRevision;
  final Future<void> Function(JsonMap literature, int? pageIndex) onRead;
  @override
  State<LiteratureLibraryPage> createState() => _LiteratureLibraryPageState();
}

class _LiteratureLibraryPageState extends State<LiteratureLibraryPage> {
  final _search = TextEditingController();
  List<JsonMap> _items = [], _collections = [], _duplicates = [];
  final Set<String> _selected = {};
  String? _collection, _status, _project, _error;
  bool _fullText = false, _busy = false;
  int _total = 0, _offset = 0;
  Future<JsonMap> _call(String action, [JsonMap values = const {}]) =>
      widget.bridge.request('workbench/$action', values);
  @override
  void initState() {
    super.initState();
    _load();
  }

  @override
  void didUpdateWidget(covariant LiteratureLibraryPage oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (oldWidget.jobRevision != widget.jobRevision) _load();
  }

  @override
  void dispose() {
    _search.dispose();
    super.dispose();
  }

  Future<void> _run(Future<void> Function() work) async {
    if (_busy) return;
    setState(() {
      _busy = true;
      _error = null;
    });
    try {
      await work();
    } catch (error) {
      if (mounted) setState(() => _error = '$error');
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _load() => _run(() async {
    final result = await _call(
      _fullText ? 'reader/search' : 'reader/library',
      _fullText
          ? {'query': _search.text, 'offset': _offset}
          : {
              'query': _search.text,
              'offset': _offset,
              'collection_id': _collection,
              'status': _status,
              'project_id': _project,
            },
    );
    final collections = await _call('reader/collections');
    if (mounted) {
      setState(() {
        _items = jsonMaps(result['items']);
        _total = result['total'] as int;
        _collections = jsonMaps(collections['items']);
        _duplicates = jsonMaps(result['duplicate_candidates']);
      });
    }
  });
  Future<void> _jobs() async {
    final openJobs = widget.onOpenJobs;
    if (openJobs != null) {
      openJobs();
      return;
    }
    await Navigator.of(context).push(
      MaterialPageRoute(
        builder: (_) => WorkbenchJobsPage(bridge: widget.bridge),
      ),
    );
  }

  Future<void> _import([List<String>? dropped]) async {
    final paths =
        dropped ?? await chooseFiles(widget.bridge, filter: 'PDF (*.pdf)');
    if (paths.isEmpty || !mounted) return;
    final options = await workbenchForm(context, '导入 ${paths.length} 篇 PDF', [
      InputSpec(
        'project_id',
        '关联项目（可选）',
        options: recordOptions(widget.projects),
        value: _project,
        required: false,
      ),
      const InputSpec(
        'mode',
        '存储方式',
        value: 'managed',
        options: {'managed': '托管副本', 'reference': '引用原文件'},
      ),
    ], submit: '导入');
    if (options == null) return;
    await _run(() async {
      await _call('jobs/start', {
        'kind': 'reader/import_pdfs',
        'params': {
          'paths': paths,
          'project_id': options['project_id'],
          'managed_copy': options['mode'] == 'managed',
        },
      });
    });
    await _load();
  }

  Future<void> _lookupIdentifier([String? candidate]) async {
    final values = candidate == null
        ? await workbenchForm(context, '通过 DOI / arXiv 入库', [
            const InputSpec('identifier', 'DOI / arXiv 编号'),
          ], submit: '下一步')
        : null;
    final identifier = candidate ?? values?['identifier'] as String?;
    if (identifier == null || !mounted) return;
    var saved = false;
    await _run(() async {
      final pending = await _call('reader/lookup_identifier', {
        'identifier': identifier,
        'confirmed': false,
      });
      if (!mounted) return;
      final confirmed = await showDialog<bool>(
        context: context,
        builder: (ctx) => AlertDialog(
          title: const Text('确认联网查询'),
          content: SelectableText(
            "${pending['normalized_id']}\n${pending['target_url']}",
          ),
          actions: [
            TextButton(
              onPressed: () => Navigator.pop(ctx),
              child: const Text('取消'),
            ),
            FilledButton(
              onPressed: () => Navigator.pop(ctx, true),
              child: const Text('确认查询'),
            ),
          ],
        ),
      );
      if (confirmed != true || !mounted) return;
      final metadata = await _call('reader/lookup_identifier', {
        'identifier': identifier,
        'confirmed': true,
      });
      if (!mounted) return;
      final edited = await workbenchForm(context, '确认题录信息', [
        for (final (key, label) in [
          ('title', '标题'),
          ('authors', '作者'),
          ('publication_year', '年份'),
          ('venue', '期刊 / 会议'),
          ('doi', 'DOI'),
          ('abstract', '摘要'),
        ])
          InputSpec(
            key,
            label,
            value: metadata[key] ?? '',
            required: key == 'title',
            number: key == 'publication_year',
            lines: key == 'abstract' ? 4 : 1,
          ),
      ]);
      if (edited == null || !mounted) return;
      await _call('reader/import_identifier', {
        'identifier': identifier,
        'confirmed': true,
        'project_id': _project,
        'values': {...edited, 'url': metadata['url']},
      });
      saved = true;
    });
    if (saved && mounted) await _load();
  }

  Future<void> _extractIdentifiers(JsonMap row) async {
    String? selected;
    await _run(() async {
      final result = await _call('reader/extract_identifiers', {
        'literature_id': row['id'],
      });
      if (!mounted) return;
      final ids = [
        ...result['dois'] as List,
        ...result['arxiv_ids'] as List,
      ].cast<String>();
      selected = await showDialog<String>(
        context: context,
        builder: (ctx) => SimpleDialog(
          title: const Text('从 PDF 提取 DOI / arXiv'),
          children: [
            if (ids.isEmpty) const ListTile(title: Text('前三页未检测到编号')),
            for (final id in ids)
              SimpleDialogOption(
                onPressed: () => Navigator.pop(ctx, id),
                child: Text(id),
              ),
            SimpleDialogOption(
              onPressed: () => Navigator.pop(ctx),
              child: const Text('关闭'),
            ),
          ],
        ),
      );
    });
    if (selected != null && mounted) await _lookupIdentifier(selected);
  }

  Future<void> _metadata(JsonMap row) async {
    final values = await workbenchForm(context, '文献信息', [
      InputSpec('title', '标题', value: row['title']),
      InputSpec('authors', '作者', value: row['authors'] ?? '', required: false),
      InputSpec(
        'publication_year',
        '年份',
        value: row['publication_year'] ?? '',
        required: false,
        number: true,
      ),
      InputSpec('venue', '期刊 / 会议', value: row['venue'] ?? '', required: false),
      InputSpec('doi', 'DOI', value: row['doi'] ?? '', required: false),
      InputSpec(
        'keywords',
        '关键词 / 标签',
        value: row['keywords'] ?? '',
        required: false,
      ),
      InputSpec(
        'read_status',
        '阅读状态',
        value: row['read_status'] ?? 'inbox',
        options: const {
          'inbox': '收件箱',
          'queued': '待读队列',
          'reading': '阅读中',
          'read': '已读',
          'archived': '归档',
        },
      ),
      InputSpec(
        'abstract',
        '摘要',
        value: row['abstract'] ?? '',
        lines: 4,
        required: false,
      ),
    ]);
    if (values != null) {
      await _run(() async {
        await _call('reader/metadata', {
          'literature_id': row['id'],
          'values': values,
        });
      });
      await _load();
    }
  }

  Future<void> _action(String action) async {
    if (action == 'jobs') {
      await _jobs();
      await _load();
      return;
    }
    if (action == 'import_bibtex' || action == 'import_ris') {
      final paths = await chooseFiles(
        widget.bridge,
        filter: action == 'import_bibtex' ? 'BibTeX (*.bib)' : 'RIS (*.ris)',
      );
      if (paths.length != 1) return;
      await _run(() async {
        final result = await _call('reader/bibliography', {
          'format': action.substring(7),
          'path': paths.single,
        });
        if (mounted) {
          await showWorkbenchResult(
            context,
            '导入 ${(result['imported'] as List).length} 条，已有 DOI 重复 ${(result['duplicates'] as List).length} 条。',
          );
        }
      });
      await _load();
      return;
    }
    if (action == 'collection') {
      final values = await workbenchForm(context, '新建文献分类', [
        const InputSpec('name', '分类名称'),
      ]);
      if (values != null) {
        await _run(() async {
          await _call('reader/collections', values);
        });
        await _load();
      }
      return;
    }
    if (action == 'relocate') {
      if (_selected.length != 1) {
        setState(() => _error = '请选择一篇需要重定位的文献');
        return;
      }
      final paths = await chooseFiles(widget.bridge, filter: 'PDF (*.pdf)');
      if (paths.length == 1) {
        await _run(() async {
          await _call('reader/relocate', {
            'literature_id': _selected.single,
            'path': paths.single,
          });
        });
        await _load();
      }
      return;
    }
    if (action == 'evidence') {
      await _evidence();
      return;
    }
    if (action == 'templates') {
      await _templates();
      return;
    }
    if (_selected.isEmpty) {
      setState(() => _error = '请先勾选文献');
      return;
    }
    if (action == 'batch_tags' || action == 'batch_status') {
      final tags = action == 'batch_tags';
      final values = await workbenchForm(context, tags ? '批量标签' : '批量改阅读状态', [
        if (tags)
          const InputSpec('tags', '新增标签（逗号分隔）')
        else
          const InputSpec(
            'status',
            '阅读状态',
            options: {
              'inbox': '收件箱',
              'queued': '待读',
              'reading': '阅读中',
              'read': '已读',
              'archived': '归档',
            },
          ),
      ]);
      if (values == null) return;
      await _run(() async {
        await widget.bridge.request('literature/batch_update', {
          'literature_ids': _selected.toList(),
          if (tags)
            'add_tags': jsonText(values['tags'])
                .split(RegExp('[,，;；]'))
                .map((tag) => tag.trim())
                .where((tag) => tag.isNotEmpty)
                .toList()
          else
            'read_status': values['status'],
        });
      });
      await _load();
      return;
    }
    if (action == 'assign') {
      final values = await workbenchForm(context, '放入文献分类', [
        InputSpec('collection_id', '分类', options: recordOptions(_collections)),
      ]);
      if (values != null) {
        await _run(() async {
          await _call('reader/collections', {
            'collection_id': values['collection_id'],
            'literature_ids': _selected.toList(),
          });
        });
      }
    } else if (action == 'queue') {
      await _run(() async {
        for (final id in _selected) {
          await _call('reader/metadata', {
            'literature_id': id,
            'values': {'read_status': 'queued'},
          });
        }
      });
      await _load();
    } else if (action == 'index') {
      await _run(() async {
        for (final id in _selected) {
          await _call('jobs/start', {
            'kind': 'reader/index',
            'params': {'literature_id': id},
          });
        }
      });
      await _load();
    } else if (action == 'export_notes') {
      await _run(() async {
        final result = await _call('reader/export_notes', {
          'literature_ids': _selected.toList(),
        });
        if (mounted) {
          await showWorkbenchResult(context, '笔记已导出：${result['path']}');
        }
      });
    } else if (action.startsWith('export_')) {
      await _run(() async {
        final result = await _call('reader/bibliography', {
          'format': action.substring(7),
          'literature_ids': _selected.toList(),
        });
        if (mounted) {
          await showWorkbenchResult(context, '已导出：${result['path']}');
        }
      });
    }
  }

  Future<void> _templates() async {
    await _run(() async {
      final result = await _call('reader/templates');
      if (!mounted) return;
      final templates = jsonMaps(result['items']);
      final chosen = await workbenchForm(context, '阅读模板', [
        InputSpec(
          'id',
          '选择模板',
          value: 'new',
          options: {'new': '新建模板', ...recordOptions(templates)},
        ),
      ], submit: '继续');
      if (chosen == null || !mounted) return;
      final current = templates
          .where((r) => r['id'] == chosen['id'])
          .firstOrNull;
      final values = await workbenchForm(context, '编辑阅读模板', [
        InputSpec('name', '模板名称', value: current?['name'] ?? ''),
        InputSpec(
          'fields',
          '每行一个阅读问题',
          value: current == null
              ? '研究问题\n方法\n数据\n主要结论\n局限\n与自己课题的关系\n待验证想法'
              : (jsonDecode(jsonText(current['fields_json'])) as List).join(
                  '\n',
                ),
          lines: 7,
        ),
      ]);
      if (values != null) {
        await _call('reader/templates', {
          'template_id': current?['id'],
          'name': values['name'],
          'fields': jsonText(
            values['fields'],
          ).split('\n').where((s) => s.trim().isNotEmpty).toList(),
        });
      }
    });
  }

  Future<void> _evidence() async {
    await _run(() async {
      var result = await _call('reader/questions', {'project_id': _project});
      if (!mounted) return;
      final choose = await workbenchForm(context, '研究问题与文献证据', [
        InputSpec(
          'question',
          '研究问题',
          value: 'new',
          options: {
            'new': '新建研究问题',
            for (final q in jsonMaps(result['items']))
              jsonText(q['id']): jsonText(q['title']),
          },
        ),
        const InputSpec('new_title', '新问题标题（选择新建时填写）', required: false),
      ], submit: '查看');
      if (choose == null) return;
      var id = choose['question'];
      if (id == 'new') {
        result = await _call('reader/questions', {
          'title': choose['new_title'],
          'project_id': _project,
        });
        id = result['question_id'];
      }
      final question = jsonMaps(
        result['items'],
      ).firstWhere((q) => q['id'] == id);
      final notes = await _call('reader/all_notes');
      if (!mounted) return;
      final attached = jsonMaps(question['notes']);
      final selection = await workbenchForm(
        context,
        '${question['title']} · 已关联 ${attached.length} 篇笔记',
        [
          InputSpec(
            'note_id',
            '添加证据笔记（可选）',
            options: {
              for (final note in jsonMaps(notes['items']))
                jsonText(note['id']):
                    '${note['literature_title']} · ${note['title']}',
            },
            required: false,
          ),
          const InputSpec(
            'export',
            '保存后导出证据笔记',
            value: 'yes',
            options: {'yes': '导出 Markdown', 'no': '仅保存关联'},
          ),
        ],
      );
      if (selection == null) return;
      await _call('reader/questions', {
        'question_id': id,
        'note_ids': selection['note_id'] == null ? [] : [selection['note_id']],
      });
      if (selection['export'] == 'yes') {
        final exported = await _call('reader/export_notes', {
          'question_id': id,
        });
        if (mounted) {
          await showWorkbenchResult(context, '已导出：${exported['path']}');
        }
      }
    });
  }

  Future<void> _read(JsonMap row) async {
    if (!_fullText) {
      await widget.onRead(row, null);
      return;
    }
    final result = await widget.bridge.request('workbench/reader/get', {
      'literature_id': row['literature_id'],
    });
    if (!mounted) return;
    await widget.onRead(jsonMap(result['item']), row['page_index'] as int?);
  }

  @override
  Widget build(BuildContext context) => Scaffold(
    body: FileDropArea(
      onFiles: _import,
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          WorkspaceHeader(
            title: '文献库与证据',
            onBack:
                widget.onBack ??
                (Navigator.canPop(context)
                    ? () => Navigator.maybePop(context)
                    : null),
            backLabel: widget.backLabel,
            actions: [
              FilledButton.icon(
                onPressed: _busy ? null : () => _import(),
                icon: const Icon(Icons.upload_file),
                label: const Text('导入 PDF'),
              ),
              OutlinedButton(
                onPressed: _busy ? null : () => _lookupIdentifier(),
                child: const Text('通过 DOI / arXiv 入库'),
              ),
              PopupMenuButton<String>(
                tooltip: '文献管理操作',
                onSelected: _action,
                itemBuilder: (_) => const [
                  PopupMenuItem(
                    value: 'import_bibtex',
                    child: Text('导入 BibTeX'),
                  ),
                  PopupMenuItem(value: 'import_ris', child: Text('导入 RIS')),
                  PopupMenuDivider(),
                  PopupMenuItem(
                    value: 'export_bibtex',
                    child: Text('导出所选 BibTeX'),
                  ),
                  PopupMenuItem(value: 'export_ris', child: Text('导出所选 RIS')),
                  PopupMenuItem(value: 'export_notes', child: Text('导出所选阅读笔记')),
                  PopupMenuDivider(),
                  PopupMenuItem(value: 'batch_tags', child: Text('批量标签')),
                  PopupMenuItem(value: 'batch_status', child: Text('批量改阅读状态')),
                  PopupMenuItem(value: 'queue', child: Text('所选加入待读队列')),
                  PopupMenuItem(value: 'index', child: Text('为所选建立全文索引')),
                  PopupMenuDivider(),
                  PopupMenuItem(value: 'relocate', child: Text('重定位所选 PDF')),
                  PopupMenuItem(value: 'collection', child: Text('新建文献分类')),
                  PopupMenuItem(value: 'assign', child: Text('所选文献放入分类')),
                  PopupMenuItem(value: 'templates', child: Text('编辑阅读模板')),
                  PopupMenuDivider(),
                  PopupMenuItem(value: 'evidence', child: Text('研究问题与证据')),
                  PopupMenuItem(value: 'jobs', child: Text('后台任务与备份')),
                ],
                child: const Padding(
                  padding: EdgeInsets.all(AppSpace.sm),
                  child: Text('更多'),
                ),
              ),
            ],
          ),
          Container(
            padding: const EdgeInsets.symmetric(
              horizontal: AppSpace.lg,
              vertical: AppSpace.md,
            ),
            decoration: BoxDecoration(
              color: AppPalette.of(context).surface,
              border: Border(
                bottom: BorderSide(color: AppPalette.of(context).line),
              ),
            ),
            child: Wrap(
              spacing: 12,
              runSpacing: 10,
              crossAxisAlignment: WrapCrossAlignment.center,
              children: [
                SizedBox(
                  width: 270,
                  child: TextField(
                    controller: _search,
                    decoration: const InputDecoration(
                      labelText: '搜索文献 / 原文 / 批注 / 笔记',
                      border: OutlineInputBorder(),
                    ),
                    onSubmitted: (_) {
                      _offset = 0;
                      _load();
                    },
                  ),
                ),
                FilterChip(
                  label: const Text('跨论文全文搜索'),
                  selected: _fullText,
                  onSelected: (v) {
                    setState(() => _fullText = v);
                    _offset = 0;
                    _load();
                  },
                ),
                DropdownButton<String>(
                  hint: const Text('全部分类'),
                  value: _collection,
                  items: [
                    const DropdownMenuItem(value: '', child: Text('全部分类')),
                    ..._collections.map(
                      (c) => DropdownMenuItem(
                        value: jsonText(c['id']),
                        child: Text(jsonText(c['name'])),
                      ),
                    ),
                  ],
                  onChanged: (v) {
                    _collection = v == '' ? null : v;
                    _offset = 0;
                    _load();
                  },
                ),
                DropdownButton<String>(
                  hint: const Text('全部状态'),
                  value: _status,
                  items: const [
                    DropdownMenuItem(value: '', child: Text('全部状态')),
                    DropdownMenuItem(value: 'queued', child: Text('待读队列')),
                    DropdownMenuItem(value: 'reading', child: Text('阅读中')),
                    DropdownMenuItem(value: 'read', child: Text('已读')),
                  ],
                  onChanged: (v) {
                    _status = v == '' ? null : v;
                    _offset = 0;
                    _load();
                  },
                ),
                DropdownButton<String>(
                  hint: const Text('全部项目'),
                  value: _project,
                  items: [
                    const DropdownMenuItem(value: '', child: Text('全部项目')),
                    ...widget.projects.map(
                      (p) => DropdownMenuItem(
                        value: jsonText(p['id']),
                        child: Text(jsonText(p['name'])),
                      ),
                    ),
                  ],
                  onChanged: (v) {
                    _project = v == '' ? null : v;
                    _offset = 0;
                    _load();
                  },
                ),
              ],
            ),
          ),
          if (_selected.isNotEmpty)
            Container(
              padding: const EdgeInsets.symmetric(horizontal: AppSpace.lg),
              decoration: BoxDecoration(
                color: AppPalette.of(context).surfaceAlt,
                border: Border(
                  bottom: BorderSide(color: AppPalette.of(context).line),
                ),
              ),
              child: Wrap(
                spacing: AppSpace.sm,
                crossAxisAlignment: WrapCrossAlignment.center,
                children: [
                  Text('已选 ${_selected.length} 篇'),
                  TextButton(
                    onPressed: _busy ? null : () => _action('index'),
                    child: const Text('为所选建立全文索引'),
                  ),
                  TextButton(
                    onPressed: _busy ? null : () => setState(_selected.clear),
                    child: const Text('取消选择'),
                  ),
                ],
              ),
            ),
          if (_busy) const LinearProgressIndicator(),
          if (_error != null)
            SelectableText(_error!, style: const TextStyle(color: Colors.red)),
          if (_duplicates.isNotEmpty)
            Padding(
              padding: const EdgeInsets.all(8),
              child: Text(
                '发现 ${_duplicates.length} 组 DOI 重复候选：${_duplicates.map((d) => d['doi']).take(5).join('；')}。可按 DOI 搜索并核对元数据。',
              ),
            ),
          Expanded(
            child: Center(
              child: ConstrainedBox(
                constraints: const BoxConstraints(maxWidth: 1440),
                child: _items.isEmpty
                    ? const Center(child: Text('没有匹配记录。全文搜索前请为 PDF 建立索引。'))
                    : ListView.builder(
                        itemCount: _items.length,
                        itemBuilder: (context, index) {
                          final row = _items[index];
                          final id = jsonText(
                            row[_fullText ? 'literature_id' : 'id'],
                          );
                          final textStatus = const {
                            'text': '文本可提取',
                            'no_text': '无文本层',
                            'encrypted': '已加密',
                            'corrupted': '文件损坏或缺失',
                            'font_issue': '字体异常',
                          }[row['text_layer_status']];
                          final metadata =
                              ['authors', 'publication_year', 'doi']
                                  .map((field) => jsonText(row[field]).trim())
                                  .where((value) => value.isNotEmpty)
                                  .join(' · ');
                          final indexStatus =
                              const {
                                'indexed': '全文已索引',
                                'no_text_layer': '无文本层，尚未建立全文索引',
                                'stale': 'PDF 已变化，请重新索引',
                                'not_indexed': '尚未建立全文索引',
                              }[row['index_status']] ??
                              '尚未导入 PDF';
                          return ListTile(
                            leading: Checkbox(
                              value: _selected.contains(id),
                              onChanged: (v) => setState(() {
                                if (v == true) {
                                  _selected.add(id);
                                } else {
                                  _selected.remove(id);
                                }
                              }),
                            ),
                            title: Row(
                              children: [
                                Expanded(
                                  child: Text(
                                    jsonText(row['title']),
                                    overflow: TextOverflow.ellipsis,
                                  ),
                                ),
                                if (!_fullText && textStatus != null)
                                  AppStatusChip(
                                    textStatus,
                                    tone: row['text_layer_status'] == 'text'
                                        ? AppTone.success
                                        : AppTone.warning,
                                  ),
                              ],
                            ),
                            subtitle: Text(
                              _fullText
                                  ? '${const {'pdf': '原文', 'note': '笔记', 'annotation': '批注'}[row['kind']]} · 第 ${(row['page_index'] as int) + 1} 页\n${row['snippet']}'
                                  : [
                                      if (metadata.isNotEmpty) metadata,
                                      indexStatus,
                                    ].join('\n'),
                            ),
                            onTap: () => _read(row),
                            isThreeLine: _fullText || metadata.isNotEmpty,
                            trailing: _fullText
                                ? const Icon(Icons.open_in_new)
                                : PopupMenuButton<String>(
                                    enabled: !_busy,
                                    onSelected: (action) {
                                      if (action == 'edit') {
                                        _metadata(row);
                                      } else {
                                        _extractIdentifiers(row);
                                      }
                                    },
                                    itemBuilder: (_) => const [
                                      PopupMenuItem(
                                        value: 'edit',
                                        child: Text('编辑文献信息'),
                                      ),
                                      PopupMenuItem(
                                        value: 'extract',
                                        child: Text('从 PDF 提取 DOI / arXiv'),
                                      ),
                                    ],
                                  ),
                          );
                        },
                      ),
              ),
            ),
          ),
          Row(
            mainAxisAlignment: MainAxisAlignment.center,
            children: [
              IconButton(
                tooltip: '上一页',
                onPressed: _offset == 0 || _busy
                    ? null
                    : () {
                        _offset -= 50;
                        _load();
                      },
                icon: const Icon(Icons.chevron_left),
              ),
              Text('$_total 条 · 第 ${_offset ~/ 50 + 1} 页'),
              IconButton(
                tooltip: '下一页',
                onPressed: _offset + 50 >= _total || _busy
                    ? null
                    : () {
                        _offset += 50;
                        _load();
                      },
                icon: const Icon(Icons.chevron_right),
              ),
              IconButton(
                tooltip: '刷新',
                onPressed: _busy ? null : _load,
                icon: const Icon(Icons.refresh),
              ),
            ],
          ),
        ],
      ),
    ),
  );
}
