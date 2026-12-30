"""Difficulty adjustment and timestamp rules (v029, default-on v034).

Launch-shaped proof-of-work difficulty, on by default (v034
launch decision): DifficultyConfig enables unless constructed
with enabled=False, and ChainState, Node, and header/block
validation resolve a missing config (None) to the default
enabled config. Default initial bits stay at the scaled
prototype value TARGET_BITS, so CPU mining stays instant inside
the first retarget interval. LAUNCH_INITIAL_BITS_PROVISIONAL in
params records the provisional launch value from simulation,
pending calibration against real Gamma hardware; no default
path uses that value yet. Explicit enabled=False selects legacy
fixed difficulty (TARGET_BITS) for test and development chains:
legacy headers carry no bits field and the after-parent
timestamp rule applies exactly. With difficulty on, every
non-genesis header carries a bits field (genesis stays exempt),
validation requires bits to equal the value computed from
ancestor headers, proof of work checks against that value, and
fork choice sums 2**bits per block, so cumulative work decides,
never block count alone.

Retarget rule. Difficulty holds constant inside an interval and
adjusts at heights divisible by the interval. The adjustment reads
the median timestamp of the first median_window headers in the
closing interval and the median timestamp of the last
median_window headers, compares the span against the expected
span at target spacing, and moves bits by the nearest whole bit,
clamped to max_step bits per interval and to the min/max bits
bounds. Median endpoints blunt boundary gaming: one header at an
interval edge cannot move a median, and a future-stuffed edge
header cannot inflate the next interval span the way a single
first/last timestamp pair allows. Integer comparisons decide the
step, so every node computes the identical value with no float
rounding differences.

Timestamp rule with difficulty on. A block timestamp must
exceed the median of the previous median_window timestamps
(median-time-past) and stay within max_future_sec of local time.
A single future-dated block therefore cannot force descendant
timestamps forward: honest timestamps near local time stay valid
once the median window holds honest headers. Legacy mode keeps
the stricter after-parent rule.

Parameter status. Target spacing (600 seconds) follows the spec.
Interval, step bound, median window, future limit, and bits
bounds stand as proposals under the founder trust instruction,
veto stands. Initial bits calibration for launch stays deferred
to real Gamma hardware; the provisional simulation value sits
in params as LAUNCH_INITIAL_BITS_PROVISIONAL.

No emergency difficulty drop (v034 launch decision, explicit
rejection). No rule here lowers bits inside an interval after
a long timestamp gap, and a slow interval moves bits by the
bounded retarget step only. A timestamp-triggered drop pays
miners for waiting or for future-dating, so waiting becomes a
mining strategy. Bond escrow plus the 56-day credited-work
activation path also give the miner population inertia: the
activated set cannot turn over instantly, so a sudden hashrate
collapse reads as a bounded shock for the retarget to absorb,
not a cliff needing an emergency path. Spec shape holds:
difficulty starts at a minimum and adjusts normally, so one
small rig can carry the chain at the start.

Honest limits. Majority timestamp lying stays outside the model,
as in Bitcoin: sustained colluding timestamps can push difficulty
away from wall-clock spacing, bounded by the step clamp per
interval. A hashrate collapse far below the calibrated level
stretches the closing interval in wall-clock time before any
downward retarget can land. Simulation verifies convergence after
bounded shocks; real scale stays unproven.
"""

from .params import (
    MAX_BITS,
    MAX_FUTURE_SEC,
    MAX_RETARGET_BITS_STEP,
    MEDIAN_TIME_WINDOW,
    MIN_BITS,
    RETARGET_INTERVAL,
    TARGET_BITS,
    TARGET_SPACING_SEC,
)


class DifficultyConfig:
    """Difficulty parameters. Enabled by default (v034).

    enabled=False selects legacy fixed-difficulty mode for test
    and development chains. Initial bits default to the scaled
    prototype value TARGET_BITS, not the provisional launch
    value, pending real-hardware calibration.
    """

    def __init__(
        self,
        enabled=True,
        initial_bits=TARGET_BITS,
        interval=RETARGET_INTERVAL,
        spacing_sec=TARGET_SPACING_SEC,
        max_step=MAX_RETARGET_BITS_STEP,
        median_window=MEDIAN_TIME_WINDOW,
        max_future_sec=MAX_FUTURE_SEC,
        min_bits=MIN_BITS,
        max_bits=MAX_BITS,
    ):
        self.enabled = bool(enabled)
        self.initial_bits = int(initial_bits)
        self.interval = int(interval)
        self.spacing_sec = int(spacing_sec)
        self.max_step = int(max_step)
        self.median_window = int(median_window)
        self.max_future_sec = int(max_future_sec)
        self.min_bits = int(min_bits)
        self.max_bits = int(max_bits)
        if self.interval <= self.median_window:
            raise ValueError("retarget interval must exceed median window")
        if self.median_window < 1 or self.spacing_sec < 1:
            raise ValueError("median window and spacing must be positive")
        if not (1 <= self.min_bits <= self.initial_bits <= self.max_bits <= 256):
            raise ValueError("bits bounds out of order")
        if self.max_step < 1 or self.max_future_sec < 0:
            raise ValueError("step bound and future limit out of range")

    def to_dict(self):
        return {
            "enabled": self.enabled,
            "initial_bits": self.initial_bits,
            "interval": self.interval,
            "spacing_sec": self.spacing_sec,
            "max_step": self.max_step,
            "median_window": self.median_window,
            "max_future_sec": self.max_future_sec,
            "min_bits": self.min_bits,
            "max_bits": self.max_bits,
        }

    @classmethod
    def from_dict(cls, data):
        """Config from a stored dict, or None on malformed input."""
        if not isinstance(data, dict):
            return None
        try:
            return cls(
                enabled=data["enabled"] is True,
                initial_bits=data["initial_bits"],
                interval=data["interval"],
                spacing_sec=data["spacing_sec"],
                max_step=data["max_step"],
                median_window=data["median_window"],
                max_future_sec=data["max_future_sec"],
                min_bits=data["min_bits"],
                max_bits=data["max_bits"],
            )
        except (KeyError, TypeError, ValueError, OverflowError):
            return None


def difficulty_on(config):
    return config is not None and getattr(config, "enabled", False)


def config_or_default(config):
    """Config with None resolved to the default enabled config.

    ChainState, Node, and header/block validation share this
    resolution, so a missing config means difficulty on (v034)
    everywhere, and only an explicit enabled=False config selects
    legacy fixed difficulty.
    """
    if config is None:
        return DifficultyConfig()
    return config


def bits_of_header(header, default=TARGET_BITS):
    """Bits claimed by a header, clamped to a safe range.

    Unvalidated or persisted headers reach work summation through
    this path, so a hostile bits value can never force a giant
    integer. Validated headers carry exact required bits already.
    """
    if isinstance(header, dict):
        bits = header.get("bits")
        if isinstance(bits, int) and not isinstance(bits, bool):
            return max(0, min(256, bits))
    return default


def median_timestamp(timestamps):
    """Median with the Bitcoin index rule: sorted middle-upper."""
    ordered = sorted(timestamps)
    return ordered[len(ordered) // 2]


def median_time_past(ancestor_headers, config):
    """Median of the last median_window ancestor timestamps."""
    window = ancestor_headers[-config.median_window:]
    return median_timestamp([h["timestamp"] for h in window])


def _step_for_span(expected, actual, max_step):
    """Nearest whole-bit step for expected/actual, clamped.

    Step s applies when 2**(s - 0.5) <= expected/actual <
    2**(s + 0.5). Squared integer comparisons keep the result
    exact and identical on every platform. A non-positive actual
    span counts as maximally fast.
    """
    if actual <= 0:
        return max_step
    # Compare (expected/actual)**2 against 2**(2s+1) boundaries.
    ratio_sq_num = expected * expected
    ratio_sq_den = actual * actual
    for step in range(max_step, -max_step - 1, -1):
        # Lower boundary for this step: ratio >= 2**(step - 0.5),
        # squared: ratio_sq >= 2**(2*step - 1).
        power = 2 * step - 1
        if power >= 0:
            if ratio_sq_num >= ratio_sq_den * (1 << power):
                return step
        else:
            if ratio_sq_num * (1 << (-power)) >= ratio_sq_den:
                return step
    return -max_step


def required_bits(ancestor_headers, config):
    """Bits required for the block after the given ancestors.

    ancestor_headers runs genesis first, parent last, so the next
    height equals the ancestor count. Inside an interval, parent
    bits carry forward. At a retarget height, median endpoints of
    the closing interval decide the bounded step.
    """
    height = len(ancestor_headers)
    parent = ancestor_headers[-1]
    parent_bits = bits_of_header(parent, default=config.initial_bits)
    if height < config.interval or height % config.interval != 0:
        return parent_bits
    window = ancestor_headers[-config.interval:]
    width = config.median_window
    start_med = median_timestamp([h["timestamp"] for h in window[:width]])
    end_med = median_timestamp([h["timestamp"] for h in window[-width:]])
    span_blocks = config.interval - width
    expected = span_blocks * config.spacing_sec
    actual = end_med - start_med
    step = _step_for_span(expected, actual, config.max_step)
    return max(config.min_bits, min(config.max_bits, parent_bits + step))
