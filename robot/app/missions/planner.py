"""Mission planner: structured intent -> mission plan (and the route it drives)."""

from __future__ import annotations

from dataclasses import dataclass, field

from app.ai.intent import UserIntent
from app.config.models import NavigationConfig
from app.navigation.models import Waypoint

SUPPORTED_MISSIONS = (
    "patrol",
    "security",
    "follow-me",
    "row-inventory",
    "search",
    "return-to-dock",
)

# The missions whose job is to drive an ordered route. `search` and `follow-me`
# react to what the eye sees instead, so they are never given the patrol route.
ROUTE_MISSIONS = ("patrol", "security")

# A patrol is allowed to repeat its route, and a spoken number is trusted only
# inside this window: the same bound the AI agent's `start_patrol` tool already
# applies, so an order of "patrol 900 laps" cannot queue a day of driving.
MAX_LAPS = 10


class UnsupportedMissionError(ValueError):
    pass


# SIMULATED placeholder coordinates for mission waypoint labels. There is no
# real odometry/floorplan yet, so these are the *intended* robot-local metres
# and MUST be replaced with configured route maps once the Pi has odometry.
# They are not hardware truth (AGENTS.md).
WAYPOINT_COORDS: dict[str, tuple[float, float]] = {
    "w1": (1.0, 0.0),
    "w2": (2.0, 0.0),
    "w3": (3.0, 0.0),
    "row-a": (0.5, 0.0),
    "row-b": (0.5, 1.0),
    "dock": (0.0, 0.0),
}


def resolve_route(plan: MissionPlan) -> list[Waypoint]:
    """Map a mission plan's waypoint labels to navigation Waypoint objects.

    Unknown labels resolve to the origin so a plan can never silently target a
    non-existent destination far from the robot.
    """
    route: list[Waypoint] = []
    for label in plan.waypoints:
        x_m, y_m = WAYPOINT_COORDS.get(label, (0.0, 0.0))
        route.append(Waypoint(label=str(label), x_m=x_m, y_m=y_m))
    return route


@dataclass
class MissionPlan:
    mission: str
    params: dict = field(default_factory=dict)
    waypoints: list = field(default_factory=list)
    retries_allowed: int = 1
    strategy: str = "unknown"
    source_text: str = ""
    # The coordinates this mission will drive, or [] when it has none. The
    # runtime arms navigation from this field and nothing else, so what a plan
    # means to drive is decided here, by configuration, not at the motor.
    route: list[Waypoint] = field(default_factory=list)
    route_source: str = ""

    def summary(self) -> dict:
        return {
            "mission": self.mission,
            "params": self.params,
            "waypoints": self.waypoints,
            "route": [w.label for w in self.route],
            "route_source": self.route_source,
            "retries_allowed": self.retries_allowed,
            "strategy": self.strategy,
        }


class MissionPlanner:
    """Pure mapping; execution, retry and self-verification are runtime layers."""

    def __init__(self, nav: NavigationConfig | None = None) -> None:
        # The operator's route map. `None` is the test/legacy shape: a planner
        # built with no config still plans, it just has no real route to arm.
        self.nav = nav

    def plan(self, intent: UserIntent) -> MissionPlan:
        action = intent.action
        if action not in SUPPORTED_MISSIONS:
            raise UnsupportedMissionError(
                f"mission {action!r} not supported; supported: {list(SUPPORTED_MISSIONS)}"
            )
        templates = {
            "patrol": (
                dict(strategy="waypoint-loop", waypoints=["w1", "w2", "w3"], retries_allowed=1)
            ),
            "security": (
                dict(
                    strategy="patrol-with-vision",
                    waypoints=["w1", "w2", "w3"],
                    retries_allowed=2,
                )
            ),
            "follow-me": dict(strategy="track-and-approach", retries_allowed=3),
            "row-inventory": (
                dict(strategy="row-sweep", waypoints=["row-a", "row-b"], retries_allowed=2)
            ),
            "search": dict(
                strategy="object-search" if intent.params.get("goal_word") else "grid-search",
                waypoints=[],
                retries_allowed=3,
            ),
            "return-to-dock": (
                dict(strategy="waypoint-reverse", waypoints=["dock"], retries_allowed=1)
            ),
        }
        entry = templates[action]
        plan = MissionPlan(
            mission=action,
            params=intent.params,
            # `.get`, not `[...]`: `follow-me` has no waypoints, and a KeyError
            # here escaped `submit`'s `except ValueError`, so a spoken "follow
            # me" crashed the command path instead of being planned.
            waypoints=list(entry.get("waypoints", [])),
            retries_allowed=entry["retries_allowed"],
            strategy=entry["strategy"],
            source_text=intent.text,
        )
        plan.route = self.route_for(plan)
        if plan.route_source == "configured":
            # The plan's waypoint list is what status paths and mission records
            # quote, so it names the places the robot will really drive.
            plan.waypoints = [w.label for w in plan.route]
        return plan

    def route_for(self, plan: MissionPlan) -> list[Waypoint]:
        """The positions this plan will actually drive.

        `navigation.patrol_route` is the operator's own floor map, in metres
        measured from where the robot was put down, and it is used verbatim -
        repeated for the laps asked for. A route mission with no configured map
        keeps the placeholder label route so nothing about an existing plan
        changes, but it is labelled `simulated`, and the runtime arms only a
        `configured` route. That is the whole point of this method: what a
        patrol drives is configuration the operator wrote, never a coordinate
        the code invented (AGENTS.md rule 2).
        """
        points = list(self.nav.patrol_route) if self.nav is not None else []
        if plan.mission in ROUTE_MISSIONS and points:
            labels = [p.label or f"p{i + 1}" for i, p in enumerate(points)]
            route = [
                Waypoint(label=f"{label}#{lap}" if lap > 1 else label,
                         x_m=points[i].x_m, y_m=points[i].y_m, source="configured")
                for lap in range(1, self.laps(plan) + 1)
                for i, label in enumerate(labels)
            ]
            plan.route_source = "configured"
            return route
        route = resolve_route(plan)
        if route:
            plan.route_source = ("SIMULATED placeholder coordinates "
                                 "(app/missions/planner.WAYPOINT_COORDS)")
        return route

    def laps(self, plan: MissionPlan) -> int:
        """Repeat count for a route mission, clamped to `MAX_LAPS`.

        A spoken number wins over the configured default; anything that is not
        a number, or is out of the allowed window, falls back to the default
        rather than to a guess.
        """
        try:
            requested = int(plan.params.get("laps"))
        except (TypeError, ValueError):
            requested = self.nav.laps if self.nav is not None else 1
        return max(1, min(MAX_LAPS, requested or 1))
