"""Commons spending proposal and exit rule record (v032, v034).

Design status split by decision. Exit stands wired into
consensus (v034 launch decision): exit notice transaction,
two-window notice span, bond release at effect with zero
earnings forfeit, queue place dropped at notice, two-window
cooldown, full-path rejoin. Consensus code lives in
exit_tx.py, activation.py, and validation.py state
preparation. Exit logic in this module stays as the tested
rule-shape record behind that wiring; no chain path reads
this module for exit validity.

Commons spending stays proposal only, and commons stays
locked (v034 launch decision): commons outputs carry the
commons lock and reject every spend attempt, for activated,
waiting, and exited systems alike. Commons balance only
grows. Proposal evaluation in this module carries zero
consensus effect: enabling the proposal config changes no
block validity, no balance, and no coin lock. Wiring commons
spending into consensus needs a later decision plus new
transaction types, replay validation, mempool rules, template
packing, and coin lock transitions.

Commons proposal shape, retained for that later decision:

- One identity, one vote, among activated systems. Spec
  snapshot language says registered systems; activated-only
  voting stands as a proposal deviation for founder review,
  because registration alone costs nothing and a registered
  majority can mint at zero bond cost.
- Vote delay: a proposal created in window W becomes
  executable no earlier than window W plus the delay.
  Delay gives opposition time to organize and gives every
  node the same tally window.
- Spend cap: commons spending inside one window caps at a
  fraction of commons balance at window start. Proposal
  fraction: 25 percent per window. A captured vote drains
  slowly, never in one block.
- Quorum plus majority: votes cast must reach a quorum
  fraction of activated systems, and yes votes must exceed
  no votes. Proposal quorum: one half.
- Commons spending can misdirect funds at worst. Commons
  holds no power over issuance, cap, payouts, eligibility,
  or consensus rules, under every option.

Exit rule shape, as wired:

- Notice first: exit notice in block H takes effect after
  the notice span. Notice span: 2 windows.
- Bond releases at exit effect, never at notice. Earnings
  forfeit: none. Spendable balance, escrow overflow, and
  settled work earnings stay with the exiting system.
- Queue place forfeits at notice. A waiting system cannot
  exit, rejoin, and keep or improve queue position.
- Rejoin restarts the full path: fresh bond escrow, full
  credited-work wait, queue entry at the back. Cooldown
  after exit adds a further span before rejoin registration
  counts. Cooldown: 2 windows.
- Anti-gaming limit, stated plainly: identity creation
  costs nothing, so exit rules cannot stop a fresh identity.
  Bond, wait, and queue price a fresh identity. Exit rules
  only stop one identity from cycling faster than the
  standard path, and stop bond release from funding instant
  re-entry under the same identity.
"""

# Proposal parameters for commons; exit spans match wired
# consensus defaults in activation.py. Window counts follow the
# prototype window abstraction; mainnet windows run longer.
COMMONS_VOTE_DELAY_WINDOWS = 1
COMMONS_CAP_FRAC_PER_WINDOW = 0.25
COMMONS_QUORUM_FRAC = 0.5
EXIT_NOTICE_WINDOWS = 2
EXIT_COOLDOWN_WINDOWS = 2


class CommonsExitProposalConfig:
    """Proposal parameters. Disabled by default.

    Enabled flag gates proposal evaluation only. No chain
    path reads the flag, so enabling the flag changes no
    block validity and no balance. Exit consensus reads
    activation config spans, never this config.
    """

    def __init__(
        self,
        enabled=False,
        commons_vote_delay_windows=COMMONS_VOTE_DELAY_WINDOWS,
        commons_cap_frac=COMMONS_CAP_FRAC_PER_WINDOW,
        commons_quorum_frac=COMMONS_QUORUM_FRAC,
        exit_notice_windows=EXIT_NOTICE_WINDOWS,
        exit_cooldown_windows=EXIT_COOLDOWN_WINDOWS,
    ):
        self.enabled = bool(enabled)
        self.commons_vote_delay_windows = int(commons_vote_delay_windows)
        self.commons_cap_frac = float(commons_cap_frac)
        self.commons_quorum_frac = float(commons_quorum_frac)
        self.exit_notice_windows = int(exit_notice_windows)
        self.exit_cooldown_windows = int(exit_cooldown_windows)
        if self.commons_vote_delay_windows < 0:
            raise ValueError("vote delay must stay non-negative")
        if not 0 < self.commons_cap_frac <= 1:
            raise ValueError("commons cap fraction out of bounds")
        if not 0 < self.commons_quorum_frac <= 1:
            raise ValueError("commons quorum fraction out of bounds")
        if self.exit_notice_windows < 0 or self.exit_cooldown_windows < 0:
            raise ValueError("exit spans must stay non-negative")


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def evaluate_commons_spend(
    config,
    proposal,
    votes,
    activated_addrs,
    commons_balance_units,
    window_start_balance_units,
    spent_this_window_units,
    current_window,
):
    """Evaluate one commons spend proposal. Returns (ok, reason, tally).

    Proposal fields: recipient, amount_units, created_window.
    Votes map address to boolean. Only activated addresses
    count; duplicate identity votes collapse through the map
    shape; votes from outside the activated set ignore.
    Amounts hold integer units. Every rejection names a
    reason; no path raises on malformed proposal input.
    """
    tally = {"yes": 0, "no": 0, "activated": 0, "cap_units": 0}
    if config is None or not config.enabled:
        return False, "commons proposal disabled", tally
    if not isinstance(proposal, dict):
        return False, "proposal malformed", tally
    amount = proposal.get("amount_units")
    created = proposal.get("created_window")
    recipient = proposal.get("recipient")
    if not _is_int(amount) or amount <= 0:
        return False, "proposal amount malformed", tally
    if not _is_int(created) or created < 0:
        return False, "proposal window malformed", tally
    if not isinstance(recipient, str) or not recipient:
        return False, "proposal recipient malformed", tally
    if not _is_int(current_window) or current_window < 0:
        return False, "current window malformed", tally
    for value in (
        commons_balance_units,
        window_start_balance_units,
        spent_this_window_units,
    ):
        if not _is_int(value) or value < 0:
            return False, "commons balance malformed", tally
    activated = set(activated_addrs or ())
    tally["activated"] = len(activated)
    if not activated:
        return False, "no activated voters", tally
    if current_window < created + config.commons_vote_delay_windows:
        return False, "vote delay not elapsed", tally
    cap_units = int(window_start_balance_units * config.commons_cap_frac)
    tally["cap_units"] = cap_units
    if spent_this_window_units + amount > cap_units:
        return False, "commons window cap exceeded", tally
    if amount > commons_balance_units:
        return False, "commons balance insufficient", tally
    if not isinstance(votes, dict):
        return False, "votes malformed", tally
    for addr, choice in votes.items():
        if addr not in activated or not isinstance(choice, bool):
            continue
        if choice:
            tally["yes"] += 1
        else:
            tally["no"] += 1
    cast = tally["yes"] + tally["no"]
    quorum = int(len(activated) * config.commons_quorum_frac)
    if len(activated) * config.commons_quorum_frac > quorum:
        quorum += 1
    if cast < quorum:
        return False, "commons quorum not reached", tally
    if tally["yes"] <= tally["no"]:
        return False, "commons majority not reached", tally
    return True, "", tally


def plan_exit(
    config,
    record,
    notice_window,
    bond_units,
    spendable_units,
    escrow_overflow_units,
):
    """Exit timeline for one system. Returns (ok, reason, plan).

    Record fields read: activated, qualified_height. Plan
    fields: notice_window, exit_window, bond_release_window,
    bond_release_units, earnings_kept_units,
    earnings_forfeit_units (always zero), queue_place_kept
    (always false), rejoin_earliest_window,
    rejoin_restarts_full_path (always true).
    """
    plan = {}
    if config is None or not config.enabled:
        return False, "exit proposal disabled", plan
    if not isinstance(record, dict):
        return False, "record malformed", plan
    if not _is_int(notice_window) or notice_window < 0:
        return False, "notice window malformed", plan
    for value in (bond_units, spendable_units, escrow_overflow_units):
        if not _is_int(value) or value < 0:
            return False, "exit amount malformed", plan
    exit_window = notice_window + config.exit_notice_windows
    plan = {
        "notice_window": notice_window,
        "exit_window": exit_window,
        "bond_release_window": exit_window,
        "bond_release_units": bond_units,
        "earnings_kept_units": spendable_units + escrow_overflow_units,
        "earnings_forfeit_units": 0,
        "queue_place_kept": False,
        "rejoin_earliest_window": exit_window
        + config.exit_cooldown_windows,
        "rejoin_restarts_full_path": True,
        "was_activated": bool(record.get("activated")),
        "was_waiting": (
            not record.get("activated")
            and record.get("qualified_height") is not None
        ),
    }
    return True, "", plan


def rejoin_allowed(config, exit_window, current_window, full_path_complete):
    """True only after cooldown plus a full fresh activation path.

    full_path_complete means fresh bond escrow filled, full
    credited-work wait served, and queue admission reached
    under standard rules. Cooldown alone never reactivates,
    and exit never shortens the standard path.
    """
    if config is None or not config.enabled:
        return False, "exit proposal disabled"
    if not _is_int(exit_window) or not _is_int(current_window):
        return False, "window malformed"
    if current_window < exit_window + config.exit_cooldown_windows:
        return False, "exit cooldown not elapsed"
    if not full_path_complete:
        return False, "full activation path not complete"
    return True, ""
