#!/usr/bin/env python3
"""Stage 9.3 - закрытие коридора Усть-Куйга - Северный - Нижнеянск по реальным
бюллетеням РЕЧ-22 (сентябрь 2026) для разных осадок судна.

Только стандартная библиотека. Ничего в проекте не меняет: читает CSV и пишет
новые файлы в research/results_stage9_3/.

Что считает:
  * глубина коридора на дату = минимум опубликованных глубин двух плеч;
  * плечо проходимо порожним, если (глубина - запас под килем) >= осадка порожнём;
  * для демо-судна (синтетика): допустимая загрузка d(q)=100+1.5q, 0..40 т;
  * для каждого класса осадки: первая дата закрытия, закрыт ли с первого бюллетеня;
  * иллюстративное предупреждение по Trend (по последним трём бюллетеням, 1-3 суток)
    и его заблаговременность. Persistence даёт заблаговременность 0 по построению.
Осадки 220/290 см - ориентиры из ТЗ ("около"); 100 см и запас 10 см - допущения.
"""
import argparse
import csv
import hashlib
import json
import os
import sys
from datetime import date

REACHES = ["Усть-Куйга — Северный", "Северный — Нижнеянск"]
SHORT = {REACHES[0]: "Усть-Куйга—Северный", REACHES[1]: "Северный—Нижнеянск"}

DEMO_D0, DEMO_DMAX, DEMO_QMAX = 100.0, 160.0, 40.0  # синтетическое демо-судно

SCENARIOS = [
    {"id": "demo-main", "label": "Демо-судно (синтетика), порожнём 100 см", "d0": 100.0, "src": "синтетика"},
    {"id": "sweep-120", "label": "Чувствительность: порожнём 120 см", "d0": 120.0, "src": "перебор"},
    {"id": "sweep-140", "label": "Чувствительность: порожнём 140 см", "d0": 140.0, "src": "перебор"},
    {"id": "sweep-160", "label": "Чувствительность: порожнём 160 см", "d0": 160.0, "src": "перебор"},
    {"id": "sweep-180", "label": "Чувствительность: порожнём 180 см", "d0": 180.0, "src": "перебор"},
    {"id": "sweep-200", "label": "Чувствительность: порожнём 200 см", "d0": 200.0, "src": "перебор"},
    {"id": "tz-empty", "label": "Судно по ТЗ, порожнём около 220 см", "d0": 220.0, "src": "ТЗ"},
    {"id": "tz-loaded", "label": "Судно по ТЗ, в полном грузу около 290 см", "d0": 290.0, "src": "ТЗ"},
]


def fmt(d):
    return d.strftime("%d.%m") if d else "-"


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def load_series(path):
    series = {r: {} for r in REACHES}
    pub_mismatch = set()
    n_rows = 0
    with open(path, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            reach = (row.get("reach") or "").strip()
            if reach not in series:
                continue
            try:
                bd = date.fromisoformat(row["bulletin_date"].strip())
                depth = float(row["depth_cm"])
            except (KeyError, ValueError):
                continue
            n_rows += 1
            rel = (row.get("depth_relation") or "").strip()
            cur = series[reach].get(bd)
            if cur is None or depth < cur[0]:
                series[reach][bd] = (depth, rel)
            pd_raw = (row.get("published_date") or "").strip()
            if pd_raw and pd_raw != bd.isoformat():
                pub_mismatch.add((bd.isoformat(), pd_raw))
    return series, n_rows, sorted(pub_mismatch)


def demo_max_load(depth, ukc):
    """Целые тонны по d(q)=100+1.5q; None, если не проходит даже порожнём."""
    if depth is None:
        return None
    allowed = depth - ukc
    if allowed < DEMO_D0:
        return None
    k = (DEMO_DMAX - DEMO_D0) / DEMO_QMAX
    q = int((allowed - DEMO_D0) // k)
    return max(0, min(int(DEMO_QMAX), q))


def trend_warning(known, d0, ukc):
    for i, (d, h) in enumerate(known):
        if h - ukc < d0:
            return d  # уже закрыто
        if i >= 2:
            d2, h2 = known[i - 2]
            days = (d - d2).days
            if days <= 0:
                continue
            slope = (h - h2) / days
            if any(h + slope * k - ukc < d0 for k in (1, 2, 3)):
                return d
    return None


def build_svg(dates, depth_by_reach, corridor, ukc, marks=None):
    W, H, ml, mr, mt, mb = 940, 520, 70, 40, 70, 90
    ymax = 320.0
    n = len(dates)
    pw, ph = W - ml - mr, H - mt - mb

    def X(i):
        return ml + (i * pw / (n - 1) if n > 1 else 0)

    def Y(v):
        return mt + (1 - v / ymax) * ph

    def esc(s):
        return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    o = []
    o.append('<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" viewBox="0 0 %d %d" font-family="Arial, Helvetica, sans-serif">' % (W, H, W, H))
    o.append('<rect width="100%" height="100%" fill="#ffffff"/>')
    o.append('<text x="%d" y="30" font-size="18" font-weight="bold" fill="#111">Глубина на коридоре Яны и осадка судов, сентябрь 2026</text>' % ml)
    o.append('<text x="%d" y="50" font-size="12" fill="#555">Опубликованная глубина РЕЧ-22 (минимум по плечу) против порога: осадка порожнём + запас %d см</text>' % (ml, ukc))
    for v in range(0, 321, 50):
        o.append('<line x1="%d" y1="%.1f" x2="%d" y2="%.1f" stroke="#e5e5e5"/>' % (ml, Y(v), ml + pw, Y(v)))
        o.append('<text x="%d" y="%.1f" font-size="11" fill="#555" text-anchor="end">%d</text>' % (ml - 8, Y(v) + 4, v))
    o.append('<text x="18" y="%.1f" font-size="11" fill="#555" transform="rotate(-90 18 %.1f)" text-anchor="middle">см</text>' % (mt + ph / 2, mt + ph / 2))
    for i, d in enumerate(dates):
        if i % 3 == 0 or i == n - 1:
            o.append('<text x="%.1f" y="%d" font-size="11" fill="#555" text-anchor="middle">%s</text>' % (X(i), mt + ph + 18, fmt(d)))
    thr = [
        ("демо-судно (синтетика): 100 + %d = %d см" % (ukc, 100 + ukc), 100 + ukc, "#2e7d32"),
        ("судно по ТЗ порожнём: ≈220 + %d = %d см" % (ukc, 220 + ukc), 220 + ukc, "#e65100"),
        ("судно по ТЗ в грузу: ≈290 + %d = %d см" % (ukc, 290 + ukc), 290 + ukc, "#b71c1c"),
    ]
    for label, v, col in thr:
        o.append('<line x1="%d" y1="%.1f" x2="%d" y2="%.1f" stroke="%s" stroke-width="1.5" stroke-dasharray="6 4"/>' % (ml, Y(v), ml + pw, Y(v), col))
        o.append('<text x="%d" y="%.1f" font-size="11" fill="%s">%s</text>' % (ml + 6, Y(v) - 5, col, esc(label)))
    colors = {REACHES[0]: "#1565c0", REACHES[1]: "#6a1b9a"}
    base = [(X(i), Y(corridor[d][0])) for i, d in enumerate(dates) if corridor.get(d)]
    if base:
        o.append('<polyline fill="none" stroke="#9e9e9e" stroke-opacity="0.45" stroke-width="9" stroke-linejoin="round" points="%s"/>' % " ".join("%.1f,%.1f" % p for p in base))
    for reach in REACHES:
        pts = [(X(i), Y(depth_by_reach[reach][d])) for i, d in enumerate(dates) if depth_by_reach[reach].get(d) is not None]
        if pts:
            o.append('<polyline fill="none" stroke="%s" stroke-width="2" points="%s"/>' % (colors[reach], " ".join("%.1f,%.1f" % p for p in pts)))
            for p in pts:
                o.append('<circle cx="%.1f" cy="%.1f" r="2.5" fill="%s"/>' % (p[0], p[1], colors[reach]))
    for md_, mlabel, mcol in (marks or []):
        if md_ in dates:
            mx = X(dates.index(md_))
            o.append('<line x1="%.1f" y1="%d" x2="%.1f" y2="%d" stroke="%s" stroke-width="1.5" stroke-dasharray="2 4"/>' % (mx, mt, mx, mt + ph, mcol))
            o.append('<text x="%.1f" y="%.1f" font-size="11" fill="%s">%s</text>' % (mx + 5, Y(28), mcol, esc(mlabel)))
    ly = H - 48
    o.append('<line x1="%d" y1="%d" x2="%d" y2="%d" stroke="%s" stroke-width="2"/><text x="%d" y="%d" font-size="12" fill="#111">%s</text>' % (ml, ly, ml + 24, ly, colors[REACHES[0]], ml + 30, ly + 4, esc(SHORT[REACHES[0]])))
    o.append('<line x1="%d" y1="%d" x2="%d" y2="%d" stroke="%s" stroke-width="2"/><text x="%d" y="%d" font-size="12" fill="#111">%s</text>' % (ml + 210, ly, ml + 234, ly, colors[REACHES[1]], ml + 240, ly + 4, esc(SHORT[REACHES[1]])))
    o.append('<line x1="%d" y1="%d" x2="%d" y2="%d" stroke="#9e9e9e" stroke-opacity="0.6" stroke-width="9"/><text x="%d" y="%d" font-size="12" fill="#111">лимитирующая глубина коридора (подложка)</text>' % (ml + 430, ly, ml + 454, ly, ml + 460, ly + 4))
    o.append('<text x="%d" y="%d" font-size="10" fill="#777">Источник глубин: бюллетени РЕЧ-22 (АЛБВВП). Осадки 220/290 см - ориентиры из ТЗ, 100 см и запас - допущения; перекаты и семантика глубин в бюллетенях различаются.</text>' % (ml, H - 18))
    o.append("</svg>")
    return "\n".join(o)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--csv", default="data/yana/stage9_1/rech22_depth_width_202609.csv")
    ap.add_argument("--out", default="research/results_stage9_3")
    ap.add_argument("--ukc", type=float, default=10.0, help="запас под килем, см (допущение)")
    a = ap.parse_args()
    ukc = a.ukc

    if not os.path.isfile(a.csv):
        print("ОШИБКА: не найден файл %s. Запускайте из корня проекта." % a.csv)
        sys.exit(1)

    series, n_rows, pub_mismatch = load_series(a.csv)
    for r in REACHES:
        if not series[r]:
            print("ОШИБКА: в CSV нет данных для плеча '%s'." % r)
            sys.exit(1)

    dates = sorted(set(d for r in REACHES for d in series[r]))
    depth_by_reach = {r: {d: (series[r][d][0] if d in series[r] else None) for d in dates} for r in REACHES}
    corridor = {}
    for d in dates:
        vals = [(series[r][d][0], r, series[r][d][1]) for r in REACHES if d in series[r]]
        corridor[d] = min(vals) if len(vals) == len(REACHES) else None
    known = [(d, corridor[d][0]) for d in dates if corridor[d]]
    if len(known) < 3:
        print("ОШИБКА: слишком мало дат с данными по обоим плечам.")
        sys.exit(1)
    unknown_dates = [d for d in dates if not corridor[d]]

    summary_rows = []
    for sc in SCENARIOS:
        d0 = sc["d0"]
        closed = [d for d, h in known if h - ukc < d0]
        first_closure = closed[0] if closed else None
        closed_from_start = bool(first_closure and first_closure == known[0][0])
        last_open = None
        if first_closure and not closed_from_start:
            last_open = max(d for d, h in known if d < first_closure)
        warn = trend_warning(known, d0, ukc)
        lead = (first_closure - warn).days if (first_closure and warn and not closed_from_start) else None
        summary_rows.append({
            "id": sc["id"], "label": sc["label"], "source": sc["src"],
            "empty_or_loaded_draft_cm": d0, "threshold_cm": d0 + ukc,
            "first_closure_date": first_closure.isoformat() if first_closure else None,
            "closed_from_first_bulletin": closed_from_start,
            "last_open_date": last_open.isoformat() if last_open else None,
            "days_closed_of_known": len(closed), "days_known": len(known),
            "trend_warning_date": warn.isoformat() if warn else None,
            "trend_lead_days": lead,
        })

    demo_loads = {d: demo_max_load(corridor[d][0] if corridor[d] else None, ukc) for d in dates}
    first_restr = next((d for d in dates if corridor[d] and (demo_loads[d] is None or demo_loads[d] < int(DEMO_QMAX))), None)

    os.makedirs(a.out, exist_ok=True)

    csv_path = os.path.join(a.out, "corridor_closure.csv")
    with open(csv_path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["bulletin_date", "depth_ust_kuyga_severny_cm", "depth_severny_nizhneyansk_cm",
                    "corridor_depth_cm", "limiting_reach", "depth_relation_limiting",
                    "demo_main_max_load_t"] + ["passes_%s" % s["id"] for s in SCENARIOS])
        for d in dates:
            c = corridor[d]
            row = [d.isoformat(), depth_by_reach[REACHES[0]][d], depth_by_reach[REACHES[1]][d],
                   c[0] if c else "", SHORT[c[1]] if c else "", c[2] if c else "",
                   ("" if not c else (demo_loads[d] if demo_loads[d] is not None else "closed"))]
            for s in SCENARIOS:
                row.append("" if not c else int(c[0] - ukc >= s["d0"]))
            w.writerow(row)

    meta = {
        "stage": "9.3", "purpose": "corridor closure vs vessel draft, real RECH-22 depths",
        "source_csv": a.csv, "source_sha256": sha256_file(a.csv),
        "rows_used": n_rows, "bulletins_known": len(known), "bulletins_missing_a_reach": [d.isoformat() for d in unknown_dates],
        "first_bulletin": known[0][0].isoformat(), "last_bulletin": known[-1][0].isoformat(),
        "under_keel_clearance_cm": ukc,
        "published_vs_bulletin_date_mismatches": pub_mismatch,
        "demo_main_first_load_restriction": first_restr.isoformat() if first_restr else None,
        "assumptions": [
            "Запас под килем задан допущением, не нормативом.",
            "Осадки 220/290 см - ориентиры 'около' из ТЗ; не паспорт судов ЛОРП.",
            "Демо-судно d(q)=100+1.5q для 0-40 т - синтетика.",
            "Глубина коридора = минимум опубликованных глубин двух плеч; разные перекаты и семантика промеров не унифицированы.",
            "Дата доступности = дата бюллетеня; часовой пояс времени публикации в источнике не указан, это не publication-verified replay.",
            "Trend-предупреждение иллюстративно: по 3 последним бюллетеням, горизонт 1-3 суток, 16 точек. Не валидированный прогноз.",
        ],
        "scenarios": summary_rows,
    }
    with open(os.path.join(a.out, "corridor_closure_summary.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)

    with open(os.path.join(a.out, "corridor_closure.svg"), "w", encoding="utf-8") as f:
        dm_ = [x for x in summary_rows if x["id"] == "demo-main"][0]
        marks_ = []
        if first_restr:
            marks_.append((first_restr, "демо-судно: загрузка меньше 40 т с %s" % fmt(first_restr), "#2e7d32"))
        if dm_["first_closure_date"]:
            _c = date.fromisoformat(dm_["first_closure_date"])
            marks_.append((_c, "демо-судно: плечо закрыто с %s" % fmt(_c), "#2e7d32"))
        f.write(build_svg(dates, depth_by_reach, corridor, int(ukc) if ukc == int(ukc) else ukc, marks_))

    def cell_closure(s):
        if not s["first_closure_date"]:
            return "не закрывался"
        d = date.fromisoformat(s["first_closure_date"])
        return ("закрыт с 1-го бюллетеня (%s)" % fmt(d)) if s["closed_from_first_bulletin"] else fmt(d)

    def cell_warn(s):
        if s["closed_from_first_bulletin"] or not s["first_closure_date"]:
            return "-"
        w = date.fromisoformat(s["trend_warning_date"]) if s["trend_warning_date"] else None
        if w is None:
            return "нет"
        return "%s (за %d сут.)" % (fmt(w), s["trend_lead_days"])

    md = []
    md.append("# Stage 9.3 - закрытие коридора для разных осадок (реальные глубины РЕЧ-22)\n")
    md.append("Ряд: %s - %s, %d бюллетеней. Запас под килем %g см (допущение). Глубина коридора - минимум по двум плечам.\n" % (fmt(known[0][0]), fmt(known[-1][0]), len(known), ukc))
    md.append("| Класс осадки | Порог, см | Первое закрытие | Trend-предупреждение (иллюстр.) | Дней закрыто |")
    md.append("|---|---:|---|---|---:|")
    for s in summary_rows:
        md.append("| %s | %g | %s | %s | %d из %d |" % (s["label"], s["threshold_cm"], cell_closure(s), cell_warn(s), s["days_closed_of_known"], s["days_known"]))
    md.append("")
    if first_restr:
        dm = [s for s in summary_rows if s["id"] == "demo-main"][0]
        md.append("Демо-судно (синтетика): ограничение загрузки (меньше 40 т) с %s, закрытие плеча %s.\n" % (
            fmt(first_restr), fmt(date.fromisoformat(dm["first_closure_date"])) if dm["first_closure_date"] else "не наступило"))
    md.append("## Как читать и что нельзя утверждать\n")
    md.append("- Для судна с осадкой порожнём около 220 см порог по опубликованной глубине нарушен с первого бюллетеня ряда; дату возникновения ограничения до него определить нельзя.")
    md.append("- 220/290 см - ориентиры из ТЗ, не паспорта судов ЛОРП; 100 см и запас - допущения. Строки с перебором осадки - чувствительность, не реальные суда.")
    md.append("- Trend считается по трём последним бюллетеням на 1-3 суток вперёд; заблаговременность иллюстративна (16 точек, нет валидации). Persistence по построению даёт 0 суток. Значение может превышать 3 суток, если экстраполяция тренда заранее поймала падение, - это не точность прогноза.")
    md.append("- Дата доступности принята равной дате бюллетеня; часовой пояс публикации в источнике не указан.")
    md.append("- Внешний прогноз 21.09 (4 суток до 25.09) и срез 22.09 (3 суток) - другие определения заблаговременности; здесь они не используются.")
    md.append("- Это глубины по разным перекатам с исходной семантикой нижних границ; дизельные поставки и фактические рейсы здесь не оцениваются.")
    with open(os.path.join(a.out, "corridor_closure.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(md) + "\n")

    print("")
    print("Stage 9.3 - коридор, реальные глубины РЕЧ-22: %s - %s (%d бюллетеней), запас %g см" % (fmt(known[0][0]), fmt(known[-1][0]), len(known), ukc))
    print("-" * 96)
    print("%-44s %6s  %-30s %s" % ("Класс осадки", "порог", "первое закрытие", "Trend-предупреждение"))
    for s in summary_rows:
        print("%-44s %6g  %-30s %s" % (s["label"][:44], s["threshold_cm"], cell_closure(s), cell_warn(s)))
    if first_restr:
        print("-" * 96)
        print("Демо-судно: ограничение загрузки с %s" % fmt(first_restr))
    if pub_mismatch:
        print("Внимание: published_date != bulletin_date в %d парах (см. summary.json)." % len(pub_mismatch))
    print("")
    print("Готово. Файлы в %s/ :" % a.out)
    for name in ("corridor_closure.md", "corridor_closure.csv", "corridor_closure.svg", "corridor_closure_summary.json"):
        print("  " + name)
    print("OK")


if __name__ == "__main__":
    main()
