#!/usr/bin/env python3
"""Block explorer for the Mutu P2P prototype.

Reads node status files and writes one explorer.html page. The page
reloads in the browser every 5 seconds. No server runs. No state
files open here: state files hold key material, and status files
hold only chain and balance summaries.
"""

import argparse
import html
import json
import os
import sys
import time

STATUS_FILES = (
    ("status-a.json", "Node A"),
    ("status-b.json", "Node B"),
    ("status-act-a.json", "Activation A"),
    ("status-act-b.json", "Activation B"),
    ("status-strat-a.json", "Stratum A"),
    ("status-strat-b.json", "Stratum B"),
    ("status-strat-axeos-a.json", "Axeos A"),
    ("status-strat-axeos-b.json", "Axeos B"),
)
STALE_SECONDS = 30
REFRESH_SECONDS = 5
OUTPUT_NAME = "explorer.html"


def display_number(data, key, decimals):
    """Format one numeric status field, or "-" when absent."""
    value = data.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return "-"
    return "%.*f" % (decimals, value)


def display_int(data, key):
    """Format one integer status field, or "-" when absent."""
    value = data.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        return "-"
    return str(value)


def display_text(data, key):
    """Escape one text status field, or "-" when absent."""
    value = data.get(key)
    if not isinstance(value, str) or not value:
        return "-"
    return html.escape(value)


def display_reject_reasons(data):
    """Format per-reason reject counts, or "-" when absent."""
    value = data.get("stratum_reject_reasons")
    if not isinstance(value, dict) or not value:
        return "-"
    parts = ["%s: %d" % (key, count) for key, count in sorted(value.items())]
    return html.escape(", ".join(parts))


def format_age(age):
    """Format an age in seconds as human time, never raw seconds.

    Ages under a minute read as just now. Larger ages read in
    minutes, hours and minutes, or days and hours.
    """
    if age is None:
        return "unknown"
    seconds = float(age)
    if seconds < 60:
        return "just now"
    if seconds < 3600:
        return "%dm ago" % int(seconds // 60)
    if seconds < 86400:
        hours = int(seconds // 3600)
        minutes = int((seconds % 3600) // 60)
        if minutes:
            return "%dh %dm ago" % (hours, minutes)
        return "%dh ago" % hours
    days = int(seconds // 86400)
    hours = int((seconds % 86400) // 3600)
    if hours:
        return "%dd %dh ago" % (days, hours)
    return "%dd ago" % days


def load_status(directory, filename, label):
    """Load one status file.

    Returns a dict with label, filename, data, problem, and age.
    Missing files, bad JSON, and non-object JSON all report a
    problem instead of raising.
    """
    path = os.path.join(directory, filename)
    try:
        age = time.time() - os.path.getmtime(path)
    except OSError:
        return {
            "label": label,
            "filename": filename,
            "data": None,
            "problem": "no file",
            "age": None,
        }
    try:
        with open(path) as handle:
            data = json.load(handle)
    except ValueError:
        return {
            "label": label,
            "filename": filename,
            "data": None,
            "problem": "bad JSON",
            "age": age,
        }
    except OSError:
        return {
            "label": label,
            "filename": filename,
            "data": None,
            "problem": "read failed",
            "age": age,
        }
    if not isinstance(data, dict):
        return {
            "label": label,
            "filename": filename,
            "data": None,
            "problem": "bad format",
            "age": age,
        }
    return {
        "label": label,
        "filename": filename,
        "data": data,
        "problem": None,
        "age": age,
    }


def collect(directory):
    """Load every known status file from one directory."""
    return [
        load_status(directory, filename, label)
        for filename, label in STATUS_FILES
    ]


def is_fresh(entry):
    """True when an entry holds data updated within the stale limit."""
    return (
        entry["data"] is not None
        and entry["age"] is not None
        and entry["age"] <= STALE_SECONDS
    )


GROUPS = (
    ("Standard", ("status-a.json", "status-b.json")),
    ("Activation", ("status-act-a.json", "status-act-b.json")),
    ("Stratum", ("status-strat-a.json", "status-strat-b.json")),
    ("Axeos", ("status-strat-axeos-a.json", "status-strat-axeos-b.json")),
)


def group_agreement(entries):
    """Compare fresh nodes inside one run pair.

    Returns a (status, detail) pair for one pair. Matched means
    every fresh node in the pair shares height and tip. Diverged
    means fresh tips in the pair differ. Fewer than two fresh nodes
    give a single-node result. No fresh nodes give a stale result
    when status files exist, and a no-fresh-nodes result when no
    status file exists for the pair.
    """
    fresh = [entry for entry in entries if is_fresh(entry)]
    if not fresh:
        if any(entry["data"] is not None for entry in entries):
            return "STALE", "Status files present but none fresh."
        return "NO FRESH NODES", "No fresh status file found."
    if len(fresh) == 1:
        return "SINGLE FRESH NODE", "Only %s is fresh." % fresh[0]["label"]
    points = {
        (entry["data"].get("height"), entry["data"].get("tip"))
        for entry in fresh
    }
    if len(points) == 1:
        height, tip = points.pop()
        return (
            "MATCHED",
            "Fresh nodes agree at height %s tip %s."
            % (height, tip),
        )
    detail = "; ".join(
        "%s: height %s tip %s"
        % (
            entry["label"],
            entry["data"].get("height"),
            entry["data"].get("tip"),
        )
        for entry in fresh
    )
    return "DIVERGED", "Fresh node tips differ. " + detail


def agreement(entries):
    """Compare fresh nodes, separately per run pair.

    Each pair runs a separate chain with separate state files, so
    tips agree inside a pair, never across pairs. The overall
    status counts only pairs with at least one fresh node: pairs
    with no fresh node never contribute a matched claim. Returns
    a (status, detail) pair: DIVERGED when any fresh pair
    diverged, MATCHED when every fresh pair matched, SINGLE
    FRESH NODE when fresh pairs exist without a divergence or a
    full match, and NO FRESH NODES when no pair has a fresh
    node. The detail lists every pair status separately.
    """
    by_filename = {entry["filename"]: entry for entry in entries}
    results = []
    for group_name, filenames in GROUPS:
        group_entries = [
            by_filename[name] for name in filenames if name in by_filename
        ]
        status, detail = group_agreement(group_entries)
        fresh_count = sum(1 for entry in group_entries if is_fresh(entry))
        results.append((group_name, status, detail, fresh_count))
    fresh_results = [item for item in results if item[3] > 0]
    if not fresh_results:
        overall = "NO FRESH NODES"
    elif any(status == "DIVERGED" for _n, status, _d, _c in fresh_results):
        overall = "DIVERGED"
    elif all(status == "MATCHED" for _n, status, _d, _c in fresh_results):
        overall = "MATCHED"
    else:
        overall = "SINGLE FRESH NODE"
    detail = "; ".join(
        "%s: %s (%s)" % (name, status, item)
        for name, status, item, _count in results
    )
    return overall, detail


def _present_int(data, key):
    value = data.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return str(value)


def _present_number(data, key, decimals):
    value = data.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return "%.*f" % (decimals, value)


def _present_text(data, key):
    value = data.get(key)
    if not isinstance(value, str) or not value:
        return None
    return html.escape(value)


def _common_value(entries, key):
    values = []
    for entry in entries:
        data = entry["data"]
        if data is not None and key in data:
            values.append(data[key])
    if not values:
        return None
    if all(value == values[0] for value in values):
        return values[0]
    return "VARIES"


def _sum_int(entries, key):
    total = 0
    found = False
    for entry in entries:
        data = entry["data"]
        if data is None:
            continue
        value = data.get(key)
        if isinstance(value, bool) or not isinstance(value, int):
            continue
        total += value
        found = True
    return total if found else None


def _merged_reject_reasons(entries):
    merged = {}
    for entry in entries:
        data = entry["data"]
        if data is None:
            continue
        value = data.get("stratum_reject_reasons")
        if not isinstance(value, dict):
            continue
        for reason, count in value.items():
            if isinstance(count, int) and not isinstance(count, bool):
                merged[reason] = merged.get(reason, 0) + count
    if not merged:
        return None
    return html.escape(
        ", ".join(
            "%s: %d" % (reason, count)
            for reason, count in sorted(merged.items())
        )
    )


def render_summary(pair_entries):
    """Render the at-a-glance summary for one pair.

    Summary values come from fresh nodes when any exist, and
    from the most recent known nodes otherwise. Height, tip,
    registry, and issued show a common value when fresh nodes
    agree, and VARIES when fresh nodes differ. Peers, shares,
    blocks, and rejects sum across nodes in the pair, since
    stratum fields exist on the mining node only.
    """
    fresh = [entry for entry in pair_entries if is_fresh(entry)]
    source = fresh if fresh else [
        entry for entry in pair_entries if entry["data"] is not None
    ]
    if not source:
        return ""
    height = _common_value(source, "height")
    tip = _common_value(source, "tip")
    registry = _common_value(source, "registry")
    issued = _common_value(source, "total_issued")
    peers = _sum_int(source, "peers")
    utxo_count = _sum_int(source, "utxo_count")
    spendable_total = _sum_int(source, "spendable_total")
    locked_total = _sum_int(source, "locked_total")
    shares = _sum_int(source, "stratum_shares")
    blocks = _sum_int(source, "stratum_blocks")
    rejects = _sum_int(source, "stratum_rejected")
    reasons = _merged_reject_reasons(source)
    ages = [entry["age"] for entry in source if entry["age"] is not None]
    updated = format_age(min(ages)) if ages else "unknown"
    # Sum fields default to 0, never an em-dash placeholder: a pair
    # with no stratum fields sums to 0, and a varied issued value
    # reads as VARIES. The em dash rendered as a diamond glyph in
    # some fonts, so no summary value uses it.
    if isinstance(issued, (int, float)) and not isinstance(issued, bool):
        issued_text = "%0.2f" % issued
    elif issued == "VARIES":
        issued_text = "VARIES"
    else:
        issued_text = "-"
    # A text value (VARIES) in the large height slot would overflow
    # its grid cell into the tip cell at 36px, so text heights use
    # a smaller size and every value wraps inside its own cell.
    height_kind = "big" if isinstance(height, int) else "big text"
    registry_kind = "text" if registry == "VARIES" else ""
    issued_kind = "text" if issued_text == "VARIES" else ""
    stats = [
        ("Height", height_kind, str(height) if height is not None else "-"),
        ("Tip", "mono", html.escape(str(tip)) if tip is not None else "-"),
        ("Peers", "", str(peers) if peers is not None else "0"),
        ("Shares", "", str(shares) if shares is not None else "0"),
        ("Blocks", "", str(blocks) if blocks is not None else "0"),
        ("Rejects", "", str(rejects) if rejects is not None else "0"),
        ("Registry", registry_kind, str(registry) if registry is not None else "-"),
        ("Issued", issued_kind, issued_text),
        ("UTXO count", "", str(utxo_count) if utxo_count is not None else "0"),
        ("Spendable (units)", "", str(spendable_total) if spendable_total is not None else "0"),
        ("Locked (units)", "", str(locked_total) if locked_total is not None else "0"),
    ]
    grid = "".join(
        '<div class="stat"><span class="stat-label">%s</span>'
        '<span class="stat-value %s">%s</span></div>'
        % (label, kind, value)
        for label, kind, value in stats
    )
    extra = ""
    if reasons is not None:
        extra = '<p class="summary-note">Reject reasons: %s</p>' % reasons
    return (
        '<div class="summary">%s<p class="summary-note">'
        "Last update: %s</p>%s</div>"
        % (grid, html.escape(updated), extra)
    )


def render_card(entry):
    """Render one status file as one detail card.

    Only fields present and non-empty for the node appear.
    Missing activation fields, missing stratum fields, and
    empty peer address lists produce no row, never a dash row.
    Zero remains a value: a zero count or a zero balance shows.
    """
    label = html.escape(entry["label"])
    filename = html.escape(entry["filename"])
    if entry["problem"] is not None:
        return (
            '<div class="node missing"><h3>%s</h3>'
            "<p>%s: %s</p></div>"
            % (label, filename, html.escape(entry["problem"]))
        )
    data = entry["data"]
    stale = not is_fresh(entry)
    rows = [("File", filename)]
    field_rows = [
        ("Node", _present_text(data, "node")),
        ("Height", _present_int(data, "height")),
        ("Tip", _present_text(data, "tip")),
        ("Header height", _present_int(data, "header_height")),
        ("Registry", _present_int(data, "registry")),
        ("Activated", _present_int(data, "activated")),
        ("Waiting", _present_int(data, "waiting")),
        ("Escrow total", _present_number(data, "escrow_total", 2)),
        ("Own balance", _present_number(data, "own_balance", 4)),
        ("Total issued", _present_number(data, "total_issued", 2)),
        ("Commons", _present_number(data, "commons", 2)),
        ("UTXO count", _present_int(data, "utxo_count")),
        ("Spendable total (units)", _present_int(data, "spendable_total")),
        ("Locked total (units)", _present_int(data, "locked_total")),
        ("UTXO hash", _present_text(data, "utxo_hash")),
        ("Peers", _present_int(data, "peers")),
        ("Mempool", _present_int(data, "mempool")),
        ("Banned", _present_int(data, "banned")),
        ("Stratum shares", _present_int(data, "stratum_shares")),
        ("Stratum blocks", _present_int(data, "stratum_blocks")),
        ("Stratum rejected", _present_int(data, "stratum_rejected")),
        ("Stratum miners", _present_int(data, "stratum_miners")),
    ]
    for key, value in field_rows:
        if value is not None:
            rows.append((key, value))
    peers = data.get("peer_addrs")
    if isinstance(peers, list) and peers:
        rows.append(
            ("Peer addresses", html.escape(", ".join(str(item) for item in peers)))
        )
    reasons = data.get("stratum_reject_reasons")
    if isinstance(reasons, dict) and reasons:
        rows.append(
            (
                "Stratum reject reasons",
                html.escape(
                    ", ".join(
                        "%s: %d" % (key, count)
                        for key, count in sorted(reasons.items())
                        if isinstance(count, int) and not isinstance(count, bool)
                    )
                ),
            )
        )
    age_text = format_age(entry["age"])
    stale_text = ' <span class="stale">STALE</span>' if stale else ""
    rows.append(("Last update", age_text + stale_text))
    body = "".join(
        "<tr><th>%s</th><td>%s</td></tr>" % (key, value) for key, value in rows
    )
    return (
        '<div class="node"><h3>%s</h3><table>%s</table></div>' % (label, body)
    )


def render_pair_summary(group_name, pair_entries):
    """Render one pair summary card, without detail rows.

    Summary cards live in their own grid, separate from the
    detail grid, so summary boxes align with each other even
    when detail lengths differ.
    """
    status, detail = group_agreement(pair_entries)
    live = any(is_fresh(entry) for entry in pair_entries)
    pair_class = "pair pair-summary" if live else "pair pair-summary stale-pair"
    badge_class = status.lower().replace(" ", "-")
    summary = render_summary(pair_entries)
    if not summary:
        summary = '<p class="summary-note">No data.</p>'
    return (
        '<section class="%s"><h2>%s</h2>'
        '<p class="pair-status"><span class="badge %s">%s</span> %s</p>'
        "%s</section>"
        % (
            pair_class,
            html.escape(group_name),
            badge_class,
            html.escape(status),
            html.escape(detail),
            summary,
        )
    )


def render_pair_details(group_name, pair_entries):
    """Render one pair detail card, without the summary.

    The heading is an h3, not a second h2, so the summary
    heading remains the unique pair heading on the page.
    Detail cards live in their own grid, separate from the
    summary grid, so detail boxes align with each other
    even when node detail lengths differ.
    """
    status, detail = group_agreement(pair_entries)
    live = any(is_fresh(entry) for entry in pair_entries)
    pair_class = "pair pair-details" if live else "pair pair-details stale-pair"
    badge_class = status.lower().replace(" ", "-")
    cards = "".join(render_card(entry) for entry in pair_entries)
    return (
        '<section class="%s"><h3 class="detail-heading">%s nodes</h3>'
        '<p class="pair-status"><span class="badge %s">%s</span> %s</p>'
        '<div class="nodes">%s</div></section>'
        % (
            pair_class,
            html.escape(group_name),
            badge_class,
            html.escape(status),
            html.escape(detail),
            cards,
        )
    )


def render(entries):
    """Render the full explorer page for one set of entries.

    Live pairs appear first. Pairs with no fresh node appear
    below, under a separate stale heading, and never enter the
    overall agreement claim. The stylesheet is inline: the page
    opens from disk with no server and no external assets.
    """
    status, detail = agreement(entries)
    banner_class = status.lower().replace(" ", "-")
    by_filename = {entry["filename"]: entry for entry in entries}
    live_summaries = []
    live_details = []
    stale_summaries = []
    stale_details = []
    for group_name, filenames in GROUPS:
        pair_entries = [
            by_filename[name] for name in filenames if name in by_filename
        ]
        summary = render_pair_summary(group_name, pair_entries)
        details = render_pair_details(group_name, pair_entries)
        if any(is_fresh(entry) for entry in pair_entries):
            live_summaries.append(summary)
            live_details.append(details)
        else:
            stale_summaries.append(summary)
            stale_details.append(details)
    sections = ""
    if live_summaries:
        sections += (
            '<div class="summary-grid">' + "".join(live_summaries) + "</div>"
        )
    if live_details:
        sections += (
            '<div class="detail-grid">' + "".join(live_details) + "</div>"
        )
    if stale_summaries or stale_details:
        sections += (
            '<div class="stale-heading"><h2>Stale pairs</h2>'
            "<p>Pairs with no fresh status file. Data below is "
            "from an older run.</p></div>"
        )
        if stale_summaries:
            sections += (
                '<div class="summary-grid">' + "".join(stale_summaries) + "</div>"
            )
        if stale_details:
            sections += (
                '<div class="detail-grid">' + "".join(stale_details) + "</div>"
            )
    generated = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())
    page = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta http-equiv="refresh" content="5">
<title>Mutu P2P prototype explorer</title>
<style>
* { box-sizing: border-box; }
body { font-family: system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Helvetica, Arial, sans-serif; margin: 0; background: #0A0A0B; color: #D6D6D2; line-height: 1.6; }
header { background: linear-gradient(180deg, #232D4B 0%, #171E33 100%); border-top: 3px solid #E57200; border-bottom: 1px solid #2A2A2E; padding: 28px 32px 24px; }
header h1 { color: #F2F2EF; margin: 0 0 8px; font-size: clamp(26px, 4vw, 36px); line-height: 1.15; }
header p { margin: 0; color: #C9C9C6; font-size: 15px; }
main { max-width: 1080px; margin: 0 auto; padding: 24px 32px 32px; display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 22px; align-items: stretch; }
.summary-grid, .detail-grid { grid-column: 1 / -1; display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 22px; align-items: stretch; }
.banner { grid-column: 1 / -1; border: 1px solid #2A2A2E; border-left: 3px solid #E57200; border-radius: 12px; background: #16161A; padding: 20px 24px; }
.banner.matched { border-left-color: #E57200; }
.banner.diverged { border-left-color: #d93025; }
.banner p { margin: 8px 0 0; color: #D6D6D2; font-size: 15px; }
.banner strong { color: #F2F2EF; font-size: 18px; }
.stale-heading { grid-column: 1 / -1; }
.stale-heading h2 { color: #F2F2EF; margin: 8px 0 4px; font-size: 24px; }
.stale-heading p { margin: 0; color: #C9C9C6; }
.pair { background: #16161A; border: 1px solid #2A2A2E; border-left: 3px solid #E57200; border-radius: 12px; padding: 24px 24px 20px; height: 100%; display: flex; flex-direction: column; min-width: 0; }
.pair-summary .summary { flex: 1; }
.pair-details .nodes { flex: 1; }
.detail-heading { color: #F2F2EF; margin: 0 0 8px; font-size: 20px; line-height: 1.15; }
.pair.stale-pair { border-left-color: #5f6368; }
.pair h2 { color: #F2F2EF; margin: 0 0 8px; font-size: 24px; line-height: 1.15; }
.pair-status { margin: 0 0 16px; color: #C9C9C6; font-size: 15px; }
.badge { display: inline-block; background: #E57200; color: #0A0A0B; font-weight: 700; font-size: 13px; letter-spacing: 0.04em; padding: 2px 10px; border-radius: 999px; margin-right: 8px; }
.badge.diverged { background: #d93025; color: #F2F2EF; }
.badge.stale, .badge.no-fresh-nodes, .badge.single-fresh-node { background: #5f6368; color: #F2F2EF; }
.summary { border: 1px solid #2A2A2E; border-radius: 12px; padding: 16px; margin-bottom: 16px; display: grid; grid-template-columns: repeat(auto-fit, minmax(85px, 1fr)); gap: 12px 16px; }
.summary .stat { display: block; margin: 0; min-width: 0; overflow: hidden; }
.stat-label { display: block; color: #C9C9C6; font-size: 12px; letter-spacing: 0.08em; text-transform: uppercase; }
.stat-value { display: block; color: #F2F2EF; font-size: 20px; font-weight: 700; line-height: 1.25; min-width: 0; overflow-wrap: anywhere; word-break: break-word; }
.stat-value.big { font-size: clamp(24px, 4vw, 36px); }
.stat-value.big.text { font-size: clamp(18px, 3vw, 22px); }
.stat-value.text { font-size: 20px; }
.stat-value.mono { font-size: 15px; font-family: ui-monospace, Menlo, Consolas, monospace; word-break: break-all; }
.summary-note { margin: 4px 0 0; color: #C9C9C6; font-size: 14px; grid-column: 1 / -1; }
.nodes { display: grid; gap: 16px; min-width: 0; }
.node { border-top: 1px solid #2A2A2E; padding-top: 12px; min-width: 0; overflow-wrap: anywhere; }
.node h3 { color: #F2F2EF; margin: 0 0 8px; font-size: 18px; }
.node.missing { color: #C9C9C6; }
.node p { margin: 0; font-size: 15px; }
table { border-collapse: collapse; width: 100%; }
th { text-align: left; padding-right: 1em; vertical-align: top; color: #C9C9C6; font-weight: 600; font-size: 14px; }
td { word-break: break-all; color: #D6D6D2; font-size: 15px; }
.stale { color: #d93025; font-weight: bold; }
footer { max-width: 1080px; margin: 0 auto; padding: 0 32px 48px; color: #77777C; font-size: 13px; }
footer p { margin: 0 0 6px; }
@media (max-width: 900px) {
  main { grid-template-columns: 1fr; }
  .summary-grid, .detail-grid { grid-template-columns: 1fr; }
}
@media (max-width: 760px) {
  main { grid-template-columns: 1fr; padding: 20px 20px 32px; }
  .summary-grid, .detail-grid { grid-template-columns: 1fr; }
  .summary { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  header { padding: 24px 20px 20px; }
  .pair { padding: 20px 20px 16px; }
}
@media (max-width: 420px) {
  .summary { grid-template-columns: 1fr; }
  .stat-value.big { font-size: 24px; }
}
</style>
</head>
<body>
<header><h1>Mutu P2P prototype explorer</h1>
<p>Generated: @@GENERATED@@</p></header>
<main>
<div class="banner @@BANNER_CLASS@@"><strong>AGREEMENT: @@STATUS@@</strong><p>@@DETAIL@@</p></div>
@@SECTIONS@@
</main>
<footer>
<p>Page reloads every 5 seconds. Content updates only when explorer.py is running.</p>
<p>Reads status files only. State files stay closed.</p>
</footer>
</body>
</html>
""".replace("@@GENERATED@@", generated)
    page = page.replace("@@BANNER_CLASS@@", banner_class)
    page = page.replace("@@STATUS@@", html.escape(status))
    page = page.replace("@@DETAIL@@", html.escape(detail))
    page = page.replace("@@SECTIONS@@", sections)
    return page


def write_once(directory, output=OUTPUT_NAME):
    """Collect status files, render, and write the page atomically."""
    entries = collect(directory)
    page = render(entries)
    path = os.path.join(directory, output)
    tmp = path + ".tmp"
    with open(tmp, "w") as handle:
        handle.write(page)
    os.replace(tmp, path)
    return page


def main(argv=None):
    """Run the explorer generator loop."""
    parser = argparse.ArgumentParser(description="Mutu P2P prototype explorer")
    parser.add_argument("--dir", default=".", help="status file directory")
    parser.add_argument("--output", default=OUTPUT_NAME, help="page filename")
    parser.add_argument("--interval", type=float, default=REFRESH_SECONDS,
                        help="seconds between page writes")
    parser.add_argument("--once", action="store_true",
                        help="write one page and exit")
    args = parser.parse_args(argv)
    try:
        write_once(args.dir, args.output)
    except OSError as exc:
        print("Explorer write failed: %s" % exc)
        return 1
    if args.once:
        return 0
    print("Explorer running: %s (refresh %ss)" % (args.output, args.interval),
          flush=True)
    print("Close this window to stop updates.", flush=True)
    try:
        while True:
            time.sleep(args.interval)
            try:
                write_once(args.dir, args.output)
            except OSError as exc:
                print("Explorer write failed: %s" % exc, flush=True)
    except KeyboardInterrupt:
        print("Explorer stopped.", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
