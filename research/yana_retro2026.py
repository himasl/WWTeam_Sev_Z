"""Public Yana observations and explicitly synthetic replay around September 2026."""

import csv
from dataclasses import replace
from datetime import date, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from time import perf_counter

from zavoz.corridor import evidence, load
from zavoz.domain import InvalidInput
from zavoz.forecast import Level, backtest, brier, forecast, ice_window, transport_condition
from zavoz.pilot import build_problem, dumps, explain_changes
from zavoz.planning import report

ROOT = Path("data/yana")
THRESHOLD_CM = 450
SOURCE_GATE = "https://www.albvvp.ru/press-center/news/novosti-organizatsii/itogi-arkticheskoy-navigatsii-2026-goda-zakrytie-sudokhodnoy-obstanovki-na-rekakh-yana-i-indigirka/"
RESTRICTION = date(2026, 9, 25)
END = date(2026, 9, 30)
AUTHORITY_REPORT_PUBLISHED = date(2026, 10, 19)
WARNING_DATE = date(2026, 9, 21)
WARNING_URL = "https://www.albvvp.ru/activity/sudovoditelyam/detail.php?code=rech-22-sever-21-09-2026&section=north-bulletin"
RESTRICTION_NOTICE = "https://www.albvvp.ru/activity/sudovoditelyam/download.php?element_id=2001&file_id=1745"
ICE_BULLETIN = "https://14.mchs.gov.ru/deyatelnost/press-centr/operativnaya-informaciya/5830294"


def read_archive(path):
    with path.open(encoding="utf-8", newline="") as stream:
        output = []
        for row in csv.DictReader(stream):
            if row["unit"] != "cm":
                raise InvalidInput("historical hydro threshold requires centimetres")
            output.append(Level(row["station"], date.fromisoformat(row["observation_date"]),
                date.fromisoformat(row["published_date"]), float(row["level_raw"]),
                row["unit"], row["source_url"]))
        return output


def replay_data(source, hydro_sha, *, before_action, receipt_delay_days=0):
    # All operational records here are a counterfactual, not a reconstruction of actual voyages.
    anchor = datetime.fromisoformat("2026-09-21T00:00:00+10:00")
    if type(receipt_delay_days) is not int or not 0 <= receipt_delay_days <= 3 or (
            receipt_delay_days and not before_action):
        raise InvalidInput("unsupported historical receipt delay")
    cut = 1+receipt_delay_days if before_action else 5
    selected = "early" if before_action else "late"
    as_of = anchor+timedelta(days=cut)
    synthetic = {"source": "fixture-v1", "status": "SYNTHETIC",
                 "observed": anchor.date().isoformat()}

    def shift(value):
        return (anchor+(datetime.fromisoformat(value)-source.anchor)).isoformat()

    lot = source.schedule["lot"] | {
        "ready": shift(source.schedule["lot"]["ready"]),
        "provenance": synthetic, "published_at": anchor.isoformat(),
    }
    slots = tuple(replace(slot, evidence=evidence(synthetic, source.sources),
                          published_at=anchor, season_end_tick=3*9+2,
                          book=3*5 if slot.id.startswith("late-") else slot.book,
                          depart=3*5+1 if slot.id == "regular-lower" else slot.depart)
                  for slot in source.slots)
    original = next(row for row in source.scenarios["cases"] if row["id"] == selected)
    raw = original["branches"][0]
    # The affected regular craft and reserve authorization are a synthetic case definition.
    # The October official report is never exposed to this pre-event decision.
    conditional_warning = transport_condition(
        issued=WARNING_DATE if before_action else RESTRICTION,
        as_of=as_of.date(), official="forecast" if before_action else "closed",
    )
    condition = ("closed" if conditional_warning.status in ("forecast","closed")
                 else "unknown")
    updated = original | {
        "as_of": as_of.isoformat(), "reveal": as_of.isoformat(), "assumptions": synthetic,
        "locks": {} if before_action else {"demo-diesel:regular-lower": 18},
        "branches": [raw | {"id": "assumed_constraint", "signal": "assumed_constraint",
                           "conditions": {"regular-upper": {"status": condition}},
                           "probability_provenance": synthetic}]}
    original_stock = source.stocks["early"]
    stock = tuple(row | dict(at=3*cut, timestamp=as_of.isoformat(),
                        stock_t=row["stock_t"]-(cut-1)*row["rate_t_per_day"],
                        observed=anchor.date().isoformat()) for row in original_stock)
    label = f"{selected}-delay-{receipt_delay_days}" if receipt_delay_days else selected
    key = sha256(f"{source.digest}:{hydro_sha}:{label}:retro-v1".encode()).hexdigest()
    return replace(source, anchor=anchor, slots=slots, stocks={selected: stock},
                   schedule=source.schedule | {"lot": lot, "version": "yana-retro2026-v1"},
                   scenarios=source.scenarios | {"cases": [updated]}, digest=key), selected


def make_report(root=ROOT):
    began = perf_counter()
    path = root/"raw/hydro_archive.csv"
    observations = read_archive(path)
    sha = sha256(path.read_bytes()).hexdigest()
    gauge = tuple(x for x in observations if x.station == "Усть-Куйга")
    threshold_record = next(x for x in sorted(gauge,key=lambda x:x.published)
                            if x.published <= RESTRICTION and x.value < THRESHOLD_CM)
    alerts = {}
    for meth in ("persistence", "local_drift", "ridge_ar"):
        opportunities = []
        for origin in sorted({x.published for x in gauge if x.published < RESTRICTION}):
            for lead in (1, 2, 3):
                if origin+timedelta(days=lead) > RESTRICTION:
                    continue
                f = forecast(gauge, origin, lead)
                prediction = f["forecasts"].get(meth)
                if f["status"] == "forecast" and prediction is not None and prediction < THRESHOLD_CM:
                    opportunities.append({"available_eod": origin.isoformat(),
                        "valid_for": f["target"], "value_cm": prediction,
                        "calendar_days_before_restriction": (RESTRICTION-origin).days})
        alerts[meth] = min(opportunities, key=lambda x:x["available_eod"], default=None)
    dataset = load(root)
    evaluations = {}
    for scenario, early in (("after_public_forecast",True), ("after_published_restriction",False)):
        snapshot, mode = replay_data(dataset, sha, before_action=early)
        problem, provenance = build_problem(snapshot, mode)
        result = report(problem, time_limit=2)
        explain_changes(problem, result)
        evaluations[scenario] = {"as_of":provenance["as_of"],
            "status":result["solution"]["status"], "window":result["decision_window"],
            "range_proof":"conditional on synthetic transport and demand assumptions",
            "knowledge_source":WARNING_URL if early else RESTRICTION_NOTICE,
            "knowledge_type":"dated public forecast used for a stress branch" if early
                             else "dated published restriction, simulated vessel selection",
            "modelled_plan":result["original"],"changes":result["changes"],
            "modelled_fixed": {k:result["comparisons"]["fixed"][k]
                               for k in ("shortage","cost","probability")},
            "counterfactual": {k:result["solution"]["evaluation"][k]
                               for k in ("shortage","cost","probability")},
            "project_risk_by_recipient":result["recommended_risk"],
            "gate_is_official_permission":False}
    return {
       "schema":"zavoz.yana-retro2026.v1","hydro_archive_sha256":sha,
       "public_facts":{"restriction_effective":RESTRICTION.isoformat(),
          "navigation_marks_removed":END.isoformat(),"authority_report_published":
              AUTHORITY_REPORT_PUBLISHED.isoformat(),"source":SOURCE_GATE,
          "threshold_reference_cm":THRESHOLD_CM,
          "public_hydrological_forecast":{"published_date":WARNING_DATE.isoformat(),
             "time_as_listed":"12:14:56","timezone_recorded":False,
             "window":"2026-09-21/2026-09-30","minimum_gauge_ust_kuiga_cm":430,
             "minimum_depth_ust_kuiga_severny_cm":130,
             "calendar_days_before_restriction":(RESTRICTION-WARNING_DATE).days,
             "source":WARNING_URL},
          "same_day_restriction_notice":{"published_date":RESTRICTION.isoformat(),
             "time_as_listed":"12:54:24","source":RESTRICTION_NOTICE},
          "earliest_observed_below_threshold":{"published_date":threshold_record.published.isoformat(),
              "value_cm":threshold_record.value,"source":threshold_record.source,
              "calendar_days_before_restriction":(RESTRICTION-threshold_record.published).days},
          "prior_ice_warning":{"issued":"2026-09-22","period":"2026-10-01/2026-10-04",
                               "event":"drifting ice forecast, Saydy–Ust-Kuyga", "source":ICE_BULLETIN},
          "voyage_dispatch_stock_tariff_log_available":False},
       "official_forecast_window_check": {
           station: {"published_daily_n":len(values), "forecast_minimum_cm":predicted,
                     "observed_daily_minimum_cm":min(values),
                     "forecast_minus_daily_minimum_cm":predicted-min(values)}
           for station, predicted in (("Усть-Куйга",430),("Нижнеянск",75))
           if (values := [r.value for r in observations if r.station==station
                         and WARNING_DATE <= r.observed <= END])
       },
       "chronological_quality":{
          station:{str(h):backtest(tuple(x for x in observations if x.station==station),
                                   horizon=h) for h in (1,2,3)}
          for station in sorted({r.station for r in observations})},
       "first_gauge_threshold_forecast_before_restriction":alerts,
       "ice_climatology":{event:ice_window([],station="Усть-Куйга",event=event,
           season=2026,as_of=date(2026,9,23)) for event in ("freeze_up","breakup")},
       "forecast_risk_calibration":brier(()),
       "modelled_replay":evaluations,
       "limits":["gauge trigger estimates a gauge threshold, not navigable depth or clearance",
          "October source is retrospective truth only, not a September forecast input",
          "replay prices, stocks, reserves and draft compatibility are synthetic and conditional",
          "reported delivery totals cannot substitute for a completed voyage ledger"],
       "seconds":perf_counter()-began}


def main():
    report_data=make_report()
    out=Path("research/results_stage3")
    out.mkdir(parents=True,exist_ok=True)
    (out/"retro2026.json").write_text(dumps(report_data)+"\n",encoding="utf-8")
    only_forecast = {key: report_data[key] for key in ("hydro_archive_sha256",
        "chronological_quality", "first_gauge_threshold_forecast_before_restriction",
        "official_forecast_window_check", "ice_climatology", "forecast_risk_calibration")}
    (out/"forecast2026.json").write_text(
        dumps({"schema":"zavoz.data-forecast-evaluation.v1", **only_forecast})+"\n",
        encoding="utf-8")
    print(dumps({"gauge_signal":report_data["public_facts"]["earliest_observed_below_threshold"],
                 "alerts":report_data["first_gauge_threshold_forecast_before_restriction"],
                 "replay":{k:x["counterfactual"]
                           for k,x in report_data["modelled_replay"].items()}}))


if __name__=="__main__":
    main()
