APEX_TIERS = {"Master", "Grandmaster", "Challenger"}

def get_rank_value(rank_str: str | None, lp: int | None) -> int:
    """Helper to calculate a numeric value for sorting ranks."""
    parts = (rank_str or "").strip().split()
    if not parts or parts[0].lower() == "unranked":
        return -1

    tier = parts[0].title()
    lp_val = int(lp or 0)

    apex_values = {
        "Master": 100_000,
        "Grandmaster": 200_000,
        "Challenger": 300_000,
    }
    if tier in apex_values:
        return apex_values[tier] + lp_val

    tier_values = {
        "Iron": 0, "Bronze": 400, "Silver": 800, "Gold": 1200,
        "Platinum": 1600, "Emerald": 2000, "Diamond": 2400,
    }
    if tier not in tier_values:
        return -1

    div_values = {"IV": 0, "III": 100, "II": 200, "I": 300}
    div = parts[1].upper() if len(parts) > 1 else "IV"
    return tier_values[tier] + div_values.get(div, 0) + lp_val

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