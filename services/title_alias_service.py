"""Other names the library already stores for a title, used to search each site in its own language."""
from __future__ import annotations

import db
from services import ownership_service
from sources.registry import fold_key

MAX_ALIASES = 4
MAX_ALIAS_LEN = 100


def stored_aliases(query: str, owner_user_id: int | None = None) -> list:
    """Names (original and English) of titles in the library or the known-titles list that match `query`,
    without the query itself. A private title's names are used only for people who may see it."""
    qkey = fold_key(query)
    if len(qkey) < 2:
        return []
    visible_to = ownership_service.visible_to_filter(
        None if owner_user_id is None else {"user_id": owner_user_id})
    names = []
    try:
        for d in db.list_dramas(search=query, visible_to=visible_to):
            names += [d.get("title_zh"), d.get("title_en")]
        for k in db.list_known_titles(search=query):
            names += [k.get("title_original"), k.get("title_en")]
    except Exception:     # a lookup that fails must not stop the search itself
        return []
    seen, out = {qkey}, []
    for n in names:
        n = (n or "").strip()
        key = fold_key(n)
        if not n or len(n) > MAX_ALIAS_LEN or key in seen:
            continue
        seen.add(key)
        out.append(n)
        if len(out) >= MAX_ALIASES:
            break
    return out
