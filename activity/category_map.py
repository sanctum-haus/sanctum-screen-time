"""Domain/hostname → category classification, hardware-independent.

Extracted from firewalla-bridge.js's local category map. The bridge and this
module must stay in sync; the canonical place is here (Python) and the bridge
should consume a generated JSON export in the future.

classify() returns None for unknown hosts so callers can choose whether to
bucket them as "other" or ignore them.
"""

from __future__ import annotations

# Individual services. Suffix-matched, so any subdomain of a listed domain
# resolves to the service. Keep this list alphabetical inside each group
# to make merge conflicts legible.
CATEGORY_MAP: dict[str, tuple[str, ...]] = {
    # ── video streaming ─────────────────────────────────────────
    "amazon_prime": ("primevideo.com", "amazonvideo.com", "aiv-cdn.net",
                     "aiv-delivery.net", "atv-ps.amazon.com"),
    "apple_tv_plus": ("tv.apple.com", "play.itunes.apple.com",
                      "hls.itunes.apple.com", "uts-api.itunes.apple.com"),
    "crave": ("crave.ca", "capi.9c9media.com",
              "pe-ak-vp01a-9c9media.akamaized.net"),
    "crunchyroll": ("crunchyroll.com", "vrv.co", "cr-unblocker.com"),
    "disney": ("disneyplus.com", "disney-plus.net", "bamgrid.com",
               "dssott.com", "disney.io", "disneystreaming.com"),
    "hulu": ("hulu.com", "hulustream.com", "huluim.com",
             "hbonow.com", "hbomax.com", "max.com"),
    "netflix": ("netflix.com", "nflxvideo.net", "nflximg.net",
                "nflxext.com", "nflxso.net"),
    "paramount": ("paramountplus.com", "cbsi.com", "cbsaavideo.com",
                  "pplusstatic.com"),
    "peacock": ("peacocktv.com", "nbcuni.com"),
    "plex": ("plex.tv", "plex.direct"),
    "youtube": ("youtube.com", "youtu.be", "ytimg.com", "googlevideo.com",
                "youtubei.googleapis.com"),

    # ── audio ──────────────────────────────────────────────────
    "spotify": ("spotify.com", "scdn.co", "spotifycdn.com",
                "audio-ak-spotify-com.akamaized.net"),

    # ── social ─────────────────────────────────────────────────
    "bluesky": ("bsky.app", "bsky.social"),
    "facebook": ("facebook.com", "fbcdn.net", "fb.com", "facebook.net"),
    "instagram": ("instagram.com", "cdninstagram.com"),
    "pinterest": ("pinterest.com", "pinimg.com"),
    "reddit": ("reddit.com", "redd.it", "redditstatic.com"),
    "snapchat": ("snapchat.com", "snap.com", "sc-cdn.net"),
    "tiktok": ("tiktok.com", "tiktokv.com", "musical.ly", "tiktokcdn.com"),
    "tumblr": ("tumblr.com",),
    "twitter": ("twitter.com", "x.com", "twimg.com"),

    # ── messaging ──────────────────────────────────────────────
    "discord": ("discord.com", "discordapp.com", "discord.gg", "discord.media"),
    "telegram": ("telegram.org", "t.me", "telegram.me"),
    "whatsapp": ("whatsapp.com", "whatsapp.net"),

    # ── gaming ─────────────────────────────────────────────────
    "epicgames": ("epicgames.com", "unrealengine.com"),
    "fortnite": ("fortnite.com",),
    "minecraft": ("minecraft.net", "mojang.com"),
    "roblox": ("roblox.com", "rbxcdn.com"),
    "steam": ("steampowered.com", "steamcommunity.com", "steamstatic.com"),
    "twitch": ("twitch.tv", "twitchcdn.net", "jtvnw.net"),

    # ── educational / learning (earns bonus entertainment time, never blocked) ──
    "brilliant": ("brilliant.org",),
    "duolingo": ("duolingo.com", "duolingo.cn", "duedge.net"),
    "google_classroom": ("classroom.google.com",),
    "khan_academy": ("khanacademy.org", "kastatic.org", "kasandbox.org"),
    "school_portal": ("powerschool.com", "schoology.com", "instructure.com"),
    "wikipedia": ("wikipedia.org", "wikimedia.org", "wikidata.org",
                  "wiktionary.org"),

    # ── adult / concerning (kept in map so we can block, never report usage) ──
    "tinder": ("tinder.com", "gotinder.com"),
    "onlyfans": ("onlyfans.com",),

    # ── synthetic: byte-delta "this device was active this minute" ───────────
    # Emitted by connectors that can see traffic volume but not destinations
    # (the Purple baseline). Graduates out of this bucket when a richer
    # connector (Gold Pro flow log, MSP) attributes specific services.
    "network_active": (),
}

# Category → high-level group for threshold evaluation. A parent typically
# cares about "video streaming total" not "Netflix vs Disney specifically,"
# and the nudge logic operates on the group.
CATEGORY_GROUPS: dict[str, str] = {
    # video
    "amazon_prime":  "video_streaming",
    "apple_tv_plus": "video_streaming",
    "crave":         "video_streaming",
    "crunchyroll":   "video_streaming",
    "disney":        "video_streaming",
    "hulu":          "video_streaming",
    "netflix":       "video_streaming",
    "paramount":     "video_streaming",
    "peacock":       "video_streaming",
    "plex":          "video_streaming",
    "youtube":       "video_streaming",
    # audio
    "spotify":       "audio",
    # social
    "bluesky":       "social",
    "facebook":      "social",
    "instagram":     "social",
    "pinterest":     "social",
    "reddit":        "social",
    "snapchat":      "social",
    "tiktok":        "social",
    "tumblr":        "social",
    "twitter":       "social",
    # messaging (counts separately — we rarely want to restrict talking to friends)
    "discord":       "messaging",
    "telegram":      "messaging",
    "whatsapp":      "messaging",
    # gaming
    "epicgames":     "gaming",
    "fortnite":      "gaming",
    "minecraft":     "gaming",
    "roblox":        "gaming",
    "steam":         "gaming",
    "twitch":        "gaming",
    # educational
    "brilliant":        "educational",
    "duolingo":         "educational",
    "google_classroom": "educational",
    "khan_academy":     "educational",
    "school_portal":    "educational",
    "wikipedia":        "educational",
    # adult
    "tinder":        "adult",
    "onlyfans":      "adult",
    # synthetic
    "network_active": "activity",
}

# Precompute a reverse lookup sorted by domain length descending, so longer
# matches (e.g. "audio-ak-spotify-com.akamaized.net") win over shorter
# ("akamaized.net" not in the map at all but a future addition wouldn't
# collide).
_DOMAIN_TO_CATEGORY: tuple[tuple[str, str], ...] = tuple(
    sorted(
        ((domain.lower(), cat) for cat, domains in CATEGORY_MAP.items() for domain in domains),
        key=lambda pair: len(pair[0]),
        reverse=True,
    )
)


def classify(hostname: str | None) -> str | None:
    """Return the category for a hostname, or None if unknown.

    Suffix-matched on dotted boundaries: "m.youtube.com" matches "youtube.com",
    but "notyoutube.com" does not (the preceding character must be '.' or
    start-of-string).
    """
    if not hostname:
        return None
    h = hostname.strip().lower().rstrip(".")
    if not h:
        return None
    for domain, category in _DOMAIN_TO_CATEGORY:
        if h == domain or h.endswith("." + domain):
            return category
    return None


def group_for(category: str | None) -> str | None:
    """Map a category (e.g. 'youtube') to its group (e.g. 'video_streaming')."""
    if not category:
        return None
    return CATEGORY_GROUPS.get(category)
