#!/usr/bin/env python3
"""Scripted stratum miner (demo). No hardware required.

Connects to a stratum controller, authorizes as one system address,
and hashes candidate headers until shares and blocks are found.
Signed submits use the element identity key derived from the node
seed, mirroring run_node.py element derivation. Unsigned submits
skip the identity proof.

Example (controller on loopback, demo system A):

    python mine_stratum.py --node-seed mutu-demo-node-a --port 3333

Stop with Ctrl+C. A --blocks limit stops after that many blocks.
"""

import argparse
import secrets
import sys
import time

from mutu_p2p.daa import SoftwareElement
from mutu_p2p.signing import keypair_from_seed
from mutu_p2p.stratum_client import ScriptedMiner, StratumError


def main(argv=None):
    parser = argparse.ArgumentParser(description="Scripted stratum miner")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=3333)
    parser.add_argument("--node-seed", default="mutu-demo-node-a",
                        help="seed for the payout address and element")
    parser.add_argument("--password", default="x")
    parser.add_argument("--unsigned", action="store_true",
                        help="submit without an identity signature")
    parser.add_argument("--blocks", type=int, default=0,
                        help="stop after this many blocks (0 runs until stopped)")
    args = parser.parse_args(argv)

    _priv, _pub, address = keypair_from_seed(args.node_seed)
    element = None
    if not args.unsigned:
        element = SoftwareElement.from_seed(args.node_seed + "|element")
    miner = ScriptedMiner()
    try:
        miner.connect(args.host, args.port)
        miner.subscribe()
        ok, reason, pending = miner.authorize(address, args.password)
        if not ok:
            print("authorize rejected: %s" % reason)
            return 1
        job = None
        for msg in pending:
            if msg.get("method") == "mining.notify":
                from mutu_p2p.stratum_client import parse_notify

                job = parse_notify(msg["params"])
        if job is None:
            job = miner.wait_job()
        print(
            "mining as %s at height %d (share bits %d, block bits %d)"
            % (address[:12], job["height"], job["share_bits"], job["block_bits"])
        )
        shares = 0
        blocks = 0
        start_nonce = secrets.randbits(32)
        while True:
            nonce = miner.find_nonce(job, job["share_bits"], start=start_nonce)
            if nonce is None:
                print("no share found in range; waiting for a new job")
                job = miner.wait_job()
                continue
            sig = None
            if element is not None:
                sig = miner.sign_share(element, job, nonce)
            accepted, is_block = miner.submit(job, nonce, sig)
            if accepted:
                shares += 1
                start_nonce = nonce + 1
                if is_block:
                    blocks += 1
                    print(
                        "block found at height %d (shares %d)"
                        % (job["height"], shares)
                    )
                    if args.blocks and blocks >= args.blocks:
                        print("block limit reached: %d blocks, %d shares" % (blocks, shares))
                        return 0
                    job = miner.wait_job()
                    start_nonce = secrets.randbits(32)
                    continue
            else:
                # Stale job or rejected share: take the freshest job.
                try:
                    job = miner.wait_job(timeout=2.0)
                except StratumError:
                    pass
                start_nonce = nonce + 1
    except StratumError as exc:
        print("stratum error: %s" % exc)
        return 1
    except KeyboardInterrupt:
        print("stopped.")
        return 0
    finally:
        miner.close()


if __name__ == "__main__":
    sys.exit(main())
