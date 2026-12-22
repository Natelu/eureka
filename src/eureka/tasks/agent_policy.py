"""Bind model-selected group names to trusted candidates without classifying user text."""


def resolve_verified_group(groups, query_name):
    """Never resolve a duplicate title by order. Opaque refs are local to this task."""
    query = (query_name or "").strip()
    if query in groups:
        return tuple(groups[query][:2])
    if "·" in query:
        head = query.split("·", 1)[0].strip()
        if head in groups:
            return tuple(groups[head][:2])
    matches = [row for row in groups.values() if not query or row[1].casefold() == query.casefold()]
    if len(matches) == 1:
        return tuple(matches[0][:2])
    return None, "" if matches else query
