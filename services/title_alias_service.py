"""Other names the library already stores for a title, used to search each site in its own language."""
from __future__ import annotations

import db
from services import ownership_service
from sources.registry import fold_key

MAX_ALIASES = 4
MAX_ALIAS_LEN = 100


def stored_aliases(query: str, owner_user_id: int | None = None, exact: bool = False) -> list:
    """Names (original and English) of titles in the library or the known-titles list that match `query`,
    without the query itself. A private title's names are used only for people who may see it. `exact`: only
    a title called `query`, not a sequel or spin-off with `query` in its name."""
    qkey = fold_key(query)
    if len(qkey) < 2:
        return []
    visible_to = ownership_service.visible_to_filter(
        None if owner_user_id is None else {"user_id": owner_user_id})
    try:
        titles = [(d.get("title_zh"), d.get("title_en")) for d in db.list_dramas(search=query, visible_to=visible_to)]
        titles += [(k.get("title_original"), k.get("title_en")) for k in db.list_known_titles(search=query)]
    except Exception:     # a lookup that fails must not stop the search itself
        return []
    if exact:
        titles = [t for t in titles if qkey in {fold_key(n or "") for n in t}]
    seen, out = {qkey}, []
    for n in (n for t in titles for n in t):
        n = (n or "").strip()
        key = fold_key(n)
        if not n or len(n) > MAX_ALIAS_LEN or key in seen:
            continue
        seen.add(key)
        out.append(n)
        if len(out) >= MAX_ALIASES:
            break
    return out
