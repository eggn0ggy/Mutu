"""Activation: bond escrow, credited-work windows, activation queue.

Prototype readings, not decided spec. Readings below are for founder
review. Activation is opt-in through ActivationConfig: chains without
an enabled config keep legacy behavior exactly, so existing tests and
demo runs stay unchanged. Chains with an enabled config use the
readings below.

Window: prototype window blocks from params, default 40. Two full
windows of credited work means work_blocks_required blocks with a
positive work claim after registration. A block counts when the
system is in the effective registry for that block and the block
work claim is positive. Work before registration does not count.

Credited work amount (v034 launch decision): qualification also
requires at least min_th_days TH-days of credited work, default
10. One window counts window_days days, default 28, so each
block adds claim times window_days over window_blocks TH-days,
where claim is credited TH/s for that block. Default shape:
80 blocks at 0.7 days per block spans 56 days, a Gamma-scale
1.2 TH/s claim totals 67.2 TH-days, and a 0.1 TH/s trickle
totals 5.6 TH-days and does not qualify at 80 blocks despite a
full bond. Continued credited work keeps accumulating, so a
small system qualifies later once the amount crosses the bar.
Seeded qualified_height records bypass the amount check, same
as bond and work blocks.
Attestation is deferred to a possible future upgrade and is not
a launch requirement. Work counts with or without attested
status. The attested flag grants no launch-path advantage.

Bond: BOND_AMOUNT coins, self-funded from escrowed work earnings.
Pre-activation work earnings fill escrow first, up to the bond.
Overflow past a full bond goes to the spendable balance. A full
escrow marks the bond posted. The bond stays locked while activated
and never enters the spendable balance. Conservation counts escrow
with balances and commons: balances plus commons plus escrow equals
total issued.

Payout gating: pre-activation systems earn the work slice only.
Producer payouts require activation. A pre-activation block
finder still mines, but the producer slice redirects into the
work pool for that block, so the finder earns a work share and
no producer share. No dividend slice exists in folded payouts.

Queue: qualification means bond posted, work blocks complete,
and TH-days at or past the minimum, recorded
at the block height where the second condition completes. Order is
first-in-first-out by qualification height, then registry order.
When the activated count is below the queue threshold, the queue is
off: every qualified pending system activates at the next block.
When the activated count reaches the threshold, the queue is on:
activations happen only at window boundaries, capped at floor
(queue_frac times activated count), minimum one per boundary.
The mainnet threshold is 1000. Tests use a lower threshold through
the config; the cap logic is identical.

Genesis: registry entries at genesis count as activated unless an
entry carries an explicit activated flag, with or without attested
status. Entries registered through transactions start
pre-activation. An entry upgraded through registration keeps prior
tracking. Attestation changes no activation timing.

Exit (v034 launch decision): exit notice in block H takes
effect at H plus two windows. Queue place drops at notice:
qualified_height clears and queue processing skips records with
a standing notice. During notice the system stays registered
and earns normally, activated or waiting. At effect block
start, before payouts, the registry entry leaves, escrow
releases to spendable balance in full, earnings forfeit is
zero, and the record marks exited with cooldown running two
windows past effect. Registration for an exited address or
identity rejects while height stands below cooldown end.
Rejoin after cooldown resets the record to fresh
pre-activation: escrow, work blocks, and TH-days restart at
zero, and the full bond, wait, and queue path runs again.
Waiting systems exit under the same rule, with partial escrow
releasing at effect.

State: activation records live beside the registry, never inside
registry entries, so persisted registry shape stays unchanged.
Records are fully derivable from chain history: escrow, work
blocks, qualification, activation, exit notice, effect, and
cooldown all recompute during replay.
"""

import math

from .params import WINDOW_BLOCKS

BOND_AMOUNT = 5.0
ACTIVATION_WORK_WINDOWS = 2
ACTIVATION_QUEUE_THRESHOLD = 1000
ACTIVATION_QUEUE_FRAC = 0.10
BOND_TOL = 1e-9
# v034 launch decision: minimum credited work amount for
# qualification, and days per window for TH-days accounting.
MIN_TH_DAYS = 10.0
WINDOW_DAYS = 28.0
TH_DAYS_TOL = 1e-9
# v034 launch decision: exit notice span and post-exit
# cooldown, in windows. Bond releases at effect, forfeit zero.
EXIT_NOTICE_WINDOWS = 2
EXIT_COOLDOWN_WINDOWS = 2


class ActivationConfig:
    """Activation parameters. Disabled by default (legacy behavior)."""

    def __init__(
        self,
        enabled=False,
        bond_amount=BOND_AMOUNT,
        work_windows=ACTIVATION_WORK_WINDOWS,
        window_blocks=WINDOW_BLOCKS,
        queue_threshold=ACTIVATION_QUEUE_THRESHOLD,
        queue_frac=ACTIVATION_QUEUE_FRAC,
        min_th_days=MIN_TH_DAYS,
        window_days=WINDOW_DAYS,
        exit_notice_windows=EXIT_NOTICE_WINDOWS,
        exit_cooldown_windows=EXIT_COOLDOWN_WINDOWS,
    ):
        self.enabled = bool(enabled)
        self.bond_amount = float(bond_amount)
        self.work_windows = int(work_windows)
        self.window_blocks = int(window_blocks)
        self.queue_threshold = int(queue_threshold)
        self.queue_frac = float(queue_frac)
        self.min_th_days = float(min_th_days)
        self.window_days = float(window_days)
        self.exit_notice_windows = int(exit_notice_windows)
        self.exit_cooldown_windows = int(exit_cooldown_windows)
        if self.window_blocks < 1 or self.window_days <= 0:
            raise ValueError("window blocks and window days must be positive")
        if self.min_th_days < 0:
            raise ValueError("minimum TH-days must not be negative")
        if self.exit_notice_windows < 0 or self.exit_cooldown_windows < 0:
            raise ValueError("exit spans must stay non-negative")

    @property
    def work_blocks_required(self):
        return self.work_windows * self.window_blocks


def window_of_height_config(height, window_blocks):
    """1-based window for a 1-based block height under a window size."""
    if height <= 0:
        return 0
    return (height - 1) // window_blocks + 1


def _exit_record_fields():
    return {
        "exit_notice_height": None,
        "exit_effect_height": None,
        "cooldown_until_height": None,
        "exited": False,
        "identity_pub": None,
    }


def new_pre_activation_record():
    record = {
        "activated": False,
        "bond_posted": False,
        "escrow": 0.0,
        "work_blocks": 0,
        "th_days": 0.0,
        "qualified_height": None,
        "activated_height": None,
    }
    record.update(_exit_record_fields())
    return record


def new_activated_record(activated_height=0):
    record = {
        "activated": True,
        "bond_posted": True,
        "escrow": 0.0,
        "work_blocks": 0,
        "th_days": 0.0,
        "qualified_height": None,
        "activated_height": activated_height,
    }
    record.update(_exit_record_fields())
    return record


def record_from_entry(entry, genesis):
    """Activation record for one registry entry.

    Genesis entries default to activated, unless an explicit
    activated flag says otherwise. Attested status changes no
    default. Non-genesis entries
    default to pre-activation. Explicit escrow, work_blocks,
    th_days, qualified_height, and activated_height fields in the
    entry are honored when present, so tests can seed
    near-qualification states through genesis entries.
    """
    if "activated" in entry:
        activated = bool(entry["activated"])
    elif genesis:
        activated = True
    else:
        activated = False
    if activated:
        record = new_activated_record(activated_height=0)
        if "activated_height" in entry and entry["activated_height"] is not None:
            record["activated_height"] = entry["activated_height"]
        _seed_exit_fields(record, entry)
        return record
    record = new_pre_activation_record()
    if isinstance(entry.get("escrow"), (int, float)) and not isinstance(
        entry.get("escrow"), bool
    ):
        record["escrow"] = float(entry["escrow"])
    if isinstance(entry.get("work_blocks"), int):
        record["work_blocks"] = entry["work_blocks"]
    th_days = entry.get("th_days")
    if (
        isinstance(th_days, (int, float))
        and not isinstance(th_days, bool)
        and 0 <= th_days <= 1e15
        and math.isfinite(th_days)
    ):
        record["th_days"] = float(th_days)
    if entry.get("qualified_height") is not None:
        record["qualified_height"] = entry["qualified_height"]
    if entry.get("bond_posted") is not None:
        record["bond_posted"] = bool(entry["bond_posted"])
    _seed_exit_fields(record, entry)
    return record


def _seed_exit_fields(record, entry):
    """Honor explicit identity and exit fields in a seeded entry.

    Test seeding only: consensus records derive exit fields from
    exit transactions during replay, never from registry entries
    a registration transaction can carry.
    """
    identity_pub = entry.get("identity_pub")
    if isinstance(identity_pub, str):
        record["identity_pub"] = identity_pub
    for field in (
        "exit_notice_height",
        "exit_effect_height",
        "cooldown_until_height",
    ):
        value = entry.get(field)
        if isinstance(value, int) and not isinstance(value, bool):
            record[field] = value
    if entry.get("exited") is not None:
        record["exited"] = bool(entry["exited"])


def initial_activation_for_registry(registry):
    """Activation map for a genesis registry, in registry order."""
    activation = {}
    for entry in registry:
        activation[entry["address"]] = record_from_entry(entry, genesis=True)
    return activation


def ensure_records(activation, registry):
    """Copy of activation with records for every registry address.

    Missing addresses gain pre-activation records, unless the
    registry entry carries explicit activation fields. Existing
    records are copied unchanged, so a legacy upgrade keeps prior
    tracking instead of resetting it. One exception: an exited
    record beside a registry entry means rejoin registration
    stands validated after cooldown, so the record resets to
    fresh pre-activation and the full path runs again. An exited
    record without a registry entry stays exited, so cooldown
    checks keep reading it.
    """
    result = {addr: dict(rec) for addr, rec in activation.items()}
    for entry in registry:
        addr = entry["address"]
        if addr not in result or result[addr].get("exited"):
            result[addr] = record_from_entry(entry, genesis=False)
    return result


def count_activated(activation, registry=None):
    """Activated count, restricted to registry addresses when given."""
    if registry is None:
        return sum(1 for rec in activation.values() if rec["activated"])
    return sum(
        1 for entry in registry if activation.get(entry["address"], {}).get("activated")
    )


def escrow_total(activation):
    return sum(rec.get("escrow", 0.0) for rec in activation.values())


def process_queue(activation, registry, height, config):
    """Activation set for one block, after queue processing.

    Returns a copy with newly activated records marked at this
    height. Input is never mutated. Qualification must already be
    recorded in the input: qualification from the current block
    takes effect at a later block, never the same block.
    """
    result = {addr: dict(rec) for addr, rec in activation.items()}
    order = {entry["address"]: idx for idx, entry in enumerate(registry)}
    pending = []
    for addr, idx in order.items():
        rec = result.get(addr)
        if rec is None or rec["activated"]:
            continue
        if rec.get("exited") or rec.get("exit_notice_height") is not None:
            # Queue place drops at exit notice and never returns
            # during notice, effect, or cooldown.
            continue
        if rec["qualified_height"] is None:
            continue
        pending.append((rec["qualified_height"], idx, addr))
    if not pending:
        return result
    pending.sort()
    activated_count = count_activated(result, registry)
    if activated_count < config.queue_threshold:
        for _height, _idx, addr in pending:
            result[addr]["activated"] = True
            result[addr]["activated_height"] = height
        return result
    prev_window = window_of_height_config(height - 1, config.window_blocks)
    cur_window = window_of_height_config(height, config.window_blocks)
    if cur_window == prev_window:
        return result
    cap = int(math.floor(config.queue_frac * activated_count))
    if cap < 1:
        cap = 1
    for _height, _idx, addr in pending[:cap]:
        result[addr]["activated"] = True
        result[addr]["activated_height"] = height
    return result


def split_work_earnings(work_pay, registry, activation_for_block, config):
    """Split total work earnings into spendable and escrowed parts.

    Returns (balance_adds, escrow_adds). Systems not yet activated
    escrow work earnings up to the bond, with or without attested
    status; overflow goes to the spendable balance. Activated
    systems keep full work earnings as spendable balance.
    """
    by_addr = {entry["address"]: entry for entry in registry}
    balance_adds = {}
    escrow_adds = {}
    for addr, amount in work_pay.items():
        entry = by_addr.get(addr)
        rec = activation_for_block.get(addr)
        if entry is not None and rec is not None and not rec["activated"]:
            before = rec.get("escrow", 0.0)
            room = config.bond_amount - before
            if room < 0.0:
                room = 0.0
            escrow_add = amount if amount < room else room
            balance_adds[addr] = amount - escrow_add
            escrow_adds[addr] = escrow_add
        else:
            balance_adds[addr] = amount
            escrow_adds[addr] = 0.0
    return balance_adds, escrow_adds


def update_after_block(activation_for_block, registry, claims, escrow_adds, height, config):
    """Activation map after one block, with tracking advanced.

    Work blocks count for not yet activated systems with a
    positive claim in this block, with or without attested status.
    TH-days accumulate claim times window_days over window_blocks
    per block (v034), claim in credited TH/s, for the same
    not-yet-activated systems. Escrow advances by the split
    amounts. Qualification records the height where bond, work
    blocks, and TH-days all complete. Activated records stay
    frozen.
    """
    result = {addr: dict(rec) for addr, rec in activation_for_block.items()}
    for entry in registry:
        addr = entry["address"]
        rec = result.get(addr)
        if rec is None:
            rec = record_from_entry(entry, genesis=False)
            result[addr] = rec
        if rec["activated"] or rec.get("exited"):
            continue
        claim = claims.get(addr, 0.0)
        if claim > 0:
            rec["work_blocks"] = rec.get("work_blocks", 0) + 1
            rec["th_days"] = rec.get("th_days", 0.0) + (
                claim * config.window_days / config.window_blocks
            )
        escrow_add = escrow_adds.get(addr, 0.0)
        if escrow_add:
            total = rec.get("escrow", 0.0) + escrow_add
            if total > config.bond_amount:
                total = config.bond_amount
            rec["escrow"] = total
        if rec["escrow"] >= config.bond_amount - BOND_TOL:
            rec["bond_posted"] = True
        if (
            rec["bond_posted"]
            and rec.get("work_blocks", 0) >= config.work_blocks_required
            and rec.get("th_days", 0.0) >= config.min_th_days - TH_DAYS_TOL
            and rec.get("qualified_height") is None
            and rec.get("exit_notice_height") is None
        ):
            # No qualification under a standing exit notice:
            # queue place dropped at notice stays dropped, even
            # though escrow and work keep counting during notice.
            rec["qualified_height"] = height
    return result


def due_exit_addresses(activation, height):
    """Addresses whose exit effect lands at or before height.

    Effect heights derive from notice height plus the notice
    span, and blocks replay in height order, so effect lands
    exactly on its height in honest replay. At-or-before keeps
    the transition total if a seeded record carries a past
    effect height. Exited records never transition twice.
    """
    due = []
    for addr, rec in (activation or {}).items():
        if rec.get("exited"):
            continue
        effect = rec.get("exit_effect_height")
        if rec.get("exit_notice_height") is None or effect is None:
            continue
        if isinstance(effect, int) and effect <= height:
            due.append(addr)
    return due


def apply_due_exits(activation, height):
    """Exit effect transition at block start. Returns (records, releases).

    Releases map address to escrow amount moving to spendable
    balance at this height, in full, with zero earnings
    forfeit. Records mark exited, deactivated, bond unposted,
    escrow zero, queue place cleared. Notice, effect, and
    cooldown heights stay on the record for cooldown checks.
    Input is never mutated.
    """
    result = {addr: dict(rec) for addr, rec in (activation or {}).items()}
    releases = {}
    for addr in due_exit_addresses(result, height):
        rec = result[addr]
        releases[addr] = float(rec.get("escrow", 0.0))
        rec["escrow"] = 0.0
        rec["activated"] = False
        rec["bond_posted"] = False
        rec["qualified_height"] = None
        rec["exited"] = True
    return result, releases


def apply_exit_notices(activation, notices, height, config):
    """Record exit notices from one block. Returns a copy.

    Notices list (address, identity_pub) pairs already validated
    against parent state. Effect lands at height plus notice
    windows times window blocks; cooldown ends at effect plus
    cooldown windows times window blocks. Queue place drops
    immediately through qualified_height clearing. Activated
    status, escrow, and earnings stand unchanged during notice.
    """
    result = {addr: dict(rec) for addr, rec in (activation or {}).items()}
    effect = height + config.exit_notice_windows * config.window_blocks
    cooldown_until = (
        effect + config.exit_cooldown_windows * config.window_blocks
    )
    for addr, identity_pub in notices:
        rec = result.get(addr)
        if rec is None:
            rec = new_pre_activation_record()
            result[addr] = rec
        rec["exit_notice_height"] = height
        rec["exit_effect_height"] = effect
        rec["cooldown_until_height"] = cooldown_until
        rec["qualified_height"] = None
        if identity_pub:
            rec["identity_pub"] = identity_pub
    return result
