#!/usr/bin/env python3
"""Guided join setup command for the Mutu P2P prototype (v031).

Commands: create, resume, confirm, restore, registration,
submit, status. Create makes a system identity locally, sets a
passphrase through hidden prompts, and starts paper backup
verification. Backup verification cannot be skipped. Restore
takes paper words and a new passphrase through hidden prompts
and recreates the identical identity. Every command unlocks
the encrypted guided state with the passphrase. Submit queues
the signed registration in a running node submit inbox
directory and checks the node receipt on retry. Registration
prints the signed transaction as JSON. Status reads a node
state file and prints plain bond, work, activation, and
locked-earnings lines.

Recovery words print only during the backup step. Passphrase
never prints, persists, or logs. Seed storage and encoding
limits sit in mutu_p2p/guided_join.py documentation: prototype
encoding, not BIP39-compatible; seed encrypted at rest under
the passphrase. Forgotten passphrase plus paper words restores
identity. Forgotten passphrase plus lost paper means no
recovery.
"""

import argparse
import getpass
import json
import os
import sys

from mutu_p2p.activation import ActivationConfig
from mutu_p2p.chain import ChainState
from mutu_p2p.difficulty import DifficultyConfig
from mutu_p2p.daa import TEST_ROOTS
from mutu_p2p.guided_join import (
    BACKUP_WARNING_LINES,
    ENCODING_LABEL,
    STEP_ADDRESS_CONFIRMED,
    STEP_BACKUP_PENDING,
    STEP_BACKUP_VERIFIED,
    STEP_REGISTERED,
    GuidedJoin,
    GuidedJoinError,
)
from mutu_p2p.mempool import Mempool
from mutu_p2p.persist import apply_state, load_state

DEFAULT_STATE = "guided-join-state.json"


def _print_words(flow, output_fn):
    output_fn("Recovery words (%s):" % ENCODING_LABEL)
    for index, word in enumerate(flow.recovery_words(), start=1):
        output_fn("%2d. %s" % (index, word))
    for line in BACKUP_WARNING_LINES:
        output_fn(line)


def _verify_from_paper(flow, input_fn, output_fn):
    first, second = flow.backup_challenge_positions()
    first_word = input_fn("Type word %d from paper copy: " % first)
    second_word = input_fn("Type word %d from paper copy: " % second)
    flow.verify_backup(first_word, second_word)
    output_fn("Backup verification passed.")
    output_fn("Payout address: %s" % flow.payout_address)
    output_fn("Next step: confirm command.")


def _load_existing(path, secret_input_fn, output_fn):
    if not os.path.exists(path) and not os.path.exists(path + ".bak"):
        raise GuidedJoinError("guided state file missing; run create or restore")
    passphrase = secret_input_fn("Type passphrase: ")
    flow = GuidedJoin.load(path, passphrase=passphrase)
    if flow.migration_warning:
        output_fn(flow.migration_warning)
    return flow


def _new_passphrase(secret_input_fn):
    first = secret_input_fn("Set passphrase (8+ characters): ")
    second = secret_input_fn("Type passphrase again: ")
    if first != second:
        raise GuidedJoinError("passphrase entries differ; nothing saved")
    return first


class _ChainHolder:
    """Minimal holder for persist.apply_state chain replay."""

    def __init__(self, data):
        self.roots = TEST_ROOTS
        self.activation_config = ActivationConfig(
            enabled=data.get("activation_enabled") is True
        )
        # Status replay uses the stored difficulty mode exactly:
        # stored enabled resumes enabled, stored disabled or
        # legacy-era state with blocks replays as legacy, and
        # genesis-only state takes the default. Mode never
        # flips silently during a status read.
        stored = DifficultyConfig.from_dict(data.get("difficulty_config"))
        if stored is not None:
            self.difficulty_config = stored
        elif any(
            isinstance(block, dict)
            and isinstance(block.get("header"), dict)
            and block["header"].get("height") not in (0, None)
            for block in (data.get("blocks") or {}).values()
        ):
            self.difficulty_config = DifficultyConfig(enabled=False)
        else:
            self.difficulty_config = DifficultyConfig()
        self.chain = ChainState(
            [dict(s) for s in data["genesis_systems"]],
            roots=self.roots,
            activation_config=self.activation_config,
            difficulty_config=self.difficulty_config,
        )
        self.mempool = Mempool()

    def _sync_registry(self):
        pass


def _status_lines(guided_path, node_state_path, secret_input_fn, output_fn):
    flow = _load_existing(guided_path, secret_input_fn, output_fn)
    data, warning = load_state(node_state_path)
    if data is None:
        raise GuidedJoinError(
            warning or "node state file missing; status needs chain state"
        )
    holder = _ChainHolder(data)
    apply_warning = apply_state(holder, data)
    if apply_warning:
        raise GuidedJoinError(apply_warning)
    return flow.submission_lines() + flow.status_lines(holder.chain)


def build_parser():
    parser = argparse.ArgumentParser(
        description="Guided join setup for Mutu P2P prototype"
    )
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("create", "resume", "confirm", "restore",
                 "registration", "submit", "status"):
        child = sub.add_parser(name)
        child.add_argument("--state", default=DEFAULT_STATE,
                           help="guided state file path")
        if name == "create":
            child.add_argument("--device-th", type=float, default=1.2,
                               help="declared device rate in TH/s")
        if name == "restore":
            child.add_argument("--device-th", type=float, default=1.2,
                               help="declared device rate in TH/s")
        if name == "submit":
            child.add_argument("--inbox", default="submit-inbox",
                               help="running node submit inbox directory")
        if name == "status":
            child.add_argument("--node-state", default="node-state.json",
                               help="node state file path")
    return parser


def main(argv=None, input_fn=input, secret_input_fn=None, output_fn=print):
    if secret_input_fn is None:
        secret_input_fn = getpass.getpass
    args = build_parser().parse_args(argv)
    try:
        if args.command == "create":
            if os.path.exists(args.state):
                raise GuidedJoinError(
                    "guided state file exists; run resume or restore elsewhere"
                )
            passphrase = _new_passphrase(secret_input_fn)
            flow = GuidedJoin(args.state, device_th=args.device_th,
                              passphrase=passphrase)
            flow.create_system()
            output_fn("System created locally. Identity key stays on machine.")
            _print_words(flow, output_fn)
            _verify_from_paper(flow, input_fn, output_fn)
        elif args.command == "resume":
            flow = _load_existing(args.state, secret_input_fn, output_fn)
            output_fn("Setup step: %s" % flow.step)
            for line in flow.submission_lines():
                output_fn(line)
            output_fn("Payout address: %s" % flow.payout_address)
            if flow.step == STEP_BACKUP_PENDING:
                _print_words(flow, output_fn)
                _verify_from_paper(flow, input_fn, output_fn)
            elif flow.step == STEP_BACKUP_VERIFIED:
                output_fn("Next step: confirm command.")
            elif flow.step == STEP_ADDRESS_CONFIRMED:
                output_fn("Next step: submit command with node inbox.")
            elif flow.step == STEP_REGISTERED:
                output_fn("Next step: status command.")
        elif args.command == "confirm":
            flow = _load_existing(args.state, secret_input_fn, output_fn)
            output_fn("Payout address: %s" % flow.payout_address)
            output_fn(
                "Payout address and system identity are the same key. "
                "Earnings pay to the address."
            )
            typed = input_fn("Type payout address exactly: ")
            flow.confirm_address(typed)
            output_fn("Address confirmation passed.")
            output_fn("Next step: submit command with node inbox.")
        elif args.command == "restore":
            if os.path.exists(args.state):
                raise GuidedJoinError(
                    "guided state file exists; restore needs a fresh path"
                )
            phrase = secret_input_fn("Type recovery words in order: ")
            passphrase = _new_passphrase(secret_input_fn)
            flow = GuidedJoin(args.state, device_th=args.device_th,
                              passphrase=passphrase)
            flow.restore_from_words(phrase)
            output_fn("Identity restored from paper words.")
            output_fn("Payout address: %s" % flow.payout_address)
            output_fn("Next step: confirm command.")
        elif args.command == "registration":
            flow = _load_existing(args.state, secret_input_fn, output_fn)
            output_fn(json.dumps(flow.registration_tx(), indent=2, sort_keys=True))
        elif args.command == "submit":
            flow = _load_existing(args.state, secret_input_fn, output_fn)
            if flow.check_submission(args.inbox):
                output_fn("Submission status: registered.")
            else:
                _ok, message = flow.submit_via_inbox(args.inbox)
                output_fn(message)
                for line in flow.submission_lines():
                    output_fn(line)
        elif args.command == "status":
            for line in _status_lines(args.state, args.node_state,
                                      secret_input_fn, output_fn):
                output_fn(line)
    except GuidedJoinError as exc:
        output_fn("Error: %s" % exc)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
