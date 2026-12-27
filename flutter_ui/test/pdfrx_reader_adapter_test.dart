import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pdfrx/pdfrx.dart' show PdfRect;
import 'package:youth_research_flutter_ui/literature_reader_page.dart';
import 'package:youth_research_flutter_ui/reader_pdf_overlays.dart';
import 'package:youth_research_flutter_ui/reader_pdf_viewer.dart';

import 'test_pdf_fixture.dart';

void main() {
  test(
    'PDFium bounds round-trip through persisted and overlay coordinates',
    () {
      const page = Size(600, 800);
      const viewport = Rect.fromLTWH(10, 20, 300, 400);
      const pdf = PdfRect(60, 720, 180, 640);
      final points = ReaderPdfGeometry.fromPdf(pdf, page.height);
      expect(points, const Rect.fromLTRB(60, 80, 180, 160));
      expect(ReaderPdfGeometry.toPdf(points, page.height), pdf);
      final overlay = ReaderPdfGeometry.toOverlay(points, page, viewport);
      expect(overlay, const Rect.fromLTRB(40, 60, 100, 100));
      expect(
        ReaderPdfGeometry.toPage(overlay.topLeft, page, viewport),
        points.topLeft,
      );
      expect(
        ReaderPdfGeometry.toPage(overlay.bottomRight, page, viewport),
        points.bottomRight,
      );
      expect(
        ReaderPdfGeometry.focus(
          const Rect.fromLTRB(.1, .1, .3, .2),
          page,
          normalized: true,
        ),
        points,
      );
      expect(ReaderPdfGeometry.focus(points, page, normalized: false), points);
    },
  );

  testWidgets('page overlays paint all markup kinds and route widget taps', (
    tester,
  ) async {
    const bounds = Rect.fromLTWH(30, 70, 120, 16);
    final markups = [
      for (final kind in ReaderMarkupKind.values)
        ReaderMarkup(
          1,
          kind,
          [bounds, bounds.translate(0, 20)],
          Colors.red,
          .5,
          2,
        ),
    ];
    const box = ReaderTextBox(
      pageNumber: 1,
      position: Offset(40, 180),
      size: Size(200, 80),
      text: 'Text box',
      fontSize: 18,
      textColor: Colors.red,
      backgroundColor: Colors.yellow,
      borderColor: Colors.brown,
      isBold: true,
    );
    const marker = ReaderNoteMarker(1, Offset(595, 842), Colors.blue);
    final selected = <ReaderOverlay>[];
    await tester.pumpWidget(
      MaterialApp(
        home: Center(
          child: SizedBox(
            width: 595,
            height: 500,
            child: ReaderPageOverlays(
              pageNumber: 1,
              pageSize: TestPdfBackend.pageSize,
              overlays: [...markups, box, marker],
              onSelected: selected.add,
            ),
          ),
        ),
      ),
    );
    final painter =
        tester
                .widget<CustomPaint>(
                  find.byWidgetPredicate(
                    (widget) =>
                        widget is CustomPaint &&
                        widget.painter is ReaderMarkupPainter,
                  ),
                )
                .painter!
            as ReaderMarkupPainter;
    expect(painter.markups, markups);
    expect(
      (Canvas canvas) => painter.paint(canvas, const Size(595, 500)),
      paints
        ..rect(color: Colors.red.withValues(alpha: .15))
        ..line()
        ..path(),
    );
    expect(
      tester.widget<Text>(find.text('Text box')).style!.fontWeight,
      FontWeight.bold,
    );
    await tester.tap(find.text('Text box'));
    await tester.tap(find.byIcon(Icons.comment_outlined));
    expect(selected, [box, marker]);
  });

  testWidgets(
    'reader persists PDF selection and navigates search and outline',
    (tester) async {
      await tester.binding.setSurfaceSize(const Size(1400, 950));
      addTearDown(() => tester.binding.setSurfaceSize(null));
      final backend = TestPdfBackend(
        ['Sample first', 'Sample second', ''],
        outline: const [
          ReaderOutlineNode('PDF chapter', 2, [
            ReaderOutlineNode('Appendix', 3, []),
          ]),
        ],
      );
      final pdf = writeTestPdf(backend.pages);
      final savedAnchors = <Map<String, dynamic>>[];
      await tester.pumpWidget(
        MaterialApp(
          home: LiteratureReaderPage(
            literature: const [
              {'id': 'paper', 'title': 'Study'},
            ],
            activeLiteratureId: 'paper',
            projectId: null,
            projects: const [],
            pdfBackend: backend,
            onBack: () {},
            onSelectLiterature: (_) {},
            onResearchSurface: (_) {},
            onOpenDocument: (_, _) async => {'path': pdf.path},
            onSaveReaderState: (_, _, _, _, _, _) async {},
            onLoadAnnotations: (_, _) async => [],
            onSaveAnnotation: (_, _, _, anchor, _, _, _) async {
              savedAnchors.add(anchor);
            },
            onDeleteAnnotation: (_) async {},
            onLoadNotes: (_, _) async => [],
            onSaveNote: (_, _, _, _, _) async {},
            onLinkProject: (_, _) async {},
            onTranslate: (_, _) async => '',
          ),
        ),
      );
      await tester.pumpAndSettle();
      final viewer = find.byType(ReaderPdfSurface);
      final controller = tester.widget<ReaderPdfSurface>(viewer).controller;
      expect(await controller.getPageText(1), 'Sample first');
      expect(await controller.getPageText(1), 'Sample first');
      expect(await controller.getPageText(3), isEmpty);
      expect(await controller.getPageText(4), isEmpty);
      expect(backend.extractionCount, 2);
      tester.widget<ReaderPdfSurface>(viewer).onSelectionChanged(
        'Sample',
        const Rect.fromLTWH(100, 170, 100, 14),
        const [ReaderTextLine(Rect.fromLTWH(60, 80, 120, 80), 'Sample', 1)],
      );
      await tester.pump(const Duration(milliseconds: 100));
      await tester.tap(find.byTooltip('高亮'));
      await tester.pumpAndSettle();
      expect(savedAnchors.single['normalized_rects'], [
        {'left': 60, 'top': 80, 'right': 180, 'bottom': 160, 'page_number': 1},
      ]);
      controller.searchText('Sample');
      await tester.pumpAndSettle();
      expect(find.text('1 / 2'), findsOneWidget);
      await tester.tap(find.byTooltip('下一个匹配'));
      await tester.pumpAndSettle();
      expect(find.text('2 / 2'), findsOneWidget);
      expect(controller.pageNumber, 2);
      await tester.tap(find.byTooltip('上一个匹配'));
      await tester.pumpAndSettle();
      expect(controller.pageNumber, 1);
      await tester.tap(find.byTooltip('关闭文内搜索'));
      await tester.pumpAndSettle();
      expect(find.text('1 / 2'), findsNothing);
      await tester.tap(find.byTooltip('目录').first);
      await tester.pumpAndSettle();
      expect(find.text('PDF chapter'), findsOneWidget);
      await tester.tap(find.text('Appendix'));
      await tester.pumpAndSettle();
      expect(controller.pageNumber, 3);
      expect(
        tester.widget<ReaderPdfSurface>(viewer).layout,
        ReaderPdfLayout.continuous,
      );
      await tester.tap(find.text('适宽'));
      await tester.pumpAndSettle();
      expect(
        tester.widget<ReaderPdfSurface>(viewer).layout,
        ReaderPdfLayout.single,
      );
      expect(controller.pageNumber, 3);
      await tester.tap(find.text('适页'));
      await tester.pumpAndSettle();
      expect(
        tester.widget<ReaderPdfSurface>(viewer).layout,
        ReaderPdfLayout.continuous,
      );
      expect(controller.pageNumber, 3);
      await tester.pumpWidget(const SizedBox.shrink());
    },
  );
}
