import 'dart:math' as math;

import 'package:flutter/material.dart';
import 'package:pdfrx/pdfrx.dart' show PdfRect;

abstract final class ReaderPdfGeometry {
  static Rect fromPdf(PdfRect rect, double height) => Rect.fromLTRB(
    rect.left,
    height - rect.top,
    rect.right,
    height - rect.bottom,
  );

  static PdfRect toPdf(Rect rect, double height) =>
      PdfRect(rect.left, height - rect.top, rect.right, height - rect.bottom);

  static Rect toOverlay(Rect rect, Size page, Rect overlay) => Rect.fromLTRB(
    overlay.left + rect.left / page.width * overlay.width,
    overlay.top + rect.top / page.height * overlay.height,
    overlay.left + rect.right / page.width * overlay.width,
    overlay.top + rect.bottom / page.height * overlay.height,
  );

  static Offset toPage(Offset point, Size page, Rect overlay) => Offset(
    (point.dx - overlay.left) / overlay.width * page.width,
    (point.dy - overlay.top) / overlay.height * page.height,
  );

  static Rect focus(Rect rect, Size page, {required bool normalized}) =>
      normalized ? toOverlay(rect, const Size(1, 1), Offset.zero & page) : rect;
}

sealed class ReaderOverlay {
  const ReaderOverlay(this.pageNumber);
  final int pageNumber;
}

enum ReaderMarkupKind { highlight, underline, squiggly }

class ReaderMarkup extends ReaderOverlay {
  const ReaderMarkup(
    super.pageNumber,
    this.kind,
    this.bounds,
    this.color,
    this.opacity,
    this.thickness,
  );
  final ReaderMarkupKind kind;
  final List<Rect> bounds;
  final Color color;
  final double opacity;
  final double thickness;
}

class ReaderTextBox extends ReaderOverlay {
  const ReaderTextBox({
    required int pageNumber,
    required this.position,
    required this.size,
    required this.text,
    required this.fontSize,
    required this.textColor,
    required this.backgroundColor,
    required this.borderColor,
    required this.isBold,
  }) : super(pageNumber);

  final Offset position;
  final Size size;
  final String text;
  final double fontSize;
  final Color textColor, backgroundColor, borderColor;
  final bool isBold;
}

class ReaderNoteMarker extends ReaderOverlay {
  const ReaderNoteMarker(super.pageNumber, this.position, this.color);
  final Offset position;
  final Color color;
}

typedef ReaderOverlayInteraction =
    Widget Function(Widget child, VoidCallback onTap);

class ReaderPageOverlays extends StatelessWidget {
  const ReaderPageOverlays({
    super.key,
    required this.pageNumber,
    required this.pageSize,
    required this.overlays,
    required this.onSelected,
    this.interaction,
  });

  final int pageNumber;
  final Size pageSize;
  final List<ReaderOverlay> overlays;
  final ValueChanged<ReaderOverlay> onSelected;
  final ReaderOverlayInteraction? interaction;

  Widget _interactive(ReaderOverlay overlay, Widget child) {
    void onTap() => onSelected(overlay);
    return interaction?.call(child, onTap) ??
        GestureDetector(
          behavior: HitTestBehavior.opaque,
          onTap: onTap,
          child: child,
        );
  }

  @override
  Widget build(BuildContext context) => LayoutBuilder(
    builder: (context, constraints) {
      final area = Offset.zero & constraints.biggest;
      final scale = area.height / pageSize.height;
      final entries = overlays.where((entry) => entry.pageNumber == pageNumber);
      return Stack(
        fit: StackFit.expand,
        children: [
          IgnorePointer(
            child: CustomPaint(
              painter: ReaderMarkupPainter(
                entries.whereType<ReaderMarkup>().toList(),
                pageSize,
              ),
            ),
          ),
          for (final box in entries.whereType<ReaderTextBox>())
            Positioned.fromRect(
              rect: ReaderPdfGeometry.toOverlay(
                box.position & box.size,
                pageSize,
                area,
              ),
              child: _interactive(
                box,
                Container(
                  clipBehavior: Clip.hardEdge,
                  decoration: BoxDecoration(
                    color: box.backgroundColor,
                    border: Border.all(color: box.borderColor),
                  ),
                  padding: EdgeInsets.all(2 * scale),
                  child: Text(
                    box.text,
                    style: TextStyle(
                      color: box.textColor,
                      fontSize: box.fontSize * scale,
                      fontWeight: box.isBold
                          ? FontWeight.bold
                          : FontWeight.normal,
                    ),
                  ),
                ),
              ),
            ),
          for (final marker in entries.whereType<ReaderNoteMarker>())
            _marker(marker, area),
        ],
      );
    },
  );

  Widget _marker(ReaderNoteMarker marker, Rect area) {
    final extent = math.min(26.0, math.min(area.width, area.height));
    final point = ReaderPdfGeometry.toOverlay(
      marker.position & Size.zero,
      pageSize,
      area,
    ).topLeft;
    return Positioned(
      left: point.dx.clamp(0.0, area.width - extent),
      top: point.dy.clamp(0.0, area.height - extent),
      width: extent,
      height: extent,
      child: _interactive(
        marker,
        DecoratedBox(
          decoration: BoxDecoration(
            color: marker.color,
            borderRadius: BorderRadius.circular(4),
          ),
          child: Icon(
            Icons.comment_outlined,
            size: extent * .65,
            color: Colors.white,
          ),
        ),
      ),
    );
  }
}

class ReaderMarkupPainter extends CustomPainter {
  const ReaderMarkupPainter(this.markups, this.pageSize);
  final List<ReaderMarkup> markups;
  final Size pageSize;

  @override
  void paint(Canvas canvas, Size size) {
    final area = Offset.zero & size;
    canvas.save();
    canvas.clipRect(area);
    for (final markup in markups) {
      final stroke = math.max(
        .5,
        markup.thickness * size.height / pageSize.height,
      );
      final paint = Paint()
        ..color = markup.color.withValues(alpha: markup.opacity.clamp(0, 1))
        ..strokeWidth = stroke;
      for (final bounds in markup.bounds) {
        final rect = ReaderPdfGeometry.toOverlay(bounds, pageSize, area);
        switch (markup.kind) {
          case ReaderMarkupKind.highlight:
            // Keep the PDF glyphs readable even for persisted opacity 1.
            canvas.drawRect(
              rect,
              paint
                ..color = markup.color.withValues(
                  alpha: markup.opacity.clamp(0, 1) * .3,
                ),
            );
          case ReaderMarkupKind.underline:
            canvas.drawLine(rect.bottomLeft, rect.bottomRight, paint);
          case ReaderMarkupKind.squiggly:
            final path = Path()..moveTo(rect.left, rect.bottom);
            final step = math.max(2.0, stroke * 2);
            var up = true;
            for (var x = rect.left + step; x < rect.right; x += step) {
              path.lineTo(x, rect.bottom + (up ? -stroke : stroke));
              up = !up;
            }
            path.lineTo(rect.right, rect.bottom);
            canvas.drawPath(path, paint..style = PaintingStyle.stroke);
        }
      }
    }
    canvas.restore();
  }

  @override
  bool shouldRepaint(ReaderMarkupPainter oldDelegate) =>
      oldDelegate.markups != markups || oldDelegate.pageSize != pageSize;
}
