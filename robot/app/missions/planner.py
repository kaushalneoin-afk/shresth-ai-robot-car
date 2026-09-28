"""Mission planner: structured intent -> mission plan (future NAV execution)."""

from __future__ import annotations

from dataclasses import dataclass, field

from app.ai.intent import UserIntent

SUPPORTED_MISSIONS = (
    "patrol",
    "security",
    "follow-me",
    "row-inventory",
    "search",
    "return-to-dock",
)


class UnsupportedMissionError(ValueError):
    pass


@dataclass
class MissionPlan:
    mission: str
    params: dict = field(default_factory=dict)
    waypoints: list = field(default_factory=list)
    retries_allowed: int = 1
    strategy: str = "unknown"
    source_text: str = ""

    def summary(self) -> dict:
        return {
            "mission": self.mission,
            "params": self.params,
            "waypoints": self.waypoints,
            "retries_allowed": self.retries_allowed,
            "strategy": self.strategy,
        }


class MissionPlanner:
    """Pure mapping; execution, retry and self-verification are runtime layers."""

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
            "search": dict(strategy="grid-search", retries_allowed=3),
            "return-to-dock": (
                dict(strategy="waypoint-reverse", waypoints=["dock"], retries_allowed=1)
            ),
        }
        entry = templates[action]
        return MissionPlan(
            mission=action,
            params=intent.params,
            waypoints=entry["waypoints"],
            retries_allowed=entry["retries_allowed"],
            strategy=entry["strategy"],
            source_text=intent.text,
        )
