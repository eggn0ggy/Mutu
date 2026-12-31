# Launch gates

Status date: Dec 30, 2026. Prototype version: v035.
Verdict: not launch-ready. Public testnet readiness also
stands incomplete. Internal testing hardens tested paths
only. Nothing here counts as a security audit, and no
bulletproof claim stands.

Founder launch decisions landed Dec 30, 2026, all ten.
Decision gates below record the decision, the code
evidence, and the remaining unblock path where hardware,
calendar time, recruited operators, or a founder push
still stand between prototype and launch.

Gate states: PASS means evidence stands in the prototype
tree. FAIL means a known gap stands open. BLOCKED means a
founder decision, real hardware, real time, or an external
step must land before progress. Every gate lists evidence
and an unblock path.

## Gate table

| Gate | State | Evidence | Unblock path |
| --- | --- | --- | --- |
| Consensus rules implemented | PASS | Folded payouts, mesa issuance, credited cap, bond plus 56-day wait, activation queue, software identity, most-work finality, UTXO locks, exit consensus. Full suite passes. | Keep suite green. |
| Difficulty default and calibration | BLOCKED | Founder decision Dec 30, 2026: difficulty default-on for all nodes. Retarget every 100 blocks, plus or minus 2 bits clamp, median-time-past, most-work fork choice. Legacy fixed difficulty stands as explicit test/dev flag only. Stored mode flips hard-error at startup, never silent. Provisional launch initial bits: 49, from simulation of one Gamma near 1.2 TH/s. Prototype initial bits stay scaled at 8. | Calibration against real Gamma hardware in Virginia: measure sustained device rate, confirm block spacing near 10 minutes at provisional bits with a handful of systems, set launch initial bits from measurement, never from simulation alone. |
| Emergency drop | PASS | Founder decision Dec 30, 2026: no emergency difficulty drop, retarget only. Explicit rejection: a timestamp-triggered drop pays miners for waiting or future-dating. Bond plus 56-day activation gives population inertia, so hashrate cannot flood in or out at factory speed and the clamped retarget has time to work. Tests prove long gaps inside an interval keep bits and a slow interval moves only the bounded step. | Keep suite green. Honest cost stands: a true hashrate collapse crawls until retarget intervals pass. |
| Registration cap | PASS | Founder decision Dec 30, 2026: consensus cap on registrations per block, 20 per block working number. Over-cap blocks reject in registration resolution, block validation, and replay. Template packing takes at most 20 registrations, remainder stays pooled. Mempool pooled-registration cap of 100 stands as relay policy. Flood tests cover 20 accepted, 21 invalid, template packing under a 25-registration pool. | Keep suite green. |
| Side-branch pruning | PASS | Founder decision Dec 30, 2026: prune old side-branch block bodies, keep headers. Node storage policy, not consensus. Depth parameter proposal: 100 blocks behind the active tip. Re-delivered pruned bodies restore for deep-reorg recovery, then prune again while still side and deep. Flood tests bound stored side bodies while headers and work accounting remain. | Keep suite green. Depth value stays a labelled proposal parameter. |
| Seed list trust | BLOCKED | Founder decision Dec 30, 2026: multiple independent seed operators. Mechanism from v032: shipped list file, operator list, merge and override modes, rotation, anchor learning after handshake. Shipped list holds zero addresses. No real onion address ships, none invented. Signing-skip at launch stands as a proposal: signing proves list origin, never seed honesty. | Recruit 5 to 7 independent seed operators at public testnet prep, collect real seed addresses from operators, founder approval of operator set. Cold-start trust statement below stays true after every mitigation. |
| Commons rules | PASS | Founder decision Dec 30, 2026: commons locked at launch, voting later by voluntary fork. Commons outputs reject every spend in consensus for activated, waiting, and exited signers. No vote transaction exists. Proposal logic from v032 stays testnet-flagged with zero consensus effect, proven by test. Commons holds no power over issuance, cap, payouts, eligibility, or consensus rules. | Spending rules land later through voluntary fork, designed against real network data. Locked balance grows until then. |
| Exit rules | PASS | Founder decision Dec 30, 2026: exit with notice, bond back, cooldown. Exit transaction wired into consensus: two-window notice, queue place lost at notice, bond and escrow release at exit effect, zero earnings forfeit, registry removal at effect, two-window cooldown, full-path rejoin with fresh bond, credited-work wait, 10 TH-days bar, and queue. Replay, mempool, template, UTXO lock conversion, and persistence covered by tests, including queue-dodge and bond-cycling attacks. | Keep suite green. Known limits: deferred-attestation identities with payout address apart from identity key cannot exit under the identity-match rule; guided-join rejoin nonce wiring stands open. |
| 10 TH-days bar | PASS | Founder decision Dec 30, 2026: enforce the 10 TH-days minimum work bar. Credited work amount accumulates per block; qualification requires bond, work blocks, and at least 10 TH-days. A Gamma at 1.2 TH/s reaches 67.2 TH-days across 56 days. A trickle system at 0.1 TH/s reaches 5.6 and does not qualify on schedule. Exact-boundary tests pass. | Keep suite green. |
| Quantum-resistant signatures | PASS | Hybrid Ed25519 + ML-DSA-44 (FIPS 204) signatures wired through wallet transfers, UTXO spends, software registration, exit, guided join identity, seed-list signing, stratum identity shares, and deferred-attestation scaffolding (v035). Both components must verify; Ed-only, PQ-only, swapped-component, truncated, oversized, version-downgrade, and cross-type replay material reject in tests/test_hybrid_quantum_v035.py. Address v2 keeps the full 256-bit hash commitment. One 32-byte master seed derives both keys, so paper recovery and the wallet vault restore the identical hybrid identity. Measured: registration about 7,955 bytes, 20 registrations about 159 KB against the 2 MB block cap, one-input UTXO transaction about 8,172 bytes (roughly 257 per block), sign about 0.50 ms and verify about 0.68 ms on the build machine. SHA-256 proof-of-work stands unchanged: Grover gives a square-root speedup, retarget plus cap, bond, wait, and queue bound a quantum miner. | Keep suite green. Dependency floor: `cryptography` 47 or newer for ML-DSA support; older releases fail at import, so node setup must install or upgrade before first run. ML-DSA-44 parameter choice stands as a proposal, founder veto stands; ML-DSA-65 costs about 640 more public-key bytes and 889 more signature bytes per signature. Pi-class verify timing stands as estimate until hardware runs it. No absolute resistance claim: future cryptanalysis can weaken either scheme, versioned formats keep migration planned. |
| Node wallet encryption | PASS | Node wallet private key and element secret encrypt under passphrase in state version 2 (v033): scrypt plus ChaCha20-Poly1305, same envelope as guided seed (v031). Plaintext state migrates in place with backup scrubbing. Locked node syncs, relays, reports status, and mines; spending waits for unlock. | Keep suite green. Passphrase choice and paper backup stay operator duties. Unlocked process memory and copies elsewhere on disk stay outside file encryption. |
| Tor plus Gamma real | FAIL | Tor sync between two machines stands proven from earlier runs. Gamma shares stand proven against the stratum bridge. Combined Tor plus Gamma run on real hardware stands unproven. Difficulty calibration rides on the same session. | Hardware session in Virginia: Gamma, controller, Tor transport, activation mode, matching status files, calibration measurement. |
| Three real machines | FAIL | Three-node churn passes in simulation (v022). Eclipse resistance passes in simulation with an honest anchor (v028). Three real machines over Tor stand unproven. | P16s node setup completion, then three-machine Tor run with dropout and rejoin, status and snapshot agreement recorded. |
| Real 56-day run | FAIL | Activation timing passes in compressed simulation. Real 56-day credited-work run stands unproven. | Calendar run from registration through activation on real hardware. |
| Public testnet soak | BLOCKED | Founder decision Dec 30, 2026: soak until gates pass, no fixed date. No public testnet runs yet. Soak checklist below publishes the ending evidence. | Close seed operator, repo sync, Tor plus Gamma, and calibration gates, then public soak with strangers joining, incident log, restart and reorg observation, until every soak gate passes. |
| Repo sync | BLOCKED | v034 sync pushed Dec 30, 2026 as de65944 through Tor, 88 files, public tree verified against manifest. v035 hybrid signatures coded after that push; REPO_SYNC_MANIFEST.md refreshed to v035. Public repo therefore lags one version until the next push. | Founder pushes v035 through Tor with a founder-approved commit message, then verification of public tree against manifest. |
| P16s node setup | BLOCKED | Node setup on the P16s machine stands started and incomplete. No verified node run from that machine stands recorded. | Complete machine setup, run node, record status output, join two-node or Tor run. |

## Founder decisions, Dec 30, 2026

1. Difficulty default-on for all nodes. Calibration
   against real Gamma deferred until Virginia.
2. No emergency difficulty drop. Retarget only.
3. Consensus cap on registrations per block, 20 per
   block working number.
4. Prune old side-branch block bodies, keep headers.
5. Multiple independent seed operators, recruited at
   public testnet prep.
6. Commons locked at launch, voting later by voluntary
   fork.
7. Exit with notice, bond back, cooldown.
8. Enforce the 10 TH-days minimum work bar.
9. Repo sync approved after decisions coded. Founder
   pushes through Tor, commit message founder-approved.
10. Public testnet soak until gates pass, no fixed date.

## Difficulty calibration procedure

Provisional launch initial bits stand at 49, from
simulation: one Gamma near 1.2 TH/s converges near
49 bits at 10-minute spacing. Simulation never sets
launch calibration alone.

Calibration session, real Gamma in Virginia:

1. Run controller plus Gamma against the stratum bridge
   at provisional bits. Record sustained device rate
   across hours, not peak dashboard readings.
2. Confirm share acceptance and block spacing near
   10 minutes with a handful of systems mining.
3. Adjust initial bits so early blocks land near target
   spacing without instant retarget pressure. One bit
   doubles or halves expected time.
4. Record measured rate, chosen bits, and session
   evidence in the gate table before public testnet.
5. Stratum block-bits filter must track required bits
   after retargets; operator raises the filter or found
   blocks reject. No consensus risk stands in the filter.

## Public testnet soak checklist

Founder decision: soak ends on evidence, never on a
calendar date. Thresholds below stand as proposals,
labelled, pending founder veto.

- At least 25 independent nodes observed online across
  the soak, run by operators outside the founding setup.
- At least 3 seed operators stable across the soak,
  with 5 to 7 recruited before launch.
- One full 56-day activation cycle completed by a
  stranger system: registration, bond, credited work,
  10 TH-days bar, activation, spendable earnings.
- No open consensus bug. Every incident logged, every
  consensus incident closed with a regression test.
- Tor plus Gamma proven on real hardware, difficulty
  calibrated from measurement.
- Restart, reorg, exit, and rejoin observed on the
  public network without manual state repair.
- Repo public tree matches the sync manifest.

## Cold-start seed trust, plain statement

Seed addresses are a trust point. A fresh node holds no
address book, no anchors, and no tried history. First
addresses come from a shipped list, an operator-added list,
explicit peer flags, or an address shared through another
channel. A poisoned list, or a list where every seed sits
under attacker control, eclipses a fresh node until one
honest address arrives. Eclipse at cold start can feed a
valid fork with less work and hide the honest chain.

Mitigations bound damage. Mitigations never remove the
trust point:

- Multiple independent seed operators raise poisoning cost.
- Operator-added seeds and override mode drop shipped trust.
- Rotation spreads first dials across seeds.
- Signing proves list origin under one signer key. Trust
  moves to signer key distribution. Signing never proves
  seed honesty. Signing-skip at launch stands as proposal.
- Anchor learning ends seed privilege after honest contact.
  Anchors persist across restarts and redial first.
- Staleness marking flags old lists instead of silent use.

## Commons, locked at launch

Current state: commons accumulates and never spends.
Founder decision Dec 30, 2026 keeps that state at
launch. Proposal logic with vote delay, 25 percent
per-window cap, quorum, and majority stays
testnet-flagged with zero consensus effect.

Reasoning: launch stands as the weakest capture moment,
with the smallest activated count. A locked pot grows
while the network hardens. Spending rules designed with
real voter behaviour data beat spending rules guessed
before launch. Later spending lands through voluntary
fork only.

Commons spending can misdirect funds at worst under
every future option. Commons holds no power over
issuance, cap, payouts, eligibility, or consensus rules.

## Exit, wired into consensus

Current state: exit transaction exists in consensus.
Notice spans two windows. Queue place forfeits at
notice. Bond and escrow release at exit effect, never
at notice. Earnings forfeit stands at zero. Registry
entry removes at effect. Cooldown spans two windows
after effect. Rejoin restarts the full path: fresh
bond escrow, full credited-work wait, 10 TH-days bar,
queue entry at the back.

Anti-gaming limit: identity creation costs nothing.
Exit rules stop one identity from cycling faster than
the standard path. Bond, credited-work wait, work bar,
and queue price fresh identities. No exit rule makes
fake identities impossible.

## Proven and unproven, summary

Proven in simulation and internal tests: chain sync,
most-work selection, churn reconvergence, activation and
queue maths, software registration, attack regressions,
eclipse resistance with honest anchor, fuzz and resource
bounds, encrypted guided seed, node wallet encryption,
hybrid quantum-resistant signatures,
local submit inbox, seed list mechanism, commons locked
in consensus, exit and rejoin in consensus, difficulty
default-on with clamped retarget, registration cap,
10 TH-days bar, side-branch pruning, verified snapshot
agreement.

Unproven: Tor plus Gamma together, difficulty
calibration on real hardware, three real machines,
real 56-day run, public testnet soak, real scale,
patient attacker behaviour, seed operator operation,
v035 repo sync push, Pi-class hybrid verify timing.
