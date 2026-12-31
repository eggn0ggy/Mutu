"""Local file-drop submit inbox for registration transactions (v031).

Transport, stated honestly: a shared local directory, nothing
more. Guided join writes one JSON file per registration into
the inbox directory. A running node polls the directory,
submits each file through Node.submit_registration (the same
validate, pool, and relay path as any peer transaction), moves
the file under processed/, and writes a receipt under
receipts/. No socket, no RPC, no network surface. Same-machine
prototype wiring only; a remote submit path stays deferred.

Idempotence: file name is the transaction id, content is the
signed registration. Re-dropping the identical transaction is
a no-op or a duplicate rejection at the node, never a second
registration. Receipts carry txid, outcome, and reason only.
Registration transactions hold public material only, so inbox
files and receipts hold no seed, passphrase, or recovery words.
"""

import json
import os

from .params import MAX_TX_BYTES

MAX_DROPS_PER_PASS = 100
_DUPLICATE_REASONS = ("duplicate txid", "duplicate nullifier")


def _txid_ok(txid):
    return (
        isinstance(txid, str)
        and len(txid) == 64
        and all(c in "0123456789abcdef" for c in txid)
    )


def _atomic_write(path, payload):
    tmp = path + ".tmp"
    with open(tmp, "wb") as fh:
        fh.write(payload)
    os.replace(tmp, path)


def drop_registration(inbox_dir, tx):
    """Queue one registration transaction in the inbox directory.

    Returns the drop path. Identical re-drop is a no-op. Raises
    OSError when the directory cannot take the file, so callers
    keep a plain retry state and lose nothing.
    """
    if not isinstance(tx, dict) or not _txid_ok(tx.get("txid")):
        raise ValueError("registration transaction malformed")
    payload = json.dumps(tx, sort_keys=True).encode()
    if len(payload) > MAX_TX_BYTES:
        raise ValueError("registration transaction over size cap")
    os.makedirs(inbox_dir, exist_ok=True)
    path = os.path.join(inbox_dir, tx["txid"] + ".json")
    if os.path.exists(path):
        with open(path, "rb") as fh:
            existing = fh.read()
        if existing == payload:
            return path
        # ML-DSA signing is randomized (v035): a rebuilt copy of
        # the same registration carries fresh signature bytes
        # under the same txid. Same content apart from signature
        # fields is the same drop, a no-op, never an error.
        try:
            old = json.loads(existing.decode())
        except (ValueError, UnicodeDecodeError):
            old = None
        if isinstance(old, dict):
            def _strip(item):
                return {
                    k: v for k, v in item.items()
                    if k not in ("identity_sig", "signature")
                }
            if _strip(old) == _strip(tx):
                return path
        raise ValueError("inbox holds different content for txid")
    _atomic_write(path, payload)
    return path


def read_receipt(inbox_dir, txid):
    """Receipt dict for txid, or None when no receipt exists."""
    if not _txid_ok(txid):
        return None
    path = os.path.join(inbox_dir, "receipts", txid + ".json")
    try:
        if os.path.getsize(path) > 64 * 1024:
            return None
        with open(path, "rb") as fh:
            data = json.loads(fh.read().decode())
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _write_receipt(inbox_dir, txid, ok, reason, duplicate):
    receipts = os.path.join(inbox_dir, "receipts")
    os.makedirs(receipts, exist_ok=True)
    payload = json.dumps(
        {"txid": txid, "ok": bool(ok), "reason": reason,
         "duplicate": bool(duplicate)},
        sort_keys=True,
    ).encode()
    _atomic_write(os.path.join(receipts, txid + ".json"), payload)


def process_inbox(node, inbox_dir, log=None):
    """Submit queued drops through a running node. Returns results.

    Each result holds txid, ok, reason, duplicate. Malformed
    drops reject with a receipt and move aside, never crash the
    pass. A kill mid-pass leaves drops in place for the next
    pass; node duplicate rejection covers reprocessing.
    """
    results = []
    try:
        names = sorted(os.listdir(inbox_dir))
    except OSError:
        return results
    processed_dir = os.path.join(inbox_dir, "processed")
    for name in names[:MAX_DROPS_PER_PASS]:
        if not name.endswith(".json"):
            continue
        path = os.path.join(inbox_dir, name)
        if not os.path.isfile(path):
            continue
        stem = name[:-5]
        txid = stem if _txid_ok(stem) else None
        ok, reason, duplicate = False, "malformed drop", False
        try:
            if os.path.getsize(path) > MAX_TX_BYTES:
                reason = "drop over size cap"
            else:
                with open(path, "rb") as fh:
                    tx = json.loads(fh.read().decode())
                if not isinstance(tx, dict) or tx.get("txid") != stem:
                    reason = "malformed drop"
                else:
                    ok, reason = node.submit_registration(tx)
                    duplicate = (not ok) and reason in _DUPLICATE_REASONS
                    if ok:
                        reason = ""
        except (OSError, ValueError, UnicodeDecodeError):
            ok, reason, duplicate = False, "malformed drop", False
        if txid is not None:
            try:
                _write_receipt(inbox_dir, txid, ok, reason, duplicate)
            except OSError:
                pass
        try:
            os.makedirs(processed_dir, exist_ok=True)
            os.replace(path, os.path.join(processed_dir, name))
        except OSError:
            pass
        if log is not None:
            log("inbox registration %s: %s"
                % (stem[:12], "pooled" if ok else reason))
        results.append(
            {"txid": txid, "ok": ok, "reason": reason,
             "duplicate": duplicate}
        )
    return results
