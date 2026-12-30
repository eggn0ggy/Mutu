"""Wire messages: JSON envelopes over a stream transport.

Envelope: {"type": ..., "payload": {...}}.
Message types: version, verack, getheaders, headers, getdata, block, tx,
addr, ping, pong. Unknown types are rejected by decode.
"""

import json

# One wire line cap, shared with transports (v030). A block message
# wraps a block capped at MAX_BLOCK_BYTES (2 MB) plus envelope, so
# 4 MB leaves headroom without letting one line grow without bound.
MAX_MESSAGE_BYTES = 4 * 1024 * 1024

MSG_TYPES = {
    "version",
    "verack",
    "getheaders",
    "headers",
    "getdata",
    "block",
    "tx",
    "addr",
    "ping",
    "pong",
}


def encode(msg_type, payload):
    if msg_type not in MSG_TYPES:
        raise ValueError("unknown message type: %r" % (msg_type,))
    data = json.dumps({"type": msg_type, "payload": payload}).encode()
    if len(data) > MAX_MESSAGE_BYTES:
        raise ValueError("message over size cap")
    return data


def _no_duplicates(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("duplicate key")
        obj[key] = value
    return obj


def _reject_constant(_name):
    raise ValueError("non-finite constant")


def decode(data_bytes):
    """Returns ((msg_type, payload), "") or (None, reason).

    Hardening (v030): size cap before parsing, exact envelope field
    set, duplicate keys reject (a repeated type field previously
    let the last value win, so one line read as two message types
    to two parsers), NaN and Infinity constants reject, and deep
    nesting rejects through the parser recursion guard instead of
    raising into the read loop.
    """
    if not isinstance(data_bytes, (bytes, bytearray)):
        return None, "message not bytes"
    if len(data_bytes) > MAX_MESSAGE_BYTES:
        return None, "message over size cap"
    try:
        obj = json.loads(
            bytes(data_bytes).decode(),
            object_pairs_hook=_no_duplicates,
            parse_constant=_reject_constant,
        )
    except Exception:
        return None, "bad json"
    if not isinstance(obj, dict):
        return None, "envelope not an object"
    if set(obj) != {"type", "payload"}:
        return None, "envelope field set mismatch"
    msg_type = obj.get("type")
    payload = obj.get("payload")
    if msg_type not in MSG_TYPES:
        return None, "unknown message type"
    if not isinstance(payload, dict):
        return None, "payload not an object"
    return (msg_type, payload), ""


def version_msg(node_id, height, tip, genesis_hash, services):
    return {
        "node_id": node_id,
        "version": 1,
        "height": height,
        "tip": tip,
        "genesis": genesis_hash,
        "services": services,
    }


def headers_msg(headers):
    return {"headers": headers}


def block_msg(block):
    return {"block": block}


def tx_msg(tx):
    return {"tx": tx}


def addr_msg(addrs):
    return {"addrs": addrs}
