"""Transparent limit/offset paging over WAHA listing routes.

WAHA accepts any limit, but this tool caps a single request at 1000 items
(allowlist). Larger --limit values and --all-pages are served by sequential
requests of at most `page_size` items, paced by the client like any other
request. Items are de-duplicated by id across pages.

`--limit N` keeps its single-request meaning: N rows are scanned from --offset,
so a paged result equals what one request with limit=N would return. For
message listings WAHA drops reactions/poll votes/protocol messages *after*
applying the limit, so a short page there doesn't mean the end; paging stops
at the first empty page instead.
"""

MAX_PAGE_SIZE = 1000
MAX_TOTAL = 1_000_000


class PagingError(Exception):
    pass


def needs_paging(limit, all_pages, page_size):
    return bool(all_pages) or limit > page_size


def fetch(client, segments, query, *, limit=None, offset=None, all_pages=False, page_size=MAX_PAGE_SIZE,
          short_page_ends=True, key=None):
    """GET a listing, paging when needed. Returns (data, stats); stats is None for a single request.

    `query` should already hold "limit" and "offset" keys (None is fine) so the
    parameter order on the wire stays stable.
    """
    page_size = max(1, min(int(page_size), MAX_PAGE_SIZE))
    if not needs_paging(limit, all_pages, page_size):
        return client.get_json(segments, {**query, "limit": limit, "offset": offset}), None

    key = key or (lambda item: item.get("id") if isinstance(item, dict) else None)
    start = offset or 0
    items, seen = [], set()
    stats = {"pages": 0, "pageSize": page_size, "items": 0, "duplicates": 0, "end": None}
    scanned = 0
    while all_pages or scanned < limit:
        want = page_size if all_pages else min(page_size, limit - scanned)
        page = client.get_json(segments, {**query, "limit": want, "offset": start + scanned})
        stats["pages"] += 1
        scanned += want
        if not isinstance(page, list):
            raise PagingError("WAHA returned a non-list page")
        added = 0
        for item in page:
            k = key(item)
            if k is not None:
                if k in seen:
                    stats["duplicates"] += 1
                    continue
                seen.add(k)
            items.append(item)
            added += 1
        if not page:
            stats["end"] = "empty page"
            break
        if short_page_ends and len(page) < want:
            stats["end"] = "short page"
            break
        if added == 0:  # the server ignored the offset; don't loop forever
            stats["end"] = "page repeated earlier items"
            break
    else:
        stats["end"] = "limit reached"
    stats["items"] = len(items)
    return items, stats
