# Mutu P2P prototype

A two-node peer-to-peer prototype. Nodes find each other, sync headers
and blocks, relay transactions, gossip peer addresses, and follow the
most-work valid chain. Transport is abstracted behind an interface, so
the same node logic runs over a local transport (tests), loopback TCP
(the two-node run), and Tor (the Tor two-node run).

This prototype is transport, not consensus. Consensus rules stay fixed:
mesa issuance, folded payouts after a 2 percent commons
(49 percent producer and 51 percent work from the remainder), the
per-system watt cap enforced as a credited TH/s schedule, and
settlement rules. The prototype proves the networking layer. It is not
a mainnet node, and it shares no state with the frozen testnet chain.

## Files

- `run_node.py` - command line node runner (loopback TCP).
- `run_two_nodes.bat` - starts two nodes on one Windows PC.
- `run_two_nodes_daa.bat` - starts two DAA nodes on one Windows PC.
- `run_two_nodes_activation.bat` - starts two DAA nodes with
  activation on one Windows PC.
- `run_two_nodes_tor.bat` - starts two nodes on one Windows PC over Tor.
- `run_two_nodes_stratum.bat` - starts two DAA activation nodes with a
  stratum controller on node A, no software mining.
- `run_two_nodes_stratum_gamma.bat` - Mutu-native Gamma launcher:
  share bits 40, block bits 44, separate gamma state and status
  files. A scripted miner works against this launcher; a real
  Gamma does not (see the AxeOS section below).
- `run_two_nodes_stratum_gamma_axeos.bat` - AxeOS Gamma launcher:
  Bitcoin-format jobs, share bits 40, block bits 44, separate
  AxeOS state and status files.
- `run_explorer.bat` - starts the explorer generator and opens the page.
- `explorer.py` - reads status files and writes `explorer.html`.
- `mine_stratum.py` - scripted stratum miner for demos, no hardware.
- `smoke_stratum.py` - live two-process stratum smoke test.
- `mutu_p2p/stratum.py` - stratum controller and TCP server.
- `mutu_p2p/stratum_client.py` - scripted stratum miner client.
- `mutu_p2p/axeos.py` - Bitcoin-format translation for AxeOS
  hardware miners, plus the AxeOS TCP server.
- `mutu_p2p/axeos_client.py` - simulated AxeOS miner client for
  tests, speaking Bitcoin Stratum V1.
- `mutu_p2p/activation.py` - bond escrow, credited-work windows,
  activation queue, payout gating, activation state.
- `mutu_p2p/daa.py` - element interface, software element, test
  issuer, attestation verification, registration transactions.
- `mutu_p2p/difficulty.py` - difficulty adjustment (v029):
  retarget rule, median-time-past, bits accounting, config.
- `guided_join.py` - guided join command: create, resume,
  confirm, restore, registration, submit, status.
- `mutu_p2p/guided_join.py` - guided setup state machine,
  recovery words, plain status.
- `mutu_p2p/seed_vault.py` - passphrase encryption envelope
  (v031): scrypt plus ChaCha20-Poly1305.
- `mutu_p2p/wallet_vault.py` - node wallet encryption (v033):
  wallet private key plus element secret under passphrase,
  locked operation, paper-word restore, unlock backoff.
- `mutu_p2p/submit_inbox.py` - local file-drop registration
  submit inbox (v031): drop, node polling, receipts.
- `mutu_p2p/seed_list.py` - seed list mechanism (v032):
  shipped and operator lists, merge and override, rotation,
  optional signing, staleness marking.
- `seeds.json` - shipped seed list, zero addresses. Real
  addresses land only from recruited independent operators.
- `seeds.example.json` - example-marked placeholder format,
  never dialed.
- `mutu_p2p/commons_exit_proposal.py` - commons spending
  proposal logic (v032), testnet flagged, zero consensus
  effect. Commons stands locked at launch by founder
  decision Dec 30, 2026.
- `mutu_p2p/exit_tx.py` - exit transaction in consensus
  (v034): signed notice, two-window span, bond release at
  effect, cooldown, full-path rejoin.
- `mutu_p2p/snapshot.py` - verified status snapshot (v032):
  headline numbers recomputed from blocks, loud mismatch.
- `LAUNCH_GATES.md` - launch gate checklist, pass, fail,
  and blocked states with evidence and unblock paths.
- `REPO_SYNC_MANIFEST.md` - exact proposed public push
  contents and exclusions. No push has run.
- `mutu_p2p/persist.py` - disk state: encrypted wallet vault
  record, chain blocks and headers, orphans, tip registry, seen
  nullifiers, mempool. Atomic writes with quiet retries,
  replay-verified load, plaintext migration with backup scrub.
- `mutu_p2p/params.py` - spec constants, subsidy and cap schedules,
  peer and message limits.
- `mutu_p2p/signing.py` - Ed25519 keys, addresses, transaction signing.
- `mutu_p2p/block.py` - block and header hashing, proof of work,
  genesis block.
- `mutu_p2p/validation.py` - payout math, header, payout, and
  transaction validation, block size gate.
- `mutu_p2p/mempool.py` - pending transactions, pending-spend tracking,
  lowest-fee eviction, registration pooling (registrations pack first,
  transfers evict first).
- `mutu_p2p/chain.py` - chain state, header and block tips, orphans,
  reorg, conservation check.
- `mutu_p2p/messages.py` - message envelopes and constructors.
- `mutu_p2p/transport.py` - transport interface, local transport for
  tests, loopback TCP transport for the run.
- `mutu_p2p/tor.py` - Tor transport: SOCKS dials, control-port onion
  service, persisted onion key.
- `mutu_p2p/peer.py` - peer state, rate limits, ban scores, address book.
- `mutu_p2p/node.py` - node logic: handshake, sync, validation, relay,
  mining, ping/pong, status.
- `tests/` - logic tests (standard library unittest, no network, no Tor).

## Requirements

- Python 3.10 or newer.
- The `cryptography` package, version 47 or newer. ML-DSA
  post-quantum signatures (v035) need that floor; older releases
  lack the ML-DSA module and fail at import. Install or upgrade
  with: `python -m pip install "cryptography>=47"`

Demo keys are derived from the `--node-seed` value. Demo keys hold no
value. Never use a demo seed outside a demo run.

## Two-node run on Windows

Option 1: double-click `run_two_nodes.bat`. Two PowerShell windows open.

Option 2: open two PowerShell windows, change into the prototype
folder in each, then run one command per window.

Window 1 (node A, mines):

```
python run_node.py --port 18001 --mine --mine-interval 5 --node-seed mutu-demo-node-a --status-file status-a.json
```

Window 2 (node B, syncs from A, then sends one demo transfer to A):

```
python run_node.py --port 18002 --peers 127.0.0.1:18001 --node-seed mutu-demo-node-b --inject-to-seed mutu-demo-node-a --inject-amount 1.0 --status-file status-b.json
```

What to expect:

- Node A mines a block every 5 seconds and prints each new height.
- Node B connects to A, handshakes, then syncs block by block.
  The B log shows `block accepted` lines catching up to A.
- Once B holds a balance, B sends 1.0 to A. The B log shows
  `injected tx ...`. The transfer lands in a later mined block, and
  both mempools clear.
- `status-a.json` and `status-b.json` converge: same height, same tip,
  same total issued, same commons. Both show 1 peer.
- Stop with Ctrl+C in each window. State saves to `state-a.json` and
  `state-b.json` (see Persistence across restarts below). A restart
  resumes from the saved tip instead of resyncing from genesis.

## Two-node run with DAA attestation on Windows

The DAA run proves registration from scratch: the registry starts
empty, and each node registers through attestation instead of
starting from a fixed demo registry.

Option 1: double-click `run_two_nodes_daa.bat`. Two PowerShell
windows open.

Option 2: open two PowerShell windows, change into the prototype
folder in each, then run one command per window.

Window 1 (node A, mines, registers in its first block):

```
python run_node.py --port 18001 --mine --mine-interval 5 --node-seed mutu-demo-node-a --status-file status-a.json --daa --device-th 1.2
```

Window 2 (node B, syncs from A, registers after connecting, then
sends one demo transfer to A):

```
python run_node.py --port 18002 --peers 127.0.0.1:18001 --node-seed mutu-demo-node-b --inject-to-seed mutu-demo-node-a --inject-amount 1.0 --status-file status-b.json --daa --device-th 4.0
```

What to expect:

- Each log shows `DAA mode: registry starts empty` and
  `own registration pooled for the next block`.
- Node A mines block 1 containing its own registration. The
  registry count in `status-a.json` moves from 0 to 1.
- Node B connects, then broadcasts its registration once. Node A
  includes it in block 2. Both status files then show registry 2.
- From block 2 onward, both systems earn folded work pay, even
  though only A mines. Work credit follows the registry, not the
  block finder alone. No dividend slice exists.
- Once B holds a balance, B sends 1.0 to A, as in the loopback run.
- Stop with Ctrl+C in each window. State saves to `state-a.json` and
  `state-b.json`, including the registry and seen nullifiers. A
  restart resumes registered: no re-registration, no registry reset.
  `--fresh` forces a clean chain and a fresh registration.

DAA flags compose with Tor flags: `--daa` plus `--tor` runs
attestation over onion transport. The DAA batch file stays on
loopback for focus; the combined run is a later step.

## Two-node run with activation on Windows

Activation is opt-in: `--activation` on `run_node.py`, or
double-click `run_two_nodes_activation.bat`. The activation batch
file uses distinct state and status files (`state-act-a.json`,
`state-act-b.json`, `status-act-a.json`, `status-act-b.json`), so
the activation demo stays separate from the DAA demo state files.
The DAA batch file without `--activation` keeps legacy payout
behavior. Registration through deferred attestation scaffolding
records attested status and grants no advantage.

What to expect in the activation run:

- Each log shows the DAA mode lines, plus an activation line with
  bond amount, window count, and queue threshold.
- Nodes register as in the DAA run. Registered systems earn work
  only at first: work earnings escrow toward the 5.0 bond, and no
  producer or dividend share pays before activation.
- After 2 windows of credited work with a full bond, a system
  qualifies. Below the queue threshold, qualification activates at
  the next block. Status files show `activated` and `escrow_total`
  alongside `registry`.
- Stop with Ctrl+C in each window. State saves include the
  activation-enabled flag, so a restart resumes in activation mode
  with escrow, work blocks, qualification, and activation derived
  from replayed chain history. `--fresh` forces a clean chain and
  a fresh registration.

## Block explorer

`explorer.py` reads node status files and writes `explorer.html`.
No server runs. The page refreshes in the browser every 5 seconds.

Run: double-click `run_explorer.bat`. That starts the generator in
a separate window and opens `explorer.html`. Close the generator
window to stop updates. The browser page keeps the last snapshot
after the generator stops.

Or run one command from the prototype folder:

```
python explorer.py
```

`explorer.py --once` writes one page and exits.

What the page shows, per status file: node id, height, tip, header
height, registry count, activated count, escrow total, own balance,
total issued, commons, peer count, peer addresses, mempool size,
banned count, and last update age. Activated and escrow show "-"
when activation is off. The banner compares fresh nodes inside
each run pair separately: the standard pair and the activation
pair run separate chains, so tips agree inside a pair, never
across pairs. A status file older than 30 seconds shows STALE and
leaves the agreement check.

Status files read: `status-a.json`, `status-b.json`,
`status-act-a.json`, `status-act-b.json`. Missing files show as no
file. Corrupt files show as bad JSON. State files stay closed:
state files hold key material, and the explorer never opens one.
`explorer.html` is generated output: safe to delete, regenerates
on the next run.

## Two-node run over Tor on Windows

Tor first, then the nodes. Tor runs separately; the node connects
to it. The Tor daemon needs SOCKS and control ports enabled. A
minimal torrc adds two lines:

```
SocksPort 9050
ControlPort 9051
```

Start Tor with that torrc, then start the nodes. No-auth control
is the simple path (bare AUTHENTICATE). Cookie auth is the
hardened path: enable CookieAuthentication in torrc and pass
`--tor-cookie-file` with the cookie path from the Tor data
directory. Tor Browser uses SOCKS 9150 and control 9151 with
cookie auth; pass `--tor-socks 127.0.0.1:9150`, `--tor-control
127.0.0.1:9151`, and the Tor Browser cookie file path.

Option 1: double-click `run_two_nodes_tor.bat`. The script
deletes a stale node A address file, starts node A, waits for
node A to write a fresh onion address file, reads that address,
then starts node B dialing it. Key files are never deleted: a
kept key file keeps the same onion address across restarts.

Option 2: open two PowerShell windows, change into the
prototype folder in each, then run one command per window.
Start node A first and read the onion address from the A log:

```
python run_node.py --tor --port 18001 --mine --mine-interval 5 --node-seed mutu-demo-node-a --status-file status-a.json --onion-key-file onion-key-a.txt
```

Then start node B with the A onion address as the peer:

```
python run_node.py --tor --port 18002 --peers <A-ONION-ADDRESS> --node-seed mutu-demo-node-b --inject-to-seed mutu-demo-node-a --inject-amount 1.0 --status-file status-b.json --onion-key-file onion-key-b.txt
```

What to expect: the same sync and transfer flow as the
loopback run, plus an `onion address:` line in each log. The
first run generates fresh key files; later runs reuse the same
onion addresses. Distinct nodes need distinct key files: two
nodes sharing one key file share one onion address and break.
Stop with Ctrl+C in each window. State saves to `state-a.json` and
`state-b.json` and resumes on restart, same as the loopback run.

Known limitation: inbound Tor peers arrive at the local
listener as loopback connections, so an inbound peer address
reads as 127.0.0.1 with an ephemeral port. Tor does not
disclose the remote onion address to the service. Outbound
dials carry the real onion address, and sync works through
outbound dials. Onion advertisement in the version payload is
a later step.

## Persistence across restarts

One JSON file per node, default `node-state.json`, passed as
`--state-file` by the batch files (`state-a.json` for node A,
`state-b.json` for node B). Distinct nodes need distinct state
files: two nodes sharing one state file corrupt each other chain
state. Contents: wallet public key, encrypted wallet vault record
(private key plus element secret inside ciphertext, v033),
genesis registry, chain blocks and headers,
orphan blocks and headers, active tip, tip registry, seen
nullifiers, and mempool transactions plus the mempool seen set.
Derived chain state (balances, total issued, commons) is not
stored: load replays the active chain from genesis and recomputes
it, then checks replayed registry and nullifiers against the
stored copies. A mismatch means tampered state and falls back to
genesis.

Behavior:

- Default: resume when a state file exists. Chain, mempool,
  wallet, element identity, registry, and nullifiers all continue
  across restarts. A resumed DAA node skips its own registration
  when already registered, and re-broadcasts a still-pooled
  registration after connecting.
- `--fresh`: ignore saved state and start a clean chain. The next
  save overwrites the state file.
- Saved keys win over `--node-seed`: a state file keeps its wallet
  and element identity even when the seed flag changes. Use
  `--fresh` to switch identities.
- Missing state file: first run, fresh genesis, no warning.
- Corrupt, wrong-version, or structurally invalid state file:
  fresh genesis plus a warning, never a crash. A chain portion
  that fails replay keeps wallet keys and element identity but
  resets chain and mempool to genesis.
- Writes run every 5 seconds plus once on shutdown, via atomic
  tmp plus replace with the status writer quiet-retry pattern:
  6 retries at 0.5s on a locked file, one skip warning, silence
  until a write succeeds again.

Encrypted state files hold ciphertext only; disclosure of an
encrypted file alone grants no keys without the passphrase.
Plaintext version 1 state still holds key material directly:
never commit a state file, never share one. Migration through
`--encrypt-wallet` scrubs main and backup; older copies
elsewhere need manual deletion. The batch
files keep state files beside the status files, outside any repo
folder.

## Tests

From the prototype folder:

```
python -m unittest discover -s tests -v
```

Expected result: 628 tests pass. Coverage:

- `test_block.py` - genesis determinism, mined headers meet the target,
  failing nonces rejected, content roots change with content.
- `test_validation.py` - subsidy and cap schedules by height, the
  folded split with 2 percent commons and empty dividend,
  cap clamping, transaction guards (bad signature,
  insufficient balance, self-send, fee below 0.05, replay, txid
  mismatch), block size gate.
- `test_mempool.py` - add and duplicate rejection, pending-spend
  double-spend block, lowest-fee eviction, fee-descending block fill,
  apply-block removal and replay marking.
- `test_chain.py` - genesis state, extension with conservation, fork
  and reorg to the heavier chain, orphan drain on parent arrival,
  rejection of bad proof of work, tampered payouts, and over-cap
  claims, duplicate handling.
- `test_messages.py` - encode/decode round-trip for every message type,
  rejection of unknown types, bad JSON, non-object envelopes, and
  non-object payloads.
- `test_node_sync.py` - handshake, five-block sync over the local
  transport, transaction relay and inclusion, gossip, ping/pong,
  ban on an invalid block, rate-limit ban, genesis-mismatch drop,
  duplicate-connection drop.
- `test_churn_v022.py` - three simulated nodes on one local hub:
  common-tip sync with each node producing blocks, dropout while
  the remaining nodes advance, late rejoin through one peer with
  reconvergence on height, tip, balances, and UTXO hash, repeated
  churn with rotating dropout, and bad-peer ban with continued
  sync through a remaining peer.
- `test_activation_queue_v023.py` - compressed activation and
  queue simulation: registration, bond escrow, two work windows,
  qualification, next-block activation, settlement timing at the
  compressed day-56 and day-84 points, tiny-work non-qualification
  with escrow kept, queue boundary maths at 999, 1000, 1001, and
  10000 activated systems, later-boundary admission, and identity
  cost modelling.
- `test_attestation_deferred_v024.py` - non-attested lifecycle
  through bond escrow, qualification, next-block activation, and
  settlement timing; identical attested and non-attested
  treatment; tiny-work non-qualification; queue cap with
  non-attested pending systems; registered non-attested mining
  and stratum authorization; unregistered rejection.
- `test_software_registration_v025.py` - software-identity
  registration validation, duplicate and replay rejection,
  impersonation rejection, activated and attested claim
  rejection, malformed and oversized rejection, two identities
  registering, mempool pooling, peer sync, registered lifecycle
  through bond escrow and activation, tiny-work
  non-qualification.
- `test_attack_v026.py` - UTXO adversarial cases and crash
  safety: malleated and duplicate txid rejection, replay
  rejection, malformed transaction matrix without crashes,
  locked-output creation rejection, payout theft rejection,
  non-finite work claim handling, integer conservation across
  spends and fees, torn state recovery from last-good backup,
  partial tmp handling, restart at settlement, peer-delivered
  invalid block ban.
- `test_eclipse_v028.py` - eclipse simulation: address flood
  bounds, tried/new tables, anchors across restart, outbound
  diversity, feeler probes, enforced peer limits, surround
  resistance with an honest anchor, cold-start eclipse limit
  with recovery, withheld-block reconnect sync, churn rejoin
  through the address book.
- `test_header_difficulty_v029.py` - header validation and
  difficulty adjustment: retarget maths and bounds, hashrate
  shock convergence from one Gamma-scale miner to 10,000-system
  scale, timestamp manipulation bounds, median-time-past and
  future limit, low-work longer fork losing to high-work shorter
  fork, malformed header and peer payload rejection without
  crashes, three-chain and three-node reconvergence with
  identical tip and UTXO hash, difficulty persistence.
- `test_fuzz_resource_v030.py` - seeded fuzzing and resource
  bounds: mutated transactions, registrations, headers, blocks,
  wire envelopes, peer messages, mempool entries, stored state,
  and stratum submits without crashes or state damage, plus
  flood, slow-loris, orphan, session, and disk-growth bounds.
- `test_encrypted_join_v031.py` - encrypted guided state and
  live submit wiring: vault roundtrip, wrong passphrase,
  tamper, migration, paper restore under new passphrase,
  inbox relay, mining, activation, node-down queue,
  kill-mid-submit resume, leakage audits.
- `test_status_writer.py` - status writer retries, single skip
  warning on a sustained lock, resumed line on recovery.
- `test_tor.py` - SOCKS handshake bytes, control-port auth and
  ADD_ONION, onion key persistence, Tor failure modes, message
  exchange over a Tor transport, no loopback fallback.
- `test_daa.py` - element determinism and secret handling, nullifier
  stability and distinctness, credential and attestation verification
  (tampered fields, unknown and wrong roots), registration validation
  (duplicate nullifier, duplicate address, identity reuse, legacy
  upgrade, bad device rate, bad payout address, txid mismatch),
  chain registry growth, duplicate-nullifier block rejection,
  non-attested producer acceptance, folded work earnings with no
  dividend, node mining refusal when unregistered, two-node
  registration sync and
  transfer, mempool registration pooling, pack order, pruning, and
  transfer-first eviction.
- `test_persist.py` - chain and balance round-trip through disk,
  pooled transfer survival with pending-spend tracking, DAA
  registry and nullifier round-trip, nullifier double-detection
  surviving restart, random element identity continuity, fresh
  flag ignoring disk state, missing file as clean first run,
  corrupt and wrong-version files warning without crashing,
  tampered block and registry mismatch falling back to genesis,
  atomic write retries with single skip warning and resume line,
  wallet key derivation helpers.
- `test_activation.py` - config defaults, activation record
  defaults, escrow split with overflow, queue logic in isolation
  (off below threshold, cap and FIFO order on boundaries,
  minimum cap of one), activation-gated payout math (producer
  forfeiture to work, dividend gating), chain bond fill, work
  accumulation, activation after bond plus work, bond without work
  blocking activation, pre-activation work-only earnings,
  non-attested qualification and activation, genesis activated
  defaults with no attestation advantage,
  queue cap binding at boundaries in a chain, queue-off
  mid-window activation, the 80-block two-window threshold, and
  activation state surviving restart through persistence.
- `test_explorer.py` - status file loading (valid, missing, corrupt,
  non-object), field display (full activation fields, legacy files
  without activation fields, text escaping, empty peer addresses),
  agreement per run pair (matched, diverged, single fresh node, no
  fresh nodes, stale exclusion, independent pairs), page writing
  with meta refresh, and regeneration picking up status changes.
- `test_stratum.py` - difficulty validation, job template payouts
  matching software mining, share acceptance and rejection
  (below-target, stale job, unknown job, wrong address), stratum
  block adoption with peer sync and conservation, authorization
  (registered, unregistered, pending registration), signed shares
  (valid, bad signature, no identity on file, signed share before
  the first block), activation gating in templates
  (pre-activation producer redirect, genesis activated producer
  paid), status stratum fields, explorer stratum rows, TCP
  end-to-end over loopback, and books closing after stratum blocks.
- `test_axeos.py` - difficulty translation (40 bits to 256,
  44 bits to 4096, nbits round-trip, Gamma share and block
  intervals at 1.1 TH/s), Bitcoin job format (field order,
  coinbase stubs, empty merkle branch, version, nbits, ntime),
  AxeOS submits (share accepted, block adopted with peer sync
  and conservation, below-target, stale job, unknown job,
  wrong address, bad hex fields, unregistered job build
  rejected), TCP end-to-end with a simulated AxeOS miner
  (share then block, unregistered authorize rejected, configure
  disables version rolling), TCP Gamma-bits format with set_difficulty
  256 and below-target rejection, and the `--stratum-axeos`
  flag parsing.
- `test_axeos_v011.py` - known Bitcoin genesis header hash,
  independent simulated client (no server import), rolled
  version share rejected without a version field and accepted
  with one, bad version bits rejected, TCP rolled version
  share, per-reason reject counts in status files, diagnostic
  capture file contents, set_difficulty sent as int 256, and
  the `--stratum-diagnose-file` flag parsing.
- `test_axeos_v012.py` - valid coinbase stub layout
  (42-byte coinb1, 18-byte coinb2, 68-byte transaction
  parsing end to end, split boundaries at the extranonce
  slot, even hex lengths), version mask combine (captured
  live bits values, full versions, absent and zero fields,
  server and client combine agreement), and bits-only
  submits accepted directly and over TCP with the
  simulated client hashing the combined version.
- `test_axeos_v013.py` - firmware software header
  (per-word prevhash reversal, raw merkle digest,
  little-endian integers, client and server header
  agreement), XOR version rule (bits, full versions,
  absent and zero fields, server and client agreement),
  and captured live vectors: firmware header accepts
  every v012 and v011 captured submit offline, while
  the old textbook header accepts none of them.

A live two-process smoke test over loopback sockets also passed:
both nodes reached the same height and tip, the demo transfer was
injected and included, and both mempools cleared. A live two-process
DAA smoke test also passed: registry 0 to 1 to 2 across the two
nodes, both nodes earning from the second block onward, transfer
injected and included, same height and tip on both nodes. A live
two-process stratum smoke test (`smoke_stratum.py`) also passed:
254 shares and 11 stratum blocks from a signed scripted miner, both
nodes at the same height and tip, registry 2, both bonds escrowed
(10.0), activation pending by design, and books closing exactly
(A plus B plus commons plus escrow equals issued).

## Validation model

Constants mirror the spec exactly: subsidy schedule 8/12/18/26/26/
18/12/8/4/2 with a 1.0 tail, cap schedule 4.57 through 19.74 TH/s,
window 40 blocks, epoch 10 windows, commons 2 percent, producer 49
percent, work 28 percent, dividend 23 percent, flat transfer fee
0.05, dividend qualifier at 25 percent of average credited work with
square-root weighting, dividend fallback into work when no system
qualifies, fee-sink for collected fees.

Prototype simplifications, each noted for mainnet work:

- Payout math runs per block, not per window. The testnet settles per
  window; the prototype settles each block so sync tests show balances
  immediately.
- The registry starts from the genesis list and grows through
  registration transactions in blocks. Attestation is deferred
  and gates nothing. With an enabled activation config, activation
  gating applies per block, as described in the Activation
  section below.
- Uptime is 1.0 (credited work equals the smaller of device TH/s and
  the cap). The testnet models uptime below 1.0.
- Settlement is immediate. The one-window settlement delay is deferred.
- Difficulty is fixed at 8 leading zero bits. No difficulty adjustment.
- Validation replays the candidate chain from genesis. Fine at
  prototype scale; state snapshots replace replay at mainnet scale.
- The transaction model is the testnet transfer model. The UTXO layer
  is a later step.

No code was copied by import from the testnet. Constants and rules
were reimplemented narrowly in this folder, so the frozen testnet
stays untouched.

## Deferred DAA attestation scaffolding

Attestation is deferred to a possible future upgrade. Attestation
is not a launch requirement. Stock hardware with a software
identity mines, counts work, escrows a bond, and activates with
no attestation. Scaffolding below stays for a possible future
upgrade and grants no launch-path advantage.

Construction: test-issuer Ed25519 credential. One group keypair per
test root. The issuer signs a credential over an identity public key;
a verifier checks that credential against the shared group public
key. Verification proves group membership without revealing which
physical element holds the key, because every member credential
verifies under the same group public key. No unique device
certificate is presented, so no chip serial leaks. This construction
is prototype-only: the test group seed is published in code, so a
reader of the code can forge test credentials; test issuance
performs no genuineness check; nullifier derivation is trusted to
the element, not proven to verifiers. The mainnet scheme is an open design question (BBS+ or EPID-style zero knowledge are the named
candidates). Test roots only: no real root is frozen here.

Element interface: generate a key inside the element, sign with it,
attest group membership. The software element stands in for a real
chip: secret and identity private key stay private attributes, and
the API exposes signing, never key bytes. The identity key signs
work only, never spends. The payout key stays an ordinary wallet
key, separate from identity.

Nullifier: stable per element, derived from the element secret plus
the fixed basename `mutu-registration`. The same element
re-attesting yields the same nullifier, so double registration is
caught by duplicate-nullifier rejection. Distinct elements yield
distinct nullifiers. The nullifier links a system own registrations
to each other by design, for double-detection, and reveals nothing
about which chip or who owns it. The nullifier store persists to
the state file: a restart never forgets a double-registration.

Registration flow: a registration transaction carries the system
public key, the group signature, the nullifier, the root id, the
identity signature, the payout address, and the claimed device rate.
Registration is fee-free in the prototype: a new system holds no
balance to pay with. Nodes validate the attestation against a frozen
test root, check the nullifier unseen, check the payout address and
identity key unregistered, then pool the transaction. The mempool
packs registrations first, so registry liveness never waits behind
fee-paying transfers. A mined block records its registrations, and
payouts for that block compute over the effective registry: the prior
registry plus that block registrations. A miner may therefore
register itself in the block it produces. A legacy entry (listed
without attestation) accepts one registration as an upgrade to
attested. Reorg rebuilds the registry from genesis along the
candidate chain, so side-branch registrations never leak into the
active tip.

Work gating: none from attestation. Registered systems earn
folded payouts and mine with or without attested status, subject
to activation gating for producer pay. Mining refuses with
`mining system not registered` only outside the effective
registry. A node that registers mid-run starts mining
automatically once registration confirms, since the mining loop
retries that refusal instead of pausing.

## Activation in the prototype

Activation is opt-in through `ActivationConfig` (`--activation` on
`run_node.py`). Chains without an enabled config keep legacy
behavior exactly. Readings below are prototype readings for founder
review, not decided spec.

Bond: 5.0 coins, self-funded from escrowed work earnings.
Pre-activation work earnings fill escrow first, up to the bond.
Overflow past a full bond goes to the spendable balance. A full
escrow marks the bond posted. The bond stays locked while activated
and never enters the spendable balance. Conservation counts escrow
with balances and commons: balances plus commons plus escrow equals
total issued.

Work windows: 2 full windows of credited work, with a prototype
window of 40 blocks, so 80 blocks with a positive work claim after
registration. Work before registration does not count. Work counts
with or without attested status. Attestation changes no work
counting or activation timing.

Payout gating: pre-activation systems earn the work slice only.
Producer payouts require activation. A pre-activation block
finder still mines, but the producer share redirects into the
work pool for that block, so the finder earns a work share and
no producer share. Folded payouts carry no dividend slice.

Queue: qualification means bond posted plus work complete, recorded
at the block height where the second condition completes. Order is
first-in-first-out by qualification height, then registry order.
When the activated count is below the queue threshold (1000 by
default), the queue is off: every qualified pending system activates
at the next block. When the activated count reaches the threshold,
the queue is on: activations happen only at window boundaries,
capped at floor (10 percent times activated count), minimum one
per boundary. `--activation-threshold` lowers the threshold for
testing; the cap logic stays identical.

Genesis: registry entries at genesis count as activated unless an
entry carries an explicit activated flag. Entries registered through
transactions start pre-activation. Activation records live beside
the registry, never inside registry entries, so persisted registry
shape stays unchanged. Records recompute during replay from chain
history, so reorg and restart derive the same activation state.
State files store only the activation-enabled flag: a restart
resumes in the same mode. Switching modes on an existing chain
without `--fresh` resets the chain on load, with keys surviving.

## Transport

`Transport` defines `start`, `stop`, `connect`, `send`, and
`disconnect`. Two implementations exist:

- `LocalTransport` - synchronous in-process delivery through a shared
  hub. Used only by tests. Deterministic, no sockets, no Tor.
- `SocketTransport` - loopback TCP with JSON-lines framing. Used by
  the two-node run. Stands in for onion services at this stage.

- `TorTransport` - onion-service transport. Dials peer onion addresses
  through SOCKS, creates the node onion service over the control
  port with ADD_ONION, and persists the onion key to a file. Tor
  only: a non-.onion peer address is refused, and a missing Tor
  fails start with a clear message. No loopback fallback.

No Tor dependency exists in the test suite: SOCKS and control-port
interactions are mocked. The two-node loopback run needs no Tor;
the Tor two-node run needs a local Tor daemon.

## Messages

JSON envelopes: `{"type", "payload"}`. Types: `version`, `verack`,
`getheaders`, `headers`, `getdata`, `block`, `tx`, `addr`, `ping`,
`pong`. Handshake is version plus verack, with a genesis check before
any sync. Headers sync first, then block fetch for the best header
chain, then full validation before relay or building. Gossip carries
peer addresses (auto-connect to gossiped peers is deferred). Ping and
pong carry a nonce for liveness.

Ban rules: an invalid block bans the sender at once. An invalid
transaction adds 1 to the ban score, with a ban at 10. Flooding past
the per-second message limit bans the sender. Banned node ids and
addresses are dropped on sight.

## Stratum controller

The controller is built. A node with `--stratum` serves candidate
block templates as stratum jobs on a TCP port (3333 by default).
Hash units connect with the Stratum V1 flow from the v058 bridge:
subscribe, authorize, notify, submit. One field differs on purpose:
Mutu blocks carry no coinbase transaction. Payouts live in the
header-committed payout record, so a job carries header template
fields (prev_hash, height, tx_root, payout_root, producer,
timestamp) instead of coinbase stubs and merkle branches. A miner
iterates the header nonce directly. Submitted ntime is accepted but
ignored for hashing: the job timestamp is fixed.

A job template is a full block template from the current tip,
mempool, and payout rules, built through the same path software
mining uses. A stratum block therefore pays exactly what a
software-mined block would pay at the same tip. Shares are checked
against the share target; a hash meeting the share target counts
as a share, and a hash meeting the block target is a valid block,
adopted through full chain validation and relayed to peers at once.
Stale jobs (tip moved), below-target hashes, and bad identity
signatures are rejected and counted.

Difficulty: two targets in leading zero bits. The share target is
easier (share_bits below block_bits) so shares arrive often and
blocks rarely. Expected hashes per share are 2 raised to
share_bits; per block, 2 raised to block_bits. Demo runs use
share_bits 4 with block_bits 8. Stratum block_bits is a controller
filter, not the chain target: chain proof of work stays at 8 bits
in the prototype, so a stratum block at higher bits clears chain
validation. A live Gamma at about 1.1 TH/s needs share_bits near
40 for roughly one share per second (2 raised to 40 is about 1.1
trillion hashes, matching the Bitcoin difficulty 256 share rate
the v058 bridge observed), and that share target is valid only
with block_bits above 40. Share_bits 40 with block_bits 8
disables stratum: validation rejects share_bits at or above
block_bits. The Gamma launcher uses share_bits 40 with block_bits
44 (about 16 seconds per block at 1.1 TH/s, about 17 trillion
hashes per block), well below the 100-message-per-second peer
ban threshold. Share difficulty is a controller setting, never
a consensus change.

Gating: authorize checks the effective registry (tip registry plus
pooled registrations), so a miner may produce the block that
confirms its own registration. An unregistered address is
rejected. Attestation is deferred and gates nothing. Activation
gates producer pay. A pre-activation producer block is valid
with the producer share redirected into the work pool, identical
to a software-mined pre-activation block.

Work authentication: a standard submit authenticates by session
plus payout address, as in Bitcoin pools. A signed submit
(`mining.submit_signed`) adds an identity-key proof: the miner
signs the canonical share message with the element identity key,
and the controller verifies it against the registry identity
public key for that payout address. Signed submits require a
registered system with an identity key on file (demo registry
entries carry no identity key). Unsigned submits still produce
valid blocks when they meet the block target, because block
validity rests on registry membership, payout rules, and proof
of work, not on attestation or the share signature.

Run: double-click `run_two_nodes_stratum.bat` for two DAA
activation nodes with a controller on node A (port 3333, share
bits 4, no software mining), then run the scripted miner in a
third window:

```
python mine_stratum.py --node-seed mutu-demo-node-a --port 3333
```

Gamma run: edit `run_two_nodes_stratum_gamma.bat` first and
replace PC-HOTSPOT-IP with the PC hotspot IPv4 from ipconfig
(the gateway address and the phone address are not the PC
address), then double-click that launcher. Two DAA activation
nodes start with a controller on node A (port 3333, share bits
40, block bits 44, no software mining) and separate state and
status files (`state-strat-gamma-*`, `status-strat-gamma-*`), so
the Gamma demo stays separate from the scripted-miner demo.
Gamma pool settings: URL = PC hotspot IPv4, port 3333, user =
node A system address from the node A window, password x.

## AxeOS stratum translation

The Mutu-native controller above works for the scripted miner
and cannot work with a real Gamma. The Mutu-native notify
carries header template fields, and its submit expects
address, job id, ntime, nonce, and its set_difficulty sends
share_bits as a value. AxeOS speaks Bitcoin Stratum V1: its
notify expects job id, prevhash, coinbase prefix, coinbase
suffix, merkle branch, version, nbits, ntime, clean jobs; its
submit sends worker, job id, extranonce2, ntime, nonce; its
set_difficulty expects a Bitcoin difficulty float. A
Mutu-native job is therefore unparsable by AxeOS, and AxeOS
drops the connection. That drop, with the controller bound
and the Gamma connected and the network stable, is the Oct
30 live-Gamma symptom.

The AxeOS mode (`--stratum-axeos`, launcher
`run_two_nodes_stratum_gamma_axeos.bat`) keeps the
Mutu-native path intact and adds a translation layer in
`mutu_p2p/axeos.py`. The controller still builds the full
Mutu block template through the same path software mining
uses, so payouts, registrations, conservation, and
activation gating are unchanged. Only the wire shape
changes. Subscribe returns the Bitcoin subscription triple
(method list, extranonce1, extranonce2 size 4), matching
the v058 bridge shape proven with a real Gamma.
Authorize takes worker and password: worker is the node
system address, password is ignored, and authorization
checks the effective registry exactly as the Mutu-native
path does. Notify sends a Bitcoin-format job with the
v012 coinbase stubs, an empty merkle branch, version
20000000, nbits from the block difficulty, and ntime from
the template timestamp. The coinbase carries no Mutu
payout: payouts live in the Mutu template, never in the
Bitcoin coinbase, and the Bitcoin coinbase is never
submitted to the Mutu chain and never pays anyone.

Job mapping, stated plainly: one Bitcoin job id maps to
one stored Mutu template on the controller. AxeOS hashes
an 80-byte Bitcoin header built from that job (coinbase
from prefix plus extranonce1 plus extranonce2 plus
suffix, merkle root from the coinbase, integers
little-endian, prevhash with bytes reversed inside
each 4-byte word only, merkle root as the raw coinbase
digest with no reversal). That is the firmware
software header, documented in the v013 section below,
not a textbook header with full 32-byte reversals.
AxeOS does not hash the Mutu header, and the Bitcoin
header hash is never presented as a Mutu header hash. On submit, the
controller reconstructs the Bitcoin header, double-hashes
it, and checks the hash against translated difficulty
targets. A hash meeting the share target counts as a
share. A hash meeting the block target mints a Mutu
block from the stored template: the controller grinds a
Mutu nonce meeting the chain target (8 bits in the
prototype, about 256 tries) and adopts the template
through submit_stratum_block, which runs full chain
validation. Peer nodes verify the Mutu header proof of
work, payouts, registrations, and conservation, never
the Bitcoin header hash. The AxeOS hash gates the
controller minting the block; the Mutu header proof of
work is what the chain verifies.

Difficulty translation, verified: Bitcoin difficulty 1
expects about 2 raised to 32 hashes. Share bits 40
expects 2 raised to 40 hashes, so the share difficulty
is 256. Block bits 44 expects 2 raised to 44 hashes, so
the block difficulty is 4096. At about 1.1 TH/s, a share
arrives about once per second and a block about every
16 seconds. The controller sends mining.set_difficulty
with 256 and puts the block difficulty into nbits
(0x1b0ffff0 for 4096). Sending share_bits as a
difficulty value, as the Mutu-native path did, is not
valid for AxeOS: that value is bits, not a Bitcoin
difficulty.

AxeOS run: edit `run_two_nodes_stratum_gamma_axeos.bat`
first and replace PC-HOTSPOT-IP with the PC hotspot IPv4
from ipconfig (the gateway address and the phone address
are not the PC address), then double-click that
launcher. Two DAA activation nodes start with an AxeOS
controller on node A (port 3333, share bits 40, block
bits 44, no software mining on node A) and separate
state and status files (`state-strat-axeos-*`,
`status-strat-axeos-*`), so the AxeOS demo stays
separate from the scripted-miner demo and the
Mutu-native Gamma demo. Gamma pool settings match the
Gamma run above: URL = PC hotspot IPv4, port 3333,
user = node A system address from the node A window,
password x. Status files carry the same stratum counts
as the Mutu-native path, since AxeOS counts update the
shared controller counters.

Limits: the AxeOS path is unsigned by necessity, since
AxeOS cannot sign with the element identity key. Block
validity still rests on producer attestation, exactly
as in the Mutu-native unsigned path. Whether a mainnet
controller requires signed shares remains the open
decision recorded in the stratum section, not a claim
this mode settles. Version rolling is negotiated in
v013: mining.configure returns version-rolling true
with mask 1fffe000, and a submitted version-bits field
reconstructs the rolled version as job XOR bits, the
firmware submit rule (see the v013 section below).
Submitted ntime is used for reconstruction. Header
byte order follows the firmware software header, not
a textbook header, and is verified end to end with
an independent simulated AxeOS client plus offline
recomputation on captured live submits, but a live
Gamma run stays an operator decision, not part of this
build. Real difficulty adjustment stays deferred.

## AxeOS v011 fix: live 0/300 rejects

The v010 live run ended at height 0 with 0 shares
accepted, 0 blocks, and 300 rejected, with registry 0
and mempool 2 (both registrations pooled, block 1 never
mined, since neither AxeOS node software-mines). Banned
count was 0, so no peer flood ban occurred. The v010
status file carried no reject-reason breakdown, so the
live data cannot distinguish below-target from stale,
unknown, or wrong-address rejects. No single reason is
claimed for the live run: the reason was not recorded.

Audit findings, fixed in v011, all in the AxeOS path
with the Mutu-native path intact. First, the v010
mining.configure reply was an empty object, which does
not state that version rolling is off. The v011 reply
states version-rolling false with a zero mask. Second,
the v010 submit path ignored any sixth submit field.
ESP-Miner sends the full hashed version in that field
(rolled bits combined with the job version). A server
that ignores the field reconstructs a different header
whenever firmware rolls version bits, and every such
share fails as below target. The v011 path uses the
submitted version field as the header version when the
field parses as a 32-bit value, and falls back to the
job version when the field is absent. A test with a
discriminating nonce proves the change: a share hashed
with a rolled version fails without the field and
passes with it. Third, set_difficulty now sends int
256, matching the v058 bridge shape proven with a real
Gamma, instead of float 256.0.

Diagnostics, added because v010 silence hid the cause:
status files now carry per-reason reject counts
(`stratum_reject_reasons`), the node terminal logs the
first 5 rejects and then every 50th, and an opt-in
capture mode (`--stratum-diagnose-file <path>`, off by
default) appends one JSON line per AxeOS submit with
raw submit fields, reconstructed header hex, hash hex,
share and block targets, and the accept or reject
reason. A future live capture run can compare those
records against firmware share reports without guessing.

Known-header check: the Bitcoin genesis header
(version 1, zero prevhash, known merkle root, time,
bits, nonce) hashes to the known genesis hash under
the v011 header builder, ruling out a standard
construction error in version, prevhash, merkle,
ntime, nbits, nonce, or hash-integer order. The
simulated client in v011 shares no code with the
server, so round-trip tests check server validation
against an independent header builder.

## AxeOS v012 fix: valid stubs and mask combine

The v011 live capture run recorded 145 submits, all
rejected below share target, 0 shares, 0 blocks,
height 0, registry 0, mempool 2. Analysis of the 145
capture records ruled out version handling alone,
byte-order and endianness variants, extranonce
reversal, script-length insertion, and zero-byte
insertion coinbase variants: every variant scored 0
accepted out of 145. Server header construction,
targets, and the server merkle root checked out
against the server coinbase, and submitted ntime
matched the new job time exactly, ruling out a stale
job from a previous pool. The remaining suspect is
the miner-side merkle root from the coinbase
template itself, which the capture records cannot
show directly, since the recorded merkle root is the
server-side one.

Two changes, both in the AxeOS path with the
Mutu-native path intact. First, valid coinbase
stubs. The v011 coinb1 was 40 bytes with a 31-byte
prevhash field and no script-length byte, and the
original v058 bridge coinb1 was 73 hex characters
(odd length, invalid hex). Neither stub parsed as a
transaction, and neither was ever header-validated:
the v058 bridge counted submits without checking a
header. The v012 stubs parse end to end as one
68-byte coinbase transaction: coinb1 is 42 bytes
(version 01000000, vin count 01, 32 zero prevhash
bytes, index ffffffff, script-length 08), the
script is exactly the 8-byte extranonce
(extranonce1 plus extranonce2), and coinb2 is 18
bytes (sequence ffffffff, vout count 01, placeholder
value, empty output script, locktime 00000000).
Coinb1 ends exactly at the extranonce start and
coinb2 starts exactly after the extranonce end.
The stub carries no payout: the output script is
empty, payouts live in the Mutu template, and the
Bitcoin coinbase is never submitted to the Mutu
chain and never pays anyone.

Second, version mask combine, replacing the v011
replace rule. The v011 capture shows ESP-Miner
sends version-bits only (0000a000, 00024000,
00030000, 00004000, and similar), not a full
version, even though the v011 configure reply
claimed rolling was off with a zero mask. Firmware
rolls anyway, so the server must combine, not
replace. The v012 rule is BIP-310 combine through
mask 1fffe000: job bits outside the mask plus
submitted bits inside the mask. A submitted field
that already carries the job version bits outside
the mask is treated as a full version and used
as-is; an absent field falls back to the job
version. Mining.configure now returns
version-rolling true with mask 1fffe000, matching
the rule the server applies. All captured live
bits values fall inside the mask, so mask-combine
and plain OR-combine agree on captured live data.
The simulated client gains a bits-only submit
path: hash with the combined version, send only
the bits, matching the captured firmware shape.

Honest limit, unchanged: no real Gamma run was
performed in this build, so v012 does not claim
to fix the live run. The next live run with
`--stratum-diagnose-file` set is the check that
settles whether the valid stubs plus mask combine
fix the below-target rejects. If rejects persist,
the new capture records show whether the miner
merkle root still differs, and by what.

Next live run, fresh start: delete
`state-strat-axeos-*` and `status-strat-axeos-*`
before running the AxeOS launcher, since the v011
AxeOS chain is height 0 with no blocks and no value.
If rejects persist on the next live run, rerun with
`--stratum-diagnose-file` set and keep the capture
file: the reason counts plus the capture records
settle which field, if any, still differs from
firmware. Honest limit, unchanged: no real Gamma run
was performed in this build, so the next live run is
still the confirmation, with diagnostic capture as
the fallback if rejects persist.

Flags on run_node.py: `--stratum`, `--stratum-host` (loopback by
default; a LAN address serves real hardware), `--stratum-port`,
`--stratum-share-bits`, `--stratum-block-bits` (default 8, the
chain target; the Gamma launcher sets 44), `--stratum-axeos`
(Bitcoin-format AxeOS jobs instead of Mutu-native jobs),
`--stratum-diagnose-file` (AxeOS submit diagnostics, off by
default).
Status files carry
stratum counts when a controller runs: shares, blocks, rejected,
signed, miners, and per-address shares. The explorer shows shares,
blocks, rejected, and miners per node. State files stay closed
to the explorer.

Limits: the controller serves templates for any attested system,
not only its own system. That matches the bridge pattern (any
payout address) with payouts on chain to the producer, no custody,
no fee. A live Gamma run stays an operator decision, not part of
this build. The Gamma launcher prepares that run; the Gamma stays
on Solo CKPool until then. Real difficulty adjustment stays
deferred: the chain target is fixed at 8 bits in the prototype,
and stratum block_bits does not change chain difficulty.

## AxeOS v013 fix: firmware software header

The v012 live capture run recorded 52 submits, all
rejected below share target, 0 shares, 0 blocks,
height 0, registry 0, mempool 2, even though v012
fixed the coinbase stubs and combined the version.
The v012 capture records confirm both v012 changes
ran live: version_used is combined for all 52 lines,
and merkle roots differ from v011 for every shared
extranonce2 value. The remaining error was header
byte order, found by auditing public ESP-Miner
firmware source, not by guessing another variant.

Firmware path, with source locations. Notify parse
in components/stratum/stratum_api.c converts the
prevhash display hex to bytes, then applies
reverse_endianness_per_word from
components/stratum/hash_bytes.c, which reverses
bytes inside each 4-byte word only, word order
kept. Coinbase hashing in components/stratum/mining.c
concatenates prefix plus extranonce1 plus extranonce2
plus suffix and double-hashes it; with an empty
merkle branch the merkle root is that raw digest,
with no reversal. Header construction in
components/mining_job/asic_job.c writes
little-endian integers and copies prevhash and
merkle root directly as stored. The ASIC result task
in main/tasks/asic_result_task.c validates a found
nonce by hashing exactly that header, so a
controller must hash that header to accept a
firmware share. The BM13xx packet word reversals in
components/asic/bm_job_packet.c are ASIC wire
format, not pool header format. Submit sends
version bits as rolled version XOR job version in
main/tasks/stratum_v1_client.c, so the rolled
version is job XOR bits. Set_difficulty accepts
any JSON number in firmware, so int 256 is valid.
Solo jobs pass through the identical firmware
parse and build path, so Solo validation matches
the firmware software header; the Mutu server was
the outlier with textbook full reversals. No Solo
notify capture was available, so the Solo claim
rests on shared firmware path, not on a captured
Solo job.

Two changes, both in the AxeOS path with the
Mutu-native path intact. First, the header builder
now hashes the firmware software header: prevhash
per-word reversed, merkle root raw, integers
little-endian. Second, version reconstruction is
job XOR bits, the firmware submit rule, with the
full-version guard kept. The v012 valid stubs stay
in place, as do diagnose mode, reject reasons,
terminal reject logging, and the axeos launcher
flags.

Offline proof, before coding: recomputing the
captured live submits with the firmware header
plus XOR version accepts 52 of 52 v012 captures
and 145 of 145 v011 captures, while the old
textbook header accepts 0 of 52 and 0 of 145.
Every other tested combination (full-reversal
prevhash with raw merkle, per-word prevhash with
reversed merkle, no-reversal prevhash, word-order
reversals, version as-is) accepts 0 on both
captures. The genesis header test now passes the
digest-order merkle root, matching the builder
input from merkle_root_hex, and still reproduces
the known genesis hash exactly.

Honest limit, unchanged: no real Gamma run was
performed in this build, so v013 does not claim
to fix the live run until a live run confirms it.
The offline proof is on captured live submits, not
on a simulated client alone, which is stronger
than v010 through v012. The next live run with
`--stratum-diagnose-file` set is the confirmation:
shares accepted and height moving past 0 settle it,
and a fresh capture settles it if rejects persist.

## Peer v014 fix: idle socket timeout

The v009 through v013 live runs dropped the A-B peer about 10
to 11 seconds after handshake, on both sides, with no error, no
ban, and no crash, and the dropped peer never came back. The
v013 run shows the shape exactly: handshake with node A at
height 0, registration broadcast, then peer down 11 seconds
later, while Gamma submits to node A kept working. The peer
drop never blocked Gamma submits; it blocked node B from
syncing node A Gamma-mined chain.

The cause was a socket timeout, not a peer failure, found by
auditing the transport code and reproduced locally before
coding a fix. SocketTransport.connect dials with
socket.create_connection and a 10-second timeout, and
create_connection leaves that timeout on the connected
socket: a local check shows gettimeout() returning 10.0
after connect. The read loop then raises socket.timeout
after the first idle 10-second window, catches it as a
generic OSError, and closes the connection. The dialing
side closes first; the listening side then sees
end-of-file and closes second, so both sides log a peer
drop in the same second, with the dialing side naming the
dialed address and the listening side naming the ephemeral
port. A local two-node reproduction with loopback TCP
drops both peers at exactly 10.0 seconds after handshake,
matching the live 10 to 11 second timing.

Two facts explain why only the AxeOS and Gamma runs hit
the window. Standard demos relay a software-mined block
every 5 seconds, which resets the 10-second receive window
before it expires. The AxeOS demo has no software mining
on the dialing side and no P2P traffic until the first
stratum block, which took about 45 seconds in the v013
run, so the idle window expired first. The 30-second ping
loop is too slow to save an idle connection. The Tor SOCKS
path already clears the timeout after handshake with
settimeout(None); the loopback path did not, which is
also why the earlier live Tor run stayed connected.

Three changes, all outside the AxeOS path, with the v013
firmware header, valid stubs, diagnose mode, reject
reasons, terminal logging, and axeos launcher flags
unchanged, and the axeos launcher byte-identical to
v013. First, SocketTransport.connect clears the timeout
with settimeout(None) right after create_connection.
Second, both loopback and Tor read loops treat
socket.timeout as an idle window and keep waiting for
traffic instead of closing the connection, so any
socket that still carries a timeout cannot drop a peer
by idling. Third, run_node.py replaces the one-shot
connector, which exited after the first success and
never redialed, with a maintain loop that redials any
configured peer address that is not currently
connected, every 5 seconds, until the node stops. A
new Node method, connected_peer_addrs, reports current
peer addresses under the node lock for that check.
Peer-down logs now carry connection age and idle time
alongside the address, so a future drop shows whether
the connection died idle or busy. Auto-connect to
gossiped peers stays deferred: the maintain loop
redials configured peers only.

A second, related fix came out of stress-testing the
redial path: disconnect now shuts a socket down
before closing it, in the loopback and Tor
transports. Close alone does not wake a read loop
blocked in recv on another thread, and it sends no
FIN while that reader holds the socket, so the peer
never sees end-of-file and the old peer entry
lingers. A lingering entry then drops a fast redial
as a duplicate node id, which is what a reconnect
stress run showed: about 2 to 7 failures per 80
fast disconnect and reconnect cycles, all from the
duplicate check firing on a stale entry. Shutdown
wakes the local reader and sends FIN at once, so
the peer entry clears promptly in the normal case.
A redial that still hits a briefly lingering entry
is retried by the maintain loop, which is the
production path, and the reconnect test mirrors
that retry instead of asserting remote-side removal
timing. Disconnect also stops firing a peer-down
notice for a connection that was already removed,
so one drop logs once instead of twice. A peer
entry that never handshakes and never drops stays
a known follow-up: handshake timeouts and stale
peer reaping are not in this build.

Honest limit, unchanged: no real Gamma run was
performed in this build, so v014 does not claim to
fix the live run until a live run confirms it. The
next live run with `--stratum-diagnose-file` set is
the confirmation: node B staying connected past the
11-second mark, node B syncing node A chain height,
and Gamma shares still accepted, with 0 below-target
rejects, settle it. If node B still drops, the new
peer-down log lines show age and idle time for the
drop, which is the next evidence to work from.

## Explorer v015 redesign: readability and stale separation

Explorer changes only. No chain, peer, stratum, or AxeOS
logic changed in this build, and the AxeOS and transport
files are byte-identical to v014. The v014 live run is the
reason for the redesign: the explorer page from the v007
generator was hard to read and showed wrong data. A
screenshot from October 31 shows a page generated on
October 30 at 13:43, with the Standard pair at height 303
marked stale 9049 seconds ago and the Activation pair at
height 179, and no AxeOS pair at all, even though the
Gamma test had just run to height 41. The banner read
AGREEMENT: MATCHED while also reporting Standard: NO
FRESH NODES, which reads as a contradiction at a glance.
Every node was a long vertical field list, with dash
rows for fields that do not apply to the pair, such as
Activated and Escrow on a standard node and empty peer
address lists.

Six changes, all in explorer.py. First, the generator
reads stratum pairs in addition to the standard and
activation pairs: status-strat-a and status-strat-b
as the Stratum pair, and status-strat-axeos-a and
status-strat-axeos-b as the Axeos pair, including
stratum fields (shares, blocks, rejected, reject
reasons, miners) when present. Second, each pair opens
with a summary, not a field list: Height, Tip, Peers,
Shares, Blocks, Rejects, Registry, and Issued, with
height shown large. Height, tip, registry, and issued
show a common value when fresh nodes agree and VARIES
when fresh nodes differ. Peers, shares, blocks, and
rejects sum across nodes in the pair, since stratum
fields exist on the mining node only. Full node details
sit below the summary, as secondary content. Third,
stale handling is separate from agreement. Each pair
carries a status: MATCHED, DIVERGED, SINGLE FRESH
NODE, STALE when status files exist but none are
fresh, or NO FRESH NODES when no status file exists.
Live pairs appear first. Pairs with no fresh node
appear below, under a separate Stale pairs heading.
The overall banner counts only pairs with at least
one fresh node, so a stale pair never contributes a
matched claim, and a run with no fresh node at all
reports NO FRESH NODES, never MATCHED. Fourth, times
are human: just now, minutes ago, hours and minutes
ago, never raw seconds. A 9049-second-old file reads
as 2h 30m ago. Fifth, detail rows show only fields
present and non-empty for the node. Missing activation
fields, missing stratum fields, and empty peer address
lists produce no row, never a dash row. Zero remains
a value: a zero count or a zero balance shows. Sixth,
the page style matches the Mutu website: dark
background, surface cards with a navy header gradient
and an orange left border and orange accents only,
near-white headings, system-ui text, a two-column
grid on desktop and a single column on mobile. The
stylesheet is inline in the generated page, since the
page opens from disk with no server and no external
assets. No logo image, no orb, no script.

Invariants hold: the generator reads status files
only, runs no server and no port, and writes
explorer.html only. The footer now states the live
versus frozen distinction plainly: the page reloads
every 5 seconds, and content updates only when
explorer.py is running. A frozen file reloads the
same old content, and the generated timestamp shows
when the content was written.

## Explorer v016 fix: card alignment and placeholder glyphs

Explorer changes only. No chain, peer, stratum, or AxeOS
logic changed in this build, and the AxeOS file is
byte-identical to v013, v014, and v015. The v015 page
looked jangled in a two-column grid: cards in the same
row did not align, because the main grid used
align-items: start, so each card kept its own height,
and each card mixed a summary with node details of
different lengths. A taller card left a gap under its
row-mate, and bottoms did not line up. A second
glitch in the same screenshots: summary Shares, Blocks,
and Rejects for pairs with no stratum fields showed
a diamond glyph, and Issued for a varied pair showed
the same glyph, because the summary used an em-dash
placeholder that rendered as a missing glyph in some
fonts.

Four changes, all in explorer.py. First, the main
grid and the new summary and detail grids use
align-items: stretch, and every card uses height
100 percent with a column flex layout, so cards in
the same row share a top and a bottom on desktop
two-column layout and on mobile single-column
layout. Second, summaries and details are separate
grids: a summary grid holds one summary card per
pair, and a detail grid holds one detail card per
pair, so summary boxes align with each other and
detail boxes align with each other, instead of
mixing heights across sections. The summary heading
remains the unique pair h2; detail headings are h3
node headings, so live summaries still appear before
the Stale pairs heading and stale summaries after
it. Third, summary stats use a real four-column
grid instead of inline blocks, so stat boxes line
up inside a summary card. Fourth, placeholders are
gone from summaries: sum fields with no stratum
data read as 0, a varied issued value reads as
VARIES, and other missing summary values read as
a plain ASCII hyphen, never an em dash. No other
explorer data logic changed: pairs, summary fields,
stale separation, human times, and noise suppression
are exactly as in v015, and the website style is
unchanged.

## Explorer v017 fix: VARIES overlay, diagnose flag in the bat

Two changes only. First, explorer.py: in the v016 stale
pairs screenshot, the Stratum summary showed HEIGHT =
VARIES and TIP = VARIES overlapping, because the height
value renders at 36px and the word VARIES is wider than
its four-column grid cell, with no wrap rule to hold it
inside the cell. The data was correct (the two Stratum
nodes disagree on height, tip, registry, and issued, so
VARIES is right); the presentation was broken. A text
height now renders at 22px instead of 36px, every summary
value wraps inside its own cell (overflow-wrap and
word-break), and each stat cell hides overflow, so no
summary value can spill into its neighbour, for any
combination of numeric and VARIES values. The v016
alignment is unchanged: equal-height rows, summary grid
separated from detail grid, same dark website style.
The summary grid is now responsive as well: it uses
auto-fit columns with an 85px minimum, so it holds
four columns on wide cards, drops to two as the card
narrows, and stacks on very narrow windows, instead
of four cramped columns. Card and detail grids use
minmax(0, 1fr) tracks so long values cannot force a
column wide, large height values shrink with the
viewport (clamp), and the two-column card layout
collapses to one column at 900px, before cards get
cramped. No summary or detail value can overlap
another at any width: every value wraps inside its
own cell. Second, the AxeOS launcher bat now ships
with the diagnose flag on the node A line, after
--stratum-block-bits 44: --stratum-diagnose-file
axeos-diagnose.json, and with the hotspot IP baked
in on the same A line only: --stratum-host
172.20.10.3. Each appears exactly once in the bat,
on the A line only, never on the B line, and no
other IP is baked in. If the hotspot address ever
changes, that host field is the only bat field to
check; the flag never needs re-adding. No chain,
peer, stratum, or AxeOS logic changed; explorer.py
and the AxeOS launcher bat are the only files changed
besides the README and tests.

## UTXO layer v018: folded payouts, integer units, settlement coinbase

v018 replaces the balance model for consensus money with a UTXO
set, on the folded payout structure. Units are integers only:
1 mutu = 100,000,000 units, no floats in consensus. After 2%
commons off the top of each block subsidy, the remainder splits
49% producer (+ all block fees) / 51% work. Totals: commons 2%,
producer 48.02%, work 49.98%. The old 49/28/23 split, the sqrt
dividend tilt, and the 25% pay threshold are gone: work is
pro-rata to capped credited work in the window, delegated work
is full pro-rata, operator fee capped at 5%. No separate
dividend slice exists. Legacy transfer transactions remain in
the code for demo compatibility, but fees on that path now go
to the block producer, not a fee-sink balance, and the fee-sink
term is gone from books-closing checks.

Per-block coinbase (first tx, null prevout, height in scriptSig):
commons output, then producer output, both locked until the
window maturity height. No work outputs in normal coinbases.
Work is window-aggregated: the settlement block (first block at
or after window_end + settlement delay) carries one work output
per earning system, total 51% of the post-commons remainder of
all blocks in that window, floored per system, remainder units
to the settlement producer. Settlement work outputs are
spendable immediately at settlement height; settlement delay
and maturity are the same single delay, not stacked. Work
outputs below dust (1,000 units) are not created as UTXOs:
the amount carries forward in a deterministic per-system
pending balance, reproducible by replaying block history, and
joins the next window share. Carry-forward, never forfeiture,
never folding into producer.

Prototype scaling, stated plainly: the prototype window is 40
blocks, so prototype settlement delay is one prototype window
(40 blocks). Mainnet window is 28 days = 4,032 blocks at 10
minutes, and mainnet maturity is window_end + 4,032. The rule
is identical; only the window length differs, so settlement
and maturity can be tested without mining 4,032 blocks.

Fees are rate-based: floor 1 unit per virtual byte, wallet
default 250 units for a typical 250-byte tx. Flat 0.05 is not
a fee rule. Mempool policy is FIRST_SEEN: a second tx spending
an already-pooled outpoint is rejected, never replaces the
first-seen tx, and 0-conf transactions are not settlement-
final. Mempool ordering is fee-rate first, registrations
first. Block validity is decided by the 2 MB serialized-byte
cap; the per-block tx-count value is a non-binding template
safety ceiling only, not a consensus cap, so size, not count,
decides throughput. No SegWit-related fields are present, so
witness counting and sigop caps are not defined in this build;
the cap is raw serialized bytes (header + coinbase + all txs
+ work claims + payout commitments, as transmitted).

Activation and escrow in UTXO form: escrowed earnings for
unactivated systems are created as UTXOs in settlement blocks
with an additional activation lock (spendable only after
activation AND maturity height, whichever is later). When
cumulative escrowed earnings reach 5 coins, a bond-locked
output of 5 coins is created in the next settlement block,
locked while the system is active; exit/bond-release rules
remain open and are not invented here. Commons outputs are
unspendable in this build and accumulate; commons spending
rules are deferred, not invented here. Activation work bar:
10 TH-days over 56 days (mainnet), in addition to bond 5 and
56 days credited work in both windows and a queue slot if
engaged (queue off in seed below 1,000 eligible, +10% per
window after). Seed systems may produce blocks from
registration, but all earnings stay escrowed until activation:
producing is permissionless, spending is gated.

Transaction format: version, inputs (outpoint txid+vout,
public key, signature), outputs (amount, address, lock kind:
spendable, escrow-locked, bond-locked, commons), locktime =
block height only, txid = hash of canonical content excluding
signatures. Pay-to-address only. No multisig, no arbitrary
opcodes, no covenants, no smart contracts, no privacy features
(no ring signatures, no hidden amounts). Lightning is
format-preserving only: Bitcoin tx format and semantics
(version, sequence, locktime) are kept so a later fork can add
SegWit + P2WSH + BIP 65/68/112/113. Reserved opaque bytes
alone do not count as Lightning hooks, and Lightning is not
enabled in this build.

Persistence and reorg: connect/disconnect are exact inverses
by replay; UTXO persistence is atomic per block through the
existing state save; maturity is re-validated on the new chain
after reorg; orphaned coinbases vanish and are never mempooled;
a reorg across a settlement boundary reproduces the UTXO set
byte-for-byte (tested). Explorer adds summary fields only:
utxo_count, spendable_total, locked_total (units). No
transaction list, no live feed in this build. Stratum header
construction, block-bits 44, share-bits 40, diagnose flag,
and bat host are unchanged; they are a regression gate, not a
feature changed here. AxeOS code is unchanged from v013-v017.
No live Gamma run in this build. No old 49/28/23 split remains
in payouts, activation payouts, or tests.

## Peer-wire UTXO submission v019

v018 proved UTXO spends in-process, but a UTXO transaction
sent over the peer wire to a running node failed: Node._on_tx
routed every non-registration transaction through the legacy
balance mempool, so a valid UTXO spend was rejected and the
sender peer gained ban score. v019 routes UTXO transactions
arriving over the wire through mempool.add_utxo, with the same
activated set logic as submit_utxo_tx. Duplicate txids drop
silently with no ban. Other failures increment ban score, with
a ban at 10, matching the legacy path. A single invalid UTXO
transaction never bans a peer on its own. Maturity, activation,
dust, and conservation checks still reject invalid UTXO
transactions on the wire path, exactly as in-process.

Live submit tool: submit_utxo_tx.py, run from the prototype
folder with node A running. Default command, for the live
axeos run at height 81 or later (activation completes at
height 81 in the prototype, after qualification at height 80;
at height 80 exactly, before activation, the script fails
clearly with no transaction submitted):

    python submit_utxo_tx.py

Defaults: peer 127.0.0.1:18001, sender seed mutu-demo-node-a,
recipient seed mutu-demo-node-b, payment 1.23456789 mutu
(123,456,789 units), requested fee 250 units, minimum height
80. The script dials node A over the peer wire, syncs blocks,
picks the first mature spendable output for the sender, and
relays the transaction over the wire. The running node stays
running; no state file is read by default and no process is
stopped. --state-file replays a stopped-node state file first,
then still syncs over the peer wire before picking an output;
a state file alone never submits. --dry-run builds and prints
without submitting.

Fee correction against the v018 example: a serialized UTXO
transaction with one input and two outputs measures about
583-623 bytes (shorter when the input txid is a settlement
txid), so the rate floor at 1 unit per byte is 583-623 units,
not 250. A requested fee of 250 units alone falls below the
floor and gets rejected. The script raises the fee to the
floor and prints requested fee, size, floor, and actual fee.
Books print exactly: input = payment + change + fee.

Output picked on a live activation run: settlement work, not
a pre-activation producer output. Pre-activation producer
UTXOs carry fees only (usually zero, so no output is created);
window 1 settlement work is escrow-locked at height 80 and
becomes spendable on activation at height 81. The script
picks spendable-lock outputs, plus escrow-lock outputs once
the sender is activated. Bond and commons outputs are never
picked. Amounts on a live run differ from the activation-off
test example (384,160,000-unit producer output) because the
picked output is a settlement work share, sized by credited
work in the window.

Demo-registry chains need --demo-registry (genesis systems
from the two demo seeds) or --genesis-seeds with
seed:device_th pairs. Without the right genesis list, block
validation during sync fails and sync stays at height 0.
The live axeos run uses DAA, where the registry starts empty
and grows through registrations in blocks, so the default
empty genesis list is correct there.

No other v018 behavior changed: folded payouts, settlement
coinbase, dust, fee floor, 2 MB cap, stratum/AxeOS, and
explorer summary fields only are unchanged.

## Burst sync fix v020

Live v019 submit runs froze at height 95 on chains of 147
and 184, with two different timeouts. The cause was the peer
flood limit: getdata replies arrive as one message per block,
so a sync burst longer than the per-second limit banned the
sync peer mid-download, and the submit script never
reconnected, sitting idle until timeout. v020 exempts block
and headers messages from the flood limit. Sync payloads are
solicited, size-checked, and validated before acceptance;
invalid blocks still ban through the invalid-block path, and
transaction flooding still bans. The submit script now prints
sync progress every 10 seconds (height, target, peers, banned
count), prints a final peer/banned count on timeout, reconnects
when the peer drops for a reason other than a local ban, and
accepts --verbose for node log lines during sync. The old
silent stall is replaced by visible progress and a named
reason on failure. No payout, UTXO, activation, stratum/AxeOS,
or explorer behavior changed. AxeOS code is unchanged from
v013-v019.

## Test fix v021

No chain, payout, UTXO, activation, stratum/AxeOS, or explorer
behavior changed. Two test-only fixes.

First, the 12 test modules that imported shared helpers with
`from helpers import` now import `from tests.helpers import`,
and `tests/__init__.py` marks the folder as a package. The
plain discovery command and the top-level discovery command
both pass with no PYTHONPATH workaround:

```
python -m unittest discover -s tests
python -m unittest discover -s tests -t .
```

Second, the diagnose test rebuilds a fresh job after the
accepted share before submitting the bad nonce. An accepted
share can meet the block target and move the tip, which made
the first job stale and the reject reason nondeterministic
("stale job" instead of "below share target"). The fresh job
sits on the current tip, so the bad nonce is always rejected
as below target. The diagnose flag and hotspot host in the
AxeOS bat are unchanged.

## Three-node churn test v022

Test-only addition. No chain, payout, UTXO, activation,
stratum/AxeOS, or explorer behavior changed. The AxeOS bat
keeps the diagnose flag on the node A line only, after
`--stratum-block-bits 44`, with `--stratum-host 172.20.10.3`.

`tests/test_churn_v022.py` adds three tests over the
synchronous local transport. Three simulated nodes hold
distinct node identities, system identities, wallet keys, and
chain state on one machine. No physical devices, no Tor
circuits, and no Gamma hardware take part.

Proven in simulation:

- Full-mesh sync to a common tip, with each node producing
  blocks.
- Dropout: one node loses every link while the remaining two
  nodes advance seven blocks.
- Late rejoin through one peer only, closing the gap through
  header sync and block download.
- Reconvergence on identical height, tip, header height,
  balances, UTXO count, spendable total, locked total, and
  UTXO hash, with issued and commons matching height and
  conservation holding on every node.
- Repeated churn with rotating dropout, plus mining after
  rejoin relaying across a rejoined link.
- Bad-peer handling at the narrow level: an invalid block
  bans the sending peer, and sync continues through a
  remaining peer.

Not proven:

- Three physical devices, Tor transport under churn, or
  Gamma hardware under churn. Separate live runs remain
  necessary for each claim.
- Eclipse resistance as a peer-selection property. No anchor
  peers, no outbound diversity rule, and no auto-connect to
  gossiped addresses exist in the prototype, so a surrounded
  node has no tested defense beyond ban handling and sync
  through a remaining honest peer.
- Scale behavior. Three nodes on a synchronous local hub
  exercise logic only; latency, loss, and large peer counts
  stay outside the test.

Run the churn tests alone with:

```
python -m unittest tests.test_churn_v022 -v
```


## Activation and queue simulation v023

Compressed simulation only. One prototype window is 40 blocks
and stands in for a 28-day window. Two windows stand in for
56 days. Settlement of window one lands at block 80, the
compressed day-56 point. Settlement of window two lands at
block 120, the compressed day-84 point. No real 56-day run,
no real network scale, and no Gamma hardware take part.

`tests/test_activation_queue_v023.py` adds twelve tests.
Registration, bond escrow fill, two work windows, qualification
at block 80, and activation at block 81 run against chain code.
Window-one work settles as a 5-coin bond-locked output plus an
escrow-locked remainder. Activation makes the escrow remainder
spendable under UTXO validation rules. The bond output stays
locked. Window-two work settles spendable at block 120.

One bug fix rides along. Settlement output numbering used
index-derived vouts, and a bond split emits two outputs, so a
later settlement output overwrote the escrow remainder in the
UTXO set. Sequential vouts replace index-derived vouts. The
new lifecycle test failed before the fix with escrow remainder
missing, and passes after the fix.

Queue maths runs at the real threshold. At 999 activated
systems the queue stays off and every qualified system
activates mid-window. At 1000 activated systems the queue turns
on: admission happens only at window boundaries, capped at
100 systems. At 1001 activated systems the cap stays 100. At
10000 activated systems the cap is 1000. Waiting systems enter
over later boundaries as the cap grows with activated count.

Identity cost modelling stays arithmetic, not a live attack.
One identity locks a 5-coin bond and needs 56 days of credited
work. Outvoting 1000 activated systems takes 1001 identities,
5005 bond coins locked, and eight queue windows after
qualification, for a 280-day minimum. Funded identity creation
stays open. Cost prices the attack; cost does not prevent the
attack.

Not proven, and not implemented yet:

- The proposed 10 TH-days activation bar. A constant names the
  bar, and arithmetic checks the bar, but activation code gates
  on bond plus work-block count only.
- Attestation deferral in the activation path stood open in
  v023. Work counting required attested status in v023, so a
  non-attested system never qualified. Deferral lands in v024.
- A real 56-day live run, real network scale, Tor plus Gamma
  together, and eclipse resistance.

Run the simulation tests alone with:

```
python -m unittest tests.test_activation_queue_v023 -v
```

## Attestation deferral v024

Attestation is deferred to a possible future upgrade. Attestation
is not a launch requirement. Stock hardware with a software
identity counts work, escrows a bond, qualifies, and activates
with no attested status. Deferred attestation scaffolding stays
in the codebase, clearly labelled, and grants no mining, payout,
work-counting, or activation advantage.

`tests/test_attestation_deferred_v024.py` adds six tests. A
non-attested Gamma-rate system with an explicit waiting entry
fills the 5-coin bond from escrowed work, completes two
compressed work windows, qualifies at block 80, activates at
block 81, and settles window-two work spendable at block 120.
The bond output stays locked. Escrow remainder becomes spendable
under UTXO validation rules after activation. Attested and
non-attested runs match on activation record, balances, UTXO
outputs, producer pay, work pay, and empty dividend. Tiny-work
non-attested entry never fills the bond and never activates,
with escrow kept. Queue cap stays 100 at 1000 activated systems
with non-attested pending entries, with no off-boundary
admission. Registered non-attested entry mines, authorizes
through stratum, and builds a job. Unregistered address stays
rejected as not registered.

Genesis entries count as activated by default with or without
attested status, unless an explicit activated flag seeds a
waiting entry. Registrations through deferred scaffolding start
pre-activation. The proposed 10 TH-days bar stays unenforced,
pending founder veto.

Not proven:

- Tor plus Gamma together. No Gamma hardware takes part.
- A real 56-day live run or real network scale. Compressed
  blocks stand in for days, as in v023.
- Eclipse resistance, latency, loss, or large peer counts.

Run the deferral tests alone with:

```
python -m unittest tests.test_attestation_deferred_v024 -v
```

## Software-identity registration v025

Launch joining path. A new system generates one Ed25519 identity
keypair in software, derives the payout address from the identity
public key, and signs one registration transaction. Registration
carries no attestation field, no vendor credential, and no chip
proof. Registration moves no funds and carries fee 0.0. Cost sits
in the bond, the credited-work wait, and the activation queue.

Field set stays strict: type, kind, txid, identity public key,
payout address, declared device rate, fee, identity signature.
Any extra field rejects, so registration cannot claim activated
status, attested status, a posted bond, escrow, or work history.
Payout address must derive from the identity public key, and the
identity signature must cover the registration content.
Registration of an address controlled by a different key fails
validation. Duplicate identity, duplicate address, replayed txid,
bad or missing signature, malformed fields, and oversized
registrations all reject.

A valid registration pools in the mempool, relays to peers, lands
in a block, and appends a pre-activation registry entry with
attested status false. Work counts from the registration block.
Bond escrow, two credited-work windows, queue rules, and
next-block activation then apply exactly as in v023 and v024.
Two different identities can both register. Funded extra
identities stay possible: bond, wait, and queue price extra
identities, and registration prevents none.

Deferred attestation scaffolding stays in the codebase, clearly
labelled, granting no advantage. Registration through that path
and registration through the software path enter the same
registry under the same activation rules. The proposed 10
TH-days bar stays unenforced, pending founder veto.

`tests/test_software_registration_v025.py` adds eleven tests.
The new tests failed on v024 code with the registration module
missing, and pass after implementation. Compressed lifecycle:
registration at block 1, qualification at block 80, activation
at block 81, window-two work spendable at block 120, bond output
locked throughout. Tiny-work registrant never fills the bond and
never activates, with escrow kept. Peer test: registration
relays from one node to a second node, lands in a mined block,
and both nodes agree on height and registry.

Not proven:

- Tor plus Gamma together. No Gamma hardware takes part.
- A real 56-day live run or real network scale. Compressed
  blocks stand in for days, as in v023 and v024.
- Eclipse resistance, latency, loss, or large peer counts.
- Public-testnet join experience. Registration exists as a
  transaction path, not as a guided setup flow.

Run the registration tests alone with:

```
python -m unittest tests.test_software_registration_v025 -v
```

## Attack tests v026

Internal attack tests only. A pass is not a security audit.
No audit gate stands, and no audit claim appears here.

Coin-record attacks target txid malleation, duplicate txid
overwrite, replay, double-spend races, locked-output creation,
forged signatures, spending another system record, malformed
field types, payout overclaim, commons underpayment, work pay
to an unregistered system, and non-finite work claims.
Conservation checks hold in integer units after attack attempts
and across repeated spends with fees.

Holes found and fixed in v026:

- Txid field carried no content check. A fake txid collided
  with a victim record and overwrote that record in the UTXO
  set. Validation now recomputes txid from content.
- Duplicate txid across different inputs passed block
  validation. Replay checks now reject seen txids in block
  validation and chain replay.
- Malformed transactions crashed validation or returned a
  short result tuple. Strict field sets and types now reject
  malformed input with a reason, never a crash into peer
  handling. Amounts are integer units only.
- Normal transactions could create bond-locked, escrow-locked,
  or commons outputs. Normal transactions now create spendable
  outputs only. Locked records come from settlement and
  coinbase derivation.
- Non-finite work claims crashed work distribution or routed
  the full pool to the settlement producer. Non-finite and
  negative claims now count as zero credit, with exact
  conservation.
- Malformed blocks crashed chain intake. Malformed block
  shapes now reject as invalid.
- State saves had no last-good backup and no disk flush
  before replace. Saves now flush tmp content, preserve the
  previous state at a `.bak` path, and recover that backup
  after a torn or corrupt main file, with a warning. Garbage
  in main and backup fails loudly with no data.

`tests/test_attack_v026.py` adds twenty-one tests. New tests
failed on v025 code across txid, malformed, locked-output,
distribution, and crash-recovery cases, and pass after fixes,
ten consecutive runs. Full suite: 381 tests.

Not proven:

- Tor plus Gamma together. No Gamma hardware takes part.
- Real network scale, eclipse resistance, or a real 56-day run.
- Safety beyond tested paths. Internal attack tests cover
  listed cases only.

Run the attack tests alone with:

```
python -m unittest tests.test_attack_v026 -v
```

## Guided join v027

Design status: proposal under founder trust instruction.
Veto stands. Simulation only. Internal tests harden the
prototype. Nothing here counts as a security audit, and no
bulletproof claim stands.

Guided setup turns v025 software registration into a fixed
step sequence: create system, paper backup verification,
payout address confirmation, registration submission, plain
status. One create command generates the identity key locally
from a fresh 16-byte seed. Seed and private key stay on the
local machine. Registration transaction carries public key,
derived payout address, declared device rate, and identity
signature only. Payout address derives from the identity
public key, so address and identity are the same key.
Registration, payout, queue, cap, and issuance rules stay
unchanged. Attestation stays deferred. Proposed 10 TH-days
bar stays unenforced, pending founder veto.

Backup step cannot be skipped. Address confirmation,
registration transaction creation, and registration submission
all reject before backup verification passes. Verification
means typing two numbered paper words back. Recovery words
display only during the backup step. Flow text states paper
copy only, no photo copy, no cloud copy, no email copy,
stolen paper means stolen identity, store paper like cash,
and loss of paper plus loss of machine means no recovery.
No reset path exists. No admin key exists.

Recovery encoding is a prototype encoding, not
BIP39-compatible: 18 words from a fixed 256-word list, 16
seed words plus 2 checksum words, one byte per word. No
standard wordlist exists in prototype dependencies, and no
compatibility claim stands. Paper words restore the identical
identity and payout address on a fresh machine. Wrong,
missing, extra, unknown, or swapped words fail cleanly, with
no partial restore and no echo of typed words in error text.
Double registration from the same key rejects through the
node submit path.

Seed storage, stated honestly: guided state file holds
seed_hex in plaintext JSON. Pattern mirrors wallet_priv
storage in node state. File access equals identity control.
Paper backup protects against machine loss, not against
state-file theft. Superseded in v031: guided seed stands
encrypted under a passphrase; see the v031 section. Recovery words never persist in the state
file, registration transaction, or status output, and guided
join code contains no logging calls. State writes reuse
atomic tmp-plus-replace with last-good backup, so a kill
mid-setup resumes at the recorded step and a torn main file
recovers the previous step.

Plain status reads chain state directly: bond filled out of
5 coins, work counted out of 56 days with credited blocks
shown for compressed prototype time, activation estimate at
earliest under stated assumptions, spendable balance, locked
earnings with bond, escrow, settlement, and other lock
reasons separated. Status numbers match activation records
and coin records at chain tip exactly in tests.

Commands:

```
python guided_join.py create --state guided-join-state.json --device-th 1.2
python guided_join.py resume --state guided-join-state.json
python guided_join.py confirm --state guided-join-state.json
python guided_join.py restore --state guided-join-state.json
python guided_join.py registration --state guided-join-state.json
python guided_join.py status --state guided-join-state.json --node-state node-state.json
```

Registration command prints the signed registration
transaction as JSON. Self-sending submission through
Node.submit_registration is the tested in-process path.
Standalone command wiring into a running node process does
not exist yet. Superseded in v031: submit command queues
registration in a running node submit inbox; see the v031
section.

`tests/test_guided_join_v027.py` adds twenty tests. New
tests failed on v026 code with the guided join module
missing, and pass after implementation, ten consecutive
runs. Compressed lifecycle: guided registration at block 1,
qualification at block 80, activation at block 81. Restore
identity, wrong-word failure, backup skip impossibility,
double-registration rejection, exact status numbers,
mid-setup resume, torn-state recovery, and state-file word
audit all pass. Full suite: 401 tests.

Not proven:

- Tor plus Gamma together. No Gamma hardware takes part.
- Real network scale, eclipse resistance, or a real 56-day run.
- A join web page or live-node submission wiring. Guided
  setup is a state machine plus a local command.
- Recovery-word usability with real people, or encoding
  compatibility with external wallets. Encoding stays a
  labelled prototype encoding.
- Safety beyond tested paths. Internal tests cover listed
  cases only.

Run the guided join tests alone with:

```
python -m unittest tests.test_guided_join_v027 -v
```

## Eclipse resistance v028

Design status: proposal under founder trust instruction.
Veto stands. Simulation only. Internal tests harden the
prototype. Nothing here counts as a security audit, and no
bulletproof claim stands. Peer policy only: payout, queue,
cap, issuance, registration, and guided join rules stay
unchanged. Attestation stays deferred. Proposed 10 TH-days
bar stays unenforced, pending founder veto. Tor-only versus
optional clearnet stays an open founder decision; no
clearnet requirement enters through peer selection.

An eclipse attack surrounds one node with attacker peers.
Honest blocks stop arriving, and a stale or forked chain
takes the place of the real chain. Baseline behaviour,
measured on v027 code before hardening: one addr message
with 5000 entries filled the single address book to the
1000 cap, evicted both honest entries through arbitrary
set removal, and gossip sampling returned attacker entries
only, through sorted-first ordering. Forty inbound peers
connected despite a stated inbound limit of 32, because
MAX_PEERS_IN and MAX_PEERS_OUT existed as parameters with
no enforcement. Connected peer addresses never entered
the address book, no peer history persisted across
restart, and gossiped addresses never received a dial, so
a surrounded victim stayed on an attacker fork at height
2 while the honest chain stood at height 5.

Defences, each a proposal under founder trust instruction:

- Address book split into new and tried tables. New holds
  gossiped addresses never connected to, cap 1000. Tried
  holds addresses with a completed outbound handshake,
  cap 256. Gossip flood fills new only and never evicts
  tried.
- Per-source caps. Source means the peer identity that
  first supplied an address; onion addresses carry no
  subnet, so source grouping replaces subnet grouping.
  New table accepts at most 64 entries per source.
  Full-table eviction takes the oldest entry from the
  largest source, so flooding displaces entries from the
  flooding source first. First source wins on repeat
  gossip, blocking source laundering.
- Gossip acceptance bounds. Handshaked peers only, first
  10 entries per addr message, at most 100 accepted
  entries per connection, address length and charset
  validation, banned addresses rejected.
- Gossip sampling mixes half tried and half new,
  hash-ordered by round and recipient. Sorted-first
  sampling handed the full sample to lexicographically
  early attacker addresses in the baseline probe.
- Anchors. Long-lived outbound peers rank by accumulated
  connected time, at most 4 anchors and at most 2 per
  source. Address book and anchors persist in node state
  and restore with validation and caps re-applied, so
  anchor history survives restart. Malformed book content
  restores an empty book and never blocks chain restore.
  State files from before v028 restore with an empty
  book.
- Outbound selection with diversity. Fill order runs
  anchors, then tried by connected time, then new
  round-robin across sources. At most 2 outbound peers
  per source across connected plus selected. Failed
  dials back off for 60 seconds in selection, and fill
  passes fail over past dead entries to reachable ones.
- Feeler probes. One probe slot tests a new address when
  regular outbound slots stand full, at most one probe
  per 120 seconds. Completed handshake promotes the
  address into tried and releases the connection.
- Enforced limits. Outbound dials cap at 8, inbound
  connections cap at 32, duplicate dials return the
  existing connection, banned addresses refuse dialing
  and leave book and anchors on ban. Inbound flood cannot
  block outbound anchor dials.
- Auto-connect from the book. The maintain loop dials
  preferred book addresses each pass, anchors first, then
  configured addresses. Deferred status from earlier
  versions ends for auto-connect.

Sync holes found and fixed during simulation, each with a
failing test first. Orphan headers now trigger a
full-chain header request without a peer-height guard:
peer height stands unknown at verack time, so a victim on
an attacker fork never requested the honest header chain
after an honest connection. Missing-block requests cover
every missing block on the most-work header chain, not
only blocks above current height, because fork recovery
needs divergent honest blocks at and below fork height.
Orphan header and block draining rechecks membership
before deletion: recursive draining removed entries an
outer snapshot still listed, raising KeyError, swallowed
by send error handling, stalling recovery mid-sync.
Orphan blocks drain after every acceptance, not only tip
adoption, because recovery blocks land as a side branch
first. One pre-existing probabilistic test flake also
closed: discriminating-share searches in
test_axeos_v011.py and test_axeos_v012.py lacked a
block-target bound, failing roughly one run in sixteen
when the share also met block target. Test conditions
only; no stratum rule change.

`tests/test_eclipse_v028.py` adds twenty tests.
Deterministic local-hub simulation, no sleeps. Coverage:
address flood bounded per source with honest entries
surviving, oversized addr message truncation,
pre-handshake gossip ignored, gossip sample carrying
tried entries, tried surviving flood from many sources,
selection skipping banned and recently failed entries,
poisoned book import bounded, outbound per-source cap,
anchor ranking with diversity, victim with honest anchor
resisting a five-peer surround and staying on the
most-work chain, cold-start surround staying eclipsed
until one honest connection restores the most-work
chain, less-work fork rejected without a ban, withheld
blocks syncing after anchor reconnect, auto-connect to a
gossiped honest address, inbound limit enforced with
anchor dial still working, duplicate dial and outbound
cap, feeler promotion with failover fill, banned
attacker forgotten with honest anchor kept, restart
retaining anchors and book, malformed book never
blocking chain restore, honest churn rejoining through
the book and reconverging. New tests pass ten
consecutive runs. Full suite: 421 tests.

Honest limits, stated plainly. Cold start with every
seed address attacker-controlled stays eclipsed: no
anchor history exists, and no peer-selection rule
distinguishes an attacker fork from the honest chain
until one honest address arrives. Source identity is a
self-declared node id, so per-source caps raise flooding
cost without stopping identity rotation; tried and
anchor history carries the main defence. Inbound Tor
peers read as loopback addresses, so inbound addresses
never promote into tried and onion advertisement in
version payloads stays deferred. A determined attacker
with many identities, long-lived peers, and patience can
still earn tried and anchor standing over time; caps
bound the rate, nothing removes the possibility.

Not proven:

- Tor plus Gamma together. No Gamma hardware takes part.
- Three real machines, real network scale, or a real
  56-day run.
- Eclipse resistance against a live Tor network, real
  circuit behaviour, or a patient long-duration attacker.
- Cold-start seed trust. Seed list provenance stays a
  launch decision.
- Public join experience on real hardware.
- Safety beyond tested paths. Internal tests cover
  listed cases only.

Run the eclipse tests alone with:

```
python -m unittest tests.test_eclipse_v028 -v
```

## Header validation and difficulty adjustment v029

Difficulty adjustment lands as an opt-in config, mirroring the
activation pattern. Legacy fixed difficulty (8 leading zero bits)
stays the default, so demo mining stays instant and legacy header
hashes stay unchanged. An enabled difficulty config switches
consensus to launch shape: every non-genesis header carries a
bits field, validation requires bits to equal the value computed
from ancestor headers, proof of work checks at that value, and
fork choice sums 2 raised to bits per block. Cumulative work
decides. A longer low-work fork loses to a shorter high-work
fork, in header sync and in block adoption alike. Run a node in
difficulty mode with `--difficulty`, plus
`--difficulty-initial-bits` for the starting value. Difficulty
parameters persist in node state and resume on restart, matching
activation mode handling. Status output reports
`difficulty_enabled` and tip `bits`.

Retarget rule, plain form. Bits hold constant inside an interval
and adjust at interval boundaries. The adjustment compares the
median timestamp of the first 11 headers in the closing interval
against the median timestamp of the last 11, measures the span
against the expected span at 600-second target spacing, and
moves bits by the nearest whole bit, clamped to 2 bits per
interval (a factor of 4) and to bits bounds. Integer comparisons
decide the step, so every node computes the identical value.
Median endpoints blunt boundary gaming: one future-stuffed edge
header cannot move a median, and minority backdating at an
interval edge cannot ease difficulty. Majority endpoint
backdating removes at most one median window of span. Sustained
majority timestamp lying across a full interval stays bounded by
the step clamp and stays outside the honest-majority model, as
in Bitcoin.

Timestamp rule in difficulty mode. A block timestamp must exceed
the median of the previous 11 timestamps (median-time-past) and
stay within 7200 seconds of local time. A future-dated block
therefore cannot force descendant timestamps forward: honest
timestamps near local time stay valid. Legacy mode keeps the
stricter after-parent rule and the same future limit.

Parameter status, stated plainly. Target spacing at 600 seconds
follows the spec. Retarget interval (100 blocks), step bound
(2 bits), median window (11), future limit (7200 seconds), and
bits bounds (1 to 128) stand as proposals under the founder
trust instruction, veto stands. Launch initial-bits calibration
stays a founder decision. Spec shape holds: difficulty starts
at a minimum and adjusts normally, so one small rig can carry
the chain at the start. Simulation calibration points: one
Gamma-scale miner near 1.1 TH/s converges near 49 bits for
600-second spacing; 10,000 such systems converge near 62 to 63
bits. No emergency difficulty drop exists. A hashrate collapse
far below the calibrated level stretches the closing interval in
wall-clock time before a downward retarget can land, and a
timestamp-triggered drop pays miners for waiting or for
future-dating. The trade-off needs an explicit founder decision
before launch. Stratum share and block targets stay fixed
launcher values in v029; template headers carry required bits
and validation enforces required bits on submitted blocks, so a
stratum block below required difficulty rejects safely. Dynamic
stratum target wiring stays deferred.

Header hardening, both modes. Exact field set, exact types,
bounded values: protocol version must match, hashes must read
as 64 lowercase hex characters, producer length caps at 128,
nonce stays a non-negative 64-bit integer, timestamp stays an
integer, and a bits field in legacy mode rejects. Structural
checks run before hashing and before orphan storage, so
malformed peer headers reject without raising and never occupy
the orphan pool. Malformed peer payloads (non-list headers,
non-object blocks, non-integer sync cursors) reject or ban
without crashing node dispatch, and honest sync continues after
a malformed flood. A forged height-0 block rejects; exact
genesis only. Restored state headers revalidate through the
same path on load, so a tampered high-bits header entry drops
instead of steering header-tip selection after restart.

Baseline holes proven before the fix, each with a failing probe
first. Protocol version stood unchecked, so a version-999 header
accepted. Extra fields, a 100,000-character producer, non-hex
roots, a negative nonce, and a float timestamp all accepted on
the header path. Malformed headers and payloads raised
exceptions inside chain and node dispatch. A forged height-0
block adopted as tip. A block dated 7000 seconds into the future
forced every descendant timestamp past that point under the
after-parent rule. Work per block stood constant regardless of
difficulty, so fork choice reduced to block count.

`tests/test_header_difficulty_v029.py` adds thirty-five tests.
Coverage: retarget maths at exact, fast, and slow spacing; step
clamp and bits floor and ceiling; bits constant inside an
interval; config round-trip and validation; expected-value
hashrate simulation for one Gamma-scale miner converging from a
44-bit minimum, a 10,000-system shock converging near 62 bits, a
64x collapse converging back, miners joining and leaving in
waves, and an extreme-collapse stall recorded as an honest
limit; timestamp manipulation at interval edges; valid chain
acceptance; bits too low and too high rejection; insufficient
proof of work; broken prev-hash link; retarget boundary
enforcement; median-time-past and future-limit boundaries;
future-poisoned parent with honest descendant acceptance;
low-work longer fork losing on blocks and on headers;
three chains receiving divergent forks in different orders and
reconerging on identical tip, balances, and UTXO hash; strict
structure and malformed-input matrices without crashes; forged
genesis rejection; orphan header drain; node mining, status,
and three-node sync in difficulty mode; malformed peer payloads
with honest sync continuing; bad peer headers with honest chain
winning; difficulty persistence with tampered-header drop on
load. New tests pass ten consecutive runs. Full suite: 456
tests.

Honest limits, stated plainly. Internal testing hardens tested
paths only. Nothing here counts as a security audit, and no
bulletproof claim stands. Difficulty mode stands opt-in until
launch parameters receive founder confirmation; legacy demos
keep fixed difficulty. Expected-value simulation assumes block
production at mean spacing and skips variance, propagation
delay, and clock skew across real machines.

Not proven:

- Tor plus Gamma together. No Gamma hardware takes part.
- Three real machines, real network scale, or a real
  56-day run.
- Retarget behaviour under live hashrate, real clock skew, or
  a patient timestamp-manipulating majority.
- Launch initial-bits calibration and emergency-drop policy.
  Founder decisions, recorded above.
- Dynamic stratum targets tracking required bits.
- Safety beyond tested paths. Internal tests cover
  listed cases only.

Run the header and difficulty tests alone with:

```
python -m unittest tests.test_header_difficulty_v029 -v
```

## Fuzzing and resource hardening v030

Seeded property fuzzing plus resource-exhaustion bounds. Seed
20261229 drives every mutation stream, so a failure reproduces
from seed and iteration index. Operators: key deletion, type
swaps, huge and non-finite numbers, unicode and oversized
strings, nested structures, list truncation and duplication,
bit flips inside valid hex fields, and byte truncations and bit
flips of valid wire envelopes. Streams cover legacy transfers,
software registrations, attested registrations, UTXO
transactions, headers, full blocks through chain adoption, wire
decoding, peer message dispatch, mempool admission, stored-state
restore, and stratum and AxeOS submits and authorizes, 2,000
iterations per stream at full size. Invariants: no unhandled
exception, documented result shape, rejected input leaves tip,
balances, registry, UTXO hash, and mempool accounting unchanged,
accepted input conserves issuance exactly, honest input still
processes after each flood batch.

Baseline holes proven before the fix, each minimized into a
regression test. Legacy transfer validation raised on a
non-object transaction, a missing nonce, a non-hex sender key, a
huge integer amount, and an unhashable txid, and accepted a
signed transaction carrying a 3 MB junk field or a 1 MB
recipient. A payout record missing commons, carrying a string
commons, or carrying a list producer raised inside block
validation and chain adoption, and an extra payout key rode
inside an accepted block. Registration validation raised
OverflowError on a huge integer device rate. Wire decoding let
a duplicate type field read as two message types and accepted
NaN constants. Node dispatch raised on an unhashable handshake
node id, a non-object transaction, and a non-object payload.
Mempool admission raised on non-object transactions and
unhashable txids, reported success for a transaction evicted by
its own arrival (relay then amplified a transaction the pool
did not keep), ordered legacy eviction by absolute fee instead
of fee rate, and let free registrations fill the pool. Transport
read loops checked the line cap only after a newline arrived, so
bytes without a newline grew the buffer without bound and a
partial line could sit forever. Block and headers messages held
a full flood exemption, so duplicate block spam ran at line rate
with no ban. Orphan blocks capped by count only: 100 orphans at
the 2 MB block cap meant 200 MB of peer-controlled storage,
persisted to disk. Stratum and AxeOS handlers read lines with
no cap, no idle timeout, and no session cap, crashed on a JSON
array, accepted duplicate shares repeatedly, and appended one
diagnose record per submit forever. A banned connection could
resurrect as a fresh peer entry on later messages under the same
connection id. Fuzzing found two more during the fix round: an
unhashable sender inside mempool admission, and that banned-peer
resurrection.

Fixes, minimal per hole. Strict field sets and bounded types for
legacy transfers, payout records, blocks, and both registration
paths; magnitude checks before float conversion everywhere a
peer number lands; exact wire envelope with duplicate-key and
non-finite-constant rejection and a size cap before parsing;
handshake shape validation; mempool type guards, per-transaction
size cap, cached size accounting, fee-rate eviction for every
kind, honest admission results, age expiry, and a pooled
registration cap; transport buffer cap before any newline plus
a partial-line deadline from the first partial byte, idle empty
connections unaffected, socket count cap per listener; a sync
token bucket for block and headers traffic with a large burst
allowance for honest download; weighted getdata charging with
hash deduplication; per-peer orphan caps plus an orphan byte
cap; cached cumulative header work and legacy replay without
ancestor lists; stratum and AxeOS line caps, idle timeout,
session caps, per-session rate caps, malformed-line skipping,
duplicate-share rejection, and diagnose rotation; stored-state
size cap, recursion guard, shape-validated restore with live
caps re-applied to stored orphans and mempool entries.

Parameter status, stated plainly. Every new bound stands as a
proposal under the founder trust instruction, veto stands:
512 KB per pooled transaction, 100 pooled registrations, 72-hour
mempool age, 500 sync messages per second sustained with a
2,000 burst, 32 MB orphan block bytes, 25 orphans per peer,
60-second partial-line deadline, 128 sockets per transport,
64 KB stratum lines, 64 stratum sessions, 300-second stratum
idle timeout, 100 stratum messages per second per session,
10 MB diagnose rotation, 512 MB stored-state read cap. Peer
policy and local resource policy only. No issuance, payout, cap,
queue, bond, or registration rule changes. Strict field sets
close proven crash and bloat holes and change no honest
transaction, block, or registration shape.

Disk-growth accounting, stated honestly. Registration stays
free and permanent by design: bond, credited-work wait, and the
activation queue price activation, not registration. Pooled
registrations now cap, and template packing still takes
registrations first, so a miner template can carry many
registrations per block within the 2 MB block cap. A consensus
cap on registrations per block needs a founder decision and
does not land here. Side-branch blocks and headers stay stored
without a count cap, as in Bitcoin; cost per stored side block
is proof of work, trivial at legacy 8-bit difficulty and real
under difficulty mode. Full-chain replay per candidate block
stays prototype scale; snapshots stay deferred.

`tests/test_fuzz_resource_v030.py` adds forty-one tests.
Coverage: eight seeded fuzz streams with state and conservation
invariants, minimized crash and acceptance regressions,
no-newline flood disconnect, slow-loris deadline with idle
survival, mempool count and byte flood bounds with honest
high-fee-rate admission, self-eviction reporting, transaction
size cap, registration cap, age expiry, seen-set cap, sync
bucket burst and refill, duplicate block flood ban, getdata
charging and deduplication, orphan byte cap and per-peer gate,
stratum line cap and malformed lines, session cap, duplicate
share rejection, diagnose rotation, stored-state guards, header
work cache agreement. New tests pass ten consecutive runs.
Full suite: 497 tests.

Honest limits, stated plainly. Internal testing hardens tested
paths only. Nothing here counts as a security audit, and no
bulletproof claim stands. Fuzzing covers seeded mutations of
valid objects and valid envelopes, not grammar-aware generation
or coverage-guided search, and iteration counts stay bounded
for a fast suite.

Not proven:

- Tor plus Gamma together. No Gamma hardware takes part.
- Three real machines, real network scale, or a real
  56-day run.
- Behaviour under live hashrate, real clock skew, or a patient
  attacker rotating identities and addresses.
- Registration-per-block consensus cap and side-branch pruning
  policy. Founder decisions, recorded above.
- Safety beyond tested paths. Internal tests cover listed
  cases only.

Run the fuzz and resource tests alone with:

```
python -m unittest tests.test_fuzz_resource_v030 -v
```

## Encrypted guided state and live submit wiring v031

Design status: proposal under founder trust instruction.
Veto stands. Simulation only. Internal tests harden the
prototype. Nothing here counts as a security audit, and no
bulletproof claim stands. No consensus rule changes:
registration, payout, queue, cap, bond, and issuance rules
stay unchanged. Proposed 10 TH-days bar stays unenforced,
pending founder veto.

Guided state version 2 holds the identity seed encrypted
under a passphrase. Standard primitives only, from the
cryptography package: scrypt key derivation plus
ChaCha20-Poly1305 authenticated encryption. No homebrew
crypto. Random 16-byte salt and random 12-byte nonce per
record. Ciphertext binds to the identity public key through
associated data, so a swapped record or swapped public key
fails authentication. Format stands versioned in the record.

Parameter status, stated plainly. scrypt n=65536, r=8, p=1
and an 8-character passphrase minimum stand as proposals,
veto stands. Derivation uses 64 MB and measured about
0.49 seconds for encrypt plus decrypt on the test machine;
Pi-class hardware takes longer, on the order of seconds, and
no Pi measurement stands yet. Unlock happens once per
command; saves inside one process reuse the derived key with
a fresh nonce each time. Stored parameters honor bounds on
load, so a hostile state file cannot force unbounded
derivation work.

Passphrase enters through hidden prompts only. Passphrase
never persists, prints, or logs. Wrong passphrase fails
cleanly: no partial state, no state-file change, no backup
fallback. Tampered ciphertext, salt, or nonce fails the same
way. A torn main file still recovers the encrypted last-good
backup. Paper recovery words restore the identical identity
and re-encrypt under a new passphrase. Forgotten passphrase
plus paper words recovers. Forgotten passphrase plus lost
paper means no recovery. No reset path exists.

Legacy version 1 plaintext state migrates only through an
explicit passphrase load. Migration prints a warning, rewrites
main and backup files encrypted, and leaves no plaintext seed
in either file. Old copies, synced folders, or backups outside
those two files can still hold the plaintext seed; deletion of
old copies stays a manual step. Node wallet key storage in
node state stays the plaintext prototype pattern, unchanged
here. Guided seed encryption covers the guided state file
only.

Live wiring: submit command queues the signed registration in
a local file-drop inbox directory. A running node started
with --submit-inbox polls the directory each second and
submits each drop through Node.submit_registration, the same
validate, pool, and relay path as any peer transaction, then
writes a receipt and moves the drop aside. Transport is a
shared local directory only. No socket, RPC, or remote submit
path exists. Same-machine wiring only.

Pending intent saves before the drop. Node down leaves the
drop queued with plain pending and retry status; retry
re-drops the identical transaction only and loses nothing.
Kill mid-submit resumes from saved intent or unread receipt
without a second registration. Double submission after
registration rejects. A duplicate drop rejects at the node as
a duplicate and pools nothing twice. Inbox rejection keeps
the plain reason in guided state with retry open. Malformed
drops reject with a receipt and never crash the polling pass.

Commands:

```
python run_node.py --port 18001 --mine --activation --submit-inbox submit-inbox
python guided_join.py create --state guided-join-state.json --device-th 1.2
python guided_join.py confirm --state guided-join-state.json
python guided_join.py submit --state guided-join-state.json --inbox submit-inbox
python guided_join.py status --state guided-join-state.json --node-state node-state.json
```

Leakage audits in tests: seed, private key, passphrase, and
recovery words stay absent from state file ciphertext and
backup, registration transaction, inbox drops, receipts, node
logs, status lines, and error messages. Recovery words print
only during the backup step, unchanged from v027.

`tests/test_encrypted_join_v031.py` adds twenty-two tests.
New tests failed on v030 code with the vault and inbox modules
missing, and pass after implementation, ten consecutive runs.
End-to-end simulation: guided registration queues in the
inbox, a non-mining node pools and relays the transaction, a
mining peer confirms the registration, compressed activation
completes, and plain status bond, work, activation height,
spendable, and locked numbers match chain records exactly.
Full suite: 519 tests.

Not proven:

- Tor plus Gamma together. No Gamma hardware takes part.
- Three real machines, real network scale, or a real
  56-day run.
- Pi-class unlock timing. Desktop timing stands measured;
  Pi timing stands estimated only.
- Remote or network submit wiring. Inbox transport is a
  shared local directory on one machine.
- Passphrase usability with real people, or recovery-word
  encoding compatibility. Encoding stays a labelled
  prototype encoding, not BIP39-compatible.
- Node wallet key encryption. Node state key storage stays
  plaintext prototype pattern.
- Safety beyond tested paths. Internal tests cover listed
  cases only.

Run the encrypted join tests alone with:

```
python -m unittest tests.test_encrypted_join_v031 -v
```

## Launch package and public testnet readiness v032

Design status: proposals under founder trust instruction.
Veto stands. Verdict first: not launch-ready. Public
testnet readiness stands incomplete. `LAUNCH_GATES.md`
holds the gate checklist with PASS, FAIL, and BLOCKED
states, evidence, and unblock paths. Internal testing
hardens tested paths only. Nothing here counts as a
security audit, and no bulletproof claim stands.

Seed list mechanism. First peer addresses ship in
`seeds.json`, a JSON list with format marker, network name,
generation time, seed entries, and an optional Ed25519
signature over every other field. Shipped list holds zero
addresses at v032. No real onion address ships in the
prototype tree. `seeds.example.json` shows placeholder
format on the .invalid domain, example-marked, and dial
loading refuses an example list. Operator-added seeds load
through `--user-seed-file` with priority over shipped
seeds. `--seed-mode merge` merges sources, `first-only`
drops shipped seeds behind an operator list, and `none`
loads nothing. Explicit `--peers` addresses keep direct
dial behaviour. Dial order rotates deterministically per
hour and per node address. `--require-signed-seeds` refuses
unsigned or badly signed lists; `--seed-signer-pub` pins a
trusted signer. Parsing bounds file size at 256 KB and seed
count at 256 per list. Malformed lists fail loudly.
Malformed entries reject with reasons and never crash
loading. Staleness marking flags lists older than 90 days;
stale marking warns and never blocks dialing. Seed
addresses enter the address book new table under a
per-source label, with no anchor privilege and no tried
status. Completed handshakes promote seed addresses into
tried, connected time ranks anchors, and anchors persist
across restarts, exactly like gossiped addresses.

Cold-start trust, plain statement. Seed addresses are a
trust point. A fresh node holds no anchors and no tried
history, so first addresses come from outside the network.
A poisoned list, or a list where every seed sits under
attacker control, eclipses a fresh node until one honest
address arrives through another channel. Multiple
independent operators, operator override, rotation,
signing, staleness marking, and anchor learning bound
damage. No mitigation removes the trust point. Signing
proves list origin under one signer key and moves trust to
signer key distribution; signing never proves seed
honesty.

Commons spending and exit/bond-release. Inspection finding:
commons outputs reject every spend, no vote transaction
exists, bond escrow stays locked, and no exit transaction
exists. Wiring either rule into consensus needs new
transaction types, replay validation, mempool rules,
template packing, UTXO lock transitions, and persistence
changes. That wiring stands as a founder decision blocking
launch. Proposal logic lands testnet-flagged in
`mutu_p2p/commons_exit_proposal.py`, disabled by default,
with zero consensus effect. Commons proposal: activated
system voting, one identity one vote, one-window vote
delay, 25 percent of window-start commons balance per
window cap, half quorum, majority of votes cast. Exit
proposal: two-window notice, bond release at exit effect
and never at notice, zero earnings forfeit, queue place
loss at notice, two-window cooldown, full-path rejoin with
fresh bond, full credited-work wait, and queue entry at
the back. Exit cannot dodge queue position or shorten
rejoin. Identity creation costs nothing, so exit rules
stop identity cycling faster than the standard path, while
bond, wait, and queue price fresh identities. Options
analysis stands in `LAUNCH_GATES.md`.

Verified status and explorer snapshot. Status output gains
full tip, waiting count in activation mode, and a live
UTXO hash at every height including genesis. Explorer
cards show waiting count beside activated count.
`mutu_p2p/snapshot.py` recomputes height, tip linkage,
issuance total, commons total, and registry addresses from
raw blocks, then cross-checks cached height, tip, issuance,
commons, registry, activated and waiting counts, escrow
total, UTXO count, UTXO hash, and conservation. Mismatch
raises loudly. Tests recompute headline numbers
independently and match chain records, status output, and
explorer rendering exactly, in legacy and activation
modes. Tampered cached commons, tampered issuance, and
tampered block payouts all fail loudly.

Repo sync manifest. `REPO_SYNC_MANIFEST.md` lists exact
proposed public push contents from the workspace:
prototype tree plus plain-English spec sheet, with
exclusions for versioned spec snapshots, old testnet tree,
zip archives, branding, website, simulation, design notes,
and runtime artifacts. Old testnet code in the public repo
still runs old rules; code and current plan mismatch
there, and the manifest records the mismatch note. No push
has run. Manifest approval stands as a founder decision.

`tests/test_launch_v032.py` adds twenty-six tests.
Coverage: seed parsing bounds and malformed failure,
example refusal, signing and tamper failure, merge
priority, operator override, rotation determinism and
spread, staleness, address-book entry without privilege,
anchor persistence across export and import, run-node seed
wiring and signed policy, commons delay, cap, quorum,
majority, and voter set, exit timing, zero forfeit, queue
dodge rejection, cooldown and full-path rejoin, verified
snapshot agreement across chain, status, and explorer,
activation waiting counts, genesis snapshot, malformed
state failure, launch gate and manifest document checks.
New tests pass ten consecutive runs. Full suite: 545
tests.

Not proven:

- Tor plus Gamma together. No Gamma hardware takes part.
- Three real machines, real network scale, or a real
  56-day run.
- Real seed addresses or independent seed operators.
  Shipped seed list holds zero addresses.
- Commons spending or exit consensus wiring. Proposal
  logic only; commons stays unspendable and bond stays
  locked in chain behaviour.
- Node wallet key encryption. Node state key storage stays
  plaintext prototype pattern.
- Public testnet soak, repo sync, or P16s node run.
- Safety beyond tested paths. Internal tests cover listed
  cases only.

Run the launch package tests alone with:

```
python -m unittest tests.test_launch_v032 -v
```

## Node wallet encryption v033

Design status: proposals under founder trust instruction.
Veto stands. Node wallet private key and element secret now
encrypt at rest inside node state version 2, under a
passphrase, scrypt plus ChaCha20-Poly1305 through the same
envelope as guided seed storage (v031). One implementation,
no homebrew crypto. Associated data binds ciphertext to the
wallet public key. Wallet public key stays plaintext for
locked operation.

Entry paths: `--encrypt-wallet` sets a passphrase through a
hidden prompt with confirmation, `--unlock-wallet` prompts at
startup, `--wallet-passphrase-env NAME` reads a named
environment variable. Passphrase never travels as a
command-line value, never persists, never logs, and never
enters status output. Encrypted state on an interactive
terminal prompts automatically. `--locked`, or no passphrase
source, starts locked: sync, relay, status, and mining to the
public producer address continue; spending, signing, and
registration creation wait for unlock. Producer payout
records carry no signature, so locked mining earns to the
same address. Locked saves carry the vault record verbatim
and never downgrade encrypted state to plaintext.

Migration: plaintext version 1 state plus a passphrase
rewrites main and backup encrypted. Backup receives the
encrypted payload first, then main replaces atomically, so a
crash mid-migration recovers old plaintext main or new
encrypted backup, never a torn file and never lost keys.
After successful migration no plaintext key material remains
in main or backup. Copies elsewhere on disk still need
manual deletion. Deterministic demo keys without a
passphrase keep the plaintext pattern, labelled at startup;
demo keys hold no value.

Wrong passphrase, tampered ciphertext, and swapped public
key fail cleanly with generic text, no partial unlock, and
chain state untouched. In-process unlock failures back off
with doubling delay after two free attempts, proposal under
founder trust instruction, veto stands. Backoff binds one
process only: a copied file answers to scrypt cost alone, so
passphrase strength carries the real defence. Paper recovery
words restore the identical wallet under a fresh passphrase;
the old passphrase opens nothing after restore.

`tests/test_wallet_encryption_v033.py` adds seventeen tests:
ciphertext-only state and backup, unlock roundtrip with chain
restore, wrong passphrase cleanliness, tamper and public-key
swap rejection, torn-main backup recovery, short passphrase
rejection, plaintext migration with main and backup scrub,
migration idempotence, both crash windows, locked mining and
status with spending refusal, locked save vault preservation,
paper restore under a fresh passphrase, invalid words,
unlock backoff, and passphrase-source rules. Full suite: 562
tests.

Not proven:

- Tor plus Gamma together, three real machines, real network
  scale, or a real 56-day run. No hardware takes part.
- Passphrase usability with real people, or Pi-class unlock
  timing under the default scrypt parameters.
- Protection of an unlocked running process. Key material
  sits in memory while unlocked; file encryption covers the
  state file at rest only.
- Recovery after passphrase loss plus paper loss. No reset
  path exists, by design.
- Recovery-word encoding compatibility. Encoding stays a
  labelled prototype encoding, not BIP39-compatible.
- Remote submit wiring. Guided-join inbox transport stays a
  shared local directory on one machine.
- Safety beyond tested paths. Internal tests cover listed
  cases only. Nothing here counts as a security audit.

Run the wallet encryption tests alone with:

```
python -m unittest tests.test_wallet_encryption_v033 -v
```

## Launch decisions coded v034

Founder decisions Dec 30, 2026, all ten, coded and tested.
628 tests pass. Internal testing only, not an audit, not
launch-ready. Hardware proofs, calibration, seed operator
recruiting, repo push, and public soak still stand open.
Gate evidence lives in `LAUNCH_GATES.md`.

- Difficulty default-on for all nodes. Retarget every 100
  blocks, plus or minus 2 bits clamp, median-time-past,
  most-work fork choice. Legacy fixed difficulty stands as
  explicit test/dev flag only (`--legacy-fixed-difficulty`).
  Stored mode flips hard-error at startup, never silent.
  Provisional launch initial bits: 49, from simulation of
  one Gamma near 1.2 TH/s. Prototype initial bits stay
  scaled at 8. Calibration against real Gamma hardware in
  Virginia sets launch bits from measurement.
- No emergency difficulty drop. Retarget only. Explicit
  rejection: a timestamp-triggered drop pays miners for
  waiting or future-dating. Bond plus 56-day activation
  gives population inertia, so the clamped retarget has
  time to work. Honest cost: a true hashrate collapse
  crawls until retarget intervals pass.
- Registration cap in consensus: 20 registrations per
  block. Over-cap blocks reject in validation and replay.
  Template packing takes at most 20, remainder stays
  pooled. Mempool pooled cap of 100 stands as relay policy.
- Side-branch pruning: old side-branch block bodies prune
  at a depth parameter proposal of 100 blocks behind the
  active tip, headers stay. Node storage policy, not
  consensus. Re-delivered pruned bodies restore for
  deep-reorg recovery, then prune again while still side
  and deep. Header store still grows with valid-work
  headers; header pruning stands as a separate decision.
- Seed operators: multiple independent operators, 5 to 7
  recruited at public testnet prep. Shipped list holds
  zero addresses, none invented. Override mode stands.
  Signing-skip at launch stands as a proposal.
- Commons locked at launch, voting later by voluntary
  fork. Commons outputs reject every spend in consensus.
  Proposal logic stays testnet-flagged, zero effect.
- Exit in consensus: signed notice, queue place lost at
  notice, two-window notice span, bond and escrow release
  at effect, zero earnings forfeit, registry removal,
  two-window cooldown, full-path rejoin. Replay, mempool,
  template, UTXO lock conversion, and persistence tested,
  including queue-dodge and bond-cycling attacks. Known
  limits: deferred-attestation identities with payout
  address apart from identity key cannot exit under the
  identity-match rule; guided-join rejoin nonce wiring
  stands open.
- 10 TH-days minimum work bar enforced. Qualification
  requires bond, work blocks, and at least 10 TH-days of
  credited work. Gamma scale passes with wide margin.
  Trickle work does not qualify on schedule.
- Repo sync approved after decisions coded.
  `REPO_SYNC_MANIFEST.md` refreshed to v034 exact
  inclusions and exclusions. No push has run. Founder
  pushes through Tor with a founder-approved commit
  message.
- Public testnet soak until gates pass, no fixed date.
  Soak checklist with labelled proposal thresholds lives
  in `LAUNCH_GATES.md`.

Run the v034 tests alone with:

```
python -m unittest tests.test_launch_decisions_v034 -v
```


## Quantum-resistant hybrid signatures v035

Founder direction Dec 30, 2026: build quantum-resistant
signatures next. Internal testing only, not an audit, not
launch-ready. No absolute resistance claim stands.

What a large quantum computer could break before: Ed25519
signature maths, through Shor's algorithm. Forged signatures
mean forged spends, registrations, and exits wherever a public
key stands exposed.

What stands now: every signature carries two independent
signatures and both must verify. Ed25519 (64 bytes) plus
ML-DSA-44 (FIPS 204, 2,420 bytes) through the maintained
`cryptography` package, version 47 or newer. No homebrew
cryptography. Breaking one scheme gains nothing while the
other holds. ML-DSA-44 over ML-DSA-65 stands as a proposal
under founder trust instruction, veto stands: category 2
security at the smallest standardized size. ML-DSA-65 would
add about 640 public-key bytes and 889 signature bytes per
signature for category 3. SLH-DSA (FIPS 205, hash-based)
stands as the conservative alternative; signatures run far
larger, so size cost rules it out as the default here.

Format changes, all versioned for planned migration:

- Public bundle v2: version byte, Ed25519 public key,
  ML-DSA-44 public key. 1,345 bytes, 2,690 hex chars.
- Signature bundle v2: version byte, both signatures.
  2,485 bytes, 4,970 hex chars. Signed bytes bind the public
  bundle hash and a domain string; ML-DSA also takes a
  context string. Swapped keys, mixed components, and
  cross-type replay reject.
- Address v2: `mutu2` plus the full 64-hex SHA-256
  commitment. The old address truncated the hash to 36 hex
  chars. Legacy format verifies nowhere in consensus.
  Launch has not happened and no dormant coins exist, so
  fresh identities use v2 from genesis and old testnet
  state does not carry over.
- Transfer, UTXO, registration, and exit transactions carry
  version 2. Version 1 shapes reject.
- One 32-byte master seed derives both keys through
  domain-separated hashing. Paper recovery words, the
  encrypted wallet vault, guided join, and deterministic
  demo seeds restore the identical hybrid identity from the
  same single secret. Locked-node behavior stands unchanged:
  sync, relay, status, and mining continue locked; spending
  and signing wait for unlock.
- ML-DSA signing is randomized. Rebuilt transactions share
  a txid and differ in signature bytes. Submit-inbox
  duplicate handling treats same-content re-drops as no-ops.

Measured cost, this machine, JSON hex encoding:

- Registration about 7,955 bytes. Twenty registrations,
  the per-block cap, total about 159 KB, under 8 percent
  of the 2 MB block cap.
- One-input UTXO transaction about 8,172 bytes. A 2 MB
  block holds roughly 257 such transactions.
- Sign about 0.50 ms, verify about 0.68 ms per hybrid
  signature here. A full block of 257 spends verifies in
  roughly 0.18 seconds here. Pi-class hardware runs slower;
  any Pi figure stands as an estimate, not a measurement,
  until hardware runs it. Block interval is 10 minutes, so
  verification headroom stands wide under any sane estimate.
- Wallet default fee rises to 20,000 units so a hybrid
  transaction clears the 1 unit/vB floor. That is 0.0002
  mutu. Fee floor rule stands unchanged.
- Stored wallet public material grows from 64 to 2,690 hex
  chars in state. Secret material stays 32 bytes.

SHA-256 proof-of-work stands unchanged. Grover's algorithm
gives a square-root speedup against hash search, not a
break. Difficulty retarget absorbs faster search, and the
credited-work cap, bond, 56-day wait, and queue bound any
quantum miner to the same capped-system rules. Changing the
hash would break stock Gamma plug-and-play for near-zero
gain.

Honest limits: ML-DSA library support stands young
(`cryptography` 47 floor), parameter choice stands as a
proposal, future cryptanalysis can weaken either scheme,
and versioned formats exist so migration stays planned.
Quantum resistance of signatures does not cover Tor,
network metadata, or a compromised machine.

Run the v035 tests alone with:

```
python -m unittest tests.test_hybrid_quantum_v035 -v
```


## Deferred from the design doc

- Real roots (test roots only).
- Revocation-by-fork mechanics for a compromised root.
- Activation readings review: bond escrow, work windows, and the
  queue are implemented as an opt-in prototype, with readings
  listed in the Activation section above, pending founder review.
  Attestation stays deferred scaffolding with no launch-path
  advantage.
- Compact blocks (full blocks only at this stage).
- Light clients (wallets query a trusted full node at first).
- Mainnet fee policy (UTXO fee rate floor is 1 unit/vB in v018;
  the legacy transfer path still uses flat 0.05).
- Peer handshake timeouts and stale peer reaping (a peer entry
  that never handshakes and never drops lingers until the ping
  loop or a restart clears it).
- Onion advertisement in version payloads (inbound Tor peers read
  as loopback addresses until then).
- Launch difficulty calibration against real Gamma hardware:
  provisional initial bits stand at 49 from simulation.
  Difficulty default-on and no-emergency-drop landed in
  v034; dynamic stratum targets tracking required bits
  still stand open. Stratum block-bits filter must track
  required bits after retargets by operator action.
- Live Gamma run against the controller (operator decision;
  launcher prepared, share_bits 40 with block_bits 44).
- Signed-share requirement for mainnet (the controller accepts
  unsigned submits; mainnet should require signed shares or a
  signed-share protocol).
- One-window settlement delay.
- Per-message timeouts beyond the v030 partial-line and
  stratum idle bounds (handshake completion deadline).
- State snapshots instead of full-chain replay.

## Troubleshooting

- Port in use: the node exits instead of starting on a taken port.
  Change `--port` to a free port and match it in the peer `--peers`
  value.
- Windows Firewall prompt for python.exe: allow on Private networks.
  Loopback needs no exception in principle, but a prompt can appear.
- Status file stale: check both windows are still open. A stopped
  node stops writing. Restart it; it resumes from the saved state
  file. Add `--fresh` for a clean chain instead of a resume.
- Saved state warning: a corrupt or torn state file recovers the
  last-good `.bak` backup with a warning, never a crash. Garbage
  in main and backup starts fresh with a warning. A chain portion that
  fails replay keeps wallet keys and element identity but resets
  chain and mempool to genesis. State files hold key material:
  never commit one, never share one.
- Status file locked: the writer retries 6 times at 0.5s, then warns
  once and stays silent until a write succeeds again. Close the
  program holding the status file open; the next write resumes.
  Stale `.tmp` files are harmless.
- Explorer page missing: check the generator window for an error,
  then rerun `run_explorer.bat`.
- Explorer shows STALE: the node stopped writing, or the status
  file is from an older run. Restart the node; the next write
  clears STALE.
- Node B stuck at height 0: check the `--peers` address matches node
  A host and port. Start order does not matter: B redials a
  configured peer every 5 seconds until stopped, and redials again
  after a drop.
- Inject never fires: B sends only after holding a balance. Wait for
  sync plus a few mined blocks, then check the B log for
  `injected tx`.
- Node not mining in a DAA run: the log shows `mining system not
  registered`. The system must register first. Check the status file
  registry count: 0 means no registration confirmed yet. A miner
  registers in its first block; a non-mining node registers after
  its first peer connection.
- System registered but not activated: with activation enabled, a
  registered system earns work only until bond plus 2 windows
  complete. Check the status file `activated` count and
  `escrow_total`. Below the queue threshold, qualification activates
  at the next block. At or above the threshold, activation waits for
  a window boundary and the queue cap.
- Activation mode changed: a state file from a legacy run loaded
  with `--activation`, or the reverse, resets the chain on load,
  with keys surviving. Use `--fresh` for a clean chain when
  switching modes, or keep the same mode across restarts.
- Difficulty mode: retargeting proof of work stands on by
  default at 600-second target spacing. `--difficulty`
  stands as a compatibility flag. `--legacy-fixed-difficulty`
  selects legacy fixed difficulty for test and demo pacing
  only. A difficulty state file resumes difficulty
  parameters on restart. Stored mode against a conflicting
  flag hard-errors with rerun guidance; mode flips never
  happen silently. Use `--fresh` for a clean chain when
  switching modes on purpose.
- Registration not confirming: the registration must reach a miner.
  A non-mining node broadcasts only after connecting. Check the log
  for `registration broadcast to peers`. If the miner never sees it,
  check the peer connection, then restart the non-mining node: it
  pools its own registration again at startup.
- Tor unavailable at start: Tor is not running, or SOCKS or
  control ports are closed. Start Tor with both ports enabled,
  then rerun. No loopback fallback exists by design.
- Control auth failure: the cookie file path is wrong, or Tor
  uses cookie auth without a `--tor-cookie-file` flag. Check
  the cookie path in the Tor data directory.
- Node B cannot reach node A: Tor circuits take time to build.
  Wait, then check the A onion address file holds a fresh
  address. A deleted key file means a new onion address.
