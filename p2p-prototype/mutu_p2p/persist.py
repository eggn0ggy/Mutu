"""Disk persistence for prototype node state.

One JSON file per node holds wallet key material, chain
blocks and headers, orphans, the active tip, the tip registry,
seen nullifiers, and the mempool. Derived chain state (balances,
total issued, commons) is not stored: load replays the active chain
from genesis and recomputes it, so stored derived state can never
disagree with stored blocks. Persisted registry and nullifiers are
checked against replay output; a mismatch means tampered state and
falls back to genesis.

Writes use atomic tmp plus replace with quiet retries, mirroring
the status writer: 6 retries at 0.5s on a locked file, one skip
warning, silence until a write succeeds again. Tmp content is
flushed to disk before replace. The previous state file is kept
as a last-good backup beside the main file, so a torn or corrupt
main file recovers the backup instead of resetting to genesis.

Wallet storage (v033): state version 2 holds wallet private key
and element secret inside one passphrase-encrypted vault record
(see wallet_vault.py); wallet public key stays plaintext for
locked operation. Version 1 plaintext state still loads for
migration: supplying a passphrase rewrites main and backup
encrypted and scrubs plaintext key material from both files.
Saves without a wallet session keep the version 1 plaintext
pattern for deterministic demo keys only; demo keys hold no
value. A locked save carries the vault record verbatim and
never downgrades encrypted state to plaintext.

Side-branch pruning (v034) persists naturally: pruned bodies
are absent from saved blocks, headers save in full, and the
pruned hash list saves beside them. Restore replays the active
tip from stored bodies, derives pruned markers from headers
without bodies when the list is absent, and prunes deep side
bodies saved before pruning ran. No pruned body resurrects.

A missing state file means a first run: fresh genesis, no warning.
A corrupt, wrong-version, or structurally invalid file means fresh
genesis plus a warning, never a crash. A chain portion that fails
replay keeps wallet keys and element identity but resets the chain
and mempool to genesis: identity survives corrupt chain data.
"""

import json
import os
import time

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from .block import GENESIS_HASH
from .chain import ChainState
from .params import (
    MAX_MEMPOOL_TXS,
    MAX_ORPHANS,
    MAX_STATE_FILE_BYTES,
    SIDE_BRANCH_PRUNE_DEPTH,
)
from .daa import is_registration
from .exit_tx import is_exit_tx
from .mempool import Mempool
from .signing import address_of_pub
from .wallet_vault import WalletSession, WalletVaultError

STATE_VERSION = 2
LEGACY_STATE_VERSION = 1


def _fsync_dir(path):
    """Best-effort directory flush after replace. Never raises."""
    try:
        fd = os.open(os.path.dirname(os.path.abspath(path)), os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _write_tmp_replace(tmp, path, payload):
    with open(tmp, "wb") as fh:
        fh.write(payload)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    _fsync_dir(path)


def write_atomic(path, payload, warned, sleep, backup_payload=None):
    """Write bytes to path via tmp plus replace, with quiet retries.

    Returns (ok, warned, message), mirroring the status writer:
    ok True when the file was replaced; warned tracks whether a skip
    warning is already outstanding; message holds a log line or None.
    Previous content is preserved at path + ".bak" before replace,
    so load can recover the last good state after a torn write.
    backup_payload overrides preserved content: migration writes
    the encrypted payload to backup first, so a crash mid-write
    recovers either old main or new backup, never a torn file,
    and no plaintext key material survives in backup.
    """
    tmp = path + ".tmp"
    for _attempt in range(6):
        try:
            if backup_payload is not None:
                _write_tmp_replace(
                    path + ".bak.tmp", path + ".bak", backup_payload)
            elif os.path.exists(path):
                with open(path, "rb") as fh:
                    previous = fh.read()
                if previous and previous != payload:
                    _write_tmp_replace(path + ".bak.tmp", path + ".bak", previous)
            _write_tmp_replace(tmp, path, payload)
            if warned:
                return True, False, "state write resumed"
            return True, False, None
        except OSError:
            sleep(0.5)
    if warned:
        return False, True, None
    return False, True, "state write skipped: file locked; retrying silently"


def wallet_pub_from_priv(priv_hex):
    """Public key hex for a private key hex. None when unparseable."""
    try:
        key = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(priv_hex))
    except Exception:
        return None
    pub = key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )
    return pub.hex()


def node_state_to_dict(node, wallet_priv_hex, wallet_pub_hex,
                       element_secret_hex, wallet_session=None,
                       wallet_vault_record=None):
    """Serialize node state. Chain derived state is recomputed on load.

    With a wallet session or a carried vault record, state
    version 2 stores key material encrypted only. Without
    either, version 1 plaintext pattern remains for deterministic
    demo keys.

    Activation records are derived state, like balances: replay
    recomputes escrow, work blocks, qualification, and activation
    from chain history, so records are not stored. Only the
    activation-enabled flag is stored, so a restart resumes in the
    same mode instead of replaying an activation chain in legacy
    mode and falling back to genesis.
    """
    chain = node.chain
    mempool = node.mempool
    ordered_txs = sorted(
        mempool.txs.values(), key=lambda t: mempool.order[t["txid"]]
    )
    activation_config = getattr(node, "activation_config", None)
    activation_enabled = bool(
        activation_config is not None and getattr(activation_config, "enabled", False)
    )
    difficulty_config = getattr(node, "difficulty_config", None)
    if difficulty_config is None:
        # Holder objects without a node-level config still store
        # the chain mode exactly, never a null mode beside
        # non-genesis blocks.
        difficulty_config = getattr(chain, "difficulty_config", None)
    encrypted = wallet_session is not None or wallet_vault_record is not None
    state = {
        "version": STATE_VERSION if encrypted else LEGACY_STATE_VERSION,
        "activation_enabled": activation_enabled,
        # Difficulty parameters persist beside the chain, so a
        # restart resumes the same retarget rules instead of
        # replaying a difficulty chain in legacy mode or a
        # legacy chain in difficulty mode. Node resolution
        # (v034) always carries a config, enabled by default or
        # explicit legacy, so stored mode stays explicit.
        "difficulty_config": (
            difficulty_config.to_dict() if difficulty_config is not None else None
        ),
        # v028: address book plus anchors persist across restarts,
        # so anchor history survives a restart instead of
        # resetting peer selection to seed trust every launch.
        # Book content is peer policy, never consensus input.
        "peer_book": (
            node.peers.export_book()
            if getattr(node, "peers", None) is not None
            else {"anchors": [], "tried": [], "new": []}
        ),
        "wallet_pub": wallet_pub_hex,
        "genesis_systems": [dict(s) for s in chain.genesis_systems],
        "blocks": dict(chain.blocks),
        "headers": dict(chain.headers),
        # Pruned side-branch hashes (v034): bodies absent from
        # blocks, headers present above. Restore also derives
        # markers from headers without bodies, so state written
        # before this field existed restores the same way.
        "pruned_blocks": sorted(getattr(chain, "pruned_blocks", [])),
        "orphan_blocks": dict(chain.orphan_blocks),
        "orphan_headers": dict(chain.orphan_headers),
        "tip": chain.tip_hash,
        "registry": [dict(s) for s in chain.systems],
        "seen_nullifiers": sorted(chain.seen_nullifiers),
        "mempool": {
            "txs": ordered_txs,
            "seen": sorted(mempool.seen),
            "seen_order": list(mempool.seen_order),
        },
    }
    if encrypted:
        state["wallet_vault"] = (
            wallet_session.record()
            if wallet_session is not None else wallet_vault_record
        )
    else:
        state["wallet_priv"] = wallet_priv_hex
        state["element_secret"] = element_secret_hex
    return state


def _previous_has_plaintext_keys(path):
    try:
        with open(path, "rb") as fh:
            previous = json.loads(fh.read().decode())
    except (OSError, ValueError, UnicodeDecodeError, RecursionError):
        return False
    return state_has_plaintext_keys(previous)


def save_state(path, node, wallet_priv_hex, wallet_pub_hex,
               element_secret_hex, warned, sleep=time.sleep,
               wallet_session=None, wallet_vault_record=None):
    """Serialize and atomically write node state.

    Returns (ok, warned, message) from write_atomic. Encrypted
    saves scrub a plaintext previous file from backup: backup
    receives the encrypted payload instead of preserved
    plaintext. Encrypted previous files rotate normally, keeping
    last-good rollback.
    """
    payload = json.dumps(
        node_state_to_dict(node, wallet_priv_hex, wallet_pub_hex,
                           element_secret_hex,
                           wallet_session=wallet_session,
                           wallet_vault_record=wallet_vault_record),
        sort_keys=True,
    ).encode()
    backup_payload = None
    if (wallet_session is not None or wallet_vault_record is not None) \
            and _previous_has_plaintext_keys(path):
        backup_payload = payload
    return write_atomic(path, payload, warned, sleep,
                        backup_payload=backup_payload)


def _read_state_file(path):
    """Read and structurally check one state file.

    Returns (data, warning, missing). Missing means no file exists.
    """
    try:
        # Size cap before reading (v030): a state file is local
        # input, but an unbounded read turns a planted or runaway
        # file into memory exhaustion at startup. Deep nesting
        # rejects through the parser recursion guard.
        if os.path.getsize(path) > MAX_STATE_FILE_BYTES:
            return None, "saved state over size cap; starting fresh", False
        with open(path, "rb") as fh:
            data = json.loads(fh.read().decode())
    except FileNotFoundError:
        return None, None, True
    except (OSError, ValueError, UnicodeDecodeError, RecursionError):
        return None, "saved state unreadable; starting fresh", False
    if not isinstance(data, dict):
        return None, "saved state has wrong shape; starting fresh", False
    if data.get("version") not in (LEGACY_STATE_VERSION, STATE_VERSION):
        return None, "saved state version unknown; starting fresh", False
    for key in ("genesis_systems", "blocks", "headers", "tip", "mempool"):
        if key not in data:
            return None, "saved state missing field %s; starting fresh" % key, False
    if not isinstance(data["genesis_systems"], list):
        return None, "saved state genesis malformed; starting fresh", False
    if not isinstance(data["blocks"], dict):
        return None, "saved state blocks malformed; starting fresh", False
    if not isinstance(data["headers"], dict):
        return None, "saved state headers malformed; starting fresh", False
    if not isinstance(data["tip"], str):
        return None, "saved state tip malformed; starting fresh", False
    if not isinstance(data["mempool"], dict):
        return None, "saved state mempool malformed; starting fresh", False
    return data, None, False


def load_state(path, fresh=False):
    """Read and structurally check a state file.

    Returns (data, warning): data is the parsed dict or None, warning
    is a log line or None. Missing file means first run (None, None).
    Fresh flag ignores disk state entirely (None, None). A corrupt
    or torn main file recovers the last-good backup at path + ".bak"
    with a warning, instead of resetting to genesis. Recovery fails
    loudly with a warning and no data when backup content is also
    unusable.
    """
    if fresh:
        return None, None
    data, warning, missing = _read_state_file(path)
    if data is not None or missing:
        return data, warning
    backup, _backup_warning, backup_missing = _read_state_file(path + ".bak")
    if backup is not None:
        return backup, "saved state unreadable; recovered last good backup"
    if backup_missing:
        return None, warning
    return None, "saved state and backup unreadable; starting fresh"


def _shape_ok_blocks(mapping):
    if not isinstance(mapping, dict):
        return False
    for key, value in mapping.items():
        if not isinstance(key, str) or not isinstance(value, dict):
            return False
        if "header" not in value or not isinstance(value["header"], dict):
            return False
    return True


def _shape_ok_headers(mapping):
    if not isinstance(mapping, dict):
        return False
    return all(
        isinstance(key, str) and isinstance(value, dict)
        for key, value in mapping.items()
    )


def apply_state(node, data):
    """Restore chain and mempool, never raising on stored input.

    Any structural defect in stored data falls back to genesis
    with keys surviving through the caller key path. The inner
    restore validates shape field by field; this wrapper catches
    residual shape errors (missing keys, mixed-type sorts,
    unhashable entries) that a hand-edited or torn file can carry.
    """
    try:
        return _apply_state_inner(node, data)
    except (KeyError, TypeError, ValueError, AttributeError, RecursionError):
        return "saved chain unusable; starting fresh"


def _apply_state_inner(node, data):
    """Restore chain and mempool into a node from loaded state.

    Builds on temporary objects and swaps only on success, so a
    failed restore leaves the node on its genesis chain with an empty
    mempool. Returns a warning string on fallback, else None.
    """
    fallback = "saved chain unusable; starting fresh"
    genesis = data["genesis_systems"]
    def _system_ok(entry):
        if not isinstance(entry, dict):
            return False
        if not isinstance(entry.get("address"), str) or len(entry["address"]) > 128:
            return False
        device_th = entry.get("device_th")
        if isinstance(device_th, bool) or not isinstance(device_th, (int, float)):
            return False
        if isinstance(device_th, int):
            return 0 < device_th <= 1000
        return device_th == device_th and 0 < device_th <= 1000
    if not all(_system_ok(s) for s in genesis):
        return fallback
    blocks = data["blocks"]
    headers = data["headers"]
    if not _shape_ok_blocks(blocks) or not _shape_ok_headers(headers):
        return fallback
    if GENESIS_HASH not in blocks or GENESIS_HASH not in headers:
        return fallback
    orphan_blocks = data.get("orphan_blocks", {})
    orphan_headers = data.get("orphan_headers", {})
    if not _shape_ok_blocks(orphan_blocks) or not _shape_ok_headers(orphan_headers):
        orphan_blocks, orphan_headers = {}, {}
    chain = ChainState(
        [dict(s) for s in genesis],
        roots=node.roots,
        activation_config=getattr(node, "activation_config", None),
        difficulty_config=getattr(node, "difficulty_config", None),
        # Prune depth is local storage policy (v034): restore
        # keeps the running node setting instead of resetting
        # to the default depth.
        prune_depth=getattr(
            getattr(node, "chain", None),
            "prune_depth",
            SIDE_BRANCH_PRUNE_DEPTH,
        ),
    )
    chain.blocks = dict(blocks)
    # v029: restored headers revalidate through add_header in
    # height order. A tampered or stale header entry (forged bits,
    # broken link, bad proof of work) drops instead of steering
    # header-tip selection after restart. Tip-chain headers also
    # re-enter from restored blocks below, so a dropped header
    # entry never strands the active chain.
    stored_headers = [
        header for header in headers.values() if isinstance(header, dict)
    ]
    stored_headers.sort(
        key=lambda header: header.get("height")
        if isinstance(header.get("height"), int)
        and not isinstance(header.get("height"), bool)
        else -1
    )
    for header in stored_headers:
        chain.add_header(header)
    # Stored orphans re-enter through the same caps as live
    # orphans (v030): a stored file cannot restore an unbounded
    # orphan pool past the live count and byte bounds.
    for orphan_hash, orphan_block in list(orphan_blocks.items())[:MAX_ORPHANS]:
        chain._store_orphan_block(orphan_hash, orphan_block)
    chain.orphan_headers = {
        h: header
        for h, header in list(orphan_headers.items())[:MAX_ORPHANS]
        if isinstance(header, dict)
    }
    tip = data["tip"]
    if tip not in chain.blocks:
        return fallback
    hashes = chain.chain_hashes_to(tip)
    if not hashes:
        return fallback
    state, ok, _reason = chain.replay(hashes)
    if not ok:
        return fallback
    balances, seen_txids, issued, commons, registry, nullifiers, activation = state[:7]
    persisted_registry = data.get("registry")
    if isinstance(persisted_registry, list) and persisted_registry != registry:
        return fallback
    persisted_nullifiers = data.get("seen_nullifiers")
    if isinstance(persisted_nullifiers, list):
        if not all(isinstance(v, str) for v in persisted_nullifiers):
            return fallback
        if sorted(nullifiers) != sorted(persisted_nullifiers):
            return fallback
    for block_hash in hashes:
        chain.add_header(chain.blocks[block_hash]["header"])
    chain._adopt(tip, state)
    # Pruned markers (v034): stored list entries count only
    # beside a known header with no stored body, and markers
    # also derive from every header without a body, covering
    # state written before the list existed. Deep side bodies
    # saved before pruning ran prune here; active bodies and
    # genesis never prune, and no pruned body resurrects.
    stored_pruned = data.get("pruned_blocks")
    pruned = {
        h for h in chain.headers
        if h not in chain.blocks and h != GENESIS_HASH
    }
    if isinstance(stored_pruned, list):
        pruned.update(
            h for h in stored_pruned
            if isinstance(h, str)
            and h in chain.headers
            and h not in chain.blocks
        )
    chain.pruned_blocks = pruned
    chain.prune_side_branches()
    mempool_data = data["mempool"]
    pool = Mempool()
    seen = mempool_data.get("seen", [])
    seen_order = mempool_data.get("seen_order", [])
    if isinstance(seen, list):
        pool.seen = {
            v for v in seen[:10000] if isinstance(v, str) and len(v) <= 128
        }
    if isinstance(seen_order, list):
        pool.seen_order.extend(
            v for v in seen_order[:10000]
            if isinstance(v, str) and len(v) <= 128
        )
    saved_txs = mempool_data.get("txs", [])
    if not isinstance(saved_txs, list):
        saved_txs = []
    for tx in saved_txs[:MAX_MEMPOOL_TXS]:
        if not isinstance(tx, dict):
            continue
        if is_registration(tx):
            # Exit context from replayed activation, so a pooled
            # rejoin inside cooldown drops on restore exactly as
            # pool admission would reject it live.
            pool.add_registration(
                tx, registry, nullifiers, seen_txids, node.roots,
                activation=activation,
                height=chain.height + 1,
                activation_config=getattr(
                    node, "activation_config", None
                ),
            )
        elif is_exit_tx(tx):
            pool.add_exit(
                tx, registry, activation, seen_txids,
                getattr(node, "activation_config", None),
            )
        else:
            pool.add(tx, balances)
    node.chain = chain
    node.mempool = pool
    node._sync_registry()
    # v028: peer book restore validates and re-caps every entry
    # in PeerManager.import_book. A malformed book restores an
    # empty book and never blocks chain restore: peer history
    # loss degrades eclipse resistance, chain state stays exact.
    # State files from before v028 carry no peer_book field and
    # restore with an empty book.
    peer_book = data.get("peer_book")
    if peer_book is not None and getattr(node, "peers", None) is not None:
        node.peers.import_book(peer_book)
    return None


def state_is_encrypted(data):
    """True when state carries an encrypted wallet vault record."""
    return isinstance(data, dict) and isinstance(
        data.get("wallet_vault"), dict)


def state_has_plaintext_keys(data):
    """True when state carries plaintext key material fields."""
    return isinstance(data, dict) and (
        data.get("wallet_priv") is not None
        or data.get("element_secret") is not None
    )


def load_wallet_session(data, passphrase, limiter=None):
    """Unlocked WalletSession from encrypted state, or None.

    None means state carries no vault record. Wrong passphrase
    or tampered record raises WalletVaultError with generic
    text; limiter records the failure for in-process backoff.
    Chain state stays untouched either way.
    """
    if not state_is_encrypted(data):
        return None
    try:
        session = WalletSession.from_record(
            data["wallet_vault"], passphrase, data.get("wallet_pub"))
    except WalletVaultError:
        if limiter is not None:
            limiter.record_failure()
        raise
    if wallet_pub_from_priv(session.wallet_priv_hex) != session.wallet_pub:
        if limiter is not None:
            limiter.record_failure()
        raise WalletVaultError("wallet record inconsistent")
    if limiter is not None:
        limiter.record_success()
    return session


def load_keys(data, passphrase=None, limiter=None):
    """Extract wallet and element keys from loaded state.

    Returns (wallet_priv_hex, wallet_pub_hex, element_secret_hex).
    Encrypted state without a passphrase returns locked keys:
    (None, wallet_pub, None), public material only. Encrypted
    state with a wrong passphrase raises WalletVaultError.
    Legacy plaintext state returns keys only when the stored
    private key parses and matches the stored public key;
    element secret only when it parses as 32 bytes.
    """
    wallet_priv = wallet_pub = element_secret = None
    if isinstance(data, dict):
        pub_hex = data.get("wallet_pub")
        if isinstance(pub_hex, str):
            wallet_pub = pub_hex
        if state_is_encrypted(data):
            if passphrase is None:
                return None, wallet_pub, None
            session = load_wallet_session(data, passphrase, limiter=limiter)
            return (session.wallet_priv_hex, session.wallet_pub,
                    session.element_secret_hex)
        priv_hex = data.get("wallet_priv")
        if isinstance(priv_hex, str) and isinstance(pub_hex, str):
            if wallet_pub_from_priv(priv_hex) == pub_hex:
                wallet_priv, wallet_pub = priv_hex, pub_hex
            else:
                wallet_pub = None
        secret_hex = data.get("element_secret")
        if isinstance(secret_hex, str):
            try:
                raw = bytes.fromhex(secret_hex)
            except ValueError:
                raw = b""
            if len(raw) == 32:
                element_secret = secret_hex
    return wallet_priv, wallet_pub, element_secret


def migrate_state_file(path, passphrase, kdf_params=None,
                       sleep=time.sleep):
    """Encrypt plaintext node state in place. Returns (session, warning).

    Already-encrypted state unlocks with the passphrase and
    returns (session, None); a wrong passphrase raises and
    changes nothing. Plaintext state rewrites main and backup
    encrypted in one atomic sequence: backup receives the
    encrypted payload first, then main replaces. A crash between
    steps recovers old plaintext main or new encrypted backup,
    never a torn file and never lost keys. Copies elsewhere on
    disk can still hold plaintext; deletion stays manual.
    """
    data, warning = load_state(path)
    if data is None:
        raise WalletVaultError("no saved state to migrate")
    if state_is_encrypted(data):
        return load_wallet_session(data, passphrase), None
    priv_hex, pub_hex, secret_hex = load_keys(data)
    if priv_hex is None:
        raise WalletVaultError("saved wallet keys unusable")
    session = WalletSession.create(
        priv_hex, pub_hex, secret_hex, passphrase,
        kdf_params=kdf_params)
    migrated = dict(data)
    migrated["version"] = STATE_VERSION
    migrated["wallet_vault"] = session.record()
    migrated.pop("wallet_priv", None)
    migrated.pop("element_secret", None)
    payload = json.dumps(migrated, sort_keys=True).encode()
    ok, _warned, message = write_atomic(
        path, payload, False, sleep, backup_payload=payload)
    if not ok:
        raise WalletVaultError(message or "state write failed")
    return session, (
        "legacy state held wallet keys in plaintext; main and "
        "backup now encrypted; older copies elsewhere still "
        "need manual deletion"
    )


def address_from_priv_hex(priv_hex):
    """Wallet address for a private key hex. None when unparseable."""
    pub_hex = wallet_pub_from_priv(priv_hex)
    if pub_hex is None:
        return None
    return address_of_pub(pub_hex)
