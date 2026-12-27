import 'local_dates.dart';

typedef JsonMap = Map<String, dynamic>;

const homeCardLabels = <String, String>{
  'tasks': '行动队列',
  'research': '科研进展',
  'papers': '关键资料',
  'reminders': '关键提醒',
  'overview': '研究脉络',
  'state': '今日状态',
  'review': '每日复盘',
  'countdown': '倒计时',
};

JsonMap jsonMap(dynamic value) {
  if (value is Map) return Map<String, dynamic>.from(value);
  return <String, dynamic>{};
}

List<JsonMap> jsonMaps(dynamic value) {
  if (value is! List) return <JsonMap>[];
  return value
      .whereType<Map>()
      .map((item) => Map<String, dynamic>.from(item))
      .toList();
}

String jsonText(dynamic value, [String fallback = '']) {
  if (value == null) return fallback;
  final text = value.toString().trim();
  return text.isEmpty ? fallback : text;
}

double jsonDouble(dynamic value, [double fallback = 0]) {
  if (value is num) return value.toDouble();
  return double.tryParse(jsonText(value)) ?? fallback;
}

class HomeSnapshot {
  const HomeSnapshot({
    required this.dashboard,
    required this.tasks,
    required this.projects,
    required this.advisorItems,
    required this.reviews,
    this.visibleCardKeys,
    this.customCountdowns = const [],
    this.userProfile = const {},
  });

  factory HomeSnapshot.fromJson(JsonMap source) {
    return HomeSnapshot(
      dashboard: jsonMap(source['dashboard']),
      tasks: jsonMaps(source['tasks']),
      projects: jsonMaps(source['projects']),
      advisorItems: jsonMaps(source['advisor_items']),
      reviews: jsonMaps(source['reviews']),
      customCountdowns: jsonMaps(source['custom_countdowns']),
      userProfile: jsonMap(source['user_profile']),
      visibleCardKeys: source['visible_cards'] is List
          ? (source['visible_cards'] as List).map((v) => v.toString()).toList()
          : null,
    );
  }

  final JsonMap dashboard;
  final JsonMap userProfile;
  String get displayName => jsonText(userProfile['display_name'], '本地用户');
  final List<JsonMap> tasks;
  final List<JsonMap> projects;
  final List<JsonMap> advisorItems;
  final List<JsonMap> reviews;
  final List<JsonMap> customCountdowns;
  final List<String>? visibleCardKeys;
  List<String> get homeCards => visibleCardKeys ?? homeCardLabels.keys.toList();
  bool showHomeCard(String key) => homeCards.contains(key);

  String get levelName => jsonText(dashboard['level_name']);
  String get lunarHint => jsonText(dashboard['lunar_hint']);
  int get streakDays => (dashboard['streak_days'] as num?)?.toInt() ?? 0;
  List<JsonMap> get todayTasks => jsonMaps(dashboard['today_tasks']);
  List<JsonMap> get countdowns => jsonMaps(dashboard['countdown_items']);
  List<JsonMap> get papers => jsonMaps(dashboard['papers']);
  String get pointBalance => jsonText(dashboard['point_balance'], '0');
  String get weekday => jsonText(dashboard['weekday'], '今天');
  String get today => jsonText(dashboard['today']);
  int get completedToday =>
      (dashboard['today_task_completed'] as num?)?.toInt() ?? 0;
  int get totalToday => (dashboard['today_task_total'] as num?)?.toInt() ?? 0;

  String get dateLabel {
    if (today.isEmpty) return weekday;
    final parts = today.split('-');
    if (parts.length < 3) return weekday;
    return '${parts[0]}年${int.tryParse(parts[1]) ?? parts[1]}月${int.tryParse(parts[2]) ?? parts[2]}日 $weekday';
  }
}

String taskTitle(JsonMap task) => jsonText(task['title'], '未命名计划');

String taskStatus(JsonMap task) =>
    jsonText(task['status_name'], jsonText(task['status_code'], '待处理'));

String taskDue(JsonMap task) {
  final due = jsonText(task['due_at']);
  if (due.isEmpty) return '未安排时间';
  final local = localDateTime(due);
  if (local != null) {
    String two(int n) => n.toString().padLeft(2, '0');
    return '${two(local.month)}-${two(local.day)} ${two(local.hour)}:${two(local.minute)}';
  }
  return due;
}

bool taskCompleted(JsonMap task) =>
    jsonText(task['status_code']) == 'completed';

String recordTitle(JsonMap record, {String fallback = '未命名条目'}) {
  for (final key in const ['name', 'title', 'project_name', 'display_name']) {
    final value = jsonText(record[key]);
    if (value.isNotEmpty) return value;
  }
  return fallback;
}

String recordDescription(JsonMap record, {String fallback = '暂无补充信息'}) {
  for (final key in const ['description', 'summary', 'notes', 'content']) {
    final value = jsonText(record[key]);
    if (value.isNotEmpty) return value;
  }
  return fallback;
}

double progressOf(JsonMap project) {
  for (final key in const ['progress_percent', 'progress', 'completion_rate']) {
    final value = jsonDouble(project[key], -1);
    if (value >= 0) return value > 1 ? value / 100 : value;
  }
  return 0;
}
