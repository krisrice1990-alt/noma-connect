"""Constants for the NOMA Advanced Christmas integration.

All protocol values in this file were taken from the decompiled
NOMA Advanced Christmas Android app (com.echo.noma_christmas, v4.2.2).
The integration talks to the exact same cloud services the app uses.
"""

from __future__ import annotations

DOMAIN = "noma_connect"
VERSION = "0.2.0"

CONF_EMAIL = "email"
CONF_PASSWORD = "password"

# ---------------------------------------------------------------------------
# NOMA cloud REST API (MyApp.java / l0/c.java in the app)
# ---------------------------------------------------------------------------
API_BASE_URL = "https://noma-api.echo-xm.com"
API_TOKEN_URL = f"{API_BASE_URL}/oauth/access_token"
API_SEARCHLIST_URL = f"{API_BASE_URL}/device/searchlist"
API_LINELIST_URL = f"{API_BASE_URL}/thing/linelist"
API_ACCEPT_HEADER = "application/vnd.qh.v2+json"

# OAuth2 client credentials hard-coded in the app itself (l0/c.java).
# These are the *app's* credentials, identical for every install of the app;
# they are not any user's personal credentials.
OAUTH_CLIENT_ID = "Smartlightsapp"
OAUTH_CLIENT_SECRET = "Smartlightsapp!@#"

# ---------------------------------------------------------------------------
# AWS IoT / Cognito (res/raw/awsconfiguration.json in the app)
# ---------------------------------------------------------------------------
AWS_REGION = "us-east-1"
COGNITO_IDENTITY_POOL_ID = "us-east-1:6a9bb944-b74f-4939-a3c3-3f7a557bc167"
COGNITO_IDENTITY_URL = f"https://cognito-identity.{AWS_REGION}.amazonaws.com/"
IOT_ENDPOINT = "a9bt9m72hzndo-ats.iot.us-east-1.amazonaws.com"
IOT_PORT = 443

# Hard-coded shared topic prefix used by the app for every account.
TOPIC_PREFIX = "r8kk5u1uw8kpk558za8upvuk5iawav81"
PUBLISH_TOPIC_TEMPLATE = "Mobile/M2C/" + TOPIC_PREFIX + "/{mac}"
SUBSCRIBE_TOPIC_TEMPLATE = "Client/C2M/" + TOPIC_PREFIX + "/{mac}"

# ---------------------------------------------------------------------------
# Binary frame protocol (MyApp.java frame builders)
# ---------------------------------------------------------------------------
FRAME_HEADER = 0xD5
FRAME_TRAILER = 0x5D

OP_POWER = 0xBD  # payload: 0/1
OP_DIMMER = 0xBF  # payload: 1-100 (app sends power-off instead of 0)
OP_THEME = 0xC4  # payload: programme byte (MyApp.N0 "set theme")
OP_LIGHTSHOW = 0xCD  # payload: animation-mode raw byte (MyApp.B0)
OP_SPEED = 0xCE  # payload: speed value (MyApp.M0)
OP_COMBO = 0xCF  # payload: programme, animation raw, speed (MyApp.t0)
OP_MOTION = 0xA7  # payload: 0/1
OP_READ_STATUS = 0xA6  # empty payload; also the status-report opcode
OP_READ_TYPE = 0xB1  # empty payload; also the product-type report opcode
OP_READ_AIRBLOWN = 0xAC  # empty payload; also the Airblown status opcode
OP_MCU_VERSION = 0xA2  # report only

# aws_type values in /device/searchlist that mean "this device is a hub".
HUB_TYPE_CODES = frozenset({"0", "00"})

# ---------------------------------------------------------------------------
# Programmes (the device "theme" byte) — AS THE APP MAPS THEM.
#
# v0.1.x got this wrong: it assumed the byte was the strings.xml
# theme01..theme39 numbering. It is not. The app's own programme list is
# MainActivity.K6 (built in MainActivity.h6, and used in E6/F6 to display
# a reported programme byte as K6[byte - 1]):
#
#   byte  1..5   lightshow1..5
#   byte  6      cool_white
#   byte  7      theme05 (Warm White)
#   byte  8      theme04 (Pure White)
#   byte  9      theme07 (Soft White)
#   byte 10      theme05 again in the app (its K6 list repeats Warm
#                White; its preview colour is the warmest white, so HA
#                labels it Antique White to keep names unique — the
#                byte sent is 10 either way)
#   byte 11      theme09 (Incandescent White)
#   byte 12..44  theme10..theme39, then red_blue, multi_colour,
#                classic_multi_colour
#
# Byte 45 = a saved custom/DIY programme and byte 46 = a custom RGB
# colour (both reported in status frames; neither is a plain programme
# the app sends with the theme command). Byte 100 exists only inside
# the app for Canada Day; on the wire the app sends it as byte 34.
# ---------------------------------------------------------------------------
THEME_NAMES: dict[int, str] = {
    1: "Christmas LightShow",
    2: "Rainbow Wave",
    3: "Frozen Fire",
    4: "Multichange",
    5: "Colour Frenzy",
    6: "Cool White",
    7: "Warm White",
    8: "Pure White",
    9: "Soft White",
    10: "Antique White",
    11: "Incandescent White",
    12: "Gold",
    13: "Red",
    14: "Orange",
    15: "Golden Yellow",
    16: "Acid Yellow",
    17: "Chartreuse",
    18: "Green",
    19: "Mint",
    20: "Turquoise",
    21: "Blue",
    22: "Royal Blue",
    23: "Lavender",
    24: "Pink",
    25: "Fuchsia",
    26: "Purple",
    27: "Valentine's Day",
    28: "St. Patrick's Day",
    29: "Mardi Gras",
    30: "Easter",
    31: "Independence Day",
    32: "Halloween",
    33: "Thanksgiving",
    34: "Red & White",
    35: "Red & Green",
    36: "White & Blue",
    37: "Red, White & Chartreuse",
    38: "Pink & Purple",
    39: "Pink & Green",
    40: "Red & Turquoise",
    41: "Red, Turquoise & Chartreuse",
    42: "Red & Blue",
    43: "Multi Colour",
    44: "Classic Multi Colour",
}

THEME_ID_BY_NAME: dict[str, int] = {name: tid for tid, name in THEME_NAMES.items()}

# Programme bytes that are a single solid colour (whites + named colours).
SOLID_THEME_IDS = frozenset(range(6, 27))

# Representative RGB for each solid-colour programme. Used to show the
# current colour in HA for solid programmes and to map an HA rgb_color
# request to the nearest solid programme (the app itself sets solid
# colours by programme byte; arbitrary per-bulb RGB uses a different,
# much larger frame family that is not implemented here).
THEME_RGB: dict[int, tuple[int, int, int]] = {
    6: (220, 235, 255),  # Cool White
    7: (255, 209, 160),  # Warm White
    8: (255, 255, 255),  # Pure White
    9: (255, 235, 200),  # Soft White
    10: (255, 220, 170),  # Antique White
    11: (255, 190, 120),  # Incandescent White
    12: (255, 180, 0),  # Gold
    13: (255, 0, 0),  # Red
    14: (255, 100, 0),  # Orange
    15: (255, 200, 0),  # Golden Yellow
    16: (200, 255, 0),  # Acid Yellow
    17: (128, 255, 0),  # Chartreuse
    18: (0, 255, 0),  # Green
    19: (100, 255, 180),  # Mint
    20: (0, 220, 200),  # Turquoise
    21: (0, 0, 255),  # Blue
    22: (40, 80, 220),  # Royal Blue
    23: (180, 140, 255),  # Lavender
    24: (255, 120, 180),  # Pink
    25: (255, 0, 160),  # Fuchsia
    26: (140, 0, 255),  # Purple
}

# ---------------------------------------------------------------------------
# Animation mode (the app's Steady / Glimmer / Chasing selector).
#
# This is separate from the programme: for solid programmes the app lets
# the user pick how the programme animates. Two app encodings exist:
#   * the raw byte sent on the wire (MyApp.B0 lightshow command and the
#     middle byte of the MyApp.t0 combo command): Steady=2, Glimmer=0,
#     Chasing=1
#   * the internal number the app stores/reports (status frames remap
#     raw 0->2, 1->3, 2->1, and searchlist "effect" uses the same
#     internal numbering): Steady=1, Glimmer=2, Chasing=3
# ---------------------------------------------------------------------------
EFFECT_MODE_NAMES: dict[int, str] = {
    1: "Steady",
    2: "Glimmer",
    3: "Chasing",
}
EFFECT_MODE_RAW: dict[int, int] = {
    1: 2,  # Steady
    2: 0,  # Glimmer
    3: 1,  # Chasing
}
EFFECT_MODE_BY_NAME: dict[str, int] = {
    name: mode for mode, name in EFFECT_MODE_NAMES.items()
}

# Coordinator slow-poll interval (seconds): re-fetch searchlist and re-ask
# every device for a fresh status frame.
DEFAULT_POLL_INTERVAL = 300

# Refresh guest AWS credentials this many seconds before they expire and
# reconnect MQTT with a fresh SigV4-presigned URL (Hatch pattern).
CREDENTIAL_REFRESH_MARGIN = 300

# App color/theme presets exclude the five dedicated LightShow programs.
COLOR_PRESET_IDS = frozenset(range(6, 45))
