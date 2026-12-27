import 'package:flutter/material.dart';

const kBackground = Color(0xFFF7F8FC);
const kInk = Color(0xFF202536);
const kMuted = Color(0xFF657084);
const kLine = Color(0xFFE9ECF3);
const kBorder = Color(0xFF79747E);
const kAccent = Color(0xFF6750C7);
const kAccentSoft = Color(0xFFEFECFF);
const kMint = Color(0xFF0F7B67);
const kCoral = Color(0xFFB3261E);
const kGold = Color(0xFF8A5A00);

class AppPalette {
  const AppPalette(this.brightness);
  AppPalette.of(BuildContext context)
    : brightness = Theme.of(context).brightness;
  final Brightness brightness;
  bool get dark => brightness == Brightness.dark;
  Color get canvas => Color(dark ? 0xFF12141C : 0xFFF7F8FC);
  Color get surface => Color(dark ? 0xFF1B1E28 : 0xFFFFFFFF);
  Color get surfaceAlt => Color(dark ? 0xFF232734 : 0xFFF2F4FA);
  Color get ink => Color(dark ? 0xFFECEEF5 : 0xFF202536);
  Color get muted => Color(dark ? 0xFFA6B0C3 : 0xFF657084);
  Color get line => Color(dark ? 0xFF2E3342 : 0xFFE9ECF3);
  Color get border => Color(dark ? 0xFF8D93A5 : 0xFF79747E);
  Color get accent => Color(dark ? 0xFF8670FF : 0xFF6750C7);
  Color get accentSoft => Color(dark ? 0xFF2B2452 : 0xFFEFECFF);
  // Small text on the dark accent container needs a lighter foreground.
  Color get accentOnSoft => Color(dark ? 0xFFA393FF : 0xFF6750C7);
  Color get danger => Color(dark ? 0xFFF28B86 : 0xFFB3261E);
  Color get dangerSoft => Color(dark ? 0xFF3E1F21 : 0xFFFBEFEE);
  Color get warning => Color(dark ? 0xFFE6A73E : 0xFF8A5A00);
  Color get warningSoft => Color(dark ? 0xFF382B14 : 0xFFFCF3E3);
  Color get success => Color(dark ? 0xFF35B69A : 0xFF0F7B67);
  Color get successSoft => Color(dark ? 0xFF15362E : 0xFFE6F5F1);

  Color get info => Color(dark ? 0xFFA9C6FF : 0xFF1D5FBF);
  Color get infoSoft => Color(dark ? 0xFF1E2A44 : 0xFFEAF1FD);

  Color get personalAccent => dark ? const Color(0xFF6FC7DB) : const Color(0xFF155E75);
  Color get personalAccentSoft => dark ? const Color(0xFF12323C) : const Color(0xFFE4F1F3);
  Color get researchAccent => dark ? const Color(0xFFD59A6E) : const Color(0xFF8A4B24);
  Color get researchAccentSoft => dark ? const Color(0xFF332319) : const Color(0xFFF7ECE3);
  Color get financeIncome => dark ? const Color(0xFF63D2C1) : const Color(0xFF0F6B63);
  Color get financeIncomeSoft => dark ? const Color(0xFF12332F) : const Color(0xFFE6F4F1);
  Color get financeExpense => dark ? const Color(0xFFFF9E93) : const Color(0xFFB42318);
  Color get financeExpenseSoft => dark ? const Color(0xFF3A1F1C) : const Color(0xFFFDECEA);
  Color get onAccent => dark ? canvas : const Color(0xFFFFFFFF);
}

abstract final class AppSpace {
  static const double xs = 4,
      sm = 8,
      md = 12,
      lg = 16,
      xl = 24,
      xxl = 32,
      xxxl = 48;
}

abstract final class AppRadius {
  static const double tag = 6, control = 8, card = 12;
}

abstract final class AppText {
  static const page = TextStyle(
    fontSize: 24,
    fontWeight: FontWeight.w700,
    height: 1.3,
  );
  static const section = TextStyle(
    fontSize: 16,
    fontWeight: FontWeight.w600,
    height: 1.3,
  );
  static const body = TextStyle(
    fontSize: 14,
    fontWeight: FontWeight.w400,
    height: 1.5,
  );
  static const emphasis = TextStyle(
    fontSize: 14,
    fontWeight: FontWeight.w600,
    height: 1.5,
  );
  static const caption = TextStyle(
    fontSize: 13,
    fontWeight: FontWeight.w400,
    height: 1.5,
  );
  static const numeric = TextStyle(
    fontFeatures: [FontFeature.tabularFigures()],
  );
  static const metric = TextStyle(
    fontSize: 24,
    fontWeight: FontWeight.w700,
    fontFeatures: [FontFeature.tabularFigures()],
  );
}

ThemeData appTheme(Brightness brightness, {bool compact = false}) {
  final p = AppPalette(brightness);
  final scheme =
      ColorScheme.fromSeed(
        seedColor: p.accent,
        brightness: brightness,
      ).copyWith(
        primary: p.accent,
        onPrimary: p.onAccent,
        primaryContainer: p.accentSoft,
        onPrimaryContainer: p.accentOnSoft,
        surface: p.surface,
        onSurface: p.ink,
        onSurfaceVariant: p.muted,
        surfaceContainer: p.surfaceAlt,
        outline: p.border,
        outlineVariant: p.line,
        error: p.danger,
        errorContainer: p.dangerSoft,
      );
  const control = RoundedRectangleBorder(
    borderRadius: BorderRadius.all(Radius.circular(AppRadius.control)),
  );
  final card = RoundedRectangleBorder(
    borderRadius: BorderRadius.circular(AppRadius.card),
    side: BorderSide(color: p.line),
  );
  OutlineInputBorder outline(Color color) => OutlineInputBorder(
    borderRadius: BorderRadius.circular(AppRadius.control),
    borderSide: BorderSide(color: color),
  );
  const minimum = Size(0, 38);
  return ThemeData(
    useMaterial3: true,
    scaffoldBackgroundColor: p.canvas,
    visualDensity: compact ? VisualDensity.compact : VisualDensity.standard,
    fontFamily: 'Microsoft YaHei UI',
    colorScheme: scheme,
    textTheme: TextTheme(
      headlineSmall: AppText.page,
      titleLarge: AppText.page,
      titleMedium: AppText.section,
      bodyMedium: AppText.body,
      bodySmall: AppText.caption.copyWith(color: p.muted),
      labelLarge: AppText.emphasis,
    ),
    cardTheme: CardThemeData(color: p.surface, elevation: 0, shape: card),
    dialogTheme: DialogThemeData(
      backgroundColor: p.surface,
      elevation: 0,
      shape: card,
    ),
    filledButtonTheme: FilledButtonThemeData(
      style: FilledButton.styleFrom(shape: control, minimumSize: minimum),
    ),
    outlinedButtonTheme: OutlinedButtonThemeData(
      style: OutlinedButton.styleFrom(
        shape: control,
        minimumSize: minimum,
        side: BorderSide(color: p.border),
      ),
    ),
    textButtonTheme: TextButtonThemeData(
      style: TextButton.styleFrom(shape: control, minimumSize: minimum),
    ),
    inputDecorationTheme: InputDecorationTheme(
      border: outline(p.border),
      enabledBorder: outline(p.border),
      focusedBorder: outline(p.accent),
      errorBorder: outline(p.danger),
      focusedErrorBorder: outline(p.danger),
    ),
    snackBarTheme: SnackBarThemeData(
      behavior: SnackBarBehavior.floating,
      width: 360,
      backgroundColor: p.surfaceAlt,
      contentTextStyle: TextStyle(color: p.ink),
      shape: card,
    ),
  );
}

class AppMenuButton<T> extends StatelessWidget {
  const AppMenuButton({
    super.key,
    required this.label,
    required this.icon,
    required this.itemBuilder,
    this.trailing,
    required this.onSelected,
    this.filled = false,
    this.style,
    this.offset = Offset.zero,
  });

  final String label;
  final IconData icon;
  final IconData? trailing;

  Widget _label() => Row(
    mainAxisSize: MainAxisSize.min,
    children: [
      Text(label),
      if (trailing case final icon?) ...[const SizedBox(width: 4), Icon(icon)],
    ],
  );
  final PopupMenuItemBuilder<T> itemBuilder;
  final PopupMenuItemSelected<T> onSelected;
  final bool filled;
  final ButtonStyle? style;
  final Offset offset;

  @override
  Widget build(BuildContext context) {
    final menu = GlobalKey<PopupMenuButtonState<T>>();
    void open() => menu.currentState?.showButtonMenu();
    return PopupMenuButton<T>(
      key: menu,
      tooltip: label,
      offset: offset,
      itemBuilder: itemBuilder,
      onSelected: onSelected,
      child: filled
          ? FilledButton.icon(
              onPressed: open,
              style: style,
              icon: Icon(icon),
              label: _label(),
            )
          : OutlinedButton.icon(
              onPressed: open,
              style: style,
              icon: Icon(icon),
              label: _label(),
            ),
    );
  }
}

Color appUrgencyColor(AppPalette palette, int? days) => switch (days) {
  null => palette.muted,
  < 0 => palette.danger,
  <= 3 => palette.warning,
  <= 7 => palette.accent,
  _ => palette.muted,
};

Color appPriorityBackground(AppPalette palette, String priority) =>
    switch (priority) {
      'high' => palette.dangerSoft,
      'low' => palette.canvas,
      _ => palette.surfaceAlt,
    };
