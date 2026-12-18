"""Display metadata; protocol model/type identifiers remain unchanged."""

CHRISTMAS_MANUFACTURER = "Gemmy"
CHRISTMAS_HUB_MODEL = "NOMA Advanced Smart 2.0 Hub"

# MainActivity.a6 routes these codes to product categories; D6 names them.
# 44 and 4B take the ordinary Light String branch; 4C is the same hub
# light-string product (older strand, confirmed on hardware in #26). These are category names,
# not unverified retail SKU numbers.
CHRISTMAS_MODELS = {
    # Gen 1 direct Wi-Fi strings confirmed by the reporter in #26.
    "3": "Light String (Gen 1)",
    "03": "Light String (Gen 1)",
    "44": "Light String",
    "4B": "Light String",
    "4C": "Light String",
    "4F": "Star Tree",
    "50": "Snowman",
    "51": "Snowman",
    "58": "Snowman",
    "55": "Airblown",
    "57": "Airblown",
    "8F": "Airblown",
    "56": "Reindeer",
    "8B": "Tree Light",
    "8D": "Curtain Light",
    "94": "Tree Topper",
}


def christmas_model(type_code):
    """Return an evidenced category, without displaying a protocol code."""
    category = CHRISTMAS_MODELS.get(str(type_code or "").upper(), "Smart Product")
    return f"NOMA Advanced Christmas {category}"


def iq_model(model):
    """Format the requested Edison label without changing model routing."""
    return {"a19-edison": "NOMA iQ A19 Edison"}.get(model, model)
