import 'dart:async';
import 'package:flutter/material.dart';
import 'app.dart';
import 'full_bridge_client.dart';
import 'local_dates.dart';
import 'models.dart';

String countdownDateKey(DateTime date) =>
    '${date.year.toString().padLeft(4, '0')}-${date.month.toString().padLeft(2, '0')}-${date.day.toString().padLeft(2, '0')}';

DateTime? countdownDate(Object? value) {
  final raw = jsonText(value);
  final date = localDateTime(raw);
  if (date == null || date.year < 1900 || date.year > 2100) return null;
  if (raw.length == 10 && countdownDateKey(date) != raw) return null;
  return date;
}

String countdownLabel(JsonMap item, DateTime today) {
  final date = countdownDate(item['due_at']);
  if (date == null) return '日期待修复';
  final days = calendarDaysUntil(date, today);
  return days == 0
      ? '就是今天'
      : days > 0
      ? '还剩 $days 天'
      : '已过 ${-days} 天';
}

class HomeCountdownCard extends StatefulWidget {
  const HomeCountdownCard({
    super.key,
    required this.items,
    this.onAdd,
    this.onManage,
    this.onEdit,
    this.clock,
  });
  final List<JsonMap> items;
  final VoidCallback? onAdd, onManage;
  final ValueChanged<JsonMap>? onEdit;
  final DateTime Function()? clock;
  @override
  State<HomeCountdownCard> createState() => _HomeCountdownCardState();
}

class _HomeCountdownCardState extends State<HomeCountdownCard>
    with WidgetsBindingObserver {
  Timer? _timer;
  DateTime get _now => (widget.clock?.call() ?? DateTime.now()).toLocal();
  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    _schedule();
  }

  void _schedule() {
    _timer?.cancel();
    final now = _now;
    final midnight = DateTime(now.year, now.month, now.day + 1);
    _timer = Timer(midnight.difference(now) + const Duration(seconds: 1), () {
      if (!mounted) return;
      setState(() {});
      _schedule();
    });
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.resumed && mounted) {
      setState(() {});
      _schedule();
    }
  }

  @override
  void dispose() {
    _timer?.cancel();
    WidgetsBinding.instance.removeObserver(this);
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final now = _now;
    final items = [...widget.items]
      ..sort((a, b) {
        final ad = countdownDate(a['due_at']), bd = countdownDate(b['due_at']);
        if (ad == null) return bd == null ? 0 : 1;
        if (bd == null) return -1;
        final an = calendarDaysUntil(ad, now), bn = calendarDaysUntil(bd, now);
        if ((an < 0) != (bn < 0)) return an < 0 ? 1 : -1;
        return an < 0 ? bn.compareTo(an) : an.compareTo(bn);
      });
    return Material(
      key: const Key('home-countdown-card'),
      color: AppPalette.of(context).surface,
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(AppRadius.card),
        side: BorderSide(color: AppPalette.of(context).line),
      ),
      child: Padding(
        padding: const EdgeInsets.all(18),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Row(
              children: [
                Icon(
                  Icons.hourglass_top_rounded,
                  color: AppPalette.of(context).accent,
                  size: 21,
                ),
                const SizedBox(width: 9),
                Expanded(
                  child: Text(
                    '倒计时',
                    style: TextStyle(
                      fontSize: 17,
                      fontWeight: FontWeight.w700,
                      color: AppPalette.of(context).ink,
                    ),
                  ),
                ),
                IconButton(
                  key: const Key('countdown-add'),
                  tooltip: '新增倒计时',
                  onPressed: widget.onAdd,
                  icon: Icon(Icons.add, color: AppPalette.of(context).accent),
                ),
                TextButton(onPressed: widget.onManage, child: const Text('管理')),
              ],
            ),
            if (items.isEmpty) ...[
              Padding(
                padding: EdgeInsets.symmetric(vertical: 18),
                child: Text(
                  '给重要的一天留个位置',
                  textAlign: TextAlign.center,
                  style: TextStyle(
                    fontSize: 16,
                    color: AppPalette.of(context).muted,
                  ),
                ),
              ),
              Center(
                child: FilledButton.tonalIcon(
                  onPressed: widget.onAdd,
                  icon: const Icon(Icons.event_outlined),
                  label: const Text('设置名称与日期'),
                ),
              ),
              const SizedBox(height: 8),
            ] else ...[
              for (final item in items.take(3))
                Padding(
                  padding: const EdgeInsets.only(top: 10),
                  child: _CountdownRow(
                    item: item,
                    today: now,
                    onTap: widget.onEdit == null
                        ? null
                        : () => widget.onEdit!(item),
                  ),
                ),
              if (items.length > 3)
                Align(
                  alignment: Alignment.centerRight,
                  child: TextButton(
                    onPressed: widget.onManage,
                    child: Text('查看全部 ${items.length} 项'),
                  ),
                ),
            ],
          ],
        ),
      ),
    );
  }
}

class _CountdownRow extends StatelessWidget {
  const _CountdownRow({required this.item, required this.today, this.onTap});
  final JsonMap item;
  final DateTime today;
  final VoidCallback? onTap;
  @override
  Widget build(BuildContext context) {
    final date = countdownDate(item['due_at']);
    final days = date == null ? null : calendarDaysUntil(date, today);
    final color = appUrgencyColor(AppPalette.of(context), days);
    return InkWell(
      onTap: onTap,
      borderRadius: BorderRadius.circular(10),
      child: Ink(
        padding: const EdgeInsets.all(14),
        decoration: BoxDecoration(
          color: color.withValues(alpha: .055),
          borderRadius: BorderRadius.circular(10),
        ),
        child: LayoutBuilder(
          builder: (context, box) {
            final title = Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  jsonText(item['title'], '未命名倒计时'),
                  maxLines: 2,
                  overflow: TextOverflow.ellipsis,
                  style: TextStyle(
                    fontSize: 16,
                    fontWeight: FontWeight.w600,
                    color: AppPalette.of(context).ink,
                  ),
                ),
                const SizedBox(height: 5),
                Text(
                  date == null ? '点击设置有效日期' : countdownDateKey(date),
                  style: TextStyle(
                    fontSize: 14,
                    color: AppPalette.of(context).muted,
                  ),
                ),
              ],
            );
            final counter = Text(
              countdownLabel(item, today),
              style: AppText.numeric.copyWith(
                fontSize: 22,
                fontWeight: FontWeight.w700,
                color: color,
              ),
            );
            if (box.maxWidth < 360 ||
                MediaQuery.textScalerOf(context).scale(1) > 1.3) {
              return Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [title, const SizedBox(height: 12), counter],
              );
            }
            return Row(
              children: [
                Expanded(child: title),
                const SizedBox(width: 16),
                counter,
              ],
            );
          },
        ),
      ),
    );
  }
}

class CountdownEditDialog extends StatefulWidget {
  const CountdownEditDialog({super.key, required this.bridge, this.item});
  final FullBridgeClient bridge;
  final JsonMap? item;
  @override
  State<CountdownEditDialog> createState() => _CountdownEditDialogState();
}

class _CountdownEditDialogState extends State<CountdownEditDialog> {
  final _form = GlobalKey<FormState>();
  late final _title = TextEditingController(
    text: jsonText(widget.item?['title']),
  );
  late DateTime? _date = countdownDate(widget.item?['due_at']);
  late final _dateText = TextEditingController(
    text: _date == null ? '' : countdownDateKey(_date!),
  );
  bool _busy = false;
  String? _error;
  @override
  void dispose() {
    _title.dispose();
    _dateText.dispose();
    super.dispose();
  }

  Future<void> _chooseDate() async {
    final date = await showDatePicker(
      context: context,
      initialDate: _date ?? DateTime.now(),
      firstDate: DateTime(1900),
      lastDate: DateTime(2100, 12, 31),
    );
    if (date != null && mounted) {
      setState(() {
        _date = date;
        _dateText.text = countdownDateKey(date);
      });
    }
  }

  Future<void> _save() async {
    if (_busy || !_form.currentState!.validate()) return;
    setState(() {
      _busy = true;
      _error = null;
    });
    try {
      await widget.bridge.request('countdowns/save', {
        'title': _title.text.trim(),
        'target_date': countdownDateKey(_date!),
        if (widget.item != null) 'countdown_id': widget.item!['id'],
      });
      if (mounted) Navigator.pop(context, true);
    } catch (error) {
      if (mounted) setState(() => _error = '保存失败，已保留填写内容。\n$error');
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  @override
  Widget build(BuildContext context) => PopScope(
    canPop: !_busy,
    child: AlertDialog(
      title: Text(widget.item == null ? '新增倒计时' : '编辑倒计时'),
      content: SizedBox(
        width: 480,
        child: SingleChildScrollView(
          child: Form(
            key: _form,
            child: Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                TextFormField(
                  key: const Key('countdown-title'),
                  controller: _title,
                  enabled: !_busy,
                  autofocus: true,
                  maxLength: 80,
                  style: const TextStyle(fontSize: 16),
                  decoration: const InputDecoration(
                    labelText: '倒计时名称',
                    hintText: '例如：论文提交、毕业答辩、生日',
                    border: OutlineInputBorder(),
                  ),
                  validator: (value) => value == null || value.trim().isEmpty
                      ? '请填写倒计时名称'
                      : value.trim().length > 80
                      ? '名称不能超过 80 个字符'
                      : null,
                ),
                const SizedBox(height: 14),
                TextFormField(
                  key: const Key('countdown-date'),
                  controller: _dateText,
                  enabled: !_busy,
                  readOnly: true,
                  onTap: _busy ? null : _chooseDate,
                  style: const TextStyle(fontSize: 16),
                  decoration: InputDecoration(
                    labelText: '目标日期',
                    hintText: '选择日期',
                    border: const OutlineInputBorder(),
                    suffixIcon: IconButton(
                      tooltip: '选择目标日期',
                      onPressed: _busy ? null : _chooseDate,
                      icon: const Icon(Icons.calendar_today_outlined),
                    ),
                  ),
                  validator: (_) => _date == null ? '请选择目标日期' : null,
                ),
                const SizedBox(height: 14),
                Text(
                  '按自然日计算；当天显示“就是今天”，过去日期显示“已过”。',
                  style: TextStyle(
                    fontSize: 14,
                    color: AppPalette.of(context).muted,
                  ),
                ),
                if (_error != null)
                  Padding(
                    padding: const EdgeInsets.only(top: 14),
                    child: Text(
                      _error!,
                      style: TextStyle(
                        fontSize: 14,
                        color: AppPalette.of(context).danger,
                      ),
                    ),
                  ),
              ],
            ),
          ),
        ),
      ),
      actions: [
        TextButton(
          onPressed: _busy ? null : () => Navigator.pop(context, false),
          child: const Text('取消'),
        ),
        FilledButton(
          key: const Key('countdown-save'),
          onPressed: _busy ? null : _save,
          child: Text(_busy ? '保存中…' : '保存'),
        ),
      ],
    ),
  );
}

class CountdownManagerDialog extends StatefulWidget {
  const CountdownManagerDialog({
    super.key,
    required this.bridge,
    required this.onChanged,
  });
  final FullBridgeClient bridge;
  final Future<void> Function() onChanged;
  @override
  State<CountdownManagerDialog> createState() => _CountdownManagerDialogState();
}

class _CountdownManagerDialogState extends State<CountdownManagerDialog> {
  List<JsonMap> _items = [];
  bool _busy = false;
  String? _error;
  @override
  void initState() {
    super.initState();
    unawaited(_load());
  }

  Future<void> _load() async {
    setState(() {
      _busy = true;
      _error = null;
    });
    try {
      final result = await widget.bridge.request('countdowns/list');
      if (mounted) setState(() => _items = jsonMaps(result['items']));
    } catch (error) {
      if (mounted) setState(() => _error = '$error');
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _edit([JsonMap? item]) async {
    final saved = await showDialog<bool>(
      context: context,
      barrierDismissible: false,
      builder: (_) => CountdownEditDialog(bridge: widget.bridge, item: item),
    );
    if (saved == true && mounted) {
      await _load();
      await widget.onChanged();
    }
  }

  Future<void> _delete(JsonMap item) async {
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (c) => AlertDialog(
        title: const Text('删除倒计时？'),
        content: Text('删除“${jsonText(item['title'])}”后将无法恢复。不会删除同名任务或日程。'),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(c, false),
            child: const Text('取消'),
          ),
          FilledButton(
            onPressed: () => Navigator.pop(c, true),
            child: const Text('删除'),
          ),
        ],
      ),
    );
    if (confirmed != true || !mounted) return;
    setState(() {
      _busy = true;
      _error = null;
    });
    try {
      await widget.bridge.request('countdowns/delete', {
        'countdown_id': item['id'],
        'confirmed': true,
      });
      if (!mounted) return;
      await _load();
      await widget.onChanged();
    } catch (error) {
      if (mounted) setState(() => _error = '删除未成功，请刷新确认。\n$error');
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  @override
  Widget build(BuildContext context) => PopScope(
    canPop: !_busy,
    child: AlertDialog(
      title: const Text('管理倒计时'),
      content: SizedBox(
        width: 620,
        height: MediaQuery.sizeOf(context).height * .55,
        child: Column(
          children: [
            if (_error != null)
              Text(
                _error!,
                style: TextStyle(color: AppPalette.of(context).danger),
              ),
            if (_busy) const LinearProgressIndicator(),
            Expanded(
              child: _items.isEmpty
                  ? const Center(child: Text('还没有倒计时，添加一个重要日期吧。'))
                  : ListView.separated(
                      itemCount: _items.length,
                      separatorBuilder: (_, _) => const SizedBox(height: 12),
                      itemBuilder: (_, i) => Row(
                        children: [
                          Expanded(
                            child: _CountdownRow(
                              item: _items[i],
                              today: DateTime.now(),
                              onTap: _busy ? null : () => _edit(_items[i]),
                            ),
                          ),
                          IconButton(
                            tooltip: '删除 ${jsonText(_items[i]['title'])}',
                            onPressed: _busy ? null : () => _delete(_items[i]),
                            icon: Icon(
                              Icons.delete_outline,
                              color: AppPalette.of(context).muted,
                            ),
                          ),
                        ],
                      ),
                    ),
            ),
          ],
        ),
      ),
      actions: [
        TextButton(onPressed: _busy ? null : _load, child: const Text('刷新')),
        TextButton(
          onPressed: _busy ? null : () => Navigator.pop(context),
          child: const Text('关闭'),
        ),
        FilledButton.icon(
          onPressed: _busy ? null : () => _edit(),
          icon: const Icon(Icons.add),
          label: const Text('新增倒计时'),
        ),
      ],
    ),
  );
}
