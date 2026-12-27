"""Offline Chinese lunar calendar for Gregorian dates in 1900–2100."""

from datetime import date

# Each word packs the leap month (low nibble), 12 regular month lengths,
# and the leap month length (bit 16). A set length bit represents 30 days.
_YEAR_DATA = tuple(int(word, 16) for word in """
04bd8 04ae0 0a570 054d5 0d260 0d950 16554 056a0 09ad0 055d2
04ae0 0a5b6 0a4d0 0d250 1d255 0b540 0d6a0 0ada2 095b0 14977
04970 0a4b0 0b4b5 06a50 06d40 1ab54 02b60 09570 052f2 04970
06566 0d4a0 0ea50 06e95 05ad0 02b60 186e3 092e0 1c8d7 0c950
0d4a0 1d8a6 0b550 056a0 1a5b4 025d0 092d0 0d2b2 0a950 0b557
06ca0 0b550 15355 04da0 0a5d0 14573 052d0 0a9a8 0e950 06aa0
0aea6 0ab50 04b60 0aae4 0a570 05260 0f263 0d950 05b57 056a0
096d0 04dd5 04ad0 0a4d0 0d4d4 0d250 0d558 0b540 0b5a0 195a6
095b0 049b0 0a974 0a4b0 0b27a 06a50 06d40 0af46 0ab60 09570
04af5 04970 064b0 074a3 0ea50 06b58 05ac0 0ab60 096d5 092e0
0c960 0d954 0d4a0 0da50 07552 056a0 0abb7 025d0 092d0 0cab5
0a950 0b4a0 0baa4 0ad50 055d9 04ba0 0a5b0 15176 052b0 0a930
07954 06aa0 0ad50 05b52 04b60 0a6e6 0a4e0 0d260 0ea65 0d530
05aa0 076a3 096d0 04afb 04ad0 0a4d0 1d0b6 0d250 0d520 0dd45
0b5a0 056d0 055b2 049b0 0a577 0a4b0 0aa50 1b255 06d20 0ada0
14b63 09370 049f8 04970 064b0 168a6 0ea50 06b20 1a6c4 0aae0
0a2e0 0d2e3 0c960 0d557 0d4a0 0da50 05d55 056a0 0a6d0 055d4
052d0 0a9b8 0a950 0b4a0 0b6a6 0ad50 055a0 0aba4 0a5b0 052b0
0b273 06930 07337 06aa0 0ad50 14b55 04b60 0a570 054e4 0d160
0e968 0d520 0daa0 16aa6 056d0 04ae0 0a9d4 0a2d0 0d150 0f252
0d520
""".split())
_MONTH_NAMES = ("正", "二", "三", "四", "五", "六", "七", "八", "九", "十", "冬", "腊")
_DIGITS = "一二三四五六七八九十"
_DAY_NAMES = (
    tuple("初" + digit for digit in _DIGITS)
    + tuple("十" + digit for digit in _DIGITS[:9])
    + ("二十",)
    + tuple("廿" + digit for digit in _DIGITS[:9])
    + ("三十",)
)


def lunar_hint(day: date) -> str:
    if not 1900 <= day.year <= 2100:
        return "农历暂不支持该年份"
    offset = (day - date(1900, 1, 31)).days
    if offset < 0:
        # The preceding lunar year ended with a 30-day twelfth month.
        return f"农历腊月{_DAY_NAMES[offset]}"
    for word in _YEAR_DATA:
        for month, name in enumerate(_MONTH_NAMES, 1):
            length = 29 + bool(word & (0x10000 >> month))
            if offset < length:
                return f"农历{name}月{_DAY_NAMES[offset]}"
            offset -= length
            if month == word & 0xF:
                length = 29 + bool(word & 0x10000)
                if offset < length:
                    return f"农历闰{name}月{_DAY_NAMES[offset]}"
                offset -= length
    raise AssertionError("Incomplete lunar calendar table")
