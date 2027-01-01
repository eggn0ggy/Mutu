# Mutu Spec Sheet, Plain English

Current as of Dec 30, 2026. Spec v0.5.2 is the adopted snapshot.
Later founder decisions supersede parts of that snapshot.
Proposals are labelled as proposals. Proposals are not settled rules.

## The idea in one paragraph

Mutu is a standalone SHA-256 coin built for small home miners.
One small miner, capped like everyone else, earns real coins regularly.
No premine. No admin keys. No factory-dominated mining.
Participation before price. Miners first. Nothing for sale at launch.
Truly peer-to-peer, over Tor, pseudonymous launch.

## Hardware

- Bitaxe-class small miners. Stock hardware. Plug and play.
- A Gamma 602 runs about 1.06 to 1.10 TH/s. TH/s means mining speed.
- Small controller computer plus miner. No mods. No soldering.
- Laptops are out as miners. Industrial ASICs gain no advantage,
  because the cap is low. Factories can exist as many capped systems.
  Factories cannot win by size alone. Each system faces the same cap,
  the same bond, and the same wait.
- GPUs are not useful Mutu miners. The puzzle is Bitcoin-style SHA-256.
  A Gamma is built only for that puzzle. A GPU burns far more power
  for far less work, and the cap makes extra power pointless.

## The cap

- 80W per system, enforced as credited work, not verified watts.
  The chain cannot measure electricity. The chain can measure work.
- Credited cap at launch: 4.57 TH/s per system.
- Cap schedule by epoch, TH/s: 4.57, 5.38, 6.33, 7.44, 8.76,
  10.30, 12.12, 14.26, 16.78, 19.74. Tail keeps 19.74.
- Honest wording: one system, one cap. The chain enforces identity,
  system, cap, and bond. The chain does not count physical chips.

## Issuance

- Block time target: 10 minutes.
- Epochs: 210,000 blocks each, about 4 years.
- New coins per block by epoch: 8, 12, 18, 26, 26, 18, 12, 8, 4, 2.
- Tail: 1.0 coin per block, forever.
- Total over the first 40 years: about 28.14 million coins.
- No issuance step is worse than a halving. The shape is a mesa:
  rises, plateaus, falls, then a permanent tail.
- No premine. Founder launches as system number one, first to
  register, with a small miner, under identical rules. Founder exits
  after genesis. No privileges.

## Payouts, folded

Founder decision, Oct 31, 2026. The old three-slice split is dead.
No separate dividend pool. No square-root weighting.
No 2.3x small-miner premium.

- Commons takes 2% off the top.
- The rest splits 49% to the block finder, 51% to mining work.
- Block finder also gets all transaction fees.
- Real totals: commons 2%, block finder 48.02%, work 49.98%.
- Never write 49 + 51 + 2. That double-counts the commons cut.
- Work pay is pro-rata to capped credited work. Proposal detail,
  pending founder veto: no pay cliff, delegated work paid full
  pro-rata before an operator fee capped at 5%.

## Joining and activation

Founder decisions, Oct 31, 2026.

- Launch identity is a software identity. No chip proof required.
- Attestation is deferred to a possible future upgrade.
  Attestation is not a launch requirement. Stock Gammas work as-is.
- Bond: 5 coins, filled from escrowed work earnings.
- Wait: 56 days of credited, sustained work before activation.
- Before activation, earnings sit locked in escrow.
- After activation, escrowed earnings become spendable.
  The bond stays locked.
- A miner who barely works never fills the bond and never activates.
  Locked earnings are kept, not taken away.
- Founder decision Dec 30, 2026: minimum work bar of 10 TH-days
  across 56 days, enforced in code. TH-days means mining speed
  multiplied by days. A Gamma at 1.2 TH/s reaches 67.2 TH-days
  and passes in about 8.3 days. A trickle miner at 0.1 TH/s
  reaches 5.6 TH-days and does not qualify on schedule.
  Waiting is not enough. Working is required.
- Founder decision Dec 30, 2026: registrations cap at 20 per
  block in consensus. Honest joining never notices the cap.
  Junk registration floods throttle to a rate storage absorbs.
- Founder decision Dec 30, 2026: exit with notice, bond back,
  cooldown. Notice spans two windows. Queue place is lost at
  notice. Bond returns at exit. No earnings are taken away.
  Rejoining restarts the full path: fresh bond, full wait,
  work bar, queue. Join freely, leave cleanly, nobody trapped.

## The queue

- Below 1,000 activated systems, the queue is off.
  Qualified systems activate right away.
- At 1,000 or more activated systems, only 10% more systems can
  activate per window. A window is 28 days in the proposal detail.
- Nobody activates early between window boundaries.
- Plain cost of fake identities: outvoting 1,000 activated systems
  takes 1,001 identities, 5,005 bond coins locked, and at least
  280 days. Money can still buy that. Cost prices and slows an
  attack. Cost does not make an attack impossible.

## Money format

- UTXO model, Bitcoin-style. Transparent at launch.
- Tier 2 privacy package dropped Oct 26, 2026. Privacy deferred,
  not foreclosed. UTXO keeps a later path open.
- v0.6 scope: UTXO layer, 2 MB block cap, Lightning hooks.
- Proposal details, pending founder veto: 1 coin equals
  100,000,000 units, integer units only, fee floor 1 unit per
  virtual byte, dust threshold 1,000 units with carry-forward.

## Network

- Peer-to-peer over Tor. Version 3 onion addresses. No public IP.
- Most-work finality, Bitcoin-style. No admin keys. No upgrade keys.
- Commons cannot change consensus rules. Founder decision
  Dec 30, 2026: commons locked at launch, voting later by
  voluntary fork. The pot grows while the network hardens.
  Issuance, caps, payouts, and eligibility sit outside
  commons control under every future option.
- Founder decision Dec 30, 2026: difficulty adjustment on by
  default for every node. Retarget every 100 blocks, bounded
  step, median-time-past. No emergency difficulty drop:
  retarget only, because a drop pays miners for waiting.
  Launch starting difficulty calibrates against a real Gamma
  before public testnet. Provisional starting point from
  simulation: 49 bits for one Gamma.
- Founder decision Dec 30, 2026: multiple independent seed
  operators run the front door, recruited at public testnet
  prep. Shipped seed list holds zero addresses until real
  operators exist. No address is ever invented.
- Founder decision Dec 30, 2026: old side-branch block bodies
  prune, headers stay. Cheap junk branches cannot fill a
  small node disk.
- Founder decision Dec 30, 2026: public testnet soak ends
  when gates pass, never on a fixed date.
- One implementation only. No independent audit gate.
  No vendor deals. No chip-company agreements.
- Public code, public spec, public testnet, public review.
- Real names stay out of Mutu material. Attribution defers to
  eggnoggy. Public pages keep personality and friendly voice.
  Technical deliverables keep impersonal voice.

## Value with no liquidity

- Nothing sells at launch. No exchange rate out the gate.
  Miners first. Participation before price.
- Bond coin never gets bought at the door. The 5-coin bond
  fills from escrowed work earnings. Self-funded. Always.
  New joiners bring work and patience, not purchase money.
- Bond stays fixed at 5 coins. Founder decision Jan 1, 2027.
  No scaling by era. Fixed is simpler and harder.
- Every coin traces to capped small-miner work. No premine.
  No cheap insider stack. History is the credibility.
- Locked supply. Bond stays locked while a system stays
  active. Escrow locks the first 56 days of earnings.
  Tradable supply starts near zero and trickles, never floods.
  First tradable coins appear only after first activations,
  past day 56, minus locked bond, minus commons cut.
- Scheduled scarcity. Issuance sits fixed on the mesa curve.
  Epoch 0 pays 8 coins per block, about 1,152 coins per day,
  about 420,480 per year. Miner share after commons: about
  98 percent.
- Bond fill at equal work, producer luck aside: under a day
  at 100 systems, about 4 days at 1,000, about 44 days at
  10,000, about 221 days at 50,000. Past roughly 12,000
  systems, bond fill takes longer than the 56-day wait and
  becomes the real gate. Fake identities get expensive in
  time. Honest late joiners also wait longer. Accepted cost
  of the fixed bond.
- Locked bond totals: 5,000 coins at 1,000 systems, about
  1.2 percent of year-one issuance. 50,000 at 10,000 systems,
  about 11.9 percent. 250,000 at 50,000 systems, about
  59.5 percent.
- Price discovery starts peer to peer. Small amounts, person
  to person, no exchange. Price reflects a network already
  mining, not a launch pump.
- Honest risk: no liquidity means near-zero price for months,
  possibly longer. Miners pay electricity for coin with no
  ready buyer. Stalled adoption leaves a hobby network, worth
  little. Value compounds only if the miner base keeps
  growing. Fun, low barriers, stock hardware carry the price,
  indirectly, long before any listing could.

## What is proven

- Two machines synced over Tor to height 381. Same tip.
  Same coin-record hash. Books closed exactly.
- Gamma mining shares accepted by the stratum bridge.
- Three-node churn in simulation: one node drops, rejoins,
  all three match again. v022, 331 tests.
- Activation and queue maths in compressed simulation.
  v023, 343 tests. A silent coin-loss bug was found and fixed.
- Stock non-attested miner joins, fills bond, activates.
  v024, 349 tests.
- Software-identity registration built. One key is both
  identity and payout address. Duplicate, replayed, forged,
  and shortcut-claiming registrations reject. v025, 360 tests.
- Internal attack test, not an audit: double-spends, locked-coin
  spending, forged signatures, producer overclaim, and replay
  all fail, books balance exactly. Holes found and fixed:
  fake transaction IDs overwriting coin records, broken
  work-claim numbers diverting payouts, fake locked outputs,
  malformed peer messages crashing validation, torn save
  files resetting the chain. v026, 381 tests.
- Guided join built: local identity creation, paper recovery
  words, registration submit through a local inbox, plain
  status. Guided seed encrypts under a passphrase. v027 and
  v031, 519 tests at v031.
- Eclipse hardening in simulation: address book split,
  anchors across restarts, diverse outbound selection,
  feeler probes. Victim with one honest anchor stayed on the
  real chain. v028.
- Difficulty retarget rule built, then made default-on by
  founder decision: 100-block interval, plus or minus 2 bits,
  median-time-past, most-work selection, no emergency drop.
  Launch calibration against real Gamma still pending. v029
  and v034.
- Fuzz and resource hardening: malformed peer input,
  floods, and stored-state attacks bounded and tested. v030.
  Registration-per-block cap and side-branch pruning landed
  by founder decision in v034.
- Seed list mechanism built: shipped list file, operator
  list, override, rotation, optional signing, anchor
  learning. Shipped list holds zero addresses. Seed
  addresses are a trust point at cold start; a poisoned
  list eclipses a fresh node until one honest address
  arrives. v032, 545 tests.
- Commons and exit proposal logic built and tested. v032.
  Founder decisions Dec 30, 2026 wired the outcomes:
  commons locked at launch with zero consensus spending
  path, exit with notice, bond release, queue place loss,
  cooldown, and full-path rejoin in consensus. v034.
- All ten founder launch decisions coded in v034:
  difficulty default-on, no emergency drop, registration
  cap, side-branch pruning, independent seed operators,
  commons locked, exit in consensus, 10 TH-days bar,
  repo sync approved after coding, soak until gates pass.
  628 tests. Launch gate checklist updated. Verdict stays
  not launch-ready: hardware proofs, calibration, seed
  operators, repo push, and soak still stand open.
- Public repo synced Dec 30, 2026: v034 prototype and this
  spec sheet pushed through Tor as de65944, 88 files.
- Quantum-resistant hybrid signatures built in v035:
  every signature carries Ed25519 plus ML-DSA-44, the
  standardized post-quantum scheme, and both must verify.
  A quantum computer breaking one scheme gains nothing
  while the other holds. No absolute resistance claim
  stands. Addresses keep the full 256-bit hash. Paper
  words still restore the same identity. Cost measured:
  registration about 8 KB, twenty registrations under
  8 percent of a block, roughly 257 one-input spends per
  2 MB block, verify well under a millisecond per
  signature on the build machine. SHA-256 mining stands
  unchanged: quantum search only gains a square-root
  speedup, difficulty adjusts, and the cap, bond, wait,
  and queue bind a quantum miner to the same rules.
  Node software needs cryptography package version 47
  or newer for ML-DSA support.

## What is not proven

- Tor plus Gamma together, at the same time, on real hardware.
- Three or more real machines over Tor.
- Eclipse resistance on a real network. Simulation passes
  with an honest anchor; cold start with every seed under
  attacker control stays eclipsed until one honest address
  arrives.
- A real 56-day activation run.
- Real network scale. No 1,000-system network exists yet.
- Multi-machine header validation.
- Passphrase usability with real people. Node wallet keys
  now encrypt under a passphrase in the state file (v033),
  and paper words restore the same wallet. A lost passphrase
  plus lost paper still means a lost identity. No reset.
- Difficulty calibration against real Gamma hardware.
  Provisional bits come from simulation only.
- Real seed operators. Model decided, operators not yet
  recruited, shipped list holds zero addresses.
- Public testnet soak. Repo sync for v034 pushed Dec 30,
  2026; v035 pushed Dec 31, 2026.
- Pi-class timing for hybrid signature verification.
  Build-machine timing stands measured; small-controller
  timing stands as estimate until hardware runs it.

## Timeline, honest estimate

- Own machines plus Gamma over Tor: days to a few weeks,
  once back with the Gamma. Router and dashboard are the unknowns.
- Public test chain strangers can join: about 2 to 4 months.
- Real launch with real value: about 6 to 12 months.
  Miner recruitment and public testing set that date,
  more than code speed does.
