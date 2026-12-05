#!/usr/bin/env python3
"""Stage 9.3 - rolling replay по реальным бюллетеням РЕЧ-22 (сентябрь 2026).

Только стандартная библиотека. Ничего в проекте не меняет: читает CSV и пишет
новые файлы в research/results_stage9_3/.

Для каждой даты решения D берутся ТОЛЬКО бюллетени с bulletin_date <= D.
Строится прогноз глубины коридора на 1-3 суток (Persistence и Trend по трём
последним бюллетеням), по нему считается доступная загрузка демо-судна
d(q)=100+1.5q (синтетика, 0..40 т, запас 10 см - допущение) и сравнивается с
тем, что было опубликовано потом.
Это иллюстрация на 16 точках, не валидация модели и не MILP.
"""
import argparse
import csv
import json
import os
import sys
from datetime import date, timedelta

REACHES = ["Усть-Куйга — Северный", "Северный — Нижнеянск"]
DEMO_D0, DEMO_DMAX, DEMO_QMAX = 100.0, 160.0, 40
HORIZONS = (1, 2, 3)


def fmt(d):
    return d.strftime("%d.%m")


def load_corridor(path):
    ser = {r: {} for r in REACHES}
    with open(path, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            r = (row.get("reach") or "").strip()
            if r not in ser:
                continue
            try:
                bd = date.fromisoformat(row["bulletin_date"].strip())
                dp = float(row["depth_cm"])
            except (KeyError, ValueError):
                continue
            if bd not in ser[r] or dp < ser[r][bd]:
                ser[r][bd] = dp
    dates = sorted(set(ser[REACHES[0]]) & set(ser[REACHES[1]]))
    return [(d, min(ser[r][d] for r in REACHES)) for d in dates]


def max_load(depth, ukc):
    allowed = depth - ukc
    if allowed < DEMO_D0:
        return None
    k = (DEMO_DMAX - DEMO_D0) / DEMO_QMAX
    return max(0, min(DEMO_QMAX, int((allowed - DEMO_D0) // k)))


def status(depth, ukc):
    q = max_load(depth, ukc)
    if q is None:
        return "закрыто"
    return "%d т" % q


def sev(depth, ukc):
    """0 - полная загрузка, 1 - ограничена, 2 - закрыто."""
    q = max_load(depth, ukc)
    if q is None:
        return 2
    return 1 if q < DEMO_QMAX else 0


def forecast(obs, method, h):
    d, hv = obs[-1]
    if method == "persistence" or len(obs) < 3:
        return hv
    d2, h2 = obs[-3]
    days = (d - d2).days
    if days <= 0:
        return hv
    return hv + (hv - h2) / days * h


def build_svg(series, fans, ukc):
    W, H, ml, mr, mt, mb = 940, 520, 70, 40, 70, 90
    ymin, ymax = 60.0, 220.0
    dates = [d for d, _ in series]
    n = len(dates)
    pw, ph = W - ml - mr, H - mt - mb
    idx = {d: i for i, d in enumerate(dates)}

    def X(i):
        return ml + (i * pw / (n - 1) if n > 1 else 0)

    def Y(v):
        return mt + (ymax - v) / (ymax - ymin) * ph

    o = ['<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" viewBox="0 0 %d %d" font-family="Arial, Helvetica, sans-serif">' % (W, H, W, H),
         '<rect width="100%" height="100%" fill="#ffffff"/>',
         '<text x="%d" y="30" font-size="18" font-weight="bold" fill="#111">Rolling replay: что видел диспетчер в день решения</text>' % ml,
         '<text x="%d" y="50" font-size="12" fill="#555">Факт - лимитирующая опубликованная глубина; оранжевые - Trend-прогноз на 1-3 суток, сделанный по данным до дня решения</text>' % ml]
    o.append('<defs><clipPath id="plot"><rect x="%d" y="%d" width="%d" height="%d"/></clipPath></defs>' % (ml, mt, pw, ph))
    for v in range(60, 221, 20):
        o.append('<line x1="%d" y1="%.1f" x2="%d" y2="%.1f" stroke="#e5e5e5"/>' % (ml, Y(v), ml + pw, Y(v)))
        o.append('<text x="%d" y="%.1f" font-size="11" fill="#555" text-anchor="end">%d</text>' % (ml - 8, Y(v) + 4, v))
    o.append('<text x="14" y="%.1f" font-size="11" fill="#555" transform="rotate(-90 14 %.1f)" text-anchor="middle">глубина, см</text>' % (mt + ph / 2, mt + ph / 2))
    for i, d in enumerate(dates):
        if i % 3 == 0 or i == n - 1:
            o.append('<text x="%.1f" y="%d" font-size="11" fill="#555" text-anchor="middle">%s</text>' % (X(i), mt + ph + 18, fmt(d)))
    t_close = DEMO_D0 + ukc
    t_restr = DEMO_DMAX + ukc
    for v, lab, col, anc in ((t_close, "демо-судно: закрыто ниже %d см" % t_close, "#b71c1c", "start"),
                             (t_restr, "демо-судно: загрузка меньше 40 т ниже %d см" % t_restr, "#e65100", "end")):
        o.append('<line x1="%d" y1="%.1f" x2="%d" y2="%.1f" stroke="%s" stroke-width="1.5" stroke-dasharray="6 4"/>' % (ml, Y(v), ml + pw, Y(v), col))
        o.append('<text x="%d" y="%.1f" font-size="11" fill="%s" text-anchor="%s">%s</text>' % ((ml + 6) if anc == "start" else (ml + pw - 6), Y(v) - 5, col, anc, lab))
    for d0, pts in fans:
        xs = [(X(idx[d0]), Y(dict(series)[d0]))]
        for tgt, val in pts:
            if tgt in idx:
                xs.append((X(idx[tgt]), Y(val)))
        if len(xs) > 1:
            o.append('<polyline clip-path="url(#plot)" fill="none" stroke="#ef6c00" stroke-width="1.5" stroke-opacity="0.8" points="%s"/>' % " ".join("%.1f,%.1f" % p for p in xs))
            o.append('<circle cx="%.1f" cy="%.1f" r="3" fill="#ef6c00"/>' % xs[0])
    o.append('<polyline fill="none" stroke="#546e7a" stroke-width="3" points="%s"/>' % " ".join("%.1f,%.1f" % (X(i), Y(h)) for i, (d, h) in enumerate(series)))
    for i, (d, h) in enumerate(series):
        o.append('<circle cx="%.1f" cy="%.1f" r="3" fill="#546e7a"/>' % (X(i), Y(h)))
    ly = H - 48
    o.append('<line x1="%d" y1="%d" x2="%d" y2="%d" stroke="#546e7a" stroke-width="3"/><text x="%d" y="%d" font-size="12" fill="#111">факт (опубликованная глубина коридора)</text>' % (ml, ly, ml + 24, ly, ml + 30, ly + 4))
    o.append('<line x1="%d" y1="%d" x2="%d" y2="%d" stroke="#ef6c00" stroke-width="1.5"/><circle cx="%d" cy="%d" r="3" fill="#ef6c00"/><text x="%d" y="%d" font-size="12" fill="#111">Trend-прогноз 1-3 сут. из дня решения (точка - день решения)</text>' % (ml + 330, ly, ml + 354, ly, ml + 330, ly, ml + 362, ly + 4))
    o.append('<text x="%d" y="%d" font-size="10" fill="#777">Источник глубин: РЕЧ-22 (АЛБВВП). Демо-судно и запас 10 см - допущения; даты доступности = даты бюллетеней, часовой пояс публикации не указан; 16 точек, не валидация.</text>' % (ml, H - 18))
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
    series = load_corridor(a.csv)
    if len(series) < 5:
        print("ОШИБКА: слишком мало дат с данными по обоим плечам.")
        sys.exit(1)
    actual = dict(series)

    rows, fans, warn = [], [], {"restr": None, "close": None}
    errs = {(m, h): [] for m in ("persistence", "trend") for h in HORIZONS}
    for i in range(2, len(series)):
        D = series[i][0]
        obs = [x for x in series if x[0] <= D]  # только опубликованное к дню решения
        depth_now = obs[-1][1]
        row = {"decision_date": D, "depth_now": depth_now, "status_now": status(depth_now, ukc)}
        worst = sev(depth_now, ukc)
        fan = []
        for h in HORIZONS:
            tgt = D + timedelta(days=h)
            tr = forecast(obs, "trend", h)
            pe = forecast(obs, "persistence", h)
            act = actual.get(tgt)
            row["trend_%d" % h] = tr
            row["trend_status_%d" % h] = status(tr, ukc)
            row["actual_%d" % h] = act
            row["actual_status_%d" % h] = status(act, ukc) if act is not None else ""
            worst = max(worst, sev(tr, ukc))
            fan.append((tgt, tr))
            if act is not None:
                errs[("trend", h)].append(act - tr)
                errs[("persistence", h)].append(act - pe)
        row["trend_warning"] = {0: "нет", 1: "ограничение загрузки", 2: "закрытие"}[worst]
        if worst >= 1 and warn["restr"] is None:
            warn["restr"] = D
        if worst == 2 and warn["close"] is None:
            warn["close"] = D
        fans.append((D, fan))
        rows.append(row)

    act_restr = next((d for d, h in series if sev(h, ukc) >= 1), None)
    act_close = next((d for d, h in series if sev(h, ukc) == 2), None)
    stats = {}
    for (m, h), e in errs.items():
        if e:
            stats["%s_h%d" % (m, h)] = {"n": len(e), "mae_cm": round(sum(abs(x) for x in e) / len(e), 2), "bias_cm": round(sum(e) / len(e), 2)}

    os.makedirs(a.out, exist_ok=True)
    with open(os.path.join(a.out, "rolling_replay.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        head = ["decision_date", "depth_now_cm", "status_now", "trend_warning"]
        for h in HORIZONS:
            head += ["trend_depth_+%d" % h, "trend_status_+%d" % h, "actual_depth_+%d" % h, "actual_status_+%d" % h]
        w.writerow(head)
        for r in rows:
            line = [r["decision_date"].isoformat(), r["depth_now"], r["status_now"], r["trend_warning"]]
            for h in HORIZONS:
                line += ["%.1f" % r["trend_%d" % h], r["trend_status_%d" % h],
                         "" if r["actual_%d" % h] is None else r["actual_%d" % h], r["actual_status_%d" % h]]
            w.writerow(line)

    def lead(w_, a_):
        return (a_ - w_).days if (w_ and a_) else None

    summary = {
        "stage": "9.3", "ukc_cm": ukc, "vessel": "demo-main synthetic d(q)=100+1.5q, 0-40 t",
        "decision_dates": [rows[0]["decision_date"].isoformat(), rows[-1]["decision_date"].isoformat()],
        "actual_first_load_restriction": act_restr.isoformat() if act_restr else None,
        "actual_first_closure": act_close.isoformat() if act_close else None,
        "trend_first_restriction_warning": warn["restr"].isoformat() if warn["restr"] else None,
        "trend_first_closure_warning": warn["close"].isoformat() if warn["close"] else None,
        "trend_restriction_lead_days": lead(warn["restr"], act_restr),
        "trend_closure_lead_days": lead(warn["close"], act_close),
        "forecast_error_cm": stats,
        "notes": [
            "Только бюллетени с bulletin_date <= дня решения; часовой пояс публикации в источнике не указан.",
            "Глубина коридора = минимум двух плеч; это не метрики прогноза уровня РЕЧ-22 и не метрики ГМВО.",
            "16 точек: иллюстрация, не валидация и не оценка частоты ложных тревог.",
            "Persistence по построению не предупреждает заранее.",
            "Демо-судно и запас под килем - допущения; MILP здесь не запускается.",
        ],
    }
    with open(os.path.join(a.out, "rolling_replay_summary.json"), "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)
    with open(os.path.join(a.out, "rolling_replay.svg"), "w", encoding="utf-8") as f:
        f.write(build_svg(series, fans, ukc))

    md = ["# Stage 9.3 - rolling replay (реальные глубины РЕЧ-22, демо-судно - синтетика)\n",
          "В день решения D используются только бюллетени до D включительно. Прогноз Trend - по трём последним бюллетеням, 1-3 суток. Запас под килем %g см (допущение).\n" % ukc,
          "| День решения | Глубина, см | Загрузка сейчас | Trend +1 / +2 / +3, см | Факт +1 / +2 / +3, см | Предупреждение Trend |",
          "|---|---:|---|---|---|---|"]
    for r in rows:
        tr = " / ".join("%.0f" % r["trend_%d" % h] for h in HORIZONS)
        ac = " / ".join(("%.0f" % r["actual_%d" % h]) if r["actual_%d" % h] is not None else "-" for h in HORIZONS)
        md.append("| %s | %.0f | %s | %s | %s | %s |" % (fmt(r["decision_date"]), r["depth_now"], r["status_now"], tr, ac, r["trend_warning"]))
    md += ["", "## Первые срабатывания (демо-судно)\n",
           "| Событие | Факт | Первое предупреждение Trend | Заблаговременность |", "|---|---|---|---|",
           "| Ограничение загрузки (меньше 40 т) | %s | %s | %s |" % (fmt(act_restr) if act_restr else "-", fmt(warn["restr"]) if warn["restr"] else "нет",
                                                                 ("%d сут." % lead(warn["restr"], act_restr)) if lead(warn["restr"], act_restr) is not None else "-"),
           "| Закрытие плеча | %s | %s | %s |" % (fmt(act_close) if act_close else "-", fmt(warn["close"]) if warn["close"] else "нет",
                                                  ("%d сут." % lead(warn["close"], act_close)) if lead(warn["close"], act_close) is not None else "-"),
           "", "## Ошибка прогноза глубины коридора (факт минус прогноз), см\n",
           "| Метод | Горизонт | n | MAE | Смещение |", "|---|---:|---:|---:|---:|"]
    for m in ("persistence", "trend"):
        for h in HORIZONS:
            s_ = stats.get("%s_h%d" % (m, h))
            if s_:
                md.append("| %s | %d сут. | %d | %.1f | %+.1f |" % (m, h, s_["n"], s_["mae_cm"], s_["bias_cm"]))
    md += ["", "## Как читать и что нельзя утверждать\n",
           "- Это иллюстрация на 16 бюллетенях лимитирующей глубины двух плеч, не валидация модели и не оценка ложных тревог.",
           "- Persistence по построению не предупреждает заранее; заблаговременность относится только к Trend.",
           "- Метрики не сравнимы с MAE прогноза уровня РЕЧ-22 и архива ГМВО из других отчётов.",
           "- Демо-судно d(q)=100+1.5q и запас 10 см - допущения; рекомендации MILP здесь не считаются.",
           "- Дата доступности = дата бюллетеня; часовой пояс публикации в источнике не указан.",
           "- Внешний прогноз 21.09 (4 суток) и срез 22.09 (3 суток) - другие определения заблаговременности."]
    with open(os.path.join(a.out, "rolling_replay.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(md) + "\n")

    print("")
    print("Rolling replay: решения %s - %s, запас %g см (демо-судно, синтетика)" % (fmt(rows[0]["decision_date"]), fmt(rows[-1]["decision_date"]), ukc))
    print("-" * 88)
    print("%-6s %7s %-10s %-20s %-20s %s" % ("день", "глуб.", "загрузка", "Trend +1/+2/+3", "Факт +1/+2/+3", "предупреждение"))
    for r in rows:
        tr = "/".join("%.0f" % r["trend_%d" % h] for h in HORIZONS)
        ac = "/".join(("%.0f" % r["actual_%d" % h]) if r["actual_%d" % h] is not None else "-" for h in HORIZONS)
        print("%-6s %7.0f %-10s %-20s %-20s %s" % (fmt(r["decision_date"]), r["depth_now"], r["status_now"], tr, ac, r["trend_warning"]))
    print("-" * 88)
    print("Факт: ограничение загрузки %s, закрытие %s" % (fmt(act_restr) if act_restr else "-", fmt(act_close) if act_close else "-"))
    print("Trend: первое предупреждение об ограничении %s (заблаговременность %s), о закрытии %s (%s)" % (
        fmt(warn["restr"]) if warn["restr"] else "нет", lead(warn["restr"], act_restr),
        fmt(warn["close"]) if warn["close"] else "нет", lead(warn["close"], act_close)))
    for m in ("persistence", "trend"):
        print("MAE %-11s " % m + "  ".join("+%dс: %.1f см (n=%d)" % (h, stats["%s_h%d" % (m, h)]["mae_cm"], stats["%s_h%d" % (m, h)]["n"]) for h in HORIZONS if "%s_h%d" % (m, h) in stats))
    print("")
    print("Готово. Файлы в %s/ :" % a.out)
    for name in ("rolling_replay.md", "rolling_replay.csv", "rolling_replay.svg", "rolling_replay_summary.json"):
        print("  " + name)
    print("OK")


if __name__ == "__main__":
    main()
