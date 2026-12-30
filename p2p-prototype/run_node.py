#!/usr/bin/env python3
"""Run one Mutu P2P prototype node.

Demo keys are deterministic (fixed seeds), so two demo nodes share one
system registry. Demo keys hold no value and must never be used outside
a demo run. Production nodes generate random keys.
"""

import argparse
import getpass
import json
import os
import secrets
import sys
import threading
import time

from mutu_p2p.activation import ActivationConfig
from mutu_p2p.difficulty import DifficultyConfig
from mutu_p2p.daa import (
    TEST_ROOT_ID,
    SoftwareElement,
    build_registration,
    test_issuer,
)
from mutu_p2p.node import Node
from mutu_p2p.params import TARGET_BITS
from mutu_p2p.persist import (
    apply_state,
    load_keys,
    load_state,
    load_wallet_session,
    save_state,
    state_has_plaintext_keys,
    state_is_encrypted,
)
from mutu_p2p.wallet_vault import (
    UnlockLimiter,
    WalletSession,
    WalletVaultError,
)
from mutu_p2p.seed_list import (
    SeedListError,
    apply_seeds_to_book,
    load_seed_file,
    merge_seed_sources,
    rotate_seeds,
    seed_age_status,
    verify_seed_list,
)
from mutu_p2p.signing import address_of_pub, keypair_from_seed
from mutu_p2p.submit_inbox import process_inbox
from mutu_p2p.axeos import AxeOSController, AxeOSServer
from mutu_p2p.stratum import StratumController, StratumServer
from mutu_p2p.tor import TorTransport, TorUnavailable, split_host_port
from mutu_p2p.transport import SocketTransport

DEMO_SEEDS = (
    ("mutu-demo-node-a", 1.2),
    ("mutu-demo-node-b", 4.0),
)


def demo_registry():
    systems = []
    for seed, device_th in DEMO_SEEDS:
        _priv, pub, address = keypair_from_seed(seed)
        systems.append(
            {
                "address": address,
                "device_th": device_th,
                "attested": False,
                "delegated": False,
            }
        )
    return systems


def write_status_once(path, status, warned, sleep=time.sleep):
    """Write one status snapshot with retries.

    Returns (ok, warned, message): ok True when the file was replaced;
    warned tracks whether a skip warning is already outstanding, so a
    sustained lock warns once and stays silent until a write succeeds
    again; message holds a log line or None.
    """
    tmp = path + ".tmp"
    for _attempt in range(6):
        try:
            with open(tmp, "w") as fh:
                json.dump(status, fh, indent=2)
            os.replace(tmp, path)
            if warned:
                return True, False, "status write resumed"
            return True, False, None
        except OSError:
            sleep(0.5)
    if warned:
        return False, True, None
    return False, True, "status write skipped: file locked; retrying silently"


def build_transport(args):
    """Build the node transport. Tor is opt-in; loopback stays default.

    Raises TorUnavailable when Tor flags are bad or Tor is unusable.
    Never falls back to loopback: a Tor request that fails stays failed.
    """
    if not args.tor:
        return SocketTransport(args.host, args.port)
    try:
        socks_host, socks_port = split_host_port(args.tor_socks, 9050)
        control_host, control_port = split_host_port(args.tor_control, 9051)
    except ValueError:
        raise TorUnavailable("bad Tor address flag (want host:port)")
    return TorTransport(
        host=args.host,
        port=args.port,
        socks_host=socks_host,
        socks_port=socks_port,
        control_host=control_host,
        control_port=control_port,
        cookie_file=args.tor_cookie_file,
        key_file=args.onion_key_file,
    )


def build_parser():
    parser = argparse.ArgumentParser(description="Mutu P2P prototype node")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=18001)
    parser.add_argument("--peers", default="")
    parser.add_argument("--seed-file", default="seeds.json",
                        help="shipped seed list file; missing file means no shipped seeds")
    parser.add_argument("--user-seed-file", default=None,
                        help="operator-added seed list file, priority over shipped seeds")
    parser.add_argument("--seed-mode", default="merge",
                        choices=("merge", "first-only", "none"),
                        help="merge sources, first source only, or no seed lists")
    parser.add_argument("--seed-signer-pub", default=None,
                        help="trusted seed list signer public key hex")
    parser.add_argument("--require-signed-seeds", action="store_true",
                        help="refuse unsigned or badly signed seed lists")
    parser.add_argument("--mine", action="store_true")
    parser.add_argument("--mine-interval", type=float, default=5.0)
    parser.add_argument("--node-seed", default="mutu-demo-node-a")
    parser.add_argument("--daa", action="store_true",
                        help="deferred attestation scaffolding: empty registry, register via attestation")
    parser.add_argument("--device-th", type=float, default=1.2,
                        help="device rate claimed in the DAA registration")
    parser.add_argument("--activation", action="store_true",
                        help="activation mode: bond escrow, work windows, queue")
    parser.add_argument("--activation-threshold", type=int, default=1000,
                        help="activated count where the queue turns on")
    parser.add_argument("--difficulty", action="store_true",
                        help="difficulty mode (default since v034): retargeting proof of work, median-time-past; flag kept for compatibility")
    parser.add_argument("--legacy-fixed-difficulty", action="store_true",
                        help="legacy fixed-difficulty mode for test and development chains; required to resume a stored legacy chain")
    parser.add_argument("--difficulty-initial-bits", type=int, default=TARGET_BITS,
                        help="initial difficulty in leading zero bits (prototype default; launch calibration pending)")
    parser.add_argument("--stratum", action="store_true",
                        help="serve stratum jobs from this node")
    parser.add_argument("--stratum-host", default="127.0.0.1",
                        help="stratum bind address (LAN address for real hardware)")
    parser.add_argument("--stratum-port", type=int, default=3333,
                        help="stratum TCP port")
    parser.add_argument("--stratum-share-bits", type=int, default=4,
                        help="share target in leading zero bits (below block bits)")
    parser.add_argument("--stratum-block-bits", type=int, default=TARGET_BITS,
                        help="block target in leading zero bits (above share bits)")
    parser.add_argument("--stratum-axeos", action="store_true",
                        help="serve Bitcoin-format AxeOS jobs instead of Mutu-native jobs")
    parser.add_argument("--stratum-diagnose-file", default=None,
                        help="append AxeOS submit diagnostics as JSON lines; off by default")
    parser.add_argument("--status-file", default=None)
    parser.add_argument("--state-file", default="node-state.json",
                        help="node state file for resume across restarts")
    parser.add_argument("--fresh", action="store_true",
                        help="ignore saved state and start a clean chain")
    parser.add_argument("--unlock-wallet", action="store_true",
                        help="prompt for wallet passphrase; never a CLI value")
    parser.add_argument("--encrypt-wallet", action="store_true",
                        help="encrypt wallet keys in state under a passphrase")
    parser.add_argument("--locked", action="store_true",
                        help="start locked: sync, relay, status, mining; no spending")
    parser.add_argument("--wallet-passphrase-env", default=None,
                        metavar="NAME",
                        help="environment variable holding wallet passphrase")
    parser.add_argument("--submit-inbox", default=None,
                        help="local file-drop directory for guided-join registration submits")
    parser.add_argument("--inject-to-seed", default=None)
    parser.add_argument("--inject-amount", type=float, default=1.0)
    parser.add_argument("--tor", action="store_true",
                        help="use Tor onion transport instead of loopback")
    parser.add_argument("--tor-socks", default="127.0.0.1:9050")
    parser.add_argument("--tor-control", default="127.0.0.1:9051")
    parser.add_argument("--tor-cookie-file", default=None)
    parser.add_argument("--onion-key-file", default="onion-key.txt")
    parser.add_argument("--onion-address-file", default=None)
    return parser


def _stored_chain_has_blocks(state_data):
    """True when stored state carries a non-genesis block."""
    blocks = state_data.get("blocks") if isinstance(state_data, dict) else None
    if not isinstance(blocks, dict):
        return False
    for block in blocks.values():
        if not isinstance(block, dict):
            continue
        header = block.get("header")
        if isinstance(header, dict) and header.get("height") not in (0, None):
            return True
    return False


def resolve_difficulty_config(args, state_data, log=print):
    """Difficulty config for one run. Returns (config, error).

    Difficulty runs by default (v034). Stored state never flips
    mode silently:

    - Fresh start, or no stored state: default enabled config,
      unless --legacy-fixed-difficulty selects legacy mode.
      --difficulty stands as a compatibility no-op. Both flags
      together conflict and error.
    - Stored enabled config: resumes exactly, parameters
      included. --legacy-fixed-difficulty against stored
      enabled state errors instead of resetting the chain.
    - Stored disabled config: resumes legacy only under the
      explicit --legacy-fixed-difficulty flag. Without that
      flag the run errors with rerun guidance, rather than
      flipping a legacy chain into difficulty mode or silently
      staying legacy.
    - Stored state with no parseable difficulty config
      (legacy-era state): non-genesis blocks follow the stored
      disabled rule. Genesis-only state carries no blocks to
      flip, so default difficulty applies.
    """
    legacy = bool(getattr(args, "legacy_fixed_difficulty", False))
    difficulty_flag = bool(getattr(args, "difficulty", False))
    fresh = bool(getattr(args, "fresh", False))
    initial_bits = getattr(args, "difficulty_initial_bits", TARGET_BITS)
    if legacy and difficulty_flag:
        return None, (
            "difficulty flags conflict: --difficulty and "
            "--legacy-fixed-difficulty cannot combine"
        )
    if fresh or not isinstance(state_data, dict):
        return DifficultyConfig(
            enabled=not legacy, initial_bits=initial_bits
        ), None
    stored = DifficultyConfig.from_dict(state_data.get("difficulty_config"))
    if stored is not None and stored.enabled:
        if legacy:
            return None, (
                "stored chain uses difficulty mode; "
                "--legacy-fixed-difficulty would flip mode and "
                "reset the saved chain. Rerun without the legacy "
                "flag to resume, or with --fresh for a new "
                "legacy chain"
            )
        log("difficulty resumed from saved state")
        return stored, None
    if stored is not None or _stored_chain_has_blocks(state_data):
        if not legacy:
            return None, (
                "stored chain uses legacy fixed difficulty; "
                "difficulty runs by default and mode never flips "
                "silently. Rerun with --legacy-fixed-difficulty "
                "to resume the legacy chain, or with --fresh "
                "for a new difficulty chain"
            )
        log("legacy fixed difficulty resumed from saved state")
        if stored is not None:
            return stored, None
        return DifficultyConfig(
            enabled=False, initial_bits=initial_bits
        ), None
    return DifficultyConfig(
        enabled=not legacy, initial_bits=initial_bits
    ), None


def collect_seed_entries(args, node_salt="", round_index=None, log=print):
    """Seed dial entries from operator and shipped lists (v032).

    Priority order: operator list first, shipped list last.
    Seed mode first-only drops shipped seeds behind an
    operator list. Seed mode none loads nothing. Missing
    shipped file means no shipped seeds. Missing operator
    file, malformed lists, example placeholder lists, and
    signature policy failures raise SeedListError loudly.
    Cold-start trust statement prints with every load: seed
    addresses are a trust point until honest contact.
    """
    if args.seed_mode == "none":
        log("seed lists disabled by seed mode")
        return []
    sources = []
    plan = []
    if args.user_seed_file:
        plan.append((args.user_seed_file, "user", True))
    if args.seed_file:
        plan.append((args.seed_file, "shipped", False))
    for path, label, required in plan:
        if not os.path.exists(path):
            if required:
                raise SeedListError(
                    "operator seed file missing: %s" % path)
            continue
        parsed = load_seed_file(path, source_label=label)
        if args.require_signed_seeds or (
            args.seed_signer_pub and parsed["signed"]
        ):
            if not verify_seed_list(parsed, args.seed_signer_pub):
                raise SeedListError(
                    "seed list signature check failed: %s" % path)
        age = seed_age_status(parsed["generated_at"], time.time())
        log(
            "seed list %s: %d seeds, %d rejected, signed %s, age %s"
            % (
                label,
                len(parsed["seeds"]),
                len(parsed["rejected"]),
                "yes" if parsed["signed"] else "no",
                age,
            )
        )
        sources.append((label, parsed["seeds"]))
    entries = merge_seed_sources(sources, mode=args.seed_mode)
    if entries:
        log(
            "cold start trust: seed addresses are a trust point "
            "until one honest peer connects"
        )
    if round_index is None:
        round_index = int(time.time() // 3600)
    return rotate_seeds(entries, round_index=round_index,
                        node_salt=node_salt)


def maintain_peers(node, addrs, stop_event, interval=5.0):
    """Keep outbound peers filled until stopped.

    The old connector ran once and exited after the first success, so
    a dropped peer never came back. This loop redials any configured
    address that is not currently connected, every interval, until
    the node stops. A successful dial prints once per reconnect; a
    failed dial stays silent until the next pass.

    v028: each pass first dials preferred book addresses through
    node.dial_preferred, anchors before tried before new with
    source diversity, then configured addresses. Auto-connect to
    gossiped addresses ends the deferred state from earlier
    versions; selection bounds live in the peer manager. A node
    object without dial_preferred keeps configured-only behavior.
    """
    addrs = [a.strip() for a in addrs if a.strip()]
    dial_preferred = getattr(node, "dial_preferred", None)
    if not addrs and dial_preferred is None:
        return
    while not stop_event.is_set():
        if dial_preferred is not None:
            try:
                for addr in dial_preferred():
                    print("connected to peer %s" % addr)
            except Exception:
                pass
        try:
            connected = node.connected_peer_addrs()
        except Exception:
            connected = set()
        for addr in addrs:
            if stop_event.is_set():
                return
            if addr in connected:
                continue
            conn = node.connect(addr)
            if conn is not None:
                print("connected to peer %s" % addr)
                connected.add(addr)
        stop_event.wait(interval)


def resolve_wallet_passphrase(env_name=None, prompt=False, confirm=False,
                              prompt_fn=None):
    """Wallet passphrase from environment or prompt, never CLI args.

    Environment path names the variable only; the value stays out
    of the process list. Prompt path hides typing. Confirmation
    applies when setting a new passphrase. Errors stay generic
    and never echo the passphrase.
    """
    if env_name:
        value = os.environ.get(env_name)
        if not value:
            raise ValueError("wallet passphrase environment variable unset")
        return value
    if prompt:
        ask = prompt_fn or getpass.getpass
        value = ask("Wallet passphrase: ")
        if confirm and ask("Repeat wallet passphrase: ") != value:
            raise ValueError("wallet passphrases do not match")
        return value
    return None


def main():
    parser = build_parser()
    args = parser.parse_args()

    state_data, state_warning = load_state(args.state_file, fresh=args.fresh)
    if state_warning:
        print(state_warning)
    if args.fresh and os.path.exists(args.state_file):
        print("fresh start: saved state ignored")
    stored_activation = None
    if isinstance(state_data, dict):
        stored_activation = state_data.get("activation_enabled")
    activation_enabled = args.activation or stored_activation is True
    if stored_activation is True and not args.activation:
        print("activation resumed from saved state")
    if (
        stored_activation is not None
        and stored_activation != activation_enabled
        and not args.fresh
    ):
        print("activation mode changed from saved state; saved chain may reset")
    activation_config = ActivationConfig(
        enabled=activation_enabled,
        queue_threshold=args.activation_threshold,
    )
    if activation_enabled:
        print(
            "activation enabled: bond %.1f, %d windows, queue threshold %d"
            % (
                activation_config.bond_amount,
                activation_config.work_windows,
                activation_config.queue_threshold,
            )
        )
    difficulty_config, difficulty_error = resolve_difficulty_config(
        args, state_data
    )
    if difficulty_error is not None:
        print("difficulty mode error: %s" % difficulty_error)
        return 2
    if difficulty_config.enabled:
        print(
            "difficulty enabled: initial bits %d, retarget every %d blocks, "
            "target spacing %d seconds"
            % (
                difficulty_config.initial_bits,
                difficulty_config.interval,
                difficulty_config.spacing_sec,
            )
        )
    else:
        print(
            "legacy fixed difficulty: %d bits, test and development "
            "chains only" % TARGET_BITS
        )
    # Wallet encryption (v033): encrypted state unlocks through
    # prompt or named environment variable, or starts locked.
    # Plaintext state plus --encrypt-wallet migrates on save and
    # scrubs backup. No passphrase path stores plaintext beyond
    # deterministic demo keys, labelled at startup.
    wallet_session = None
    wallet_vault_record = None
    encrypted_state = state_is_encrypted(state_data)
    want_passphrase = bool(
        args.wallet_passphrase_env or args.unlock_wallet
        or args.encrypt_wallet
        or (encrypted_state and not args.locked
            and sys.stdin.isatty())
    )
    passphrase = None
    if want_passphrase and not args.locked:
        try:
            passphrase = resolve_wallet_passphrase(
                env_name=args.wallet_passphrase_env,
                prompt=not args.wallet_passphrase_env,
                confirm=args.encrypt_wallet and not encrypted_state
                and not args.wallet_passphrase_env,
            )
        except ValueError as exc:
            print("wallet passphrase error: %s" % exc)
            return 2
    if encrypted_state and passphrase is not None:
        limiter = UnlockLimiter()
        attempts = 1 if args.wallet_passphrase_env else 3
        for attempt in range(attempts):
            try:
                wallet_session = load_wallet_session(
                    state_data, passphrase, limiter=limiter)
                break
            except WalletVaultError:
                if attempt + 1 >= attempts:
                    print("wallet unlock failed; state unchanged; "
                          "rerun or start with --locked")
                    return 2
                print("wallet unlock failed; try again")
                passphrase = resolve_wallet_passphrase(prompt=True)
        print("wallet unlocked; keys held in memory only")
    elif encrypted_state:
        wallet_vault_record = state_data["wallet_vault"]
        print("wallet locked; sync, relay, status, and mining "
              "continue; spending waits for unlock")
    if wallet_session is not None:
        saved_priv = wallet_session.wallet_priv_hex
        saved_pub = wallet_session.wallet_pub
        saved_secret = wallet_session.element_secret_hex
    else:
        saved_priv, saved_pub, saved_secret = load_keys(state_data)
    if saved_priv is not None:
        priv, pub = bytes.fromhex(saved_priv), saved_pub
        address = address_of_pub(pub)
        print("resumed wallet from saved state")
    elif encrypted_state and saved_pub is not None:
        priv, pub = None, saved_pub
        address = address_of_pub(pub)
    else:
        if state_data is not None:
            print("saved wallet keys unusable; keys derived from seed")
        priv, pub, address = keypair_from_seed(args.node_seed)
    if passphrase is not None and wallet_session is None \
            and priv is not None:
        element_secret_for_vault = saved_secret
        if args.daa and element_secret_for_vault is None:
            element_secret_for_vault = SoftwareElement.from_seed(
                args.node_seed + "|element").secret_hex()
            saved_secret = element_secret_for_vault
        try:
            wallet_session = WalletSession.create(
                priv.hex(), pub, element_secret_for_vault, passphrase)
        except WalletVaultError as exc:
            print("wallet encryption error: %s" % exc)
            return 2
        if state_has_plaintext_keys(state_data):
            print("legacy plaintext wallet keys migrate to "
                  "encrypted state on save; backup scrubbed")
        print("wallet encryption on; state holds ciphertext only")
    elif not encrypted_state and state_has_plaintext_keys(state_data):
        print("warning: wallet keys stored in plaintext in state; "
              "--encrypt-wallet protects state at rest")
    passphrase = None
    daa_registration = None
    element = None
    if args.daa:
        # DAA mode: the registry starts empty. The node element is
        # domain-separated from the wallet seed, so wallet key material
        # and element secret stay independent, as in production.
        # A saved element secret wins over the seed, so a restart
        # keeps the same system identity even for random elements.
        systems = []
        if priv is None:
            print("wallet locked; attestation registration waits for unlock")
            systems = demo_registry()
            if address not in {s["address"] for s in systems}:
                systems.append(
                    {"address": address, "device_th": 1.2,
                     "attested": False, "delegated": False})
        elif saved_secret is not None:
            element = SoftwareElement(bytes.fromhex(saved_secret))
            print("resumed element from saved state")
        else:
            element = SoftwareElement.from_seed(args.node_seed + "|element")
        if priv is not None:
            group_sig = test_issuer().issue(element.identity_pub_hex())
            daa_registration = build_registration(
                element, TEST_ROOT_ID, group_sig, address, args.device_th
            )
    else:
        systems = demo_registry()
        if address not in {s["address"] for s in systems}:
            print("WARNING: node system not in demo registry; peers using the demo")
            print("registry will reject blocks from this node.")
            systems.append(
                {"address": address, "device_th": 1.2, "attested": False, "delegated": False}
            )

    try:
        transport = build_transport(args)
        node = Node(
            transport,
            node_id=secrets.token_hex(8),
            systems=systems,
            system_id=address,
            wallet_priv=priv,
            wallet_pub=pub,
            services=["relay", "mine"] if args.mine else ["relay"],
            activation_config=activation_config,
            difficulty_config=difficulty_config,
        )
        if state_data is not None:
            restore_warning = apply_state(node, state_data)
            if restore_warning:
                print(restore_warning)
            else:
                print(
                    "resumed chain from saved state: height %d tip %s"
                    % (node.chain.height, node.chain.tip_hash[:12])
                )
        node.start()
    except TorUnavailable as exc:
        print("Tor unavailable: %s" % exc)
        print("Tor transport needs a local Tor with SOCKS and control ports.")
        print("Start Tor first, then rerun with the same flags.")
        return 2
    print("node %s listening on %s:%d as system %s" % (node.node_id, args.host, args.port, address))
    if args.daa:
        print("deferred attestation mode: registry starts empty; registration confirms via blocks")
    else:
        print("demo registry: %s" % ([s["address"][:12] for s in systems],))
    broadcast_registration = False
    if args.daa and daa_registration is not None:
        # A resumed node may already be registered (registry restored)
        # or may already hold its own registration (mempool restored).
        # Neither case re-pools: re-pooling would reject as duplicate.
        registered = any(
            s["address"] == address for s in node.chain.systems
        )
        pooled = daa_registration["txid"] in node.mempool.txs
        if registered:
            print("already registered; skipping own registration")
            if activation_enabled:
                record = node.chain.activation.get(address, {})
                if record.get("activated"):
                    print("already activated")
                else:
                    print("registered, pending activation")
        elif pooled:
            print("own registration already pooled; will broadcast after connecting")
            broadcast_registration = True
        else:
            ok, reason = node.submit_registration(daa_registration)
            if ok:
                print("own registration pooled for the next block")
                broadcast_registration = True
            else:
                print("own registration rejected: %s" % reason)
    try:
        seed_entries = collect_seed_entries(args, node_salt=address)
    except (SeedListError, OSError) as exc:
        print("seed list error: %s" % exc)
        node.stop()
        return 2
    if seed_entries:
        accepted = apply_seeds_to_book(node.peers, seed_entries)
        print(
            "seed addresses in address book: %d accepted of %d"
            % (accepted, len(seed_entries))
        )
    if args.tor:
        print("onion address: %s" % transport.onion_address)
        if args.onion_address_file:
            with open(args.onion_address_file, "w") as fh:
                fh.write(transport.onion_address)

    stop_event = threading.Event()

    connector_thread = threading.Thread(
        target=maintain_peers,
        args=(node, args.peers.split(","), stop_event),
        daemon=True,
    )
    connector_thread.start()

    if broadcast_registration:
        # A registration pooled before any peer connects reaches no
        # one. Broadcast once after the first peer connects, so a
        # non-mining node reaches the miner. The miner already holds
        # its own registration in its pool, so its broadcast is a
        # harmless duplicate for peers.
        def registration_broadcaster():
            deadline = time.time() + 60.0
            while not stop_event.is_set() and time.time() < deadline:
                if node.status()["peers"] > 0:
                    node.broadcast_registration(daa_registration)
                    print("registration broadcast to peers")
                    return
                stop_event.wait(1.0)

        threading.Thread(target=registration_broadcaster, daemon=True).start()

    if args.mine:
        node.start_mining(interval=args.mine_interval)
        print("mining enabled, interval %.1fs" % args.mine_interval)

    stratum_server = None
    if args.stratum:
        try:
            controller = StratumController(
                node,
                share_bits=args.stratum_share_bits,
                block_bits=args.stratum_block_bits,
            )
        except ValueError as exc:
            print("stratum disabled: %s" % exc)
            return 2
        node.stratum_controller = controller
        if args.stratum_axeos:
            axeos = AxeOSController(controller, diagnose_path=args.stratum_diagnose_file)
            if args.stratum_diagnose_file:
                print("axeos diagnose file: %s" % args.stratum_diagnose_file)
            stratum_server = AxeOSServer(axeos, args.stratum_host, args.stratum_port)
            stratum_server.start_background()
            print(
                "axeos stratum listening on %s:%d (share bits %d, block bits %d, "
                "share difficulty %s, block difficulty %s)"
                % (
                    args.stratum_host,
                    stratum_server.port,
                    controller.share_bits,
                    controller.block_bits,
                    axeos.share_difficulty,
                    axeos.block_difficulty,
                )
            )
        else:
            stratum_server = StratumServer(controller, args.stratum_host, args.stratum_port)
            stratum_server.start_background()
            print(
                "stratum listening on %s:%d (share bits %d, block bits %d)"
                % (
                    args.stratum_host,
                    stratum_server.port,
                    controller.share_bits,
                    controller.block_bits,
                )
            )

    if args.inject_to_seed and priv is None:
        print("inject skipped; wallet locked")
    elif args.inject_to_seed:
        _ipriv, _ipub, to_address = keypair_from_seed(args.inject_to_seed)

        def injector():
            while not stop_event.is_set():
                balance = node.status()["own_balance"]
                if balance >= args.inject_amount + 0.05:
                    tx, reason = node.create_and_broadcast_tx(to_address, args.inject_amount)
                    if tx is not None:
                        print("injected tx %s -> %s amount %.2f" % (tx["txid"][:12], to_address[:12], args.inject_amount))
                    else:
                        print("inject failed: %s" % reason)
                    return
                stop_event.wait(1.0)

        threading.Thread(target=injector, daemon=True).start()
        print("injector armed: %.2f to %s once balance allows" % (args.inject_amount, to_address[:12]))

    def status_writer():
        warned = False
        while not stop_event.is_set():
            if args.status_file:
                _ok, warned, message = write_status_once(
                    args.status_file, node.status(), warned
                )
                if message:
                    print(message)
            stop_event.wait(1.0)

    threading.Thread(target=status_writer, daemon=True).start()

    if args.submit_inbox:
        print("submit inbox: %s" % args.submit_inbox)

        def inbox_poller():
            while not stop_event.is_set():
                try:
                    process_inbox(node, args.submit_inbox, log=print)
                except Exception:
                    pass
                stop_event.wait(1.0)

        threading.Thread(target=inbox_poller, daemon=True).start()

    def state_saver():
        warned = False
        while not stop_event.is_set():
            _ok, warned, message = save_state(
                args.state_file,
                node,
                priv.hex() if priv is not None else None,
                pub,
                element.secret_hex() if element is not None else None,
                warned,
                wallet_session=wallet_session,
                wallet_vault_record=wallet_vault_record,
            )
            if message:
                print(message)
            stop_event.wait(5.0)

    threading.Thread(target=state_saver, daemon=True).start()

    try:
        while True:
            time.sleep(1.0)
    except KeyboardInterrupt:
        print("stopping node...")
    finally:
        stop_event.set()
        _ok, _warned, message = save_state(
            args.state_file,
            node,
            priv.hex() if priv is not None else None,
            pub,
            element.secret_hex() if element is not None else None,
            False,
            wallet_session=wallet_session,
            wallet_vault_record=wallet_vault_record,
        )
        if message:
            print(message)
        if stratum_server is not None:
            stratum_server.stop_server()
        node.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
