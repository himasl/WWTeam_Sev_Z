from datetime import date

from research.extract_rech22_depths import ROUTES, extract_bulletin
from research.extended_depth_backtest import predict_depth


def _entry():
    return {
        "date": "2026-09-15",
        "pdf_url": "https://example.test/15.pdf",
        "pdf_sha256": "placeholder",
        "published_time_as_listed": "12:33:05",
    }


def test_extracts_yana_reaches_and_preserves_depth_relation(monkeypatch):
    class Page:
        def extract_text(self):
            return (
                "ГЛУБИНЫ река Яна Батагай -у.р. Адыча Средний Пекарь 110 / 30 "
                "у.р. Адыча -Усть-Куйга Эгинский 95 / 40 "
                "Усть-Куйга - Северный Куйгинский 200 / 50 "
                "Северный - Нижнеянск Ледяной 210 / 40 "
                "Нижнеянск - Уэдей свыше 350 / 60 "
                "Уэдей -залив Янский прорезь 280 / 60 река Индигирка"
            )

    class Reader:
        pages = [Page()]

    monkeypatch.setattr("research.extract_rech22_depths.PdfReader", lambda _: Reader())
    rows = extract_bulletin(_entry(), b"%PDF test")
    assert len(rows) == len(ROUTES)
    assert [row["extraction_status"] for row in rows] == ["parsed"] * 6
    assert rows[2]["depth_cm"] == 200
    assert rows[2]["width_m"] == 50
    assert rows[2]["sounding_location"] == "Куйгинский"
    assert rows[4]["depth_relation"] == ">"
    assert rows[4]["source_excerpt"].startswith("Нижнеянск - Уэдей свыше")


def test_missing_depth_section_is_not_reported_as_zero(monkeypatch):
    class Page:
        def extract_text(self):
            return "ПРОГНОЗ СРЕДНЕЙ СКОРОСТИ ВЕТРА"

    class Reader:
        pages = [Page()]

    monkeypatch.setattr("research.extract_rech22_depths.PdfReader", lambda _: Reader())
    rows = extract_bulletin(_entry(), b"%PDF test")
    assert all(row["extraction_status"] == "no_depth_section" for row in rows)
    assert all(row["depth_cm"] == "" for row in rows)


def test_unrecognized_depth_value_is_marked_unparsed(monkeypatch):
    class Page:
        def extract_text(self):
            return "ГЛУБИНЫ Усть-Куйга - Северный значение повреждено река Индигирка"

    class Reader:
        pages = [Page()]

    monkeypatch.setattr("research.extract_rech22_depths.PdfReader", lambda _: Reader())
    rows = extract_bulletin(_entry(), b"%PDF test")
    row = next(item for item in rows if item["reach_id"] == "ust-kuyga-severny")
    assert row["extraction_status"] == "unparsed"
    assert row["depth_cm"] == ""


def test_recovers_common_ocr_digit_and_separator_confusions(monkeypatch):
    class Page:
        def extract_text(self):
            return (
                "ГЛУБИНЫ Усть-Куйга - Северньй Куйгинский 95 l l0 "
                "Северный - Нижuеянск Нижний Самандон t15 l 40 "
                "Нижнеянск - Уэдей 8 км 300 l 60 "
                "Уэдей * зчLлив Янский прорезь 270 l З0 рекаИндигирка"
            )

    class Reader:
        pages = [Page()]

    monkeypatch.setattr("research.extract_rech22_depths.PdfReader", lambda _: Reader())
    rows = extract_bulletin(_entry(), b"%PDF test")
    assert [row["extraction_status"] for row in rows] == ["not_listed", "not_listed"] + ["parsed"] * 4
    assert (rows[2]["depth_cm"], rows[2]["width_m"]) == (95, 10)
    assert rows[3]["sounding_location"] == "Нижний Самандон"
    assert (rows[3]["depth_cm"], rows[3]["width_m"]) == (115, 40)
    assert (rows[4]["depth_cm"], rows[4]["width_m"]) == (300, 60)
    assert (rows[5]["depth_cm"], rows[5]["width_m"]) == (270, 30)


def test_recovers_punctuation_injected_into_depth_width_separator(monkeypatch):
    class Page:
        def extract_text(self):
            return "ГЛУБИНЫ Батагай -у.р. Адыча Средний Пекарь 125.`,/ 30 река Индигирка"

    class Reader:
        pages = [Page()]

    monkeypatch.setattr("research.extract_rech22_depths.PdfReader", lambda _: Reader())
    rows = extract_bulletin(_entry(), b"%PDF test")
    row = next(item for item in rows if item["reach_id"] == "batagay-adycha")
    assert row["extraction_status"] == "parsed"
    assert (row["depth_cm"], row["width_m"]) == (125, 30)


def test_walk_forward_forecast_excludes_future_bulletins():
    rows = [
        {"date": date(2026, 9, 1), "published": date(2026, 9, 1), "depth_cm": 100.0, "relation": "="},
        {"date": date(2026, 9, 2), "published": date(2026, 9, 2), "depth_cm": 110.0, "relation": "="},
        {"date": date(2026, 9, 3), "published": date(2026, 9, 3), "depth_cm": 1000.0, "relation": "="},
    ]
    assert predict_depth(rows, date(2026, 9, 2), date(2026, 9, 3), "persistence") == (
        110.0, False, date(2026, 9, 2),
    )
    assert predict_depth(rows, date(2026, 9, 2), date(2026, 9, 3), "trend") == (
        110.0, True, date(2026, 9, 2),
    )


def test_trend_uses_three_exact_observations_and_falls_back_to_persistence():
    rows = [
        {"date": date(2026, 9, 1), "published": date(2026, 9, 1), "depth_cm": 100.0, "relation": "="},
        {"date": date(2026, 9, 2), "published": date(2026, 9, 2), "depth_cm": 110.0, "relation": "="},
        {"date": date(2026, 9, 3), "published": date(2026, 9, 3), "depth_cm": 115.0, "relation": "="},
        {"date": date(2026, 9, 4), "published": date(2026, 9, 4), "depth_cm": 500.0, "relation": "="},
    ]

    assert predict_depth(rows, date(2026, 9, 2), date(2026, 9, 4), "trend") == (
        110.0, True, date(2026, 9, 2),
    )
    assert predict_depth(rows, date(2026, 9, 3), date(2026, 9, 4), "trend") == (
        122.5, False, date(2026, 9, 3),
    )

