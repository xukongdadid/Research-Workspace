import 'package:flutter/material.dart';

/// Renders the Markdown subset used by reader notes and assistant replies.
class MarkdownNoteView extends StatelessWidget {
  const MarkdownNoteView(this.markdown, {super.key});

  final String markdown;

  static final _prefix = RegExp(r'^\s*(?:#{1,3}\s+|>\s*|[-*]\s+|\d+\.\s+)');
  static final _inline = RegExp(
    r'\*\*([^*]+)\*\*|\*([^*]+)\*|`([^`]+)`|\[([^\]]+)\]\((https?://[^\s)]+)\)|(https?://[^\s]+)',
  );

  static String summary(String markdown) => markdown
      .split('\n')
      .where((line) => !line.trimLeft().startsWith('```'))
      .map(
        (line) => line
            .replaceFirst(_prefix, '')
            .replaceAllMapped(
              _inline,
              (match) =>
                  match.groups([1, 2, 3, 4, 6]).whereType<String>().first,
            ),
      )
      .join(' ')
      .trim();

  List<InlineSpan> _spans(String line, Color linkColor) {
    final spans = <InlineSpan>[];
    var offset = 0;
    for (final match in _inline.allMatches(line)) {
      spans.add(TextSpan(text: line.substring(offset, match.start)));
      spans.add(
        TextSpan(
          text: match.groups([1, 2, 3, 4, 6]).whereType<String>().first,
          style: TextStyle(
            fontWeight: match[1] == null ? null : FontWeight.bold,
            fontStyle: match[2] == null ? null : FontStyle.italic,
            fontFamily: match[3] == null ? null : 'monospace',
            color: match[4] == null && match[6] == null ? null : linkColor,
            decoration: match[4] == null && match[6] == null
                ? null
                : TextDecoration.underline,
          ),
        ),
      );
      offset = match.end;
    }
    spans.add(TextSpan(text: line.substring(offset)));
    return spans;
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final children = <Widget>[];
    final code = <String>[];
    var fenced = false;
    void finishCode() {
      children.add(
        Container(
          width: double.infinity,
          padding: const EdgeInsets.all(8),
          color: theme.colorScheme.surfaceContainerHighest,
          child: Text(
            code.join('\n'),
            style: const TextStyle(fontFamily: 'monospace'),
          ),
        ),
      );
      code.clear();
    }

    for (final line in markdown.split('\n')) {
      if (line.trimLeft().startsWith('```')) {
        if (fenced) finishCode();
        fenced = !fenced;
      } else if (fenced) {
        code.add(line);
      } else {
        final heading = RegExp(r'^(#{1,3})\s+').firstMatch(line);
        final prefix = _prefix.firstMatch(line)?.group(0)?.trim() ?? '';
        var content = line.replaceFirst(_prefix, '');
        if (prefix == '-' || prefix == '*') {
          if (content.startsWith('[ ] ') ||
              content.toLowerCase().startsWith('[x] ')) {
            content =
                '${content[1] == ' ' ? '☐' : '☑'} ${content.substring(4)}';
          } else {
            content = '• $content';
          }
        } else if (prefix.endsWith('.') || prefix == '>') {
          content = '${prefix == '>' ? '│' : prefix} $content';
        }
        children.add(
          Padding(
            padding: EdgeInsets.only(bottom: heading == null ? 3 : 6),
            child: Text.rich(
              TextSpan(children: _spans(content, theme.colorScheme.primary)),
              style: heading == null
                  ? null
                  : TextStyle(
                      fontSize: 24.0 - heading[1]!.length * 2,
                      fontWeight: FontWeight.bold,
                    ),
            ),
          ),
        );
      }
    }
    if (fenced) finishCode();
    return SelectionArea(
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: children,
      ),
    );
  }
}
