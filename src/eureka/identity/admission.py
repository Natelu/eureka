"""Employee admission for capabilities within a trusted installation."""
import json
from collections.abc import Collection


def actor_admitted(actor: str, admitted: str | Collection[str] | None) -> bool:
    if isinstance(admitted, str):
        return actor == admitted
    return admitted is not None and actor in admitted


def calendar_read_admission(legacy_actor: str | None, actors_json: str | None) -> frozenset[str]:
    """Use the explicit roster when supplied, including an empty roster."""
    if actors_json is None:
        return frozenset((legacy_actor,)) if legacy_actor else frozenset()
    try:
        actors = json.loads(actors_json)
    except ValueError:
        raise ValueError("EUREKA_CALENDAR_READ_ACTORS must be a JSON list of staff IDs") from None
    if not isinstance(actors, list) or not all(
        isinstance(actor, str) and actor and not any(char.isspace() for char in actor)
        for actor in actors
    ):
        raise ValueError("EUREKA_CALENDAR_READ_ACTORS must be a JSON list of staff IDs")
    return frozenset(actors)
