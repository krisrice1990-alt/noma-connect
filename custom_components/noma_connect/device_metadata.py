"""Display metadata; protocol model/type identifiers remain unchanged."""

CHRISTMAS_MANUFACTURER = "NOMA Advanced"
CHRISTMAS_HUB_MODEL = "Smart 2.0 Hub"

# MainActivity.a6 routes these codes to product categories; D6 names them.
# 44 and 4B take the ordinary Light String branch. These are category names,
# not unverified retail SKU numbers.
CHRISTMAS_MODELS = {
    "44": "Light String",
    "4B": "Light String",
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
    return CHRISTMAS_MODELS.get(str(type_code or "").upper(), "Smart Product")


def iq_model(model):
    """Format the requested Edison label without changing model routing."""
    return {"a19-edison": "A19 Edison"}.get(model, model)
