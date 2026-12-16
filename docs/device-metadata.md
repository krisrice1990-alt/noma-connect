# Device metadata

| Devices | Manufacturer | Model |
| --- | --- | --- |
| Christmas strings (types 44 and 4B) | Gemmy | NOMA Advanced Christmas Light String |
| Christmas hub | Gemmy | NOMA Advanced Smart 2.0 Hub |
| iQ Edison bulbs | NOMA | NOMA iQ A19 Edison |

Model labels include the product branding so they remain meaningful in lists
that display only the model. Christmas product categories come from NOMA
Advanced Christmas Android 4.2.2: MainActivity.a6 routes types to categories,
and D6 names them. Types 44 and 4B take category 0, whose English resource
light_string is Light String. Model labels describe those product categories;
retail SKU numbers remain separate. Unmapped types use the branded Smart Product description.

Canadian Tire identifies the Christmas hub under Gemmy and calls it the NOMA
Advanced Smart 2.0 Light Hub; the official Gemmy app calls it the NOMA Advanced
Smart 2.0 Hub. The app family is NOMA Advanced Christmas.

- https://www.canadiantire.ca/en/pdp/noma-advanced-smart-voice-command-hub-1513973p.html
- https://play.google.com/store/apps/details?id=com.echo.noma_christmas
- https://www.canadiantire.ca/en/all-brands/nomaiq/tips-tricks.html

NOMA is used as the iQ manufacturer/brand label, rather than treating the iQ
product line as a company name. The internal a19-edison model identifier still
selects the same driver. Device names, entity IDs, identifiers, controls, and
physical states are unaffected by these display fields.
