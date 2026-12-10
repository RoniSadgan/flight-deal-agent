"""Human-readable labels for deals: stops, layovers, baggage, time on the ground."""

from __future__ import annotations

from flight_deals.models import Baggage, Deal

BAGGAGE_LABELS = {
    Baggage.PERSONAL_ITEM: "personal item only",
    Baggage.CABIN_BAG: "cabin bag included",
    Baggage.CHECKED_BAG: "checked bag included",
    Baggage.UNKNOWN: "bags unknown",
}


def format_minutes(minutes: int) -> str:
    """135 -> '2h 15m', 45 -> '45m', 120 -> '2h 00m'."""
    hours, mins = divmod(int(minutes), 60)
    return f"{hours}h {mins:02d}m" if hours else f"{mins}m"


def stops_short(deal: Deal) -> str:
    """Compact column value: 'Direct', '1 stop', '2 stops', 'Stops ?'."""
    if deal.stops is None:
        return "Stops ?"
    if deal.stops == 0:
        return "Direct"
    return f"{deal.stops} stop{'s' if deal.stops > 1 else ''}"


def _via(airports, minutes) -> str:
    parts = []
    for i, airport in enumerate(airports):
        parts.append(f"{airport} ({format_minutes(minutes[i])})" if minutes else airport)
    return "via " + ", ".join(parts)


def stops_label(deal: Deal) -> str:
    """Full stop/layover description, e.g.

    'Direct'
    '1 stop via IST (2h 15m)'
    '1 stop: out via IST (2h 15m) · back direct'
    'Stops unknown'
    """
    if deal.stops is None:
        return "Stops unknown"
    if deal.stops == 0:
        return "Direct"
    head = stops_short(deal)
    airports, minutes = deal.layover_airports, deal.layover_minutes
    if not airports:
        return head
    split_known = deal.outbound_stops is not None and deal.return_stops is not None
    if not split_known:
        return f"{head} {_via(airports, minutes)}"
    n_out = deal.outbound_stops
    out_a, back_a = airports[:n_out], airports[n_out:]
    out_m, back_m = (minutes[:n_out], minutes[n_out:]) if minutes else ((), ())
    out_txt = f"out {_via(out_a, out_m)}" if out_a else "out direct"
    back_txt = f"back {_via(back_a, back_m)}" if back_a else "back direct"
    return f"{head}: {out_txt} · {back_txt}"


def ground_label(deal: Deal) -> str:
    """Time on the ground at the destination, e.g. '1.3d', or '-' if unknown."""
    eff = deal.effective_days
    return "-" if eff is None else f"{eff:.1f}d"


def times_label(deal: Deal) -> str:
    """'lands 23:40, leaves 06:15', or '' when the source gave no times."""
    parts = []
    if deal.arrive_at is not None:
        parts.append(f"lands {deal.arrive_at:%H:%M}")
    if deal.return_depart_at is not None:
        parts.append(f"leaves {deal.return_depart_at:%H:%M}")
    return ", ".join(parts)


def baggage_label(deal: Deal) -> str:
    label = BAGGAGE_LABELS[deal.baggage_included]
    if deal.fare_type and deal.fare_type != "unknown":
        label = f"{deal.fare_type} fare, {label}"
    return label
