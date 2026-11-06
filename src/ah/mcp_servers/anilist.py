"""AniList as an MCP server (stdio): anime, manga, their authors and staff, characters, what's airing; and with
your account (ANILIST_TOKEN): your profile, notifications, lists, recommendations from your list, progress updates.
AniList's GraphQL API (https://docs.anilist.co); ~90 requests a minute. The token comes from AniList's own
sign-in (README: AniList) and lives only in .env.
Built into ah-core's MCP hub (agent/mcp_hub.py BUILTIN); run alone with: python -m ah.mcp_servers.anilist
"""
from __future__ import annotations

import os
import re
import time
from collections import defaultdict

import aiohttp
from mcp.server.mcpserver import MCPServer

API = "https://graphql.anilist.co"
NO_ACCOUNT = ("Not connected to an AniList account. The user needs to create an API client on "
              "anilist.co/settings/developer and put the access token in .env as ANILIST_TOKEN (README: AniList).")


def token() -> str:
    t = os.environ.get("ANILIST_TOKEN", "")
    return "" if t.startswith("${") else t  # an unset ${ANILIST_TOKEN} from the hub's config
server = MCPServer("anilist", instructions="Anime and manga facts from AniList: titles, authors and staff, "
                                           "studios, characters, scores, airing schedule.")

MEDIA = """query ($q: String, $type: MediaType) {
  Page(perPage: 5) { media(search: $q, type: $type, sort: SEARCH_MATCH) {
    id siteUrl type format status episodes chapters volumes duration averageScore popularity genres source
    title { romaji english native } startDate { year month day } endDate { year month day } season seasonYear
    description(asHtml: false) studios(isMain: true) { nodes { name } }
    staff(sort: RELEVANCE, perPage: 8) { edges { role node { name { full native } } } }
    nextAiringEpisode { episode timeUntilAiring }
    relations { edges { relationType node { title { romaji } type format } } } } } }"""

STAFF = """query ($q: String) { Staff(search: $q) {
  siteUrl name { full native alternative } primaryOccupations gender age yearsActive homeTown
  dateOfBirth { year month day } description(asHtml: false)
  staffMedia(sort: POPULARITY_DESC, perPage: 12) { edges { staffRole node { title { romaji english } type format
    startDate { year } averageScore } } } } }"""

CHARACTER = """query ($q: String) { Character(search: $q) {
  siteUrl name { full native alternative } gender age description(asHtml: false)
  media(sort: POPULARITY_DESC, perPage: 6) { edges { characterRole voiceActors(language: JAPANESE) { name { full } }
    node { title { romaji english } type } } } } }"""


async def ask(query: str, auth: bool = False, **variables) -> dict:
    """auth: send the account token (required for Viewer, notifications and changes; optional otherwise)."""
    headers = {"Authorization": f"Bearer {token()}"} if auth and token() else {}
    async with aiohttp.ClientSession() as s, s.post(API, json={"query": query, "variables": variables},
                                                    headers=headers, timeout=aiohttp.ClientTimeout(total=15)) as r:
        body = await r.json(content_type=None)
    if r.status == 429:
        raise RuntimeError("AniList rate limit reached; try again in a minute.")
    if body.get("errors") and not body.get("data"):
        msg = "; ".join(e.get("message", "?") for e in body["errors"])
        raise RuntimeError(NO_ACCOUNT if "invalid token" in msg.lower() or "unauthorized" in msg.lower() else
                           "AniList: " + msg)
    return body.get("data") or {}


async def viewer() -> dict:
    if not token():
        raise RuntimeError(NO_ACCOUNT)
    return (await ask("query { Viewer { id name } }", auth=True))["Viewer"]


def clean(text: str | None, limit: int = 700) -> str:
    """AniList descriptions carry <br>, ~!spoilers!~ and markdown links."""
    t = re.sub(r"~!.*?!~", "[spoiler hidden]", text or "", flags=re.S)
    t = re.sub(r"<[^>]+>", " ", t)
    t = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", t)
    t = re.sub(r"__|\*\*", "", t)
    t = " ".join(t.split())
    return t[:limit] + ("…" if len(t) > limit else "")


def day(d: dict | None) -> str:
    d = d or {}
    return "-".join(str(d[k]) for k in ("year", "month", "day") if d.get(k)) or "?"


def title(t: dict) -> str:
    return t.get("english") or t.get("romaji") or t.get("native") or "?"


def media_text(m: dict) -> str:
    t = m["title"]
    kind = m["type"].lower() + ("" if m.get("format") in (None, m["type"]) else f" ({m['format'].replace('_', ' ')})")
    parts = [f"{title(t)} ({t.get('romaji')}; {t.get('native')}): {kind}, "
             f"{(m.get('status') or '').replace('_', ' ').lower()}",
             f"Dates: {day(m.get('startDate'))} to {day(m.get('endDate'))}"]
    size = [f"{m[k]} {k}" for k in ("episodes", "chapters", "volumes") if m.get(k)]
    if size:
        parts.append("Length: " + ", ".join(size))
    if m.get("averageScore"):
        parts.append(f"Score: {m['averageScore']}/100, popularity {m.get('popularity')}")
    if m.get("genres"):
        parts.append("Genres: " + ", ".join(m["genres"]))
    if m.get("source"):
        parts.append("Source: " + m["source"].replace("_", " ").lower())
    studios = [n["name"] for n in (m.get("studios") or {}).get("nodes", [])]
    if studios:
        parts.append("Studio: " + ", ".join(studios))
    staff = [f"{e['node']['name']['full']} ({e['role']})" for e in (m.get("staff") or {}).get("edges", [])]
    if staff:
        parts.append("Authors and staff: " + "; ".join(staff))
    if m.get("nextAiringEpisode"):
        n = m["nextAiringEpisode"]
        parts.append(f"Next episode: {n['episode']} in {n['timeUntilAiring'] // 3600} h")
    rel = [f"{e['relationType'].replace('_', ' ').lower()}: {e['node']['title']['romaji']} ({e['node']['format']})"
           for e in (m.get("relations") or {}).get("edges", [])][:6]
    if rel:
        parts.append("Related: " + "; ".join(rel))
    parts += [clean(m.get("description")), m["siteUrl"]]
    return "\n".join(p for p in parts if p)


@server.tool()
async def anilist_media(title_query: str, kind: str = "ANY") -> str:
    """Look up an anime or manga by title: format, status, dates, episodes or chapters, score, genres, studio,
    its authors and main staff with their roles, next episode, related works and a synopsis.
    kind: ANIME, MANGA or ANY."""
    kind = kind.upper()
    data = await ask(MEDIA, q=title_query, type=kind if kind in ("ANIME", "MANGA") else None)
    found = data.get("Page", {}).get("media") or []
    if not found:
        return f"Nothing on AniList matches {title_query!r}."
    others = "; ".join(f"{title(m['title'])} ({m['type'].lower()} {m.get('format') or ''})" for m in found[1:])
    return media_text(found[0]) + (f"\n\nOther matches: {others}" if others else "")


@server.tool()
async def anilist_staff(name: str) -> str:
    """Look up a person (a manga author, director, voice actor, composer...): occupations, dates, bio, and their
    best-known works with their role in each."""
    s = (await ask(STAFF, q=name)).get("Staff")
    if not s:
        return f"No AniList staff entry matches {name!r}."
    works = [f"{title(e['node']['title'])} ({e['node']['type'].lower()}, {(e['node'].get('startDate') or {}).get('year') or '?'}): "
             f"{e['staffRole']}" for e in s["staffMedia"]["edges"]]
    return "\n".join(p for p in [
        f"{s['name']['full']} ({s['name'].get('native') or ''})",
        "Occupations: " + ", ".join(s.get("primaryOccupations") or []) if s.get("primaryOccupations") else "",
        f"Born: {day(s.get('dateOfBirth'))}" + (f", {s['homeTown']}" if s.get("homeTown") else ""),
        f"Active since: {s['yearsActive'][0]}" if s.get("yearsActive") else "",
        clean(s.get("description")),
        "Works: " + "; ".join(works) if works else "",
        s["siteUrl"]] if p)


@server.tool()
async def anilist_character(name: str) -> str:
    """Look up a character: who they are, which anime and manga they appear in (and their role there), and their
    Japanese voice actor."""
    c = (await ask(CHARACTER, q=name)).get("Character")
    if not c:
        return f"No AniList character matches {name!r}."
    apps = []
    for e in c["media"]["edges"]:
        va = ", ".join(v["name"]["full"] for v in e.get("voiceActors") or [])
        apps.append(f"{title(e['node']['title'])} ({e['node']['type'].lower()}, {e['characterRole'].lower()})"
                    + (f", voiced by {va}" if va else ""))
    return "\n".join(p for p in [f"{c['name']['full']} ({c['name'].get('native') or ''})", clean(c.get("description")),
                                 "Appears in: " + "; ".join(apps) if apps else "", c["siteUrl"]] if p)


BROWSE = """query ($type: MediaType, $sort: [MediaSort], $genre: [String], $season: MediaSeason, $year: Int,
  $status: MediaStatus) { Page(perPage: 10) { media(type: $type, sort: $sort, genre_in: $genre, season: $season,
  seasonYear: $year, status: $status, isAdult: false) { type format averageScore popularity genres episodes
  chapters seasonYear title { romaji english } nextAiringEpisode { episode timeUntilAiring } siteUrl } } }"""


@server.tool()
async def anilist_browse(kind: str = "ANIME", sort: str = "TRENDING", genre: str = "", season: str = "",
                         year: int = 0, status: str = "") -> str:
    """Browse AniList: what's trending or popular, the best-rated, a season's lineup ("this season", "fall
    2026"), by genre. kind ANIME|MANGA; sort TRENDING|POPULAR|SCORE|NEWEST; season WINTER|SPRING|SUMMER|FALL;
    status RELEASING|FINISHED|NOT_YET_RELEASED."""
    sorts = {"TRENDING": "TRENDING_DESC", "POPULAR": "POPULARITY_DESC", "SCORE": "SCORE_DESC", "NEWEST": "START_DATE_DESC"}
    v = {"type": kind.upper(), "sort": [sorts.get(sort.upper(), "TRENDING_DESC")], "genre": [genre] if genre else None,
         "season": season.upper() or None, "year": year or None, "status": status.upper() or None}
    found = (await ask(BROWSE, **v)).get("Page", {}).get("media") or []
    lines = []
    for m in found:
        n = m.get("nextAiringEpisode")
        lines.append(f"{title(m['title'])} ({m.get('format') or m['type']}, {m.get('seasonYear') or '?'}): score "
                     f"{m.get('averageScore') or '?'}, {', '.join(m.get('genres') or [])}"
                     + (f", ep {n['episode']} in {n['timeUntilAiring'] // 3600} h" if n else "") + f" {m['siteUrl']}")
    return "\n".join(lines) or "Nothing matches that."


# --- the user's account (ANILIST_TOKEN) --------------------------------------------------------------------

ME = """query { Viewer { name siteUrl unreadNotificationCount
  statistics { anime { count meanScore minutesWatched episodesWatched genres(limit: 5, sort: COUNT_DESC) { genre count } }
               manga { count meanScore chaptersRead volumesRead genres(limit: 5, sort: COUNT_DESC) { genre count } } }
  favourites { anime(perPage: 5) { nodes { title { romaji english } } } manga(perPage: 5) { nodes { title { romaji english } } }
               characters(perPage: 5) { nodes { name { full } } } } } }"""


@server.tool()
async def anilist_me() -> str:
    """The user's own AniList profile: anime and manga totals, time watched, mean scores, favourite genres,
    favourites, unread notification count."""
    if not token():
        return NO_ACCOUNT
    v = (await ask(ME, auth=True))["Viewer"]
    a, m = v["statistics"]["anime"], v["statistics"]["manga"]
    fav = v["favourites"]
    g = lambda s: ", ".join(x["genre"] for x in s.get("genres") or [])
    return "\n".join([
        f"{v['name']} ({v['siteUrl']}), {v.get('unreadNotificationCount') or 0} unread notifications",
        f"Anime: {a['count']} titles, {a['episodesWatched']} episodes, {a['minutesWatched'] // 1440} days, "
        f"mean score {a['meanScore']}; top genres {g(a)}",
        f"Manga: {m['count']} titles, {m['chaptersRead']} chapters, mean score {m['meanScore']}; top genres {g(m)}",
        "Favourite anime: " + "; ".join(title(n["title"]) for n in fav["anime"]["nodes"]),
        "Favourite manga: " + "; ".join(title(n["title"]) for n in fav["manga"]["nodes"]),
        "Favourite characters: " + "; ".join(n["name"]["full"] for n in fav["characters"]["nodes"])])


USER_BITS = "createdAt context user { name }"
MEDIA_BITS = "createdAt context media { title { romaji english } }"
NOTIFICATIONS = f"""query ($n: Int) {{ Viewer {{ unreadNotificationCount }} Page(perPage: $n) {{
  notifications(resetNotificationCount: false) {{ __typename
    ... on AiringNotification {{ createdAt episode media {{ title {{ romaji english }} }} }}
    ... on RelatedMediaAdditionNotification {{ {MEDIA_BITS} }}
    ... on MediaDataChangeNotification {{ {MEDIA_BITS} reason }}
    ... on MediaMergeNotification {{ {MEDIA_BITS} }}
    ... on MediaDeletionNotification {{ createdAt context deletedMediaTitle }}
    ... on FollowingNotification {{ {USER_BITS} }}
    ... on ActivityMessageNotification {{ {USER_BITS} }}
    ... on ActivityMentionNotification {{ {USER_BITS} }}
    ... on ActivityReplyNotification {{ {USER_BITS} }}
    ... on ActivityReplySubscribedNotification {{ {USER_BITS} }}
    ... on ActivityLikeNotification {{ {USER_BITS} }}
    ... on ActivityReplyLikeNotification {{ {USER_BITS} }}
    ... on ThreadCommentMentionNotification {{ {USER_BITS} }}
    ... on ThreadCommentReplyNotification {{ {USER_BITS} }}
    ... on ThreadCommentSubscribedNotification {{ {USER_BITS} }}
    ... on ThreadCommentLikeNotification {{ {USER_BITS} }}
    ... on ThreadLikeNotification {{ {USER_BITS} }} }} }} }}"""


def notification_text(n: dict) -> str:
    when = time.strftime("%a %d %b %H:%M", time.localtime(n.get("createdAt") or 0))
    if n["__typename"] == "AiringNotification":
        return f"{when}: episode {n['episode']} of {title(n['media']['title'])} aired"
    if n.get("deletedMediaTitle"):
        return f"{when}: {n['deletedMediaTitle']}{n.get('context') or ' was deleted'}"
    who = (n.get("user") or {}).get("name") or (title(n["media"]["title"]) if n.get("media") else "")
    return f"{when}: {who}{n.get('context') or ''}" + (f" ({n['reason']})" if n.get("reason") else "")


@server.tool()
async def anilist_notifications(count: int = 15) -> str:
    """The user's latest AniList notifications: new episodes aired, follows, likes, replies, mentions, new related
    works. Doesn't mark them read."""
    if not token():
        return NO_ACCOUNT
    d = await ask(NOTIFICATIONS, auth=True, n=max(1, min(count, 50)))
    items = [notification_text(n) for n in d["Page"]["notifications"] if n]
    return f"{d['Viewer']['unreadNotificationCount']} unread.\n" + ("\n".join(items) or "No notifications.")


LIST = """query ($id: Int, $user: String, $type: MediaType, $status: [MediaListStatus]) {
  MediaListCollection(userId: $id, userName: $user, type: $type, status_in: $status, sort: UPDATED_TIME_DESC) {
    user { name } lists { status entries { status progress progressVolumes repeat score(format: POINT_10_DECIMAL)
      updatedAt media { id type format status episodes chapters averageScore genres title { romaji english }
        nextAiringEpisode { episode timeUntilAiring } } } } } }"""


ALL = ["CURRENT", "PLANNING", "COMPLETED", "PAUSED", "DROPPED", "REPEATING"]


async def list_entries(kind: str, status: list[str] | None, user: str = "") -> tuple[str, list[dict]]:
    status = status or ALL  # AniList answers status_in: null with a 500, so "everything" is spelled out
    v = {"user": user} if user else {"id": (await viewer())["id"]}
    c = (await ask(LIST, auth=True, type=kind.upper(), status=status, **v)).get("MediaListCollection")
    if not c:
        raise RuntimeError(f"{user or 'That'} list is private, or there's no AniList user by that name.")
    # Once per title: a title in a custom list comes back again under it (17 "watching", really 9: 2026-11-04).
    seen: dict[int, dict] = {}
    for lst in c["lists"]:
        for e in lst["entries"]:
            seen.setdefault(e["media"]["id"], e)
    return c["user"]["name"], list(seen.values())


@server.tool()
async def anilist_list(kind: str = "ANIME", status: str = "CURRENT", user: str = "") -> str:
    """An anime or manga list: the user's own (connected account) or any public AniList user's by name. status:
    CURRENT (watching/reading), PLANNING, COMPLETED, PAUSED, DROPPED, REPEATING, or ALL. Shows progress, the
    user's score, and when the next episode airs."""
    st = None if status.upper() == "ALL" else [status.upper()]
    name, entries = await list_entries(kind, st, user)
    lines = []
    for e in entries[:60]:
        m, n = e["media"], e["media"].get("nextAiringEpisode")
        total = m.get("episodes") or m.get("chapters") or "?"
        lines.append(f"{title(m['title'])}: {e['status'].lower()}, {e['progress']}/{total}"
                     + (f", scored {e['score']}" if e.get("score") else "")
                     + (f", next ep {n['episode']} in {n['timeUntilAiring'] // 3600} h" if n else ""))
    return f"{name}'s {kind.lower()} list ({status.lower()}), most recently updated first:\n" + (
        "\n".join(lines) or "empty")


RECS = """query ($ids: [Int]) { Page(perPage: 15) { media(id_in: $ids) { id title { romaji english }
  recommendations(sort: RATING_DESC, perPage: 8) { nodes { rating mediaRecommendation { id type format
    averageScore genres title { romaji english } siteUrl } } } } } }"""


@server.tool()
async def anilist_recommend(kind: str = "ANIME", genre: str = "", user: str = "") -> str:
    """Recommendations from a list (the user's own, or a public AniList user's by name): what AniList's community
    recommends for the titles rated highest or in progress, minus everything already on the list. Optional genre."""
    _, entries = await list_entries(kind, None, user)
    on_list = {e["media"]["id"] for e in entries}
    liked = sorted((e for e in entries if e["status"] in ("COMPLETED", "CURRENT", "REPEATING")),
                   key=lambda e: (e.get("score") or 0, e.get("updatedAt") or 0), reverse=True)[:15]
    if not liked:
        return f"The user's {kind.lower()} list has nothing completed or in progress to go on yet."
    seeds = (await ask(RECS, ids=[e["media"]["id"] for e in liked]))["Page"]["media"]
    score, because, info = defaultdict(int), defaultdict(list), {}
    for s in seeds:
        for node in s["recommendations"]["nodes"]:
            r = node.get("mediaRecommendation")
            if not r or r["id"] in on_list or (genre and genre.lower() not in [g.lower() for g in r["genres"]]):
                continue
            score[r["id"]] += max(node.get("rating") or 0, 1)
            because[r["id"]].append(title(s["title"]))
            info[r["id"]] = r
    best = sorted(score, key=score.get, reverse=True)[:10]
    return "\n".join(f"{title(info[i]['title'])} ({info[i].get('format')}, score {info[i].get('averageScore') or '?'}, "
                     f"{', '.join(info[i]['genres'][:3])}): because you liked {', '.join(dict.fromkeys(because[i]))} "
                     f"{info[i]['siteUrl']}" for i in best) or "No new recommendations found."


# scoreRaw is always 0-100; `score` is in the user's own format (a 10-point 7.5 is 7.5/100 on a 100-point profile)
SAVE = """mutation ($id: Int, $status: MediaListStatus, $progress: Int, $score: Int) {
  SaveMediaListEntry(mediaId: $id, status: $status, progress: $progress, scoreRaw: $score) {
    status progress score media { title { romaji english } episodes chapters } } }"""


def on_list(query: str, entries: list[dict]) -> dict | None:
    """The title on their own list that the words name, what they're watching first: "Blue Box" is the Season 2
    they're on, not the global search's top hit (season 1, which then got added to the list).
    ponytail: substring match on titles; fuzzy matching if nicknames ("SAO") need to work."""
    q = " ".join(query.casefold().split())
    hits = [e for e in entries if any(q in " ".join((t or "").casefold().split())
                                      for t in e["media"]["title"].values())]
    hits.sort(key=lambda e: e["status"] not in ("CURRENT", "REPEATING"))
    return hits[0]["media"] if hits else None


@server.tool()
async def anilist_update(title_query: str, kind: str = "ANIME", progress: int = -1, status: str = "",
                         score: float = -1) -> str:
    """Change the user's own list: set episodes/chapters done (progress), status (CURRENT, PLANNING, COMPLETED,
    PAUSED, DROPPED, REPEATING) and/or score (0-10). Adds the title to the list if it isn't there."""
    _, entries = await list_entries(kind, None)
    mine = on_list(title_query, entries)
    found = [mine] if mine else (await ask(MEDIA, q=title_query, type=kind.upper())).get("Page", {}).get("media") or []
    if not found:
        return f"Nothing on AniList matches {title_query!r}."
    v = {"id": found[0]["id"], "status": status.upper() or None,
         "progress": progress if progress >= 0 else None, "score": round(score * 10) if score >= 0 else None}
    e = (await ask(SAVE, auth=True, **v))["SaveMediaListEntry"]
    total = e["media"].get("episodes") or e["media"].get("chapters") or "?"
    return f"Saved: {title(e['media']['title'])} is {e['status'].lower()}, {e['progress']}/{total}" + (
        f", scored {e['score']}" if e.get("score") else "") + "."


if __name__ == "__main__":
    server.run()
