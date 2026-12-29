from __future__ import annotations

from src.models import DimensionName, RawNewsItem

FINANCE_KEYWORDS = (
    "psr",
    "fsr",
    "squad cost",
    "amortisation",
    "amortization",
    "wage bill",
    "revenue",
    "financial",
    "accounts",
    "companies house",
    "swiss ramble",
    "kieran maguire",
    "sponsorship",
    "commercial",
    "prize money",
    "pure profit",
    "ffp",
    "valuation",
    "debt",
    "turnover",
)

MANAGEMENT_KEYWORDS = (
    "andrea berta",
    "berta",
    "kroenke",
    "kse",
    "josh kroenke",
    "tim lewis",
    "sporting director",
    "recruitment",
    "contract talks",
    "contract extension",
    "new contract",
    "new deal",
    "renewal",
    "extend contract",
    "extend his stay",
    "extend stay",
    "board",
    "executive",
    "academy manager",
    "medical",
)

PERFORMANCE_KEYWORDS = (
    "injury",
    "injured",
    "hamstring",
    "knee",
    "ankle",
    "groin",
    "fitness",
    "ruled out",
    "return",
    "doubt",
    "rotation",
    "fatigue",
    "minutes",
    "starting xi",
    "lineup",
    "tactical",
    "tactics",
    "press conference",
    "clean sheet",
    "penalty",
    "var",
    "match of the day",
)

COMMUNITY_KEYWORDS = (
    "supporters trust",
    "supporters' trust",
    "emirates atmosphere",
    "ticket price",
    "season ticket",
    "fan",
    "fans",
    "supporters",
    "poll",
    "protest",
)

MEDIA_BRIEFING_KEYWORDS = (
    "transfer",
    "target",
    "wishlist",
    "interest",
    "monitoring",
    "admire",
    "release clause",
    "loan",
    "bid",
    "offer",
    "january window",
    "summer window",
    "ornstein",
    "mokbel",
    "romano",
    "charles watts",
)

CANONICAL_ENTITIES: dict[str, tuple[str, ...]] = {
    "Bukayo Saka": ("saka",),
    "William Saliba": ("saliba",),
    "Gabriel Magalhaes": ("gabriel magalhaes", "gabriel's", "magalhaes"),
    "Declan Rice": ("declan rice", " rice "),
    "Martin Odegaard": ("odegaard", "ødegaard"),
    "Kai Havertz": ("havertz",),
    "David Raya": ("raya",),
    "Jurrien Timber": ("timber",),
    "Ben White": ("ben white",),
    "Riccardo Calafiori": ("calafiori",),
    "Mikel Merino": ("merino",),
    "Piero Hincapie": ("hincapie", "hincapié"),
    "Bruno Guimaraes": ("guimaraes", "guimarães", "bruno guimaraes"),
    "Ezri Konsa": ("konsa",),
    "Viktor Gyokeres": ("gyokeres", "gyökeres"),
    "Martin Zubimendi": ("zubimendi",),
    "Eberechi Eze": (" eze ", "eberechi eze"),
    "Noni Madueke": ("madueke",),
    "Christos Tzolis": ("tzolis",),
    "Cristhian Mosquera": ("mosquera",),
    "Kepa Arrizabalaga": ("kepa",),
    "Illan Meslier": ("meslier",),
    "Ethan Nwaneri": ("nwaneri",),
    "Myles Lewis-Skelly": ("lewis-skelly", "skelly"),
    "Max Dowman": ("dowman",),
    "Mikel Arteta": ("arteta",),
    "Andrea Berta": ("berta",),
    "KSE / Kroenke": ("kroenke", "kse"),
    "Antonio Nusa": ("nusa",),
    "Nico Williams": ("nico williams",),
    "Julian Alvarez": ("julian alvarez", "julián álvarez"),
    "PSR / Finance": ("psr", "squad cost", "amortisation", "amortization", "wage bill"),
}

NEGATIVE_PRESSURE_TERMS = (
    "injury",
    "injured",
    "ruled out",
    "blow",
    "concern",
    "stall",
    "reject",
    "problem",
    "struggle",
    "stumble",
    "criticise",
    "loss",
    "defeat",
    "fatigue",
)

POSITIVE_MOMENTUM_TERMS = (
    "agree",
    "agreed",
    "extension",
    "new deal",
    "boost",
    "return",
    "fit",
    "win",
    "victory",
    "confident",
    "breakthrough",
    "profit",
)


def extract_entities(text: str) -> list[str]:
    padded = f" {text.lower()} "
    found: list[str] = []
    for canonical, aliases in CANONICAL_ENTITIES.items():
        if any(alias in padded for alias in aliases):
            found.append(canonical)
    return found


def infer_tone(text: str, dimension: DimensionName) -> str:
    lowered = text.lower()
    neg_hits = sum(1 for t in NEGATIVE_PRESSURE_TERMS if t in lowered)
    pos_hits = sum(1 for t in POSITIVE_MOMENTUM_TERMS if t in lowered)
    if dimension == "media" and any(k in lowered for k in ("wishlist", "monitoring", "admire", "eye", "consider")):
        return "briefing_signal"
    if neg_hits > pos_hits:
        return "negative_pressure"
    if pos_hits > neg_hits:
        return "positive"
    return "neutral"


def classify_dimension(item: RawNewsItem) -> DimensionName:
    if item.source_type == "football_data":
        return "performance"

    combined = f"{item.title} {item.summary} {item.author} {item.source_name}".lower()

    # Explicit financial / accounting signals always take top priority
    if any(kw in combined for kw in FINANCE_KEYWORDS):
        return "finance"

    # Explicit open Arsenal community feeds keep 'community' unless strongly financial
    if item.default_dimension == "community" and item.source_type == "rss":
        return "community"

    # Reddit community discussions stay in community unless quoting Tier 1/Official
    if item.source_type == "reddit" and item.tier == "Community":
        return "community"
    if any(kw in combined for kw in COMMUNITY_KEYWORDS) and item.tier == "Community":
        return "community"

    # Governance, executive & contract architecture
    if any(kw in combined for kw in MANAGEMENT_KEYWORDS):
        return "management"

    # Beat reporter transfer & market briefings
    if any(kw in combined for kw in MEDIA_BRIEFING_KEYWORDS):
        return "media"

    # Match performance, tactical & injury load
    if any(kw in combined for kw in PERFORMANCE_KEYWORDS):
        return "performance"

    # Do not let generic match reports inherit 'finance' or 'management' unless keywords matched
    if item.default_dimension in ("finance", "management"):
        return "media"

    return item.default_dimension


def enrich_and_classify_items(items: list[RawNewsItem]) -> list[RawNewsItem]:
    enriched: list[RawNewsItem] = []
    for item in items:
        dim = classify_dimension(item)
        combined = f"{item.title} {item.summary}"
        entities = item.entities or extract_entities(combined)
        tone = item.tone if item.tone != "neutral" else infer_tone(combined, dim)
        enriched.append(
            item.model_copy(
                update={
                    "dimension": dim,
                    "entities": entities,
                    "tone": tone,
                }
            )
        )
    return enriched
