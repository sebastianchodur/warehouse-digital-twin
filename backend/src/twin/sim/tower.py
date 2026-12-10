"""One simulated day of the whole control tower: hub and network on one clock."""

from dataclasses import dataclass
from typing import Any

from twin.domain import Dataset, DeliveryStop
from twin.layout import Layout
from twin.network import Network
from twin.opt.tours import plan_tours
from twin.sim.hub import HubResult, HubSim
from twin.sim.network import NetworkResult, NetworkSim, Planner


@dataclass
class DayResult:
    hub: HubResult
    network: NetworkResult


class TowerSim:
    def __init__(
        self,
        layout: Layout,
        network: Network,
        data: Dataset,
        deliveries: list[DeliveryStop],
        *,
        planner: Planner = plan_tours,
        **hub_kwargs: Any,
    ) -> None:
        self.hub = HubSim(layout, data, **hub_kwargs)
        self.net = NetworkSim(network, self.hub, deliveries, planner=planner)
        self.env = self.hub.env

    def run(self) -> DayResult:
        self.hub.start()
        self.net.start()
        done = self.env.all_of([self.hub.done, self.net.tours_done])
        self.env.run(until=self.env.any_of([done, self.hub.sampler]))
        # Let linehaul trucks finish their last trip home, within the horizon.
        self.env.run(until=max(self.env.now, min(self.hub.horizon, self._last_return())))
        return DayResult(self.hub.finish(), self.net.result())

    def _last_return(self) -> float:
        ends = [v.leg[3] for v in self.net.vehicles.values() if v.leg is not None]
        return max(ends, default=self.env.now) + self.net.net.fleet.linehaul_unload_s + 1


def run_day(
    layout: Layout, network: Network, data: Dataset, deliveries: list[DeliveryStop], **kwargs: Any
) -> DayResult:
    return TowerSim(layout, network, data, deliveries, **kwargs).run()
