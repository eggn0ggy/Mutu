#!/usr/bin/env python3
"""Live two-process stratum smoke test. Loopback only, no hardware.

Starts two nodes in a temp directory (state and status files never
touch a real demo folder), runs a scripted signed miner against the
controller, and checks: shares counted, stratum blocks accepted by
the peer, matching tips, registry 2, escrow filling, and books
closing. Activation stays pending by design: 80 blocks of credited
work are required, and the smoke mines only a few.

Run from the prototype folder:

    python smoke_stratum.py

Exit code 0 means every check passed. Node logs print on failure.
"""

import json
import os
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from mutu_p2p.daa import SoftwareElement  # noqa: E402
from mutu_p2p.signing import keypair_from_seed  # noqa: E402
from mutu_p2p.stratum_client import ScriptedMiner, StratumError  # noqa: E402

TARGET_HEIGHT = 6
TIMEOUT = 180.0


def read_status(path):
    with open(path) as handle:
        return json.load(handle)


def wait_for(check, timeout, what):
    deadline = time.time() + timeout
    while time.time() < deadline:
        value = check()
        if value:
            return value
        time.sleep(0.5)
    raise AssertionError("timed out waiting for %s" % what)


def main():
    tmp = tempfile.mkdtemp(prefix="mutu-stratum-smoke-")
    status_a = os.path.join(tmp, "status-a.json")
    status_b = os.path.join(tmp, "status-b.json")
    state_a = os.path.join(tmp, "state-a.json")
    state_b = os.path.join(tmp, "state-b.json")
    base_a = [
        sys.executable, os.path.join(HERE, "run_node.py"),
        "--port", "18101", "--node-seed", "mutu-demo-node-a",
        "--status-file", status_a, "--state-file", state_a,
        "--daa", "--activation", "--device-th", "1.2",
        "--stratum", "--stratum-port", "13333", "--stratum-share-bits", "4",
    ]
    base_b = [
        sys.executable, os.path.join(HERE, "run_node.py"),
        "--port", "18102", "--peers", "127.0.0.1:18101",
        "--node-seed", "mutu-demo-node-b",
        "--inject-to-seed", "mutu-demo-node-a",
        "--status-file", status_b, "--state-file", state_b,
        "--daa", "--activation", "--device-th", "4.0",
    ]
    proc_a = subprocess.Popen(
        base_a, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
    )
    proc_b = subprocess.Popen(
        base_b, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
    )
    failures = []
    try:
        wait_for(
            lambda: os.path.exists(status_a) and os.path.exists(status_b),
            60.0,
            "status files",
        )
        # The miner must not outrun peering: B dials A once, then
        # retries every 5s, so an early miner can mine a dozen blocks
        # before B connects and registers. Wait for both peers plus
        # both pooled registrations on A before mining starts.
        def peered_and_pooled():
            try:
                a = read_status(status_a)
                b = read_status(status_b)
            except (OSError, ValueError):
                return False
            return (
                a.get("peers", 0) >= 1
                and b.get("peers", 0) >= 1
                and a.get("mempool", 0) >= 2
            )

        wait_for(peered_and_pooled, 60.0, "peering and registrations")
        _priv, _pub, address_a = keypair_from_seed("mutu-demo-node-a")
        element = SoftwareElement.from_seed("mutu-demo-node-a|element")
        miner = ScriptedMiner(timeout=30.0)
        miner.connect("127.0.0.1", 13333)
        miner.subscribe()
        ok, reason, pending = miner.authorize(address_a, "x")
        assert ok, "authorize rejected: %s" % reason
        job = None
        for msg in pending:
            if msg.get("method") == "mining.notify":
                from mutu_p2p.stratum_client import parse_notify

                job = parse_notify(msg["params"])
        if job is None:
            job = miner.wait_job()
        shares = 0
        blocks = 0
        rejected = 0
        start_nonce = 0
        deadline = time.time() + TIMEOUT
        while time.time() < deadline:
            try:
                current = read_status(status_a)
            except (OSError, ValueError):
                current = {"height": 0}
            if current.get("height", 0) >= TARGET_HEIGHT:
                break
            nonce = miner.find_nonce(job, job["share_bits"], start=start_nonce)
            if nonce is None:
                job = miner.wait_job()
                start_nonce = 0
                continue
            sig = miner.sign_share(element, job, nonce)
            accepted, is_block = miner.submit(job, nonce, sig)
            if accepted:
                shares += 1
                start_nonce = nonce + 1
                if is_block:
                    blocks += 1
                    job = miner.wait_job()
                    start_nonce = 0
            else:
                # Rejection without a new block means no refresh
                # arrives: wait briefly, then keep the current job.
                try:
                    job = miner.wait_job(timeout=2.0)
                except StratumError:
                    pass
                start_nonce = nonce + 1
                rejected += 1
                if rejected > 20:
                    raise AssertionError("too many rejected shares")
        miner.close()
        print("miner: %d shares, %d blocks" % (shares, blocks))
        if blocks < 1:
            failures.append("no stratum block found")
        # Let heights settle, then read both files at one height.
        stable = None
        stable_since = None
        deadline = time.time() + 60.0
        while time.time() < deadline:
            a = read_status(status_a)
            b = read_status(status_b)
            if a["height"] == b["height"] and a["tip"] == b["tip"]:
                if stable == a["height"]:
                    if time.time() - stable_since >= 3.0:
                        break
                else:
                    stable = a["height"]
                    stable_since = time.time()
            else:
                stable = None
            time.sleep(0.5)
        a = read_status(status_a)
        b = read_status(status_b)
        print("final: height %d tip %s" % (a["height"], a["tip"]))
        print("A balance %.4f, B balance %.4f" % (a["own_balance"], b["own_balance"]))
        print("issued %.2f, commons %.2f, escrow %.2f" % (a["total_issued"], a["commons"], a["escrow_total"]))
        print("stratum shares %d, blocks %d, rejected %d" % (a["stratum_shares"], a["stratum_blocks"], a["stratum_rejected"]))
        if a["height"] != b["height"] or a["tip"] != b["tip"]:
            failures.append("tips differ: A %s, B %s" % (a["height"], b["height"]))
        if a["registry"] != 2 or b["registry"] != 2:
            failures.append("registry not 2")
        if abs(a["escrow_total"] - 10.0) > 1e-6:
            failures.append(
                "escrow not 10.0 (both bonds): %.4f" % a["escrow_total"]
            )
        if a.get("activated") != 0:
            failures.append("activated unexpectedly nonzero before 80 blocks")
        if a["stratum_shares"] < 1 or a["stratum_blocks"] < 1:
            failures.append("stratum counts missing from status")
        held = (
            a["own_balance"]
            + b["own_balance"]
            + a["commons"]
            + a["escrow_total"]
        )
        fee = a["total_issued"] - held
        print("implied fee-sink %.4f" % fee)
        if abs(fee) > 1e-6 and abs(fee - 0.05) > 1e-6:
            failures.append("books do not close: fee-sink %.4f" % fee)
    except (AssertionError, StratumError, OSError, ValueError) as exc:
        failures.append(str(exc))
    finally:
        for proc in (proc_a, proc_b):
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
        for proc, name in ((proc_a, "A"), (proc_b, "B")):
            if failures and proc.stdout is not None:
                print("--- node %s log (tail) ---" % name)
                try:
                    out, _err = proc.communicate(timeout=5)
                    print("\n".join(out.splitlines()[-30:]))
                except Exception:
                    pass
    if failures:
        print("SMOKE FAILED:")
        for failure in failures:
            print("  - %s" % failure)
        return 1
    print("SMOKE PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
