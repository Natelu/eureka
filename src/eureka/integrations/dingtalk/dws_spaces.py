"""Read-only DWS space discovery and scoped directory listing under a verified grant."""
from dataclasses import dataclass

from eureka.integrations.dingtalk.dws_docs import (
    DOC_PAGE_BUDGET, DwsDocSearchResult, _parse_doc_item_row, _valid_node_id, list_doc_nodes_dws_mcp,
)
from eureka.integrations.dingtalk.dws_mcp import SERVER_DRIVE, SERVER_WIKI

SPACE_LABELS = {
    "orgSpace": "团队文件", "mySpace": "钉盘我的文件",
    "myWikiSpace": "我的文档", "orgWikiSpace": "组织知识库",
}
DRIVE_TYPES = {"orgSpace", "mySpace"}


@dataclass(frozen=True, repr=False)
class Space:
    kind: str
    key: str
    name: str
    root: str | None = None


def validate_space(kind, name, recent_mode):
    if kind is None and name is None:
        return
    if not isinstance(kind, str) or kind not in SPACE_LABELS or recent_mode is not None:
        raise ValueError("invalid document space")
    if name is not None and (not isinstance(name, str) or not name.strip() or len(name) > 128
                             or not name.isprintable()):
        raise ValueError("invalid document space name")


def _field(row, *keys):
    for key in keys:
        value = row.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _pages(client, token, current, server, tool, args, collections):
    """Never accept a partial page as evidence of a unique space or folder."""
    drive = server == SERVER_DRIVE
    cursor_key = "nextToken" if drive else "pageToken"
    seen, rows = set(), []
    for page in range(DOC_PAGE_BUDGET):
        if not current():
            return "denied", []
        status, parts = client.call_tool(server, tool, dict(args), token, request_id=2 + page)
        if not current() or status == "denied":
            return "denied", []
        if status != "ok":
            return "unavailable", []
        found = [(part, part[k]) for part in parts or () for k in collections if isinstance(part.get(k), list)]
        if len(found) != 1:
            return "unavailable", []
        body, batch = found[0]
        if len(batch) > 50 or not all(isinstance(row, dict) for row in batch):
            return "unavailable", []
        rows.extend(batch)
        cursor = _field(body, "nextToken", "nextPageToken", "nextCursor")
        if not cursor and body.get("hasMore", False) is False:
            return "ok", rows
        if not cursor or cursor in seen or not batch:
            break
        seen.add(cursor)
        args[cursor_key] = cursor
    return "partial", rows


def discover_spaces(client, token, current, kind):
    validate_space(kind, None, None)
    drive = kind in DRIVE_TYPES
    if drive:
        status, rows = _pages(client, token, current, SERVER_DRIVE, "list_spaces",
                              {"spaceType": kind, "maxResults": 50}, ("items", "spaces"))
    else:
        status, rows = _pages(client, token, current, SERVER_WIKI, "list_wikiSpaces",
                              {"wikiSpaceType": kind, "pageSize": 50}, ("wikiSpaces", "spaces"))
    if status != "ok":
        return status, ()
    spaces = {}
    for row in rows:
        if (any(row.get(key) not in (None, "", kind) for key in ("spaceType", "wikiSpaceType"))
                or (_field(row, "type") in SPACE_LABELS and row["type"].strip() != kind)):
            return "denied", ()
        identifier = row.get("spaceId" if drive else "workspaceId")
        if drive and type(identifier) is int:
            identifier = str(identifier)
        key = _valid_node_id(identifier)
        if not key or (drive and not key.isdecimal()):
            return "unavailable", ()
        name = _field(row, "name", "spaceName", "workspaceName")
        if len(name) > 128 or (name and not name.isprintable()):
            return "unavailable", ()
        root = _valid_node_id(row.get("rootFolderId")) if drive else None
        space = Space(kind, key, name, root)
        if key in spaces and spaces[key] != space:
            return "unavailable", ()
        spaces[key] = space
    return "ok", tuple(spaces.values())


def list_children(space, folder_id, *, client, principal, settings, token, current):
    if space.kind not in DRIVE_TYPES:
        result = list_doc_nodes_dws_mcp(
            principal=principal, settings=settings, access_token=token, grant_is_current=current,
            workspace_id=space.key, folder_id=folder_id,
        )
        if any(item.workspace_id and item.workspace_id != space.key for item in result.items):
            return DwsDocSearchResult("denied")
        return result
    parent = folder_id or space.root
    args = {"spaceId": space.key, "maxResults": 50}
    if parent:
        args["parentId"] = parent
    status, rows = _pages(client, token, current, SERVER_DRIVE, "list_files", args,
                          ("items", "files", "dentries", "entries", "nodes", "list"))
    if status not in ("ok", "partial"):
        return DwsDocSearchResult(status)
    items = {}
    for row in rows:
        if (str(row.get("spaceId", space.key)) != space.key
                or (parent and row.get("parentId", parent) != parent)):
            return DwsDocSearchResult("denied")
        name = _field(row, "name", "fileName", "dentryName", "title")
        kind = _field(row, "type", "dentryType", "fileType", "nodeType").lower()
        ext = _field(row, "extension").lower()
        if not ext and "." in name:
            ext = name.rsplit(".", 1)[1].lower()
        item = _parse_doc_item_row({
            **row, "nodeId": _field(row, "fileId", "dentryUuid", "nodeId", "id"), "name": name,
            "nodeType": "folder" if kind == "folder" or ext == "folder" else "file", "extension": ext,
        })
        if not item or (item.node_id in items and items[item.node_id] != item):
            return DwsDocSearchResult("unavailable")
        items[item.node_id] = item
    return DwsDocSearchResult(status if items or status == "partial" else "no_match", items=tuple(items.values()))
