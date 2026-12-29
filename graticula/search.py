"""Finding what the user may open on a server, by words, place, kind and owner."""

from __future__ import annotations

import re

from .portal import SERVICE_TYPES, Portal

ALL, MINE, GROUPS, ORGANIZATION = "all", "mine", "groups", "organization"
PLACES = (("My Content", MINE), ("My Groups", GROUPS), ("Organization", ORGANIZATION), ("Everything", ALL))
KINDS = (("Feature layers", "Feature Service"), ("Map images", "Map Service"), ("Imagery", "Image Service"), ("Vector tiles", "Vector Tile Service"))
SORTS = (("Best match", "relevance", "desc"), ("Title", "title", "asc"), ("Last changed", "modified", "desc"), ("Most viewed", "numviews", "desc"))
SEEN = {"private": "Only the owner", "shared": "Groups", "org": "The organization", "public": "Everyone"}
#: What makes the words a query rather than words.
LANGUAGE = re.compile(r"\b(AND|OR|NOT)\b|\b(title|owner|tags|type|group|access|orgid|id|snippet|description|created|modified):\S")
#: How many come at once.
PAGE = 50


def terms(words: str) -> str:
    """What a person typed as the server's query.

    A query in the search language (owner:x, a OR b) goes as it is. In plain words, i, İ and ı are each looked for as the
    others: the server compares letters without a language, and to it İstanbul and istanbul are two words.
    """
    words = words.strip()
    if LANGUAGE.search(words) and words.count('"') % 2 == 0 and words.count("(") == words.count(")"):
        return f"({words})"
    words = words.replace(":", " ").replace("/", " ")
    out = []
    for word in re.findall(r'-?"[^"]+"|[^\s"()]+', words):
        minus, word = ("-", word[1:]) if word.startswith("-") else ("", word)
        if not word.strip('"*-'):
            continue
        turkish = word.replace("İ", "i").replace("I", "ı")
        ways = list(dict.fromkeys((word, turkish.replace("ı", "i"), turkish, re.sub(r"\bi", "İ", turkish), turkish.replace("i", "İ"))))
        out.append(minus + (f"({' OR '.join(ways)})" if len(ways) > 1 else word))
    return " ".join(out)


def query(words: str, place: str, kind: str, owner: str, user: str, groups: list[str], organization: str) -> str:
    kinds = [kind] if kind else SERVICE_TYPES
    parts = ["(" + " OR ".join(f'type:"{k}"' for k in kinds) + ")", terms(words)]
    if place == MINE:
        parts.append(f'owner:"{user}"')
    elif place == GROUPS:
        parts.append("(" + " OR ".join(f'group:"{g}"' for g in groups) + ")")
    elif place == ORGANIZATION:
        parts.append(f'orgid:"{organization}"')
    owner = owner.strip().replace('"', "")
    if owner and place != MINE:
        parts.append(f"owner:{owner}*" if re.fullmatch(r"[\w.\-]+", owner) else f'owner:"{owner}"')
    return " ".join(p for p in parts if p)


def find(portal: Portal, words: str, place: str, kind: str, owner: str, sort: int, start: int) -> dict:
    """One page of what matches: {"results", "total", "nextStart"}."""
    me = portal.ask("/sharing/rest/community/self") if place in (GROUPS, ORGANIZATION) else {}
    groups = [g["id"] for g in me.get("groups") or []]
    if place == GROUPS and not groups:
        return {"results": [], "total": 0, "nextStart": -1}
    _name, field, order = SORTS[sort]
    if field == "relevance" and not words.strip():
        field, order = "title", "asc"  # nothing to match best
    return portal.ask("/sharing/rest/search", {
        "q": query(words, place, kind, owner, portal.user, groups, me.get("orgId") or ""),
        "sortField": field, "sortOrder": order, "start": start, "num": PAGE})


def ordered(items: list[dict], sort: int) -> list[dict]:
    """A whole listing in the order that a search would have given it."""
    field = SORTS[sort][1]
    if field in ("modified", "numviews"):
        return sorted(items, key=lambda i: -int(i.get("numViews" if field == "numviews" else field) or 0))
    return sorted(items, key=lambda i: (i.get("title") or "").casefold())
