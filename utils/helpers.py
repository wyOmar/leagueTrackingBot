APEX_TIERS = {"Master", "Grandmaster", "Challenger"}

_STANDARD_TIERS = ("Iron", "Bronze", "Silver", "Gold", "Platinum", "Emerald", "Diamond")
_STANDARD_TIER_VALUES = {tier: idx * 400 for idx, tier in enumerate(_STANDARD_TIERS)}
_STANDARD_TIER_INDEX = {tier: idx for idx, tier in enumerate(_STANDARD_TIERS)}
_DIVISIONS = ("IV", "III", "II", "I")
_DIV_VALUES = {div: idx * 100 for idx, div in enumerate(_DIVISIONS)}
_DIV_INDEX = {div: idx for idx, div in enumerate(_DIVISIONS)}
_APEX_SORT_VALUES = {
    "Master": 100_000,
    "Grandmaster": 200_000,
    "Challenger": 300_000,
}
_APEX_BRACKET_INDEX = {
    "Master": len(_STANDARD_TIERS) * len(_DIVISIONS),
    "Grandmaster": len(_STANDARD_TIERS) * len(_DIVISIONS) + 1,
    "Challenger": len(_STANDARD_TIERS) * len(_DIVISIONS) + 2,
}
_APEX_LP_BASE = len(_STANDARD_TIERS) * 400


def _parse_rank(rank_str: str | None) -> tuple[str, str] | None:
    """Parse a rank string into `(tier, division)` (empty division for apex tiers), or None if unranked/invalid."""
    parts = (rank_str or "").strip().split()
    if not parts or parts[0].lower() == "unranked":
        return None

    tier = parts[0].title()
    if tier in APEX_TIERS:
        return tier, ""
    if tier not in _STANDARD_TIER_VALUES:
        return None

    div = parts[1].upper() if len(parts) > 1 else "IV"
    if div not in _DIV_VALUES:
        div = "IV"
    return tier, div


def get_rank_value(rank_str: str | None, lp: int | None) -> int:
    """Helper to calculate a numeric value for sorting ranks."""
    parsed = _parse_rank(rank_str)
    if parsed is None:
        return -1

    tier, div = parsed
    lp_val = int(lp or 0)
    if tier in _APEX_SORT_VALUES:
        return _APEX_SORT_VALUES[tier] + lp_val
    return _STANDARD_TIER_VALUES[tier] + _DIV_VALUES[div] + lp_val


def _rank_lp_scale(parsed: tuple[str, str], lp: int | None) -> int:
    tier, div = parsed
    lp_val = int(lp or 0)
    if tier in APEX_TIERS:
        return _APEX_LP_BASE + lp_val
    return _STANDARD_TIER_VALUES[tier] + _DIV_VALUES[div] + lp_val


def _rank_bracket_index(parsed: tuple[str, str]) -> int:
    tier, div = parsed
    if tier in _APEX_BRACKET_INDEX:
        return _APEX_BRACKET_INDEX[tier]
    return _STANDARD_TIER_INDEX[tier] * len(_DIVISIONS) + _DIV_INDEX[div]


def compute_rank_change(
    old_rank: str | None,
    old_lp: int | None,
    new_rank: str | None,
    new_lp: int | None,
) -> tuple[int | None, str | None]:
    """
    Compute `(lp_delta, direction)` between two Solo/Duo rank snapshots.
    `direction` is `'promoted'`, `'demoted'`, or `None`.
    Returns `(None, None)` if either rank is Unranked/unknown.
    """
    old_parsed = _parse_rank(old_rank)
    new_parsed = _parse_rank(new_rank)
    if old_parsed is None or new_parsed is None:
        return None, None

    lp_delta = _rank_lp_scale(new_parsed, new_lp) - _rank_lp_scale(old_parsed, old_lp)
    old_bracket = _rank_bracket_index(old_parsed)
    new_bracket = _rank_bracket_index(new_parsed)

    if new_bracket > old_bracket:
        direction = "promoted"
    elif new_bracket < old_bracket:
        direction = "demoted"
    else:
        direction = None

    return lp_delta, direction


def format_lp_delta(lp_delta: int | None) -> str:
    """Format an LP delta suffix for display next to a rank."""
    if lp_delta is None:
        return ""
    if lp_delta > 0:
        return f" (+{lp_delta} LP)"
    if lp_delta < 0:
        return f" ({lp_delta} LP)"
    return " (±0 LP)"


def format_rank_label(rank_str: str | None) -> str:
    """Plain-text rank label suitable for Discord embed titles (omits division for apex tiers)."""
    parsed = _parse_rank(rank_str)
    if parsed is None:
        return "Unranked"
    tier, div = parsed
    return f"{tier} {div}".strip()


def format_rank_string(rank_str: str | None, lp: int | None, emoji_map: dict, include_lp_for_non_apex: bool = False) -> str:
    """
    Standardizes rank formatting across the bot.
    Apex tiers (Master+) always show LP. Standard tiers optionally show LP based on the context.
    """
    parts = (rank_str or "").strip().split()
    if not parts or parts[0].lower() == "unranked":
        return "Unranked"

    tier = parts[0].title()
    lp_val = int(lp or 0)
    rank_emoji = emoji_map.get(tier, tier)

    division_map = {"I": "𝐈", "II": "𝐈𝐈", "III": "𝐈𝐈𝐈", "IV": "𝐈𝐕"}

    if tier in APEX_TIERS:
        return f"{rank_emoji} {lp_val}LP"
    else:
        div = parts[1].upper() if len(parts) > 1 else ""
        fancy_div = division_map.get(div, div)
        if include_lp_for_non_apex:
            return f"{rank_emoji} {fancy_div} — {lp_val}LP"
        return f"{rank_emoji} {fancy_div}"