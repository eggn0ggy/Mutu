"""Shared helpers for prototype tests. Not a test module."""

from mutu_p2p.block import build_block, mine_header
from mutu_p2p.node import Node
from mutu_p2p.params import (
    GENESIS_TIMESTAMP,
    TARGET_SPACING_SEC,
    cap_of_height,
    subsidy_of_height,
)
from mutu_p2p.signing import keypair_from_seed
from mutu_p2p.transport import LocalHub, LocalTransport
from mutu_p2p.validation import compute_payouts


def _make_systems(specs):
    systems = []
    keys = {}
    for seed, device_th in specs:
        priv, pub, addr = keypair_from_seed(seed)
        keys[seed] = (priv, pub, addr)
        systems.append(
            {"address": addr, "device_th": device_th, "attested": True, "delegated": False}
        )
    return systems, keys


def make_systems():
    return _make_systems((("test-a", 1.2), ("test-b", 4.0)))


def make_three_systems():
    return _make_systems((("test-a", 1.2), ("test-b", 4.0), ("test-c", 2.0)))


def mine_block_on(prev_block, systems, producer, txs=()):
    height = prev_block["header"]["height"] + 1
    subsidy = subsidy_of_height(height)
    cap = cap_of_height(height)
    payouts, claims = compute_payouts(subsidy, systems, producer, cap)
    # Target-spacing timestamps from genesis (v034 difficulty
    # default-on): retarget intervals read honest spacing, so
    # required bits hold at the initial value on long helper
    # chains. Blocks on a wall-clock tip still step past the
    # parent timestamp.
    timestamp = max(
        prev_block["header"]["timestamp"] + 1,
        GENESIS_TIMESTAMP + height * TARGET_SPACING_SEC,
    )
    block = build_block(prev_block, list(txs), payouts, claims, producer, timestamp)
    block["header"] = mine_header(
        block["header"], block["header"].get("bits", 8)
    )
    return block


def _make_node(hub, label, seed, index, systems, keys, kwargs):
    transport = LocalTransport("local://%s" % label, hub)
    node = Node(
        transport,
        node_id="node-%s" % label,
        systems=systems,
        system_id=systems[index]["address"],
        wallet_priv=keys[seed][0],
        wallet_pub=keys[seed][1],
        services=["relay", "mine"],
        log=lambda msg: None,
        **kwargs,
    )
    node.start()
    return node


def make_node_pair(systems=None, keys=None, max_msg_per_sec=None):
    """Two nodes linked by a local hub. Returns (node_a, node_b)."""
    if systems is None:
        systems, keys = make_systems()
    hub = LocalHub()
    kwargs = {}
    if max_msg_per_sec is not None:
        kwargs["max_msg_per_sec"] = max_msg_per_sec
    node_a = _make_node(hub, "a", "test-a", 0, systems, keys, kwargs)
    node_b = _make_node(hub, "b", "test-b", 1, systems, keys, kwargs)
    return node_a, node_b


def make_node_triple(systems=None, keys=None, max_msg_per_sec=None):
    """Three nodes on one local hub. Returns (node_a, node_b, node_c).

    Distinct node identities, system identities, wallet keys, and
    chain state per node. No links exist at return; test code
    connects, drops, and reconnects links explicitly.
    """
    if systems is None:
        systems, keys = make_three_systems()
    hub = LocalHub()
    kwargs = {}
    if max_msg_per_sec is not None:
        kwargs["max_msg_per_sec"] = max_msg_per_sec
    node_a = _make_node(hub, "a", "test-a", 0, systems, keys, kwargs)
    node_b = _make_node(hub, "b", "test-b", 1, systems, keys, kwargs)
    node_c = _make_node(hub, "c", "test-c", 2, systems, keys, kwargs)
    return node_a, node_b, node_c
