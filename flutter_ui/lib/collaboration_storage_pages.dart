import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'package:crypto/crypto.dart';

import 'package:flutter/material.dart';

import 'app.dart';

const l3PrivacyNotice = '导师端仅展示 L3 题录与进度，不展示 PDF 全文、私人笔记、批注与译文';

class StudentReadingL3Page extends StatefulWidget {
  const StudentReadingL3Page({
    super.key,
    required this.loadProjects,
    required this.loadReading,
  });

  final Future<List<Map<String, dynamic>>> Function() loadProjects;
  final Future<List<Map<String, dynamic>>> Function(String, String) loadReading;

  @override
  State<StudentReadingL3Page> createState() => _StudentReadingL3PageState();
}

class _StudentReadingL3PageState extends State<StudentReadingL3Page> {
  late final _projects = widget.loadProjects().onError((_, _) => []);

  Future<List<Map<String, dynamic>>>? _reading;
  String? _projectId;

  @override
  Widget build(BuildContext context) {
    return Padding(
      padding: const EdgeInsets.all(16),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          const Card(
            child: Padding(
              padding: EdgeInsets.all(12),
              child: Text(l3PrivacyNotice),
            ),
          ),
          FutureBuilder<List<Map<String, dynamic>>>(
            future: _projects,
            builder: (context, snapshot) {
              if (snapshot.connectionState != ConnectionState.done) {
                return const LinearProgressIndicator();
              }
              final projects = snapshot.data ?? const [];
              if (projects.isEmpty) return const Text(restrictedAccessMessage);
              return DropdownButton<String>(
                value: _projectId,
                hint: const Text('选择指导项目'),
                items: [
                  for (final project in projects)
                    DropdownMenuItem(
                      value: project['project_id'] as String,
                      child: Text(
                        "${project['name']} · ${project['owner_name']}",
                      ),
                    ),
                ],
                onChanged: (id) {
                  final project = projects.firstWhere(
                    (p) => p['project_id'] == id,
                  );
                  setState(() {
                    _projectId = id;
                    _reading = widget
                        .loadReading(
                          project['project_id'] as String,
                          project['owner_id'] as String,
                        )
                        .onError((_, _) => []);
                  });
                },
              );
            },
          ),
          if (_reading != null)
            Expanded(
              child: FutureBuilder<List<Map<String, dynamic>>>(
                future: _reading,
                builder: (context, snapshot) {
                  if (snapshot.connectionState != ConnectionState.done) {
                    return const Center(child: CircularProgressIndicator());
                  }
                  final items = snapshot.data ?? const [];
                  if (items.isEmpty) {
                    return const Center(child: Text(restrictedAccessMessage));
                  }
                  return ListView(
                    children: [
                      for (final item in items)
                        ListTile(
                          title: Text(item['title']?.toString() ?? ''),
                          subtitle: Text(
                            [
                                  item['authors'],
                                  item['publication_year'],
                                  item['doi'],
                                  item['last_read_at'],
                                  ...?item['project_ids'] as List?,
                                ]
                                .where(
                                  (field) =>
                                      field != null &&
                                      field.toString().isNotEmpty,
                                )
                                .join(' · '),
                          ),
                          trailing: Text(
                            (item['reading_state'] ?? item['read_status'] ?? '')
                                .toString(),
                          ),
                        ),
                    ],
                  );
                },
              ),
            ),
        ],
      ),
    );
  }
}

typedef CollaborationRequest =
    Future<Map<String, dynamic>> Function(
      String method,
      Map<String, dynamic> params,
    );

List<Map<String, dynamic>> _rows(Object? value) => [
  for (final row in (value as List? ?? const []))
    if (row is Map<String, dynamic>) row,
];

class CollaborationWorkbench extends StatefulWidget {
  const CollaborationWorkbench({
    super.key,
    required this.request,
    this.reauthenticate,
  });

  final CollaborationRequest request;
  final Future<String?> Function(String scope)? reauthenticate;

  @override
  State<CollaborationWorkbench> createState() => _CollaborationWorkbenchState();
}

class _CollaborationWorkbenchState extends State<CollaborationWorkbench> {
  List<Map<String, dynamic>> _projects = [];
  List<Map<String, dynamic>> _submissions = [];
  List<Map<String, dynamic>> _results = [];
  Map<String, dynamic>? _project;
  Map<String, dynamic>? _candidate;
  Map<String, dynamic>? _archive;
  String? _projectId;
  String? _error;
  bool _busy = false;
  bool _searched = false;
  int? _stageSelection;

  @override
  void initState() {
    super.initState();
    _run(() async {
      final response = await widget.request('collab/projects', {});
      if (mounted) setState(() => _projects = _rows(response['items']));
    });
  }

  Future<void> _run(Future<void> Function() operation) async {
    if (_busy || !mounted) return;
    setState(() {
      _busy = true;
      _error = null;
    });
    try {
      await operation();
    } catch (error) {
      if (mounted) setState(() => _error = error.toString());
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _refresh(String id) async {
    final parameters = {'project_id': id};
    final project = await widget.request('collab/project_detail', parameters);
    final submissions = project['can_collaborate'] == false
        ? <String, dynamic>{}
        : await widget.request('submission/list', parameters);
    if (!mounted) return;
    setState(() {
      _project = project;
      _stageSelection = null;
      _submissions = _rows(submissions['items']);
    });
  }

  Future<void> _handover() async {
    final values = await _form(context, ['Confirm successor user ID']);
    if (values == null || !mounted) return;
    final proof = await widget.reauthenticate?.call('project_handover');
    if (proof == null || !mounted) return;
    await _run(() async {
      await widget.request('collab/project_handover', {
        'project_id': _projectId,
        'successor_id': values.single,
        'reauth_token': proof,
      });
      final response = await widget.request('collab/projects', {});
      if (!mounted) return;
      setState(() {
        _projects = _rows(response['items']);
        _projectId = null;
        _project = null;
        _candidate = null;
        _archive = null;
      });
    });
  }

  Future<void> _precheck() async {
    final values = await _form(context, [
      'Asset IDs to check, separated by commas',
    ]);
    if (values == null || !mounted) return;
    final assets = values.single
        .split(',')
        .map((id) => id.trim())
        .where((id) => id.isNotEmpty)
        .toList();
    await _run(() async {
      final check = await widget
          .request('workbench/research/pre_submission_check', {
            'project_id': _projectId,
            if (assets.isNotEmpty) 'asset_ids': assets,
            'confirmed': true,
          });
      if (!mounted) return;
      await showDialog<void>(
        context: context,
        builder: (context) => AlertDialog(
          title: const Text('Submission precheck'),
          content: SelectableText("${check['id']} ? ${check['status']}"),
          actions: [
            TextButton(
              onPressed: () => Navigator.pop(context),
              child: const Text('Close'),
            ),
          ],
        ),
      );
    });
  }

  Future<void> _loadSubmission(String id) async {
    final candidate = await widget.request('submission/detail', {
      'submission_id': id,
    });
    if (mounted) setState(() => _candidate = candidate);
  }

  Future<void> _projectAction(
    String method,
    List<String> labels,
    List<String> keys,
  ) async {
    final values = await _form(context, labels);
    if (values == null || !mounted) return;
    await _run(() async {
      final id = _projectId!;
      await widget.request(method, {
        'project_id': id,
        for (var index = 0; index < keys.length; index++)
          keys[index]: values[index],
        if (method == 'collab/share_note') 'confirmed': true,
        if (method == 'collab/add_comment') ...{
          'target_type': 'project',
          'target_id': id,
        },
      });
      await _refresh(id);
    });
  }

  Future<void> _updateProject(String method, Map<String, dynamic> values) =>
      _run(() async {
        final id = _projectId!;
        await widget.request(method, {'project_id': id, ...values});
        await _refresh(id);
      });

  Future<void> _editMember() async {
    final values = await _form(context, [
      'User ID',
      'Role (student, advisor, co_advisor, subject_lead or reviewer)',
    ]);
    if (values == null || !mounted) return;
    final role = values[1].trim();
    final canApprove =
        const {'advisor', 'co_advisor', 'subject_lead'}.contains(role) &&
        await showDialog<bool>(
              context: context,
              builder: (context) => AlertDialog(
                title: const Text('Allow this member to approve submissions?'),
                actions: [
                  TextButton(
                    onPressed: () => Navigator.pop(context, false),
                    child: const Text('Review only'),
                  ),
                  FilledButton(
                    onPressed: () => Navigator.pop(context, true),
                    child: const Text('Allow approval'),
                  ),
                ],
              ),
            ) ==
            true;
    if (!mounted) return;
    await _updateProject('collab/project_member_upsert', {
      'user_id': values[0].trim(),
      'project_role': role,
      'can_approve': canApprove,
    });
  }

  Future<void> _freeze({String? previous, String? archiveId}) async {
    Map<String, dynamic> options;
    try {
      options = await widget.request('collab/submission_options', {
        'project_id': _projectId,
      });
    } catch (error) {
      if (mounted) setState(() => _error = error.toString());
      return;
    }
    if (!mounted) return;
    final selection = await showDialog<_FreezeSelection>(
      context: context,
      builder: (context) => _FreezeSelectionDialog(
        uploads: _rows(options['uploads']),
        prechecks: _rows(options['prechecks']),
      ),
    );
    if (selection == null || !mounted) return;
    final files = selection.files;
    final reviewers =
        _rows(
          options['reviewers'] ??
              _project?['reviewers'] ??
              _project?['members'],
        ).where(
          (row) => const {
            'advisor',
            'co_advisor',
            'subject_lead',
            'reviewer',
          }.contains(row['project_role']),
        );
    final accepted = await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        title: const Text('Confirm reviewer access'),
        content: SingleChildScrollView(
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            mainAxisSize: MainAxisSize.min,
            children: [
              for (final file in files)
                Text('${file['file_name']} · ${file['asset_version_id']}'),
              const Divider(),
              for (final reviewer in reviewers)
                Text(
                  '${reviewer['display_name']} · ${reviewer['project_role']}',
                ),
            ],
          ),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(context, false),
            child: const Text('Cancel'),
          ),
          FilledButton(
            onPressed: () => Navigator.pop(context, true),
            child: const Text('Freeze package'),
          ),
        ],
      ),
    );
    if (accepted != true || !mounted) return;
    await _run(() async {
      final response = await widget.request(
        archiveId == null ? 'submission/freeze' : 'archive/new_revision',
        {
          if (archiveId == null)
            'project_id': _projectId
          else
            'archive_id': archiveId,
          if (previous != null) 'parent_submission_id': previous,
          'title': selection.title,
          'upload_ids': [for (final file in files) file['upload_id']],
          'precheck_run_id': selection.precheckId,
        },
      );
      if (!mounted) return;
      setState(() => _candidate = response);
      await _refresh(_projectId!);
    });
  }

  Future<void> _submissionAction(String method, {String? decision}) async {
    final comment = decision == 'request_changes'
        ? await _form(context, ['Reason for requesting changes'])
        : null;
    if (!mounted ||
        (decision == 'request_changes' &&
            (comment == null || comment.first.trim().isEmpty))) {
      return;
    }
    await _run(() async {
      final id = _candidate!['submission_id'] as String;
      final response = await widget.request(method, {
        'submission_id': id,
        if (decision != null) 'decision': decision,
        if (comment != null) 'comment_text': comment.first,
      });
      if (!mounted) return;
      if (method == 'archive/finalize' || method == 'archive/detail') {
        setState(() => _archive = response);
      }
      await _loadSubmission(id);
      await _refresh(_projectId!);
    });
  }

  Future<void> _preview(String itemPath) async {
    Map<String, dynamic>? result;
    await _run(() async {
      result = await widget.request('submission/preview', {
        'submission_id': _candidate!['submission_id'],
        'item_path': itemPath,
      });
    });
    if (result == null || !mounted) return;
    final preview = result!;
    await showDialog<void>(
      context: context,
      builder: (context) => AlertDialog(
        title: Text(itemPath),
        content: SingleChildScrollView(
          child: SelectableText(
            preview['preview_available'] == true
                ? "${preview['text']}${preview['truncated'] == true ? '\n[Preview truncated]' : ''}"
                : 'A text preview is unavailable for this file.',
          ),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(context),
            child: const Text('Close'),
          ),
        ],
      ),
    );
  }

  Future<void> _download(String itemPath) async {
    final values = await _form(context, ['New local filename for download']);
    if (values == null || !mounted) return;
    await _run(() async {
      final destination = File(values.single);
      if (await destination.exists()) {
        throw StateError('Choose a filename that does not already exist.');
      }
      final scope = {'archive_id': _archive!['id'], 'item_path': itemPath};
      final token = await widget.request('storage/download_token', scope);
      final response = await widget.request('storage/download_fetch', {
        ...scope,
        'download_token': token['download_token'],
      });
      await destination.create(exclusive: true);
      await destination.writeAsBytes(
        base64Decode(response['data_base64'] as String),
      );
    });
  }

  @override
  Widget build(BuildContext context) {
    final project = _project;
    final stages = _rows(project?['history']);
    final candidate = _candidate;
    final archive = _archive;
    final status = candidate?['status'];
    final roles = _projects
        .where((project) => project['id'] == _projectId)
        .expand((project) => project['project_roles'] as List)
        .toSet();
    final contributor = roles.contains('owner') || roles.contains('student');
    final advisor = roles.any(
      const {'primary_advisor', 'advisor', 'co_advisor'}.contains,
    );
    return Padding(
      padding: const EdgeInsets.all(16),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          if (_busy) const LinearProgressIndicator(),
          if (_error != null)
            Text(
              _error!,
              style: TextStyle(color: Theme.of(context).colorScheme.error),
            ),
          Row(
            children: [
              DropdownButton<String>(
                value: _projectId,
                hint: const Text('Project'),
                items: [
                  for (final item in _projects)
                    DropdownMenuItem(
                      value: item['id'] as String,
                      child: Text(item['name'] as String),
                    ),
                ],
                onChanged: _busy
                    ? null
                    : (id) => _run(() async {
                        setState(() {
                          _projectId = id;
                          _project = null;
                          _candidate = null;
                          _archive = null;
                        });
                        if (id != null) await _refresh(id);
                      }),
              ),
              const SizedBox(width: 12),
              Expanded(
                child: TextField(
                  decoration: const InputDecoration(
                    labelText: 'Search accessible research',
                  ),
                  onSubmitted: (query) => _run(() async {
                    final response = await widget.request('collab/search', {
                      'query': query,
                    });
                    if (mounted) {
                      setState(() {
                        _results = _rows(response['items']);
                        _searched = true;
                      });
                    }
                  }),
                ),
              ),
              IconButton(
                tooltip: 'Collaboration notifications',
                onPressed: _busy ? null : () => _run(_notifications),
                icon: const Icon(Icons.notifications_outlined),
              ),
            ],
          ),
          if (_searched && _results.isEmpty)
            const Text(restrictedAccessMessage),
          for (final result in _results.take(5))
            ListTile(
              title: Text(result['title'] as String),
              subtitle: Text(result['type'] as String),
              onTap: _busy
                  ? null
                  : () => _run(() async {
                      final projectId = result['project_id'] as String;
                      setState(() {
                        _projectId = projectId;
                        _candidate = null;
                        _archive = null;
                      });
                      await _refresh(projectId);
                      if (result['type'] == 'submission') {
                        await _loadSubmission(result['id'] as String);
                      }
                    }),
            ),
          if (project == null) const Text(restrictedAccessMessage),
          if (project != null)
            Expanded(
              child: Row(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Expanded(
                    child: ListView(
                      children: [
                        Text(
                          'Project stage · ${project['current_stage'] ?? ''}',
                        ),
                        if (stages.isNotEmpty)
                          Stepper(
                            physics: const NeverScrollableScrollPhysics(),
                            currentStep: _stageSelection ?? stages.length - 1,
                            onStepTapped: (index) =>
                                setState(() => _stageSelection = index),
                            controlsBuilder: (_, _) => const SizedBox.shrink(),
                            steps: [
                              for (final stage in stages)
                                Step(
                                  title: Text("${stage['to_stage']}"),
                                  subtitle: Text("${stage['from_stage']}"),
                                  content: Text("${stage['summary_notes']}"),
                                ),
                            ],
                          ),
                        if (contributor)
                          TextButton(
                            onPressed: _busy
                                ? null
                                : () => _projectAction(
                                    'collab/project_update_stage',
                                    ['Next stage', 'Stage summary'],
                                    ['to_stage', 'summary_notes'],
                                  ),
                            child: const Text('Update stage'),
                          ),
                        if (roles.contains('owner') &&
                            widget.reauthenticate != null)
                          TextButton(
                            onPressed: _busy ? null : _handover,
                            child: const Text('Hand over project'),
                          ),
                        if (project['can_update_settings'] == true)
                          SwitchListTile(
                            title: const Text(
                              'Require subject lead final approval',
                            ),
                            value:
                                project['require_lead_final'] == 1 ||
                                project['require_lead_final'] == true,
                            onChanged: _busy
                                ? null
                                : (value) => _updateProject(
                                    'collab/project_update_settings',
                                    {'require_lead_final': value},
                                  ),
                          ),
                        if (project['can_manage_members'] == true)
                          TextButton(
                            onPressed: _busy ? null : _editMember,
                            child: const Text('Add or update member'),
                          ),
                        for (final member in _rows(project['members']))
                          ListTile(
                            title: Text('${member['display_name']}'),
                            subtitle: Text(
                              "${member['project_role']} · ${member['status']}",
                            ),
                            trailing:
                                project['can_manage_members'] == true &&
                                    member['status'] == 'active' &&
                                    member['project_role'] != 'owner'
                                ? TextButton(
                                    onPressed: _busy
                                        ? null
                                        : () => _updateProject(
                                            'collab/project_member_end',
                                            {
                                              'user_id': member['user_id'],
                                              'project_role':
                                                  member['project_role'],
                                            },
                                          ),
                                    child: const Text('End membership'),
                                  )
                                : null,
                          ),
                        for (final reviewer in _rows(project['reviewers']))
                          if (!_rows(project['members']).any(
                            (member) =>
                                member['user_id'] == reviewer['user_id'] &&
                                member['project_role'] ==
                                    reviewer['project_role'] &&
                                member['status'] == 'active',
                          ))
                            ListTile(
                              title: Text("${reviewer['display_name']}"),
                              subtitle: Text(
                                "${reviewer['project_role']} · active",
                              ),
                            ),
                        TextButton(
                          onPressed: _busy
                              ? null
                              : () => _projectAction(
                                  'collab/share_note',
                                  [
                                    'Shared title',
                                    'Exact note content to share',
                                  ],
                                  ['title', 'content_markdown'],
                                ),
                          child: const Text('Confirm and share note'),
                        ),
                        for (final note in _rows(project['shared_notes']))
                          ListTile(
                            title: Text('${note['title']}'),
                            subtitle: Text('${note['content_markdown']}'),
                          ),
                        for (final comment in _rows(project['comments']))
                          ListTile(title: Text('${comment['body_text']}')),
                        TextButton(
                          onPressed: _busy
                              ? null
                              : () => _projectAction(
                                  'collab/add_comment',
                                  ['Project comment'],
                                  ['body_text'],
                                ),
                          child: const Text('Add comment'),
                        ),
                        for (final item in _submissions)
                          ListTile(
                            title: Text(item['title'] as String),
                            subtitle: Text(
                              'Round ${item['round_number']} · ${item['status']}',
                            ),
                            onTap: _busy
                                ? null
                                : () => _run(() async {
                                    setState(() => _archive = null);
                                    await _loadSubmission(
                                      item['submission_id'] as String,
                                    );
                                  }),
                          ),
                      ],
                    ),
                  ),
                  const VerticalDivider(width: 24),
                  Expanded(
                    child: ListView(
                      children: [
                        if (contributor) ...[
                          OutlinedButton(
                            onPressed: _busy
                                ? null
                                : () => showDialog<void>(
                                    context: context,
                                    builder: (_) => ResumableUploadDialog(
                                      request: widget.request,
                                      projectId: _projectId!,
                                    ),
                                  ),
                            child: const Text('Upload asset version'),
                          ),
                          OutlinedButton(
                            onPressed: _busy
                                ? null
                                : () => _freeze(
                                    archiveId:
                                        _project?['latest_archive_id']
                                            as String?,
                                  ),
                            child: Text(
                              _project?['latest_archive_id'] == null
                                  ? 'Freeze submission'
                                  : 'New archive revision',
                            ),
                          ),
                          TextButton(
                            onPressed: _busy ? null : _precheck,
                            child: const Text('Submission precheck'),
                          ),
                        ],
                        if (candidate != null) ...[
                          Text(
                            '${candidate['title']} · Round ${candidate['round_number']}',
                          ),
                          if (candidate['require_lead_final'] == true)
                            const Text('Subject lead final approval required'),
                          for (final item in _rows(
                            (candidate['manifest'] as Map?)?['items'],
                          ))
                            ListTile(
                              title: Text('${item['relative_path']}'),
                              subtitle: Text('${item['sha256']}'),
                              onTap: _busy
                                  ? null
                                  : () => _preview(
                                      item['relative_path'] as String,
                                    ),
                              trailing: archive == null
                                  ? null
                                  : IconButton(
                                      tooltip: 'Request download token',
                                      icon: const Icon(Icons.download),
                                      onPressed: _busy
                                          ? null
                                          : () => _download(
                                              item['relative_path'] as String,
                                            ),
                                    ),
                            ),
                          for (final review in _rows(candidate['reviews']))
                            ListTile(
                              title: Text(
                                '${review['decision']} · ${review['reviewer_role']}',
                              ),
                              subtitle: Text('${review['comment_text']}'),
                            ),
                          if (contributor && status == 'frozen')
                            FilledButton(
                              onPressed: _busy
                                  ? null
                                  : () =>
                                        _submissionAction('submission/submit'),
                              child: const Text('Submit'),
                            ),
                          if (contributor && status == 'changes_requested')
                            OutlinedButton(
                              onPressed: _busy
                                  ? null
                                  : () => _freeze(
                                      previous:
                                          candidate['submission_id'] as String,
                                    ),
                              child: const Text('Start next round'),
                            ),
                          if (contributor &&
                              (status == 'submitted' ||
                                  status == 'under_review'))
                            TextButton(
                              onPressed: _busy
                                  ? null
                                  : () => _submissionAction(
                                      'submission/withdraw',
                                    ),
                              child: const Text('Withdraw'),
                            ),
                          if (advisor &&
                              (status == 'submitted' ||
                                  status == 'under_review')) ...[
                            if (project['can_approve'] == true)
                              FilledButton(
                                onPressed: _busy
                                    ? null
                                    : () => _submissionAction(
                                        'submission/review',
                                        decision: 'approve',
                                      ),
                                child: const Text('Approve'),
                              ),
                            TextButton(
                              onPressed: _busy
                                  ? null
                                  : () => _submissionAction(
                                      'submission/review',
                                      decision: 'request_changes',
                                    ),
                              child: const Text('Request changes'),
                            ),
                          ],
                          if (roles.contains('subject_lead') &&
                              status == 'advisor_approved')
                            FilledButton(
                              onPressed: _busy
                                  ? null
                                  : () => _submissionAction(
                                      'submission/review',
                                      decision: 'lead_final_approve',
                                    ),
                              child: const Text('Final approval'),
                            ),
                          if (status == 'final_approved' ||
                              status == 'archived')
                            OutlinedButton(
                              onPressed: _busy
                                  ? null
                                  : () => _submissionAction(
                                      status == 'archived'
                                          ? 'archive/detail'
                                          : 'archive/finalize',
                                    ),
                              child: Text(
                                status == 'archived'
                                    ? 'Open archive'
                                    : 'Finalize archive',
                              ),
                            ),
                          if (archive != null) ...[
                            Chip(
                              label: Text(
                                '${archive['archive_no']} · v${archive['revision_number']}',
                              ),
                            ),
                            for (final revision in _rows(archive['timeline']))
                              ListTile(
                                title: Text("${revision['archive_no']}"),
                                subtitle: Text("${revision['archived_at']}"),
                                trailing: Text(
                                  "v${revision['revision_number']}",
                                ),
                              ),
                            if (contributor)
                              TextButton(
                                onPressed: _busy
                                    ? null
                                    : () => _freeze(
                                        archiveId:
                                            (_project?['latest_archive_id'] ??
                                                    archive['id'])
                                                as String,
                                      ),
                                child: const Text('New archive revision'),
                              ),
                          ],
                        ],
                      ],
                    ),
                  ),
                ],
              ),
            ),
        ],
      ),
    );
  }

  Future<void> _notifications() async {
    final response = await widget.request('collab/notifications_list', {});
    if (!mounted) return;
    final notification = await showDialog<Map<String, dynamic>>(
      context: context,
      builder: (context) => SimpleDialog(
        title: const Text('Collaboration notifications'),
        children: [
          if (_rows(response['items']).isEmpty)
            const SimpleDialogOption(child: Text(restrictedAccessMessage)),
          for (final item in _rows(response['items']))
            SimpleDialogOption(
              onPressed: () => Navigator.pop(context, item),
              child: Text('${item['title']}'),
            ),
        ],
      ),
    );
    if (notification == null) return;
    final link = await widget.request('collab/notification_open', {
      'notification_id': notification['notification_id'],
    });
    final candidate = await widget.request('submission/detail', {
      'submission_id': link['submission_id'],
    });
    if (!mounted) return;
    final projectId = candidate['project_id'] as String;
    setState(() {
      _candidate = candidate;
      _projectId = projectId;
      _archive = null;
    });
    await _refresh(projectId);
  }
}

class _FreezeSelection {
  const _FreezeSelection(this.title, this.precheckId, this.files);
  final String title;
  final String precheckId;
  final List<Map<String, dynamic>> files;
}

class _FreezeSelectionDialog extends StatefulWidget {
  const _FreezeSelectionDialog({
    required this.uploads,
    required this.prechecks,
  });
  final List<Map<String, dynamic>> uploads;
  final List<Map<String, dynamic>> prechecks;

  @override
  State<_FreezeSelectionDialog> createState() => _FreezeSelectionDialogState();
}

class _FreezeSelectionDialogState extends State<_FreezeSelectionDialog> {
  final Set<String> _selected = {};
  String _title = '';
  String? _checkId;

  @override
  Widget build(BuildContext context) {
    return AlertDialog(
      title: const Text('Select frozen asset versions'),
      content: SizedBox(
        width: 420,
        child: SingleChildScrollView(
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              TextField(
                onChanged: (title) => setState(() => _title = title),
                decoration: const InputDecoration(
                  labelText: 'Submission title',
                ),
              ),
              DropdownButton<String>(
                isExpanded: true,
                value: _checkId,
                hint: const Text('Select a passed or approved precheck'),
                items: [
                  for (final check in widget.prechecks)
                    DropdownMenuItem(
                      value: check['precheck_run_id'] as String,
                      child: Text(
                        "${check['created_at']} · ${check['status']}",
                      ),
                    ),
                ],
                onChanged: (check) => setState(() => _checkId = check),
              ),
              if (widget.uploads.isEmpty)
                const Text('No completed project uploads'),
              for (final upload in widget.uploads)
                CheckboxListTile(
                  value: _selected.contains(upload['upload_id']),
                  title: Text("${upload['file_name']}"),
                  subtitle: Text("${upload['asset_version_id']}"),
                  onChanged: (enabled) => setState(() {
                    final id = upload['upload_id'] as String;
                    if (enabled == true) {
                      _selected.add(id);
                    } else {
                      _selected.remove(id);
                    }
                  }),
                ),
            ],
          ),
        ),
      ),
      actions: [
        TextButton(
          onPressed: () => Navigator.pop(context),
          child: const Text('Cancel'),
        ),
        FilledButton(
          onPressed:
              _title.trim().isEmpty || _checkId == null || _selected.isEmpty
              ? null
              : () => Navigator.pop(
                  context,
                  _FreezeSelection(_title, _checkId!, [
                    for (final upload in widget.uploads)
                      if (_selected.contains(upload['upload_id'])) upload,
                  ]),
                ),
          child: const Text('Review visibility'),
        ),
      ],
    );
  }
}

Future<List<String>?> _form(BuildContext context, List<String> labels) {
  final values = List<String>.filled(labels.length, '');
  return showDialog<List<String>>(
    context: context,
    builder: (context) => AlertDialog(
      title: Text(labels.first),
      content: SingleChildScrollView(
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            for (var index = 0; index < labels.length; index++)
              TextField(
                onChanged: (value) => values[index] = value,
                decoration: InputDecoration(labelText: labels[index]),
                maxLines: null,
              ),
          ],
        ),
      ),
      actions: [
        TextButton(
          onPressed: () => Navigator.pop(context),
          child: const Text('Cancel'),
        ),
        FilledButton(
          onPressed: () => Navigator.pop(context, values),
          child: const Text('Confirm'),
        ),
      ],
    ),
  );
}

class ResumableUploadDialog extends StatefulWidget {
  const ResumableUploadDialog({
    super.key,
    required this.request,
    required this.projectId,
  });

  final CollaborationRequest request;
  final String projectId;

  @override
  State<ResumableUploadDialog> createState() => _ResumableUploadDialogState();
}

class _ResumableUploadDialogState extends State<ResumableUploadDialog> {
  final _path = TextEditingController();
  final _asset = TextEditingController();
  final _version = TextEditingController();
  final _resume = TextEditingController();
  String? _message;
  double? _progress;
  bool _running = false;
  String? _activeUploadId;

  Future<void> _abort(String id) async {
    try {
      await widget.request('storage/upload_abort', {'upload_id': id});
    } catch (error) {
      if (mounted) setState(() => _message = error.toString());
    }
  }

  @override
  void dispose() {
    final id = _activeUploadId;
    if (id != null) unawaited(_abort(id));
    _path.dispose();
    _asset.dispose();
    _version.dispose();
    _resume.dispose();
    super.dispose();
  }

  Future<void> _upload() async {
    setState(() {
      _running = true;
      _progress = 0;
      _message = null;
    });
    try {
      final file = File(_path.text);
      final length = await file.length();
      final hash = await sha256.bind(file.openRead()).first;
      if (!mounted) return;
      final status = _resume.text.isEmpty
          ? await widget.request('storage/upload_init', {
              'project_id': widget.projectId,
              'file_name': file.uri.pathSegments.last,
              'expected_size': length,
              'expected_sha256': hash.toString(),
              if (_asset.text.trim().isNotEmpty) 'asset_id': _asset.text.trim(),
              if (_version.text.trim().isNotEmpty)
                'asset_version_id': _version.text.trim(),
            })
          : await widget.request('storage/upload_status', {
              'upload_id': _resume.text,
            });
      final id = status['upload_id'] as String;
      if (!mounted) {
        await _abort(id);
        return;
      }
      _activeUploadId = id;
      _resume.text = id;
      if (status['expected_sha256'] != hash.toString()) {
        throw StateError('The selected file differs from the original upload.');
      }
      final total = status['total_chunks'] as int;
      final chunkSize = status['chunk_size'] as int;
      final received = Set<int>.from(status['received_chunks'] as List);
      final input = await file.open();
      try {
        for (var index = 0; index < total; index++) {
          if (!mounted) return;
          if (!received.contains(index)) {
            await input.setPosition(index * chunkSize);
            final data = await input.read(chunkSize);
            if (!mounted) return;
            await widget.request('storage/upload_chunk', {
              'upload_id': id,
              'chunk_index': index,
              'data_base64': base64Encode(data),
            });
          }
          if (mounted) setState(() => _progress = (index + 1) / total);
        }
      } finally {
        await input.close();
      }
      if (!mounted) return;
      final completed = await widget.request('storage/upload_complete', {
        'upload_id': id,
      });
      _activeUploadId = null;
      if (mounted) {
        setState(
          () => _message = completed['sha256_verified'] == true
              ? 'SHA-256 verified · $id'
              : 'Verification pending',
        );
      }
    } catch (error) {
      if (mounted) setState(() => _message = error.toString());
    } finally {
      if (mounted) setState(() => _running = false);
    }
  }

  @override
  Widget build(BuildContext context) => AlertDialog(
    title: const Text('Resumable upload'),
    content: SingleChildScrollView(
      child: Column(
        mainAxisSize: MainAxisSize.min,
        children: [
          TextField(
            controller: _path,
            enabled: !_running,
            decoration: const InputDecoration(labelText: 'Local file path'),
          ),
          TextField(
            controller: _asset,
            enabled: !_running,
            decoration: const InputDecoration(labelText: 'Asset ID'),
          ),
          TextField(
            controller: _version,
            enabled: !_running,
            decoration: const InputDecoration(labelText: 'Asset version ID'),
          ),
          TextField(
            controller: _resume,
            enabled: !_running,
            decoration: const InputDecoration(labelText: 'Resume upload ID'),
          ),
          if (_progress != null) LinearProgressIndicator(value: _progress),
          if (_message != null) SelectableText(_message!),
        ],
      ),
    ),
    actions: [
      TextButton(
        onPressed: () => Navigator.pop(context),
        child: const Text('Close'),
      ),
      FilledButton(
        onPressed: _running ? null : _upload,
        child: const Text('Upload or resume'),
      ),
    ],
  );
}
