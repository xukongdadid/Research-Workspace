import 'dart:async';
import 'dart:math' as math;

import 'package:flutter/gestures.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:pdfrx/pdfrx.dart';

import 'reader_pdf_overlays.dart';

enum ReaderPdfLayout { continuous, single }

class ReaderTextLine {
  const ReaderTextLine(this.bounds, this.text, this.pageNumber);
  final Rect bounds;
  final String text;
  final int pageNumber;
}

class ReaderOutlineNode {
  const ReaderOutlineNode(this.title, this.pageNumber, this.children);
  final String title;
  final int? pageNumber;
  final List<ReaderOutlineNode> children;

  factory ReaderOutlineNode.fromPdf(PdfOutlineNode node) => ReaderOutlineNode(
    node.title,
    node.dest?.pageNumber,
    node.children.map(ReaderOutlineNode.fromPdf).toList(growable: false),
  );
}

typedef ReaderPageTap =
    void Function(int page, Offset pagePoint, Offset globalPoint);
typedef ReaderSelectionChanged =
    void Function(String? text, Rect? region, List<ReaderTextLine> lines);

abstract interface class ReaderPdfBackend {
  Widget buildSurface(ReaderPdfSurface surface);
}

abstract interface class ReaderPdfSession {
  void jumpToPage(int page);
  void setZoom(double zoom);
  void clearSelection();
  Future<String> loadPageText(int page);
  void searchText(String query);
  void nextSearchMatch();
  void previousSearchMatch();
  void clearSearch();
}

class ReaderPdfController extends ChangeNotifier {
  ReaderPdfSession? _session;
  String? _path;
  final _text = <(String, int), Future<String>>{};
  List<Size> pageSizes = const [];
  List<ReaderOutlineNode> outline = const [];
  int pageNumber = 0;
  int get pageCount => pageSizes.length;
  String searchQuery = '';
  int? currentMatchIndex;
  int totalMatches = 0;
  bool isSearching = false;
  final overlays = ValueNotifier<List<ReaderOverlay>>(const []);

  void attach(ReaderPdfSession session, String path) {
    if (_path != path) {
      _text.clear();
      searchQuery = '';
      outline = const [];
    }
    _path = path;
    _session = session;
    pageSizes = const [];
    pageNumber = 0;
    currentMatchIndex = null;
    totalMatches = 0;
    isSearching = false;
  }

  void detach(ReaderPdfSession session) {
    if (identical(_session, session)) {
      _session = null;
      pageNumber = 0;
    }
  }

  void setOutline(List<ReaderOutlineNode> nodes) {
    outline = nodes;
    notifyListeners();
  }

  void updateSearch({
    required int? index,
    required int count,
    required bool searching,
  }) {
    currentMatchIndex = index;
    totalMatches = count;
    isSearching = searching;
    notifyListeners();
  }

  void jumpToPage(int page) => _session?.jumpToPage(page);
  void setZoom(double zoom) => _session?.setZoom(zoom);
  void clearSelection() => _session?.clearSelection();

  Future<String> getPageText(int pageNumber) async {
    final session = _session;
    final path = _path;
    if (session == null ||
        path == null ||
        pageNumber < 1 ||
        pageNumber > pageCount) {
      return '';
    }
    final key = (path, pageNumber);
    final pending = _text.putIfAbsent(
      key,
      () => session.loadPageText(pageNumber),
    );
    try {
      final result = await pending;
      return _session == session ? result : '';
    } on Exception {
      if (identical(_text[key], pending)) _text.remove(key);
      return '';
    }
  }

  void searchText(String query) {
    final text = query.trim();
    if (text.isEmpty) {
      clearSearch();
      return;
    }
    searchQuery = text;
    _session?.searchText(text);
    notifyListeners();
  }

  void nextSearchMatch() => _session?.nextSearchMatch();
  void previousSearchMatch() => _session?.previousSearchMatch();

  void clearSearch() {
    searchQuery = '';
    _session?.clearSearch();
    updateSearch(index: null, count: 0, searching: false);
  }

  @override
  void dispose() {
    overlays.dispose();
    super.dispose();
  }
}

class ReaderPdfSurface extends StatelessWidget {
  const ReaderPdfSurface({
    super.key,
    required this.path,
    required this.controller,
    required this.layout,
    required this.initialPageNumber,
    required this.initialZoomLevel,
    required this.onDocumentLoaded,
    required this.onPageChanged,
    required this.onZoomChanged,
    required this.onLoadFailed,
    required this.onSelectionChanged,
    required this.onPageTap,
    required this.onOverlaySelected,
    this.placingTextBox = false,
    this.backend,
  });

  final String path;
  final ReaderPdfController controller;
  final ReaderPdfLayout layout;
  final int initialPageNumber;
  final double initialZoomLevel;
  final ValueChanged<List<Size>> onDocumentLoaded;
  final ValueChanged<int> onPageChanged;
  final ValueChanged<double> onZoomChanged;
  final ValueChanged<String> onLoadFailed;
  final ReaderSelectionChanged onSelectionChanged;
  final ReaderPageTap onPageTap;
  final ValueChanged<ReaderOverlay> onOverlaySelected;
  final bool placingTextBox;
  final ReaderPdfBackend? backend;

  void documentLoaded(List<Size> sizes) {
    controller.pageSizes = sizes;
    controller.pageNumber = initialPageNumber;
    onDocumentLoaded(sizes);
  }

  void pageChanged(int page) {
    controller.pageNumber = page;
    onPageChanged(page - 1);
  }

  Widget pageOverlays(
    int page,
    Size size, {
    ReaderOverlayInteraction? interaction,
  }) => ValueListenableBuilder(
    valueListenable: controller.overlays,
    builder: (context, overlays, child) => ReaderPageOverlays(
      pageNumber: page,
      pageSize: size,
      overlays: overlays,
      onSelected: onOverlaySelected,
      interaction: interaction,
    ),
  );

  @override
  Widget build(BuildContext context) =>
      backend?.buildSurface(this) ??
      _PdfrxSurface(key: ValueKey((path, layout)), surface: this);
}

class _PdfrxSurface extends StatefulWidget {
  const _PdfrxSurface({super.key, required this.surface});
  final ReaderPdfSurface surface;

  @override
  State<_PdfrxSurface> createState() => _PdfrxSurfaceState();
}

class _PdfrxSurfaceState extends State<_PdfrxSurface>
    implements ReaderPdfSession {
  final _viewer = PdfViewerController();
  late final _searcher = PdfTextSearcher(_viewer)..addListener(_searchChanged);
  ReaderPdfSurface get surface => widget.surface;
  bool get _single => surface.layout == ReaderPdfLayout.single;
  double _baseZoom = 1, _lastZoom = 1;
  int _selectionGeneration = 0;
  bool _loaded = false;

  @override
  void initState() {
    super.initState();
    surface.controller.attach(this, surface.path);
    _viewer.addListener(_viewChanged);
  }

  @override
  void dispose() {
    surface.controller.detach(this);
    _viewer.removeListener(_viewChanged);
    _searcher.dispose();
    super.dispose();
  }

  void _viewChanged() {
    if (!_loaded || !_viewer.isReady) return;
    final zoom = _viewer.currentZoom / _baseZoom;
    if ((zoom - _lastZoom).abs() < .001) return;
    _lastZoom = zoom;
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (mounted && _lastZoom == zoom) surface.onZoomChanged(zoom);
    });
  }

  void _searchChanged() => surface.controller.updateSearch(
    index: _searcher.currentIndex,
    count: _searcher.matches.length,
    searching: _searcher.isSearching,
  );

  @override
  void jumpToPage(int page) {
    if (!_viewer.isReady) return;
    final target = page.clamp(1, _viewer.pageCount);
    if (_single) {
      _baseZoom = _fit(_viewer.viewSize, _viewer.pages[target - 1]);
      unawaited(
        _viewer.setZoom(
          _viewer.layout.pageLayouts[target - 1].center,
          _lastZoom * _baseZoom,
          duration: Duration.zero,
        ),
      );
      _viewer.setCurrentPageNumber(target);
    } else {
      unawaited(_viewer.goToPage(pageNumber: target, duration: Duration.zero));
    }
  }

  @override
  void setZoom(double zoom) {
    if (!_viewer.isReady) return;
    final center = _viewer.visibleRect.center;
    unawaited(
      _viewer.setZoom(center, zoom * _baseZoom, duration: Duration.zero),
    );
  }

  @override
  void clearSelection() {
    _selectionGeneration++;
    if (_viewer.isReady) {
      unawaited(_viewer.textSelectionDelegate.clearTextSelection());
    }
  }

  @override
  Future<String> loadPageText(int page) async {
    if (!_viewer.isReady) return '';
    return await _viewer.useDocument(
          (doc) async => (await doc.pages[page - 1].loadText())?.fullText ?? '',
        ) ??
        '';
  }

  @override
  void searchText(String query) {
    if (_viewer.isReady) {
      _searcher.startTextSearch(query, searchImmediately: true);
    }
  }

  @override
  void nextSearchMatch() => unawaited(_moveMatch(1));
  @override
  void previousSearchMatch() => unawaited(_moveMatch(-1));

  Future<void> _moveMatch(int direction) async {
    final count = _searcher.matches.length;
    if (count == 0) return;
    final index =
        ((_searcher.currentIndex ?? (direction > 0 ? -1 : 0)) + direction) %
        count;
    final matchPage = _searcher.matches[index].pageNumber;
    if (_single && _lastZoom <= 1.001) jumpToPage(matchPage);
    await _searcher.goToMatchOfIndex(index);
    if (mounted) _searchChanged();
  }

  @override
  void clearSearch() => _searcher.resetTextSearch();

  Future<void> _selectionChanged(PdfTextSelection selection) async {
    final generation = ++_selectionGeneration;
    if (!selection.hasSelectedText || !selection.isCopyAllowed) {
      surface.onSelectionChanged(null, null, const []);
      return;
    }
    final ranges = await selection.getSelectedTextRanges();
    final text = await selection.getSelectedText();
    if (!mounted || !_viewer.isReady || generation != _selectionGeneration) {
      return;
    }
    final lines = <ReaderTextLine>[];
    Rect? region;
    for (final range in ranges) {
      final page = _viewer.pages[range.pageNumber - 1];
      for (final fragment in range.enumerateFragmentBoundingRects()) {
        if (fragment.bounds.isEmpty) continue;
        final bounds = ReaderPdfGeometry.fromPdf(
          fragment.bounds,
          page.height,
        ).intersect(Rect.fromLTWH(0, 0, page.width, page.height));
        if (bounds.isEmpty) continue;
        final local = _viewer.calcRectForRectInsidePage(
          pageNumber: page.pageNumber,
          rect: fragment.bounds,
        );
        final visible = Rect.fromPoints(
          _viewer.documentToLocal(local.topLeft),
          _viewer.documentToLocal(local.bottomRight),
        ).intersect(Offset.zero & _viewer.viewSize);
        if (!visible.isEmpty) {
          region = region?.expandToInclude(visible) ?? visible;
        }
        lines.add(
          ReaderTextLine(
            bounds,
            range.pageText.fullText.substring(fragment.start, fragment.end),
            page.pageNumber,
          ),
        );
      }
    }
    surface.onSelectionChanged(text, region, lines);
  }

  Future<void> _loadOutline() async {
    try {
      final nodes = await _viewer.useDocument((doc) => doc.loadOutline());
      if (mounted && nodes != null) {
        surface.controller.setOutline(
          nodes.map(ReaderOutlineNode.fromPdf).toList(growable: false),
        );
      }
    } on Exception {
      // An unreadable outline does not prevent opening the document.
    }
  }

  double _fit(Size viewport, PdfPage page) {
    if (page.width <= 0 || page.height <= 0) return 1.0;
    final widthZoom = math.max(1.0, viewport.width - 16) / page.width;
    if (!_single) return widthZoom;
    return math.min(
      widthZoom,
      math.max(1.0, viewport.height - 16) / page.height,
    );
  }

  // Give each page an isolated viewport at its fit scale. The viewer still
  // retains document coordinates for selections, links and search results.
  PdfPageLayout _singleLayout(List<PdfPage> pages, Size viewport) {
    if (pages.isEmpty) {
      return PdfPageLayout(pageLayouts: const [], documentSize: Size.zero);
    }
    final largestWidth = pages.map((page) => page.width).reduce(math.max);
    final largestHeight = pages.map((page) => page.height).reduce(math.max);
    final smallestFit = pages
        .map((page) => _fit(viewport, page))
        .reduce(math.min);
    final slot = viewport.width / smallestFit;
    final height = math.max(largestHeight, viewport.height / smallestFit);
    return PdfPageLayout(
      pageLayouts: [
        for (final (index, page) in pages.indexed)
          Rect.fromCenter(
            center: Offset((index + .5) * slot, height / 2),
            width: page.width,
            height: page.height,
          ),
      ],
      documentSize: Size(math.max(largestWidth, slot * pages.length), height),
    );
  }

  bool get _pagedAtFit => _single && _lastZoom <= 1.001;

  void _onWheel(PointerSignalEvent event) {
    if (!_pagedAtFit || !_loaded || event is! PointerScrollEvent) return;
    final delta = event.scrollDelta.dy + event.scrollDelta.dx;
    if (delta == 0) return;
    GestureBinding.instance.pointerSignalResolver.register(event, (_) {
      if (HardwareKeyboard.instance.isControlPressed) {
        _viewer.handlePointerSignalEvent(event);
      } else {
        jumpToPage(
          (_viewer.pageNumber ?? surface.controller.pageNumber) +
              delta.sign.toInt(),
        );
      }
    });
  }

  @override
  Widget build(BuildContext context) => LayoutBuilder(
    builder: (context, constraints) => Listener(
      onPointerSignal: _onWheel,
      child: PdfViewer.file(
        surface.path,
        useProgressiveLoading: false,
        controller: _viewer,
        initialPageNumber: surface.initialPageNumber,
        params: PdfViewerParams(
          layoutPages: _single
              ? (pages, _) => _singleLayout(pages, constraints.biggest)
              : null,
          scrollByMouseWheel: _pagedAtFit ? null : .2,
          onInteractionEnd: (_) {
            if (_viewer.pageNumber case final page? when _pagedAtFit) {
              scheduleMicrotask(() {
                if (mounted && _pagedAtFit) jumpToPage(page);
              });
            }
          },
          pageAnchor: _single ? PdfPageAnchor.center : PdfPageAnchor.top,
          pageAnchorEnd: _single ? PdfPageAnchor.center : PdfPageAnchor.bottom,
          sizeDelegateProvider: PdfViewerSizeDelegateProviderLegacy(
            useAlternativeFitScaleAsMinScale: false,
            calculateInitialZoom: (doc, viewer, _, _) {
              if (doc.pages.isEmpty) return 1.0;
              final page = surface.initialPageNumber.clamp(1, doc.pages.length);
              _baseZoom = _fit(constraints.biggest, doc.pages[page - 1]);
              _lastZoom = surface.initialZoomLevel;
              return _baseZoom * _lastZoom;
            },
          ),
          textSelectionParams: PdfTextSelectionParams(
            enabled: !surface.placingTextBox,
            showContextMenuAutomatically: false,
            onTextSelectionChange: _selectionChanged,
          ),
          buildContextMenu: (_, _) => const SizedBox.shrink(),
          onViewerReady: (doc, _) {
            _loaded = true;
            surface.documentLoaded([
              for (final page in doc.pages) Size(page.width, page.height),
            ]);
            if (surface.controller.searchQuery.isNotEmpty) {
              searchText(surface.controller.searchQuery);
            }
            unawaited(_loadOutline());
          },
          onDocumentLoadFinished: (_, success) {
            if (!success) surface.onLoadFailed('PDF 无法读取：文件损坏、加密或不可访问');
          },
          onPageChanged: (page) {
            if (page != null) surface.pageChanged(page);
          },
          pagePaintCallbacks: [_searcher.pageTextMatchPaintCallback],
          pageOverlaysBuilder: (_, _, page) => [
            Positioned.fill(
              child: surface.pageOverlays(
                page.pageNumber,
                Size(page.width, page.height),
                interaction: (child, onTap) => PdfOverlayInteractionRegion(
                  onTap: (_) {
                    onTap();
                    return true;
                  },
                  child: child,
                ),
              ),
            ),
          ],
          onGeneralTap: (context, viewer, tap) {
            if (!surface.placingTextBox ||
                tap.type != PdfViewerGeneralTapType.tap) {
              return false;
            }
            final index = viewer.layout.pageLayouts.indexWhere(
              (rect) => rect.contains(tap.documentPosition),
            );
            if (index < 0) return false;
            final page = viewer.pages[index];
            final point = ReaderPdfGeometry.toPage(
              tap.documentPosition,
              Size(page.width, page.height),
              viewer.layout.pageLayouts[index],
            );
            surface.onPageTap(
              index + 1,
              point,
              viewer.documentToGlobal(tap.documentPosition) ??
                  tap.localPosition,
            );
            return true;
          },
        ),
      ),
    ),
  );
}
