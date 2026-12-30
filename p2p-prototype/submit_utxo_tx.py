"""Submit one UTXO transaction over the peer wire.

Run from the prototype folder, with node A running:

    python submit_utxo_tx.py

Default submission: 1.23456789 mutu (123,456,789 units) from the
demo seed mutu-demo-node-a to the demo seed mutu-demo-node-b,
change back to the sender, fee raised to the rate floor when the
requested fee falls below it. A serialized UTXO transaction with
one input and two outputs measures about 623 bytes, so the rate
floor at 1 unit per byte is about 623 units: a requested fee of
250 units alone falls below the floor and gets rejected. The
script raises the fee to the floor and prints both numbers, so
the submitted fee is never below the floor.

Peer-wire path (default): a relay-only node dials node A on
127.0.0.1:18001, syncs blocks over the peer protocol, picks the
first mature spendable output for the sender, builds the
transaction, pools it locally, and relays it over the wire. The
running node stays running; no state file is read and no process
is stopped.

Genesis registry: the live axeos run uses DAA, where the
registry starts empty and grows through registrations recorded
in blocks, so the default genesis list is empty and correct
there. A demo-registry chain (genesis systems known at genesis)
needs those systems for block validation during sync: pass
--demo-registry for the two demo seeds, or --genesis-seeds
with seed:device_th pairs. Without the right genesis list,
block validation fails and sync stays at height 0.

State-file path (fallback): --state-file points at a stopped
node state file. Blocks from that file replay first, then the
peer-wire sync brings the chain up to the live tip before any
output is picked. A state file alone never submits: submission
still needs a live peer. When the peer is unreachable and a
state file was given, the transaction is built and printed, and
the script exits without submitting.

Failure is explicit: when no mature spendable output exists
(for example height below 80 in the prototype, where window 1
maturity is window_end 40 + delay 40 = 80), the script prints
the height, the spendable total, and the locked total, and
exits without submitting an immature transaction.

v020 sync visibility: the sync loop prints progress every
10 seconds (height, target, peers, banned count), so a stall
is visible instead of silent, and reconnects when the peer
drops for a reason other than a local ban. Block and headers
messages are exempt from the peer flood limit in node.py,
because a burst sync of a chain longer than the per-second
limit used to ban the sync peer mid-download.

No output in this script uses first- or second-person wording.
"""

import argparse
import secrets
import sys
import time
from decimal import Decimal, InvalidOperation

from mutu_p2p.activation import ActivationConfig
from mutu_p2p.difficulty import DifficultyConfig
from mutu_p2p.node import Node
from mutu_p2p.persist import apply_state, load_state
from mutu_p2p.signing import keypair_from_seed
from mutu_p2p.transport import SocketTransport
from mutu_p2p.utxo import (
    DUST_UNITS,
    LOCK_ESCROW,
    LOCK_SPENDABLE,
    UNITS_PER_COIN,
    create_utxo_tx,
    tx_size_bytes,
)

DEFAULT_SEED = "mutu-demo-node-a"
DEFAULT_TO_SEED = "mutu-demo-node-b"
DEFAULT_PEER = "127.0.0.1:18001"
DEFAULT_AMOUNT = "1.23456789"
DEFAULT_FEE_UNITS = 250
DEFAULT_MIN_HEIGHT = 80


def coins(units):
    """Exact decimal coins for integer units, 8 places, no floats."""
    whole, frac = divmod(int(units), UNITS_PER_COIN)
    return "%d.%08d" % (whole, frac)


def parse_amount_units(text):
    try:
        value = Decimal(text)
    except InvalidOperation:
        raise ValueError("amount is not a decimal number: %s" % text)
    if value <= 0:
        raise ValueError("amount must be positive")
    units = value * UNITS_PER_COIN
    if units != units.to_integral_value():
        raise ValueError("amount has more than 8 decimal places: %s" % text)
    return int(units)


def build_with_fee(priv, pub, outpoint, sender, recipient, payment, fee_request):
    """Build a tx with fee raised to the rate floor when needed.

    Returns (tx, fee_units, size_bytes). Fee is not a tx field:
    fee = input amount - payment - change. Size depends on the
    input/output structure, not on the fee, so the loop settles
    in at most a few passes when the change digit count shifts.
    """
    input_amount = outpoint[2]
    fee = int(fee_request)
    tx = None
    size = 0
    for _ in range(5):
        change = input_amount - payment - fee
        if change < DUST_UNITS:
            raise ValueError(
                "change %d units is below dust %d units for input %d units"
                % (change, DUST_UNITS, input_amount))
        tx = create_utxo_tx(
            priv, pub, [(outpoint[0], outpoint[1])],
            [{"amount": payment, "address": recipient},
             {"amount": change, "address": sender}])
        size = tx_size_bytes(tx)
        floor = size  # 1 unit per byte rate floor
        if fee >= floor:
            break
        fee = floor
    else:
        raise ValueError("fee did not settle to the rate floor")
    return tx, fee, size


def pick_output(node, sender, priv, pub, recipient, payment, fee_request):
    """First mature spendable output that covers payment + fee + dust.

    Outputs sort by (txid, vout) for determinism. Maturity_height
    must be at or below the current height. Spendable-lock outputs
    are picked. Escrow-lock outputs are picked only when the
    sender is activated: settlement work created before activation
    is escrow-locked, and activation makes it spendable under
    validation, so excluding escrow entirely would leave a live
    activation run with no pickable output. Bond and commons
    outputs are never picked.
    """
    height = node.chain.height
    if node.activation_on:
        activated = {a for a, r in node.chain.activation.items()
                     if r.get("activated")}
    else:
        activated = {o["address"] for o in node.chain.utxo_set.outputs.values()}
    candidates = []
    for (txid, vout), out in node.chain.utxo_set.outputs.items():
        if out["address"] != sender:
            continue
        lock = out.get("lock")
        if lock == LOCK_SPENDABLE:
            pass
        elif lock == LOCK_ESCROW and sender in activated:
            pass
        else:
            continue
        if int(out.get("maturity_height", 0)) > height:
            continue
        candidates.append((txid, int(vout), int(out["amount"])))
    candidates.sort()
    for candidate in candidates:
        try:
            _tx, fee, _size = build_with_fee(
                priv, pub, candidate, sender, recipient, payment, fee_request)
        except ValueError:
            continue
        if candidate[2] - payment - fee >= DUST_UNITS:
            return candidate
    return None


def spendable_totals(node):
    count, spendable, locked = node.chain.utxo_set.totals(node.chain.height)
    return count, spendable, locked


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Submit one UTXO transaction over the peer wire.")
    parser.add_argument("--peer", default=DEFAULT_PEER,
                        help="node A peer address (default 127.0.0.1:18001)")
    parser.add_argument("--seed", default=DEFAULT_SEED,
                        help="sender demo seed (default mutu-demo-node-a)")
    parser.add_argument("--to-seed", default=DEFAULT_TO_SEED,
                        help="recipient demo seed (default mutu-demo-node-b)")
    parser.add_argument("--to-address", default=None,
                        help="recipient address, overrides --to-seed")
    parser.add_argument("--amount", default=DEFAULT_AMOUNT,
                        help="payment in mutu, decimal (default 1.23456789)")
    parser.add_argument("--fee", type=int, default=DEFAULT_FEE_UNITS,
                        help="requested fee in units (default 250; raised to rate floor when below it)")
    parser.add_argument("--min-height", type=int, default=DEFAULT_MIN_HEIGHT,
                        help="minimum chain height before submission (default 80)")
    parser.add_argument("--state-file", default=None,
                        help="stopped-node state file for replay before peer sync")
    parser.add_argument("--demo-registry", action="store_true",
                        help="genesis systems from the two demo seeds (demo-registry chains only)")
    parser.add_argument("--genesis-seeds", default=None,
                        help="genesis systems as seed:device_th pairs, comma separated")
    parser.add_argument("--host", default="127.0.0.1",
                        help="local listen host for the relay node (default 127.0.0.1)")
    parser.add_argument("--local-port", type=int, default=0,
                        help="local listen port for the relay node (default 0, ephemeral)")
    parser.add_argument("--timeout", type=float, default=120.0,
                        help="peer sync timeout in seconds (default 120)")
    parser.add_argument("--activation", dest="activation", action="store_true",
                        help="activation mode on (default, matches the axeos bat)")
    parser.add_argument("--no-activation", dest="activation", action="store_false",
                        help="activation mode off (legacy chains only)")
    parser.set_defaults(activation=True)
    parser.add_argument("--dry-run", action="store_true",
                        help="build and print the transaction, do not submit")
    parser.add_argument("--verbose", action="store_true",
                        help="print node log lines during sync (bans, invalid blocks, handshakes)")
    args = parser.parse_args(argv)

    try:
        payment = parse_amount_units(args.amount)
    except ValueError as exc:
        print("error: %s" % exc)
        return 1
    if args.fee < 0:
        print("error: fee must not be negative")
        return 1

    priv, pub, sender = keypair_from_seed(args.seed)
    if args.to_address:
        recipient = args.to_address
    else:
        _priv, _pub, recipient = keypair_from_seed(args.to_seed)

    genesis_systems = []
    if args.demo_registry:
        for seed, device_th in (("mutu-demo-node-a", 1.2), ("mutu-demo-node-b", 4.0)):
            _priv, _pub, address = keypair_from_seed(seed)
            genesis_systems.append(
                {"address": address, "device_th": device_th,
                 "attested": True, "delegated": False})
    elif args.genesis_seeds:
        for pair in args.genesis_seeds.split(","):
            pair = pair.strip()
            if not pair:
                continue
            try:
                seed, device_th = pair.rsplit(":", 1)
                device_th = float(device_th)
            except ValueError:
                print("error: genesis seed pair must be seed:device_th: %s" % pair)
                return 2
            _priv, _pub, address = keypair_from_seed(seed)
            genesis_systems.append(
                {"address": address, "device_th": device_th,
                 "attested": True, "delegated": False})

    activation_config = ActivationConfig(enabled=args.activation)
    # Stored state difficulty mode resumes exactly (v034):
    # stored config wins, legacy-era state with blocks replays
    # as legacy, and no state file takes the default enabled
    # config through Node resolution.
    state_data = None
    difficulty_config = None
    if args.state_file:
        state_data, warning = load_state(args.state_file)
        if warning:
            print("state warning: %s" % warning)
        if state_data is None:
            print("error: state file unreadable or missing: %s" % args.state_file)
            return 2
        difficulty_config = DifficultyConfig.from_dict(
            state_data.get("difficulty_config")
        )
        if difficulty_config is None and any(
            isinstance(block, dict)
            and isinstance(block.get("header"), dict)
            and block["header"].get("height") not in (0, None)
            for block in (state_data.get("blocks") or {}).values()
        ):
            difficulty_config = DifficultyConfig(enabled=False)
    transport = SocketTransport(args.host, args.local_port)
    if args.verbose:
        def _node_log(msg):
            print("node: %s" % msg)
    else:
        def _node_log(msg):
            pass
    node = Node(
        transport,
        node_id="submit-%s" % secrets.token_hex(4),
        systems=genesis_systems,
        system_id=sender,
        wallet_priv=priv,
        wallet_pub=pub,
        services=["relay"],
        log=_node_log,
        activation_config=activation_config,
        difficulty_config=difficulty_config,
    )

    if args.state_file:
        restore_warning = apply_state(node, state_data)
        if restore_warning:
            print("state warning: %s" % restore_warning)
        else:
            print("state replayed: height %d" % node.chain.height)

    node.start()
    try:
        conn = node.connect(args.peer)
        if conn is None:
            print("error: peer unreachable: %s" % args.peer)
            if args.state_file and node.chain.height >= args.min_height:
                candidate = pick_output(
                    node, sender, priv, pub, recipient, payment, args.fee)
                if candidate is not None:
                    tx, fee, size = build_with_fee(
                        priv, pub, candidate, sender, recipient,
                        payment, args.fee)
                    print("tx built from state file, not submitted (peer unreachable)")
                    print("txid: %s" % tx["txid"])
                    print("input: %s:%d amount %d units (%s)"
                          % (candidate[0], candidate[1], candidate[2], coins(candidate[2])))
                    print("payment: %d units (%s)" % (payment, coins(payment)))
                    print("change: %d units (%s)"
                          % (candidate[2] - payment - fee, coins(candidate[2] - payment - fee)))
                    print("fee: %d units (requested %d, size %d bytes)"
                          % (fee, args.fee, size))
            return 2

        deadline = time.time() + args.timeout
        target = args.min_height
        synced = False
        last_progress = 0.0
        last_reconnect = 0.0
        while time.time() < deadline:
            status = node.status()
            peer_heights = [p.height for p in node.peers.peers.values()
                            if p.height]
            height = status["height"]
            if peer_heights:
                target = max(args.min_height, max(peer_heights))
            if height >= target and status["peers"] > 0:
                synced = True
                break
            now = time.time()
            if now - last_progress >= 10.0:
                last_progress = now
                print("sync: height %d target %d peers %d banned %d"
                      % (height, target, status["peers"], status["banned"]))
            if status["peers"] == 0 and now - last_reconnect >= 5.0:
                last_reconnect = now
                if node.peers.banned_node_ids or node.peers.banned_addrs:
                    print("sync: peer banned locally, no reconnect")
                else:
                    print("sync: peer dropped, reconnecting to %s" % args.peer)
                    node.connect(args.peer)
            time.sleep(0.5)
        if not synced:
            status = node.status()
            print("error: peer sync timed out: height %d, target %d, peer %s"
                  % (node.chain.height, target, args.peer))
            print("sync: final peers %d banned %d"
                  % (status["peers"], status["banned"]))
            return 2

        height = node.chain.height
        candidate = pick_output(
            node, sender, priv, pub, recipient, payment, args.fee)
        if candidate is None:
            count, spendable, locked = spendable_totals(node)
            print("error: no mature spendable output for sender at height %d" % height)
            print("utxo count: %d" % count)
            print("spendable total: %d units (%s)" % (spendable, coins(spendable)))
            print("locked total: %d units (%s)" % (locked, coins(locked)))
            print("maturity: window 1 outputs mature at height 80 in the prototype")
            print("no transaction submitted")
            return 1

        tx, fee, size = build_with_fee(
            priv, pub, candidate, sender, recipient, payment, args.fee)
        change = candidate[2] - payment - fee
        books = payment + change + fee
        print("peer: %s" % args.peer)
        print("height: %d" % height)
        print("input: %s:%d amount %d units (%s)"
              % (candidate[0], candidate[1], candidate[2], coins(candidate[2])))
        print("payment: %d units (%s)" % (payment, coins(payment)))
        print("change: %d units (%s)" % (change, coins(change)))
        print("fee: %d units (requested %d, size %d bytes, floor %d units)"
              % (fee, args.fee, size, size))
        print("books: %d = %d + %d + %d" % (candidate[2], payment, change, fee))
        if books != candidate[2]:
            print("error: books check failed, no transaction submitted")
            return 1
        print("txid: %s" % tx["txid"])
        if args.dry_run:
            print("status: dry run, not submitted")
            return 0
        ok, reason = node.submit_utxo_tx(tx)
        if not ok:
            print("error: submission rejected: %s" % reason)
            return 1
        print("status: submitted over peer wire")
        print("note: pooling on the peer is confirmed when the transaction")
        print("note: appears in a mined block; input spent, outputs created")
        return 0
    finally:
        node.stop()


if __name__ == "__main__":
    sys.exit(main())
