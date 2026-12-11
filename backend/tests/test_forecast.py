"""Forecasts and what-if scenarios use only what the dispatcher knows at the time."""

from twin.domain import DisruptionKind
from twin.live import LiveTower, clock
from twin.scenarios import build, run_scenario

SEED = 15  # demo day: late truck announced 11:30, forklift breakdown 11:57
H = 3600  # the simulated day starts at 06:00 (t = 0)
AT_1130 = 5.5 * H + 60  # just after the late truck was announced


def _disruptions(live: LiveTower) -> dict[DisruptionKind, float]:
    return {d.kind: d.at_s for d in live.sim.hub.data.disruptions}


def test_forecast_hides_the_breakdown_nobody_knows_about_yet() -> None:
    live = LiveTower(seed=SEED, start_s=AT_1130)
    known = _disruptions(live)
    assert clock(known[DisruptionKind.FORKLIFT_BREAKDOWN]) == "11:57"
    spec = live.forecast()
    assert spec.known_at == known[DisruptionKind.LATE_TRUCK]
    kinds = [d.kind for d in build(spec).hub.data.disruptions]
    assert kinds == [DisruptionKind.LATE_TRUCK]  # the late truck is known, the breakdown not


def test_forecast_hides_a_late_truck_before_its_announcement() -> None:
    live = LiveTower(seed=SEED, start_s=4 * H)
    spec = live.forecast()
    data = build(spec).hub.data
    assert data.disruptions == ()
    late = next(d for d in live.sim.hub.data.disruptions if d.kind is DisruptionKind.LATE_TRUCK)
    appt = next(a for a in data.appointments if a.id == late.target_id)
    # the plan with the usual few minutes of variation, not the 169-minute delay
    assert appt.arrival_s - appt.planned_arrival_s < late.duration_s / 10


def test_forecast_agrees_with_the_live_day_up_to_now() -> None:
    live = LiveTower(seed=SEED, start_s=AT_1130)
    sim = build(live.forecast())
    sim.run_until(live.now)
    assert sim.hub.sample().values == live.sim.hub.sample().values


def test_forecast_is_the_full_day_once_everything_is_known() -> None:
    live = LiveTower(seed=SEED, start_s=7 * H)
    assert live.forecast() == live.spec
    assert live.forecast().id == live.spec.id


def test_forecast_spec_is_stable_while_the_clock_runs() -> None:
    a = LiveTower(seed=SEED, start_s=AT_1130).forecast()
    b = LiveTower(seed=SEED, start_s=AT_1130 + 600).forecast()
    assert a.id == b.id  # cached views are reused between announcements


def test_forecast_does_not_see_the_breakdown_in_its_numbers() -> None:
    live = LiveTower(seed=SEED, start_s=AT_1130)
    honest = run_scenario(live.forecast()).kpis
    hindsight = run_scenario(live.spec).kpis
    assert honest != hindsight
