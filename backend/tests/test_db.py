"""Round trip through Postgres. Skipped when the database container is not running."""

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from twin.datagen import make_dataset
from twin.db import engine
from twin.db import models as m
from twin.db.store import load_master, save_run
from twin.layout import Layout
from twin.sim.hub import run_hub

pytestmark = pytest.mark.db


@pytest.fixture(scope="module")
def eng():  # type: ignore[no-untyped-def]
    e = engine()
    try:
        with e.connect() as c:
            c.execute(text("select 1 from sim_run limit 1"))
    except OperationalError:
        pytest.skip("Postgres is not running (docker compose up -d db)")
    return e


def test_run_and_kpis_are_stored(eng, layout: Layout) -> None:  # type: ignore[no-untyped-def]
    with Session(eng) as s:
        if s.get(m.Warehouse, layout.warehouse_id) is None:  # fresh database, e.g. in CI
            load_master(eng, layout, make_dataset(1, layout))
    result = run_hub(layout, make_dataset(2, layout))
    rid = save_run(eng, layout, result, wall_ms=1.0, label="pytest")
    try:
        with Session(eng) as s:
            run = s.get(m.SimRun, rid)
            assert run is not None and run.final == pytest.approx(result.final)
            n = s.scalar(
                select(m.KpiSample.t_s)
                .where(m.KpiSample.run_id == rid)
                .order_by(m.KpiSample.t_s.desc())
            )
            assert n == result.samples[-1].t_s
            outcomes = s.scalars(select(m.OrderOutcome).where(m.OrderOutcome.run_id == rid)).all()
            assert len(outcomes) == len(result.orders)
    finally:
        with Session(eng) as s, s.begin():
            s.execute(m.SimRun.__table__.delete().where(m.SimRun.id == rid))
