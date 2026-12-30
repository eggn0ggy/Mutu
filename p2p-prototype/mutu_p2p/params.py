"""Protocol parameters for the Mutu P2P prototype.

Values mirror spec v0.5.2 as implemented by the frozen testnet (v057).
Nothing here changes consensus. Prototype-only deviations from mainnet
behavior are marked PROTOTYPE and documented in the README.
"""

# Issuance schedule: coins per block, epochs 0-9, then tail forever.
SCHEDULE = [8, 12, 18, 26, 26, 18, 12, 8, 4, 2]
TAIL_SUBSIDY = 1.0

# Credited-work cap per system by epoch: the 80W watt cap expressed as a
# frozen TH/s schedule. Tail era keeps the epoch-9 cap.
CAP_SCHEDULE = [4.57, 5.38, 6.33, 7.44, 8.76, 10.30, 12.12, 14.26, 16.78, 19.74]

EPOCH_WINDOWS = 10
WINDOW_BLOCKS = 40

COMMONS_FRAC = 0.02
PRODUCER_FRAC = 0.49
WORK_FRAC = 0.51
DIV_FRAC = 0.0
# Folded payouts (v018, Oct 31, 2026): after 2% commons off the top,
# remainder 49% producer (+fees) / 51% work. No separate dividend.
# Totals: commons 2%, producer 48.02%, work 49.98%. Never 49+51+2=102.

MIN_FEE = 0.05  # legacy transfer path only; UTXO fees are rate-based

# UTXO parameters (v018). Integer units only in UTXO consensus.
UNITS_PER_COIN = 100_000_000
DUST_UNITS = 1_000
FEE_RATE_FLOOR_UNITS_PER_VB = 1
MATURITY_BLOCKS_MAINNET = 4_032
# Prototype settlement delay is one prototype window (WINDOW_BLOCKS),
# same rule as mainnet 4,032 blocks scaled so settlement can be tested.
# Mainnet maturity = window_end + 4,032; prototype maturity =
# window_end + WINDOW_BLOCKS. See mutu_p2p/utxo.py.

PROTOCOL_VERSION = 1

# Peer limits from the approved design.
MAX_PEERS_OUT = 8
MAX_PEERS_IN = 32

# Eclipse-resistance peer selection (v028, proposal under founder
# trust instruction, veto stands; peer policy only, no consensus
# effect). Address book split: new table holds gossiped addresses
# never connected to, tried table holds addresses with a completed
# outbound handshake. Per-source caps bound poisoning from one
# gossip source. Anchors are long-lived outbound peers redialed
# first after a restart. One feeler slot probes a new address
# without holding a regular outbound slot.
MAX_NEW_ADDRS = 1000
MAX_TRIED_ADDRS = 256
MAX_NEW_PER_SOURCE = 64
MAX_OUTBOUND_PER_SOURCE = 2
MAX_ANCHORS = 4
MAX_ANCHORS_PER_SOURCE = 2
MAX_FEELERS = 1
MAX_ADDR_ACCEPTED_PER_CONN = 100
ADDR_RETRY_BACKOFF_SEC = 60.0
FEELER_INTERVAL_SEC = 120.0
MAX_ADDR_LEN = 128

# Message and mempool bounds.
MAX_BLOCK_BYTES = 2 * 1024 * 1024
# Registration cap per block (v034 launch decision): consensus
# rule, enforced in registration resolution so block validation
# and replay reject an over-cap block. Template packing takes
# at most this many registrations and leaves the rest pooled.
# The mempool registration cap below stays a separate relay
# policy bound.
MAX_REGISTRATIONS_PER_BLOCK = 20
MAX_MEMPOOL_TXS = 1000
MAX_HEADERS_PER_MSG = 200
MAX_ADDRS_PER_MSG = 10
# Non-binding template safety ceiling only, NOT a consensus cap.
# Block validity is decided by the 2 MB serialized-byte cap, so size,
# not count, decides throughput. No binding per-block tx-count cap.
MAX_TXS_PER_BLOCK = 10000
MAX_MEMPOOL_BYTES = 10 * 1024 * 1024
MAX_ORPHANS = 100

# Misbehavior handling.
BAN_THRESHOLD = 10
MAX_MSG_PER_SEC = 100

# Resource bounds (v030). Every value in this block stands as a
# proposal under the founder trust instruction, veto stands.
# Peer policy and local resource policy only: no issuance, payout,
# cap, queue, bond, or registration rule changes. Structural field
# checks in validation.py close proven crash and bloat holes;
# size, rate, and count caps here bound work a single peer, miner
# session, or stored file can force.
MAX_TX_BYTES = 512 * 1024          # one pooled transaction, any kind
MAX_REGISTRATIONS_IN_MEMPOOL = 100  # free registrations cannot fill pool
MAX_MEMPOOL_AGE_SEC = 72 * 3600    # pooled entries expire after 3 days
MAX_SYNC_MSG_PER_SEC = 500         # block plus headers messages per peer
SYNC_BURST = 2000                 # token bucket burst for chain sync
MAX_ORPHAN_BLOCK_BYTES = 32 * 1024 * 1024  # orphan block pool byte cap
# Side-branch pruning depth (v034 launch decision): node storage
# policy only, never consensus. Side-branch block bodies at
# height <= tip height minus this depth delete from the block
# store; headers stay for fork choice and missing-body requests.
# Active-chain bodies and genesis never prune. The depth value
# stands as a proposal parameter, open to retuning; ChainState
# accepts a per-node override, with None or 0 disabling pruning
# for development.
SIDE_BRANCH_PRUNE_DEPTH = 100
MAX_ORPHANS_PER_PEER = 25          # orphan blocks plus headers per peer
MAX_PARTIAL_MSG_SEC = 60.0         # slow-loris partial line deadline
MAX_TRANSPORT_CONNS = 128          # sockets per transport listener
MAX_STRATUM_LINE_BYTES = 64 * 1024
MAX_STRATUM_SESSIONS = 64
STRATUM_IDLE_SEC = 300.0
MAX_STRATUM_MSG_PER_SEC = 100      # per miner session
MAX_DIAGNOSE_BYTES = 10 * 1024 * 1024  # AxeOS diagnose file rotation cap
MAX_STATE_FILE_BYTES = 512 * 1024 * 1024  # stored state read cap
MAX_GUIDED_STATE_BYTES = 64 * 1024

# PROTOTYPE: initial proof-of-work difficulty (8 leading zero
# bits). Difficulty adjustment runs by default (v034 launch
# decision) with initial bits at this scaled prototype value, so
# CPU mining stays instant inside the first retarget interval.
# Explicit legacy fixed-difficulty mode also mines at this value.
# See mutu_p2p/difficulty.py.
TARGET_BITS = 8

# PROVISIONAL launch initial bits: 49 leading zero bits, from
# simulation of one Gamma-scale miner (about 1.1 TH/s) converging
# near 10-minute spacing. Provisional only. Calibration against
# real Gamma hardware stands deferred, and no default path uses
# this value yet: prototype initial bits stay at TARGET_BITS.
LAUNCH_INITIAL_BITS_PROVISIONAL = 49

# Difficulty adjustment (v029, default-on v034). Target spacing
# follows the spec: 10-minute blocks. Retargets run every
# RETARGET_INTERVAL blocks and move difficulty by at most
# MAX_RETARGET_BITS_STEP bits (a factor of 4) per interval.
# Retarget endpoints use medians over MEDIAN_TIME_WINDOW headers,
# and a block timestamp must exceed the median of the previous
# MEDIAN_TIME_WINDOW timestamps and stay within MAX_FUTURE_SEC of
# local time. MAX_FUTURE_SEC names the pre-v029 future limit.
# No emergency difficulty drop exists (v034 launch decision):
# a timestamp-triggered drop pays miners for waiting or for
# future-dating, and bond plus 56-day activation gives the
# miner population inertia against sudden collapse, so the
# bounded retarget step stands as the only downward path.
TARGET_SPACING_SEC = 600
RETARGET_INTERVAL = 100
MAX_RETARGET_BITS_STEP = 2
MEDIAN_TIME_WINDOW = 11
MAX_FUTURE_SEC = 7200
MIN_BITS = 1
MAX_BITS = 128

# PROTOTYPE: fixed genesis timestamp, so every node builds identical genesis.
GENESIS_TIMESTAMP = 1761696000

# Comparison tolerances for float payout math.
TOL = 1e-6
CLAIM_TOL = 1e-9


def window_of_height(height):
    """1-based window for a 1-based block height. Genesis (0) has none."""
    if height <= 0:
        return 0
    return (height - 1) // WINDOW_BLOCKS + 1


def epoch_of_height(height):
    window = window_of_height(height)
    if window <= 0:
        return 0
    return (window - 1) // EPOCH_WINDOWS


def subsidy_of_height(height):
    epoch = epoch_of_height(height)
    if epoch < len(SCHEDULE):
        return SCHEDULE[epoch]
    return TAIL_SUBSIDY


def cap_of_height(height):
    epoch = epoch_of_height(height)
    if epoch < len(CAP_SCHEDULE):
        return CAP_SCHEDULE[epoch]
    return CAP_SCHEDULE[-1]
