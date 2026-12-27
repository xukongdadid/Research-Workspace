/// Stored instants are UTC; all calendar grouping and labels use local dates.
DateTime? localDateTime(Object? value) =>
    DateTime.tryParse(value?.toString() ?? '')?.toLocal();

String localDateLabel(Object? value, {String fallback = '未设置时间'}) {
  final date = localDateTime(value);
  return date == null ? fallback : '${date.month}月${date.day}日';
}

String tomorrowEveningIso([DateTime? clock]) {
  final now = (clock ?? DateTime.now()).toLocal();
  return DateTime(
    now.year,
    now.month,
    now.day + 1,
    18,
  ).toUtc().toIso8601String();
}

int calendarDaysUntil(DateTime due, [DateTime? clock]) {
  final now = (clock ?? DateTime.now()).toLocal();
  final local = due.toLocal();
  return DateTime.utc(
    local.year,
    local.month,
    local.day,
  ).difference(DateTime.utc(now.year, now.month, now.day)).inDays;
}

String _two(int value) => value.toString().padLeft(2, '0');

String localDateTimeLabel(Object? value, {bool chinese = true}) {
  final date = localDateTime(value);
  if (date == null) return '未设置时间';
  final time = '${_two(date.hour)}:${_two(date.minute)}';
  return chinese
      ? '${date.year}年${date.month}月${date.day}日 $time'
      : '${date.year}-${_two(date.month)}-${_two(date.day)} $time';
}
