import 'local_dates.dart';
import 'design_tokens.dart';
import 'dart:async';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'full_bridge_client.dart';
import 'models.dart';

typedef WorkbenchCall = Future<JsonMap> Function(String action, JsonMap values);

class InputSpec {
  const InputSpec(
    this.key,
    this.label, {
    this.value = '',
    this.options,
    this.lines = 1,
    this.required = true,
    this.number = false,
    this.dateTime = false,
  });
  final String key, label;
  final dynamic value;
  final Map<String, String>? options;
  final int lines;
  final bool required, number, dateTime;
}

Future<JsonMap?> workbenchForm(
  BuildContext context,
  String title,
  List<InputSpec> fields, {
  String submit = '保存',
}) => showDialog<JsonMap>(
  context: context,
  barrierDismissible: false,
  builder: (_) => _WorkbenchForm(title: title, fields: fields, submit: submit),
);

class _WorkbenchForm extends StatefulWidget {
  const _WorkbenchForm({
    required this.title,
    required this.fields,
    required this.submit,
  });
  final String title, submit;
  final List<InputSpec> fields;
  @override
  State<_WorkbenchForm> createState() => _WorkbenchFormState();
}

class _WorkbenchFormState extends State<_WorkbenchForm> {
  final _form = GlobalKey<FormState>();
  final _controllers = <String, TextEditingController>{};
  final _choices = <String, String?>{};
  @override
  void initState() {
    super.initState();
    for (final field in widget.fields) {
      if (field.options != null) {
        _choices[field.key] = field.options!.containsKey('${field.value}')
            ? '${field.value}'
            : null;
      } else {
        _controllers[field.key] = TextEditingController(
          text: field.dateTime && field.value == ''
              ? DateTime.now().toIso8601String()
              : '${field.value ?? ''}',
        );
      }
    }
  }

  @override
  void dispose() {
    for (final controller in _controllers.values) {
      controller.dispose();
    }
    super.dispose();
  }

  void _save() {
    if (!_form.currentState!.validate()) return;
    Navigator.pop(context, <String, dynamic>{
      for (final field in widget.fields)
        field.key: field.options != null
            ? _choices[field.key]
            : _controllers[field.key]!.text.trim(),
    });
  }

  @override
  Widget build(BuildContext context) => CallbackShortcuts(
    bindings: {
      const SingleActivator(LogicalKeyboardKey.enter, control: true): _save,
      const SingleActivator(LogicalKeyboardKey.escape): () =>
          Navigator.pop(context),
    },
    child: AlertDialog(
      title: Text(widget.title),
      content: SizedBox(
        width: 560,
        child: SingleChildScrollView(
          child: Form(
            key: _form,
            child: Column(
              mainAxisSize: MainAxisSize.min,
              children: [
                for (final field in widget.fields)
                  Padding(
                    padding: const EdgeInsets.only(bottom: 14),
                    child: field.options != null
                        ? DropdownButtonFormField<String>(
                            initialValue: _choices[field.key],
                            isExpanded: true,
                            decoration: InputDecoration(labelText: field.label),
                            items:
                                {
                                      if (!field.required) '': '未选择',
                                      ...field.options!,
                                    }.entries
                                    .map(
                                      (e) => DropdownMenuItem(
                                        value: e.key,
                                        child: Text(
                                          e.value,
                                          overflow: TextOverflow.ellipsis,
                                        ),
                                      ),
                                    )
                                    .toList(),
                            onChanged: (value) => _choices[field.key] = value,
                            validator: (value) =>
                                field.required &&
                                    (value == null || value.isEmpty)
                                ? '请选择${field.label}'
                                : null,
                          )
                        : field.dateTime
                        ? AppDateTimeField(
                            label: field.label,
                            value: localDateTime(_controllers[field.key]!.text),
                            onChanged: (date) => setState(() {
                              _controllers[field.key]!.text = date
                                  .toIso8601String();
                            }),
                          )
                        : TextFormField(
                            controller: _controllers[field.key],
                            minLines: field.lines,
                            maxLines: field.lines == 1 ? 1 : field.lines + 3,
                            keyboardType: field.number
                                ? const TextInputType.numberWithOptions(
                                    decimal: true,
                                    signed: true,
                                  )
                                : TextInputType.multiline,
                            decoration: InputDecoration(labelText: field.label),
                            validator: (value) =>
                                field.required &&
                                    (value?.trim().isEmpty ?? true)
                                ? '请填写${field.label}'
                                : null,
                          ),
                  ),
              ],
            ),
          ),
        ),
      ),
      actions: [
        TextButton(
          onPressed: () => Navigator.pop(context),
          child: const Text('取消'),
        ),
        FilledButton(
          onPressed: _save,
          child: Text('${widget.submit} · Ctrl+Enter'),
        ),
      ],
    ),
  );
}

int parseCents(String value) {
  final match = RegExp(r'^(-?)(\d+)(?:\.(\d{1,2}))?$').firstMatch(value.trim());
  if (match == null) throw const FormatException('金额最多两位小数');
  return (match[1] == '-' ? -1 : 1) *
      (int.parse(match[2]!) * 100 +
          int.parse((match[3] ?? '').padRight(2, '0')));
}

String centsText(dynamic value) {
  final amount = int.tryParse('$value') ?? 0;
  return '${amount < 0 ? '-' : ''}${amount.abs() ~/ 100}.${(amount.abs() % 100).toString().padLeft(2, '0')}';
}

Map<String, String> recordOptions(
  List<JsonMap> rows, [
  String label = 'name',
]) => {
  for (final row in rows)
    jsonText(row['id']): jsonText(row[label], jsonText(row['title'])),
};

Future<void> showWorkbenchResult(BuildContext context, String message) async {
  await showDialog<void>(
    context: context,
    builder: (_) => AlertDialog(
      title: const Text('操作结果'),
      content: SingleChildScrollView(child: SelectableText(message)),
      actions: [
        TextButton(
          onPressed: () => Navigator.pop(context),
          child: const Text('关闭'),
        ),
      ],
    ),
  );
}

Future<List<String>> chooseFiles(
  FullBridgeClient bridge, {
  String filter = '所有文件 (*)',
}) async {
  final result = await bridge.request('choose_path', {
    'multiple': true,
    'filter': filter,
  });
  return (result['paths'] as List? ?? []).map((e) => '$e').toList();
}

class FileDropArea extends StatefulWidget {
  const FileDropArea({super.key, required this.child, required this.onFiles});
  final Widget child;
  final ValueChanged<List<String>> onFiles;
  static const channel = MethodChannel('youth_research/file_drop');
  @override
  State<FileDropArea> createState() => _FileDropAreaState();
}

class _FileDropAreaState extends State<FileDropArea> {
  @override
  void initState() {
    super.initState();
    FileDropArea.channel.setMethodCallHandler((call) async {
      if (call.method == 'filesDropped' &&
          mounted &&
          (ModalRoute.of(context)?.isCurrent ?? false)) {
        widget.onFiles((call.arguments as List).map((e) => '$e').toList());
      }
    });
  }

  @override
  void dispose() {
    FileDropArea.channel.setMethodCallHandler(null);
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => widget.child;
}

Future<DateTime?> showAppDateTimePicker(
  BuildContext context, {
  DateTime? initial,
}) async {
  final start = (initial ?? DateTime.now()).toLocal();
  final date = await showDatePicker(
    context: context,
    initialDate: start,
    firstDate: DateTime(start.year < 1900 ? start.year : 1900),
    lastDate: DateTime(start.year > 2200 ? start.year : 2200, 12, 31),
  );
  if (date == null || !context.mounted) return null;
  final time = await showTimePicker(
    context: context,
    initialTime: TimeOfDay.fromDateTime(start),
  );
  if (time == null) return null;
  return DateTime(date.year, date.month, date.day, time.hour, time.minute);
}

class AppDateTimeField extends StatelessWidget {
  const AppDateTimeField({
    super.key,
    required this.label,
    required this.value,
    required this.onChanged,
  });
  final String label;
  final DateTime? value;
  final ValueChanged<DateTime> onChanged;

  @override
  Widget build(BuildContext context) => SizedBox(
    width: double.infinity,
    child: OutlinedButton.icon(
      style: OutlinedButton.styleFrom(
        shape: RoundedRectangleBorder(
          borderRadius: BorderRadius.circular(AppRadius.control),
        ),
      ),
      icon: const Icon(Icons.calendar_today_outlined),
      label: Text('$label · ${localDateTimeLabel(value, chinese: false)}'),
      onPressed: () async {
        final date = await showAppDateTimePicker(context, initial: value);
        if (date != null && context.mounted) onChanged(date);
      },
    ),
  );
}

class WorkspaceHeader extends StatelessWidget {
  const WorkspaceHeader({
    super.key,
    required this.title,
    this.onBack,
    this.backLabel = '返回',
    this.actions = const [],
  });

  final String title;
  final VoidCallback? onBack;
  final String backLabel;
  final List<Widget> actions;

  @override
  Widget build(BuildContext context) {
    final palette = AppPalette.of(context);
    return Material(
      color: palette.surface,
      child: DecoratedBox(
        decoration: BoxDecoration(
          border: Border(bottom: BorderSide(color: palette.line)),
        ),
        child: SizedBox(
          width: double.infinity,
          child: Padding(
            padding: const EdgeInsets.symmetric(
              horizontal: AppSpace.lg,
              vertical: AppSpace.md,
            ),
            child: Row(
              children: [
                Expanded(
                  child: Wrap(
                    spacing: AppSpace.sm,
                    crossAxisAlignment: WrapCrossAlignment.center,
                    children: [
                      if (onBack != null) ...[
                        TextButton.icon(
                          onPressed: onBack,
                          icon: const Icon(Icons.chevron_left),
                          label: Text(backLabel),
                        ),
                        const Text('/'),
                      ],
                      Text(
                        title,
                        style: Theme.of(context).textTheme.headlineSmall,
                      ),
                    ],
                  ),
                ),
                if (actions.isNotEmpty) ...[
                  const SizedBox(width: AppSpace.sm),
                  Flexible(
                    child: Align(
                      alignment: Alignment.centerRight,
                      child: Wrap(
                        alignment: WrapAlignment.end,
                        spacing: AppSpace.sm,
                        runSpacing: AppSpace.sm,
                        crossAxisAlignment: WrapCrossAlignment.center,
                        children: actions,
                      ),
                    ),
                  ),
                ],
              ],
            ),
          ),
        ),
      ),
    );
  }
}
