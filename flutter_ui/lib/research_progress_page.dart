import 'package:flutter/material.dart';

import 'app.dart';
import 'models.dart';

enum _ResearchQuickAction { project, edit, experiment, asset, reading }

class ResearchProgressPage extends StatelessWidget {
  const ResearchProgressPage({
    super.key,
    required this.projects,
    required this.activities,
    required this.relationCounts,
    required this.activeProjectId,
    required this.onSelectProject,
    required this.onCreate,
    required this.onEdit,
    required this.onDetail,
    required this.onExperiment,
    required this.onAsset,
    required this.onRecordReading,
    this.onSelectStage,
    this.onSubmissionCheck,
    this.onProjectSecurity,
    this.reviewPanel,
  });

  final List<JsonMap> projects;
  final List<JsonMap> activities;
  final JsonMap relationCounts;
  final String? activeProjectId;
  final ValueChanged<JsonMap> onSelectProject;
  final VoidCallback onCreate;
  final ValueChanged<JsonMap> onEdit;
  final ValueChanged<JsonMap> onDetail;
  final ValueChanged<JsonMap> onExperiment;
  final ValueChanged<JsonMap> onAsset;
  final VoidCallback onRecordReading;
  final void Function(JsonMap project, String stage, String status)?
  onSelectStage;
  final void Function(JsonMap project, String level)? onProjectSecurity;
  final Widget? reviewPanel;
  final ValueChanged<JsonMap>? onSubmissionCheck;

  JsonMap? get activeProject {
    for (final project in projects) {
      if (jsonText(project['id']) == activeProjectId) return project;
    }
    return projects.isEmpty ? null : projects.first;
  }

  @override
  Widget build(BuildContext context) {
    final project = activeProject;
    final content = project == null
        ? _EmptyProgress(onCreate: onCreate)
        : _ProgressContent(
            project: project,
            projects: projects,
            activities: activities,
            relationCount: jsonText(
              relationCounts[jsonText(project['id'])],
              '0',
            ),
            onSelectProject: onSelectProject,
            onProjectSecurity: onProjectSecurity == null
                ? null
                : (level) => onProjectSecurity!(project, level),
            onCreate: onCreate,
            onEdit: () => onEdit(project),
            onSelectStage: onSelectStage == null
                ? null
                : (stage, status) => onSelectStage!(project, stage, status),
            onExperiment: () => onExperiment(project),
            onAsset: () => onAsset(project),
            onRecordReading: onRecordReading,
            onDetail: () => onDetail(project),
          );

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
            key: const ValueKey('research-fluid-content'),
            constraints: const BoxConstraints(minWidth: double.infinity),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                if (project != null && onSubmissionCheck != null)
                  Align(
                    alignment: Alignment.centerRight,
                    child: OutlinedButton(
                      onPressed: () => onSubmissionCheck!(project),
                      child: const Text('提交前检查'),
                    ),
                  ),
                content,
                if (reviewPanel != null) ...[
                  const SizedBox(height: 18),
                  reviewPanel!,
                ],
              ],
            ),
          ),
        ),
      ),
    );
  }
}

class _ProgressContent extends StatelessWidget {
  const _ProgressContent({
    required this.project,
    required this.projects,
    required this.activities,
    required this.relationCount,
    required this.onSelectProject,
    required this.onCreate,
    required this.onEdit,
    required this.onSelectStage,
    required this.onProjectSecurity,
    required this.onExperiment,
    required this.onAsset,
    required this.onRecordReading,
    required this.onDetail,
  });

  final JsonMap project;
  final List<JsonMap> projects;
  final List<JsonMap> activities;
  final String relationCount;
  final ValueChanged<JsonMap> onSelectProject;
  final VoidCallback onCreate;
  final VoidCallback onEdit;
  final void Function(String, String)? onSelectStage;
  final ValueChanged<String>? onProjectSecurity;
  final VoidCallback onExperiment;
  final VoidCallback onAsset;
  final VoidCallback onRecordReading;
  final VoidCallback onDetail;

  @override
  Widget build(BuildContext context) {
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Row(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Expanded(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(
                    '科研进展',
                    style: TextStyle(
                      fontSize: 28,
                      fontWeight: FontWeight.w700,
                      color: AppPalette.of(context).ink,
                    ),
                  ),
                  SizedBox(height: 7),
                  Text(
                    '项目、实验、科研资产和关联成果集中在同一条研究脉络中。',
                    style: TextStyle(
                      color: AppPalette.of(context).muted,
                      fontSize: 13,
                    ),
                  ),
                ],
              ),
            ),
            _ProjectMenu(projects: projects, onSelected: onSelectProject),
            const SizedBox(width: 10),
            _QuickActionMenu(
              project: project,
              onCreate: onCreate,
              onEdit: onEdit,
              onExperiment: onExperiment,
              onAsset: onAsset,
              onRecordReading: onRecordReading,
            ),
          ],
        ),
        const SizedBox(height: 24),
        _ResearchPathCard(
          project: project,
          onSelectStage: onSelectStage,
          onProjectSecurity: onProjectSecurity,
        ),
        const SizedBox(height: 18),
        Row(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Expanded(
              child: _ResearchFeatureCard(
                accent: AppPalette.of(context).accent,
                icon: Icons.menu_book_rounded,
                title: '文献阅读',
                description: '文献库、阅读状态与批注',
                metric: '${jsonText(project['literature_count'], '0')} 篇待阅读',
                onTap: onRecordReading,
              ),
            ),
            const SizedBox(width: 14),
            Expanded(
              child: _ResearchFeatureCard(
                accent: AppPalette.of(context).success,
                icon: Icons.folder_open_rounded,
                title: '科研资产管理',
                description: '数据、图表与研究文件',
                metric: '${jsonText(project['asset_count'], '0')} 项资产',
                onTap: onAsset,
              ),
            ),
            const SizedBox(width: 14),
            Expanded(
              child: _ResearchFeatureCard(
                accent: AppPalette.of(context).warning,
                icon: Icons.hub_rounded,
                title: '研究关系',
                description: '论文、资产与结论连接',
                metric: '$relationCount 条关联',
                onTap: onDetail,
              ),
            ),
          ],
        ),
        const SizedBox(height: 18),
        _RecentActivityCard(activities: activities),
      ],
    );
  }
}

class _ProjectMenu extends StatelessWidget {
  const _ProjectMenu({required this.projects, required this.onSelected});

  final List<JsonMap> projects;
  final ValueChanged<JsonMap> onSelected;

  @override
  Widget build(BuildContext context) {
    return AppMenuButton<String>(
      offset: const Offset(0, 52),
      onSelected: (id) {
        for (final project in projects) {
          if (jsonText(project['id']) == id) onSelected(project);
        }
      },
      itemBuilder: (context) => projects
          .map(
            (project) => PopupMenuItem<String>(
              value: jsonText(project['id']),
              child: SizedBox(
                width: 250,
                child: Text(recordTitle(project, fallback: '未命名项目')),
              ),
            ),
          )
          .toList(),
      label: '切换项目',
      trailing: Icons.keyboard_arrow_down,
      icon: Icons.layers_outlined,
    );
  }
}

class _QuickActionMenu extends StatelessWidget {
  const _QuickActionMenu({
    required this.project,
    required this.onCreate,
    required this.onEdit,
    required this.onExperiment,
    required this.onAsset,
    required this.onRecordReading,
  });

  final JsonMap project;
  final VoidCallback onCreate;
  final VoidCallback onEdit;
  final VoidCallback onExperiment;
  final VoidCallback onAsset;
  final VoidCallback onRecordReading;

  @override
  Widget build(BuildContext context) {
    return AppMenuButton<_ResearchQuickAction>(
      label: '快捷操作',
      icon: Icons.bolt_rounded,
      offset: const Offset(0, 52),
      onSelected: (action) {
        switch (action) {
          case _ResearchQuickAction.project:
            onCreate();
          case _ResearchQuickAction.edit:
            onEdit();
          case _ResearchQuickAction.experiment:
            onExperiment();
          case _ResearchQuickAction.asset:
            onAsset();
          case _ResearchQuickAction.reading:
            onRecordReading();
        }
      },
      itemBuilder: (context) => const [
        PopupMenuItem(value: _ResearchQuickAction.edit, child: Text('编辑项目')),
        PopupMenuItem(
          value: _ResearchQuickAction.project,
          child: ListTile(
            contentPadding: EdgeInsets.zero,
            leading: Icon(Icons.add_box_outlined),
            title: Text('新建项目'),
          ),
        ),
        PopupMenuItem(
          value: _ResearchQuickAction.experiment,
          child: ListTile(
            contentPadding: EdgeInsets.zero,
            leading: Icon(Icons.biotech_outlined),
            title: Text('新建实验'),
          ),
        ),
        PopupMenuItem(
          value: _ResearchQuickAction.asset,
          child: ListTile(
            contentPadding: EdgeInsets.zero,
            leading: Icon(Icons.upload_file_outlined),
            title: Text('上传资产'),
          ),
        ),
        PopupMenuItem(
          value: _ResearchQuickAction.reading,
          child: ListTile(
            contentPadding: EdgeInsets.zero,
            leading: Icon(Icons.menu_book_outlined),
            title: Text('记录阅读'),
          ),
        ),
      ],
    );
  }
}

class _ResearchPathCard extends StatelessWidget {
  const _ResearchPathCard({
    required this.project,
    this.onSelectStage,
    this.onProjectSecurity,
  });

  final ValueChanged<String>? onProjectSecurity;

  final void Function(String, String)? onSelectStage;

  final JsonMap project;

  @override
  Widget build(BuildContext context) {
    final stageStates = jsonMap(project['stage_states']);
    const stages = [
      ('研究问题', Icons.help_outline_rounded),
      ('文献证据', Icons.menu_book_outlined),
      ('实验验证', Icons.biotech_outlined),
      ('成果整理', Icons.layers_outlined),
      ('论文提交', Icons.send_outlined),
    ];
    return _Surface(
      padding: const EdgeInsets.fromLTRB(28, 24, 28, 22),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            '当前研究路径',
            style: TextStyle(
              fontSize: 18,
              fontWeight: FontWeight.w700,
              color: AppPalette.of(context).ink,
            ),
          ),
          const SizedBox(height: 9),
          Text(
            recordTitle(project, fallback: '未命名项目'),
            style: TextStyle(
              fontSize: 17,
              fontWeight: FontWeight.w700,
              color: AppPalette.of(context).ink,
            ),
          ),
          if (onProjectSecurity != null) ...[
            const SizedBox(height: 12),
            const Text('项目默认保密级别'),
            DropdownButton<String>(
              key: const ValueKey('project-default-confidentiality'),
              value: jsonText(
                project['default_confidentiality_level'],
                'internal',
              ),
              items: const [
                DropdownMenuItem(value: 'internal', child: Text('内部')),
                DropdownMenuItem(value: 'restricted', child: Text('受限')),
                DropdownMenuItem(value: 'confidential', child: Text('保密')),
              ],
              onChanged: (level) {
                if (level != null) onProjectSecurity!(level);
              },
            ),
          ],
          const SizedBox(height: 25),
          Row(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              for (var index = 0; index < stages.length; index++) ...[
                Expanded(
                  child: PopupMenuButton<String>(
                    enabled: onSelectStage != null,
                    tooltip: stages[index].$1,
                    initialValue: jsonText(
                      stageStates[stages[index].$1],
                      'not_started',
                    ),
                    onSelected: (status) =>
                        onSelectStage?.call(stages[index].$1, status),
                    itemBuilder: (_) => const [
                      PopupMenuItem(value: 'not_started', child: Text('未开始')),
                      PopupMenuItem(value: 'in_progress', child: Text('进行中')),
                      PopupMenuItem(value: 'completed', child: Text('已完成')),
                      PopupMenuItem(
                        value: 'needs_review',
                        child: Text('需要重新验证'),
                      ),
                    ],
                    child: _ResearchStage(
                      title: stages[index].$1,
                      icon: stages[index].$2,
                      state: stageStates[stages[index].$1] == 'completed'
                          ? _StageState.completed
                          : stageStates[stages[index].$1] == 'in_progress'
                          ? _StageState.active
                          : stageStates[stages[index].$1] == 'needs_review'
                          ? _StageState.needsReview
                          : _StageState.pending,
                    ),
                  ),
                ),
                if (index < stages.length - 1)
                  Expanded(
                    child: Padding(
                      padding: const EdgeInsets.only(top: 21),
                      child: Container(
                        height: 2,
                        color: stageStates[stages[index].$1] == 'completed'
                            ? AppPalette.of(context).success
                            : stageStates[stages[index].$1] == 'in_progress'
                            ? AppPalette.of(context).accent
                            : AppPalette.of(context).line,
                      ),
                    ),
                  ),
              ],
            ],
          ),
        ],
      ),
    );
  }
}

enum _StageState { completed, active, pending, needsReview }

class _ResearchStage extends StatelessWidget {
  const _ResearchStage({
    required this.title,
    required this.icon,
    required this.state,
  });

  final String title;
  final IconData icon;
  final _StageState state;

  @override
  Widget build(BuildContext context) {
    final color = switch (state) {
      _StageState.completed => AppPalette.of(context).success,
      _StageState.active => AppPalette.of(context).accent,
      _StageState.pending => AppPalette.of(context).muted,
      _StageState.needsReview => AppPalette.of(context).warning,
    };
    final status = switch (state) {
      _StageState.completed => '已完成',
      _StageState.active => '进行中',
      _StageState.pending => '待开始',
      _StageState.needsReview => '待重新验证',
    };
    return Column(
      children: [
        Container(
          width: 54,
          height: 54,
          decoration: BoxDecoration(
            color: state == _StageState.active
                ? AppPalette.of(context).accent
                : AppPalette.of(context).surface,
            shape: BoxShape.circle,
            border: Border.all(color: color, width: 2),
          ),
          child: Icon(
            state == _StageState.completed ? Icons.check_rounded : icon,
            color: state == _StageState.active
                ? AppPalette.of(context).surface
                : color,
            size: 25,
          ),
        ),
        const SizedBox(height: 10),
        Text(
          title,
          style: TextStyle(
            color: color == AppPalette.of(context).muted
                ? AppPalette.of(context).ink
                : color,
            fontSize: 14,
            fontWeight: FontWeight.w700,
          ),
        ),
        const SizedBox(height: 5),
        Text(status, style: TextStyle(color: color, fontSize: 14)),
      ],
    );
  }
}

class _ResearchFeatureCard extends StatelessWidget {
  const _ResearchFeatureCard({
    required this.accent,
    required this.icon,
    required this.title,
    required this.description,
    required this.metric,
    required this.onTap,
  });

  final Color accent;
  final IconData icon;
  final String title;
  final String description;
  final String metric;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) => Material(
    color: Colors.transparent,
    child: InkWell(
      onTap: onTap,
      borderRadius: BorderRadius.circular(18),
      child: _Surface(
        padding: const EdgeInsets.fromLTRB(18, 18, 16, 17),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(
              children: [
                Container(
                  width: 54,
                  height: 54,
                  decoration: BoxDecoration(
                    color: accent.withAlpha(24),
                    borderRadius: BorderRadius.circular(14),
                  ),
                  child: Icon(icon, color: accent, size: 29),
                ),
                const SizedBox(width: 14),
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Text(
                        title,
                        style: TextStyle(
                          color: AppPalette.of(context).ink,
                          fontSize: 16,
                          fontWeight: FontWeight.w700,
                        ),
                      ),
                      const SizedBox(height: 5),
                      Text(
                        description,
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                        style: TextStyle(
                          color: AppPalette.of(context).muted,
                          fontSize: 14,
                        ),
                      ),
                    ],
                  ),
                ),
                Icon(
                  Icons.chevron_right_rounded,
                  color: AppPalette.of(context).muted,
                ),
              ],
            ),
            const SizedBox(height: 17),
            Text(
              metric,
              style: TextStyle(
                color: accent,
                fontSize: 20,
                fontWeight: FontWeight.w700,
              ),
            ),
          ],
        ),
      ),
    ),
  );
}

class _RecentActivityCard extends StatelessWidget {
  const _RecentActivityCard({required this.activities});

  final List<JsonMap> activities;

  @override
  Widget build(BuildContext context) => _Surface(
    padding: const EdgeInsets.fromLTRB(24, 20, 24, 10),
    child: Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Text(
          '最近动态',
          style: TextStyle(
            fontSize: 18,
            fontWeight: FontWeight.w700,
            color: AppPalette.of(context).ink,
          ),
        ),
        const SizedBox(height: 8),
        if (activities.isEmpty)
          Padding(
            padding: EdgeInsets.symmetric(vertical: 24),
            child: Text(
              '暂无科研动态。',
              style: TextStyle(
                color: AppPalette.of(context).muted,
                fontSize: 13,
              ),
            ),
          )
        else
          ...activities
              .take(3)
              .map((activity) => _ActivityRow(activity: activity)),
      ],
    ),
  );
}

class _ActivityRow extends StatelessWidget {
  const _ActivityRow({required this.activity});

  final JsonMap activity;

  @override
  Widget build(BuildContext context) {
    final category = jsonText(activity['category'], '科研');
    final color = switch (category) {
      '实验' => AppPalette.of(context).accent,
      '资产' => AppPalette.of(context).success,
      '成果' => AppPalette.of(context).warning,
      _ => AppPalette.of(context).muted,
    };
    return Container(
      padding: const EdgeInsets.symmetric(vertical: 12),
      decoration: BoxDecoration(
        border: Border(bottom: BorderSide(color: AppPalette.of(context).line)),
      ),
      child: Row(
        children: [
          Container(
            width: 32,
            height: 32,
            decoration: BoxDecoration(
              color: color.withAlpha(22),
              borderRadius: BorderRadius.circular(10),
            ),
            child: Icon(
              category == '实验'
                  ? Icons.biotech_outlined
                  : category == '资产'
                  ? Icons.folder_open_outlined
                  : Icons.article_outlined,
              color: color,
              size: 18,
            ),
          ),
          const SizedBox(width: 13),
          Expanded(
            child: Text(
              jsonText(activity['title'], '科研动态'),
              maxLines: 1,
              overflow: TextOverflow.ellipsis,
              style: TextStyle(
                color: AppPalette.of(context).ink,
                fontSize: 13,
                fontWeight: FontWeight.w600,
              ),
            ),
          ),
          const SizedBox(width: 14),
          Text(
            '$category · ${_formatActivityTime(jsonText(activity['occurred_at']))}',
            style: TextStyle(color: AppPalette.of(context).muted, fontSize: 14),
          ),
        ],
      ),
    );
  }
}

class _Surface extends StatelessWidget {
  const _Surface({
    required this.child,
    this.padding = const EdgeInsets.all(20),
  });

  final Widget child;
  final EdgeInsets padding;

  @override
  Widget build(BuildContext context) => Container(
    width: double.infinity,
    padding: padding,
    decoration: BoxDecoration(
      color: AppPalette.of(context).surface,
      borderRadius: BorderRadius.circular(AppRadius.card),
      border: Border.all(color: AppPalette.of(context).line),
      boxShadow: const [
        BoxShadow(
          color: Color(0x0C202536),
          blurRadius: 18,
          offset: Offset(0, 5),
        ),
      ],
    ),
    child: child,
  );
}

class _EmptyProgress extends StatelessWidget {
  const _EmptyProgress({required this.onCreate});

  final VoidCallback onCreate;

  @override
  Widget build(BuildContext context) => Column(
    crossAxisAlignment: CrossAxisAlignment.start,
    children: [
      Text(
        '科研进展',
        style: TextStyle(
          fontSize: 28,
          fontWeight: FontWeight.w700,
          color: AppPalette.of(context).ink,
        ),
      ),
      const SizedBox(height: 7),
      Text(
        '项目、实验、科研资产和关联成果集中在同一条研究脉络中。',
        style: TextStyle(color: AppPalette.of(context).muted, fontSize: 13),
      ),
      const SizedBox(height: 24),
      _Surface(
        padding: const EdgeInsets.symmetric(vertical: 58, horizontal: 20),
        child: Column(
          children: [
            Icon(
              Icons.science_outlined,
              color: AppPalette.of(context).muted,
              size: 34,
            ),
            const SizedBox(height: 12),
            Text(
              '还没有科研项目，先建立一个研究主线。',
              style: TextStyle(
                color: AppPalette.of(context).muted,
                fontSize: 13,
              ),
            ),
            const SizedBox(height: 18),
            FilledButton.icon(
              onPressed: onCreate,
              icon: const Icon(Icons.add_rounded),
              label: const Text('新建项目'),
            ),
          ],
        ),
      ),
    ],
  );
}

String _formatActivityTime(String value) {
  if (value.isEmpty) return '最近';
  final parsed = DateTime.tryParse(value)?.toLocal();
  if (parsed == null) {
    return value.length > 16
        ? value.substring(0, 16).replaceFirst('T', ' ')
        : value;
  }
  String two(int number) => number.toString().padLeft(2, '0');
  return '${parsed.year}-${two(parsed.month)}-${two(parsed.day)} ${two(parsed.hour)}:${two(parsed.minute)}';
}
