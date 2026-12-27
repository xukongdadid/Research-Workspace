const paperStatuses = {
  'draft': '草稿',
  'writing': '撰写中',
  'submitted': '已投稿',
  'revision': '返修中',
  'accepted': '已接收',
  'published': '已发表',
};
const advisorStatuses = {
  'open': '待处理',
  'waiting_reply': '待回复',
  'completed': '已完成',
};
String shortChecksum(String value) => value.length == 64
    ? '${value.substring(0, 8)}…${value.substring(56)}'
    : value;

/// Monetary values remain integer cents, including when formatting large balances.
String financeSignedMoney(int cents, {required bool income}) =>
    '${income ? '+' : '−'}${financeMoney(cents.abs())}';

String financeMoney(int cents, {bool symbol = true}) {
  final absolute = cents.abs();
  final whole = (absolute ~/ 100).toString().replaceAllMapped(
    RegExp(r'(\d)(?=(\d{3})+(?!\d))'),
    (match) => '${match[1]},',
  );
  return '${cents < 0 ? '−' : ''}${symbol ? '¥' : ''}$whole.${(absolute % 100).toString().padLeft(2, '0')}';
}
