"""A household member's own monthly limit for paid engines, and whether it is used up."""

import db


def paid_limit_usd(user_id) -> float | None:
    """A member's own monthly limit for paid engines, or None when none applies."""
    row = db.auth_get_user(user_id) if isinstance(user_id, int) else None
    if not row or row["is_admin"] or row.get("monthly_paid_cap_usd") is None:
        return None
    return float(row["monthly_paid_cap_usd"])


def may_use_paid(user_id) -> bool:
    """Whether this account holds engines.paid. None is the PC owner."""
    if not isinstance(user_id, int):
        return True
    row = db.auth_get_user(user_id)
    return bool(row and row["is_active"]
                and (row["is_admin"] or "engines.paid" in db.auth_get_permissions(user_id)))


def paid_limit_reached(user_id) -> bool:
    """A member whose own monthly limit for paid engines is used up (spend
    counted like the library-wide cap, from an active reset, with their
    pending bulk batches)."""
    limit = paid_limit_usd(user_id)
    return limit is not None and db.get_user_month_spend(user_id) >= limit


# Says why and what to do: a member who picks a paid engine (or leaves the default, which
# resolves to one) otherwise gets no way forward.
NOT_ALLOWED_MESSAGE = ("That engine costs money and your account can't use paid engines. "
                       "Pick Ollama, which your account can use, or ask the owner to allow "
                       "\"Paid engines\" for you.")

PRICE_UNKNOWN_MESSAGE = ("Your account has a monthly spending limit, and Baihe can't count what this "
                         "engine's server charges toward it. Pick another engine.")

# No "free engines still work": a member's runs are chosen for them, and the hosted Ollama
# model they run on counts toward the limit too, so nothing would be left for them to pick.
PAID_LIMIT_MESSAGE = ("You've reached your monthly spending limit, so AI runs are paused for you "
                      "until next month or until the PC owner raises your limit.")
