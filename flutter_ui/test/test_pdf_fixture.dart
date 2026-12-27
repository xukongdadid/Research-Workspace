import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:youth_research_flutter_ui/reader_pdf_overlays.dart';
import 'package:youth_research_flutter_ui/reader_pdf_viewer.dart';

Uint8List minimalPdf(List<String> pages) {
  final objects = [
    '<< /Type /Catalog /Pages 2 0 R >>',
    '<< /Type /Pages /Count ${pages.length} /Kids [${[for (var i = 0; i < pages.length; i++) '${4 + i * 2} 0 R'].join(' ')}] >>',
    '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>',
    for (final (index, text) in pages.indexed) ...[
      '<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] '
          '/Resources << /Font << /F1 3 0 R >> >> /Contents ${5 + index * 2} 0 R >>',
      _stream(text),
    ],
  ];
  final pdf = StringBuffer('%PDF-1.4\n');
  final offsets = <int>[];
  for (final (index, object) in objects.indexed) {
    offsets.add(pdf.length);
    pdf.write('${index + 1} 0 obj\n$object\nendobj\n');
  }
  final xref = pdf.length;
  pdf.write('xref\n0 ${objects.length + 1}\n0000000000 65535 f \n');
  for (final offset in offsets) {
    pdf.write('${offset.toString().padLeft(10, '0')} 00000 n \n');
  }
  pdf.write(
    'trailer\n<< /Size ${objects.length + 1} /Root 1 0 R >>\nstartxref\n$xref\n%%EOF\n',
  );
  return Uint8List.fromList(ascii.encode(pdf.toString()));
}

String _stream(String text) {
  final escaped = text
      .replaceAll(r'\', r'\\')
      .replaceAll('(', r'\(')
      .replaceAll(')', r'\)');
  final body = text.isEmpty ? '' : 'BT /F1 12 Tf 40 790 Td ($escaped) Tj ET\n';
  return '<< /Length ${ascii.encode(body).length} >>\nstream\n${body}endstream';
}

File writeTestPdf(List<String> pages) {
  final directory = Directory.systemTemp.createTempSync('dws-reader-');
  addTearDown(() => directory.deleteSync(recursive: true));
  return File('${directory.path}/reader.pdf')
    ..writeAsBytesSync(minimalPdf(pages));
}

class TestPdfBackend implements ReaderPdfBackend {
  TestPdfBackend(this.pages, {this.outline = const []});

  final List<String> pages;
  final List<ReaderOutlineNode> outline;
  int extractionCount = 0;
  static const pageSize = Size(595, 842);
  static const pageKey = ValueKey('test-pdf-page');

  @override
  Widget buildSurface(ReaderPdfSurface surface) =>
      _TestPdfView(backend: this, surface: surface);
}

class _TestPdfView extends StatefulWidget {
  const _TestPdfView({required this.backend, required this.surface});
  final TestPdfBackend backend;
  final ReaderPdfSurface surface;

  @override
  State<_TestPdfView> createState() => _TestPdfViewState();
}

class _TestPdfViewState extends State<_TestPdfView>
    implements ReaderPdfSession {
  ReaderPdfSurface get surface => widget.surface;
  int page = 1;
  List<int> matches = const [];
  int index = 0;

  @override
  void initState() {
    super.initState();
    surface.controller.attach(this, surface.path);
    page = surface.initialPageNumber;
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (!mounted) return;
      surface.documentLoaded(
        List.filled(widget.backend.pages.length, TestPdfBackend.pageSize),
      );
      surface.controller.setOutline(widget.backend.outline);
    });
  }

  @override
  void dispose() {
    surface.controller.detach(this);
    super.dispose();
  }

  @override
  void jumpToPage(int target) {
    setState(() => page = target);
    surface.pageChanged(target);
  }

  @override
  void setZoom(double zoom) => surface.onZoomChanged(zoom);
  @override
  void clearSelection() => surface.onSelectionChanged(null, null, const []);
  @override
  Future<String> loadPageText(int page) async {
    widget.backend.extractionCount++;
    return widget.backend.pages[page - 1];
  }

  @override
  void searchText(String query) {
    matches = [
      for (final (index, content) in widget.backend.pages.indexed)
        for (final _ in RegExp(
          RegExp.escape(query),
          caseSensitive: false,
        ).allMatches(content))
          index + 1,
    ];
    index = 0;
    _publishMatch();
  }

  void _publishMatch() {
    surface.controller.updateSearch(
      index: matches.isEmpty ? null : index,
      count: matches.length,
      searching: false,
    );
    if (matches.isNotEmpty) jumpToPage(matches[index]);
  }

  @override
  void nextSearchMatch() {
    if (matches.isEmpty) return;
    index = (index + 1) % matches.length;
    _publishMatch();
  }

  @override
  void previousSearchMatch() {
    if (matches.isEmpty) return;
    index = (index - 1) % matches.length;
    _publishMatch();
  }

  @override
  void clearSearch() => matches = const [];

  @override
  Widget build(BuildContext context) => LayoutBuilder(
    builder: (context, constraints) => GestureDetector(
      key: TestPdfBackend.pageKey,
      behavior: HitTestBehavior.opaque,
      onTapUp: (tap) {
        if (!surface.placingTextBox) return;
        final point = ReaderPdfGeometry.toPage(
          tap.localPosition,
          TestPdfBackend.pageSize,
          Offset.zero & constraints.biggest,
        );
        surface.onPageTap(page, point, tap.globalPosition);
      },
      child: surface.pageOverlays(page, TestPdfBackend.pageSize),
    ),
  );
}
