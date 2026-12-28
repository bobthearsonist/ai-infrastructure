"""What a shop_ tool call may contain.

A checkout is held to an allowlist: a field passes only if it is named here and its value has the
right form. A rule here never echoes a value, because a refused one may be personal.
"""

import json
import re


class Refused(ValueError):
    """The call has a field this server doesn't send. The message names it, never its value."""


def text(pattern: str):
    allowed = re.compile(pattern)
    return lambda value: isinstance(value, str) and allowed.fullmatch(value) is not None


def quantity(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


# IDs come from the shop, so their form is open, but without spaces, "@", braces or quotes
# they can't hold an address, an email or packed JSON.
ID = text(r'[^\s@{}"]{1,1024}')
COUNTRY = text(r"[A-Z]{2}")
PLACE = text(r"[^\W\d_](?:[^\W\d_]|[ .'’-]){0,59}")  # no digits: a street line has a number
POSTAL_CODE = text(r"[A-Za-z0-9][A-Za-z0-9 -]{1,7}")  # too short for ZIP+4 or a phone number
KIND = text(r"[a-z_]{1,32}")
HUMAN = text("human")

DESTINATION = {
    "id": ID,
    "type": KIND,
    "address_country": COUNTRY,
    "address_region": PLACE,
    "address_locality": PLACE,
    "postal_code": POSTAL_CODE,
}
CHECKOUT = {
    "line_items": [{"id": ID, "item": {"id": ID}, "quantity": quantity}],
    "context": {
        "address_country": COUNTRY,
        "address_region": PLACE,
        "postal_code": POSTAL_CODE,
        "currency": text(r"[A-Z]{3}"),
        "language": text(r"[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8}){0,3}"),
        "reviewer": HUMAN,
    },
    "fulfillment": {
        "methods": [
            {
                "id": ID,
                "type": KIND,
                "line_item_ids": [ID],
                "selected_destination_id": ID,
                "destinations": [DESTINATION],
                "groups": [{"id": ID, "selected_option_id": ID}],
            }
        ]
    },
    "discounts": {"codes": [text(r"[A-Za-z0-9_-]{1,40}")]},
}
CALL = {
    "shop": text(r"[A-Za-z0-9.-]{1,253}"),
    "checkout": CHECKOUT,
    "id": ID,
    "meta": {"idempotency-key": text(r"[A-Za-z0-9_-]{1,64}")},
}

# Field names that hold personal or payment details, compared without case or separators: any name
# containing one of these, and the short ones only as the whole name.
PERSONAL = (
    "billing", "birth", "buyer", "card", "contact", "credential", "cvc", "cvv", "email",
    "instrument", "mobile", "passport", "payment", "phone", "recipient", "street",
)  # fmt: skip
PERSONAL_WHOLE = {"cell", "fax", "iban", "pan", "ssn", "tel"}
PLACES = {"addresscountry", "addressregion", "addresslocality"}  # other addresses are refused
NAMED = ("attributes", "selected")  # a product's attributes and options, the only `name` Shop has


def filled(value: object) -> bool:
    """Whether there is a value at any depth. Shop asks clients to send back its empty objects."""
    if isinstance(value, dict):
        return any(map(filled, value.values()))
    if isinstance(value, list):
        return any(map(filled, value))
    return value is not None and value != ""


def odd_key(value: object) -> bool:
    """Whether a field name at any depth isn't a plain name, so it could be a value itself."""
    if isinstance(value, dict):
        return any(label(key) != key or odd_key(child) for key, child in value.items())
    return isinstance(value, list) and any(map(odd_key, value))


def label(key: object) -> str:
    """The field name for an error, unless the "name" may itself be the personal value."""
    return key if isinstance(key, str) and re.fullmatch(r"[A-Za-z_-]{1,40}", key) else "(unnamed)"


def check_checkout(arguments: dict) -> None:
    """Allow only the fields in CALL."""
    _check(arguments, CALL, "arguments")


def _check(value: object, rule: object, name: str) -> None:
    if value is None or value == "":
        return
    if isinstance(rule, dict) and isinstance(value, dict):
        for key, child in value.items():
            if key in rule:
                _check(child, rule[key], key)
            elif filled(child) or odd_key({key: child}):
                raise Refused(label(key))
    elif isinstance(rule, list) and isinstance(value, list):
        for child in value:
            _check(child, rule[0], name)
    elif not callable(rule) or not rule(value):
        raise Refused(name)


def check_personal(value: object, parent: str = "") -> None:
    """Refuse filled personal fields, for the tools whose other fields are open-ended."""
    if isinstance(value, str) and value.lstrip()[:1] in ("{", "[", '"'):
        try:
            # As pairs, so a repeated field can't hide behind its last value.
            unpacked = json.loads(value, object_pairs_hook=lambda pairs: [{k: v} for k, v in pairs])
        except ValueError:
            return
        except RecursionError:
            raise Refused(label(parent)) from None
        check_personal(unpacked, parent)
    elif isinstance(value, list):
        for child in value:
            check_personal(child, parent)
    elif isinstance(value, dict):
        for key, child in value.items():
            if filled(child) and personal(key, parent):
                raise Refused(label(key))
            check_personal(child, key)


def personal(key: str, parent: str) -> bool:
    plain = re.sub(r"[^a-z0-9]", "", key.lower())
    return (
        plain in PERSONAL_WHOLE
        or any(word in plain for word in PERSONAL)
        or ("address" in plain and plain not in PLACES)
        or ("name" in plain and not (key == "name" and parent in NAMED))
    )
