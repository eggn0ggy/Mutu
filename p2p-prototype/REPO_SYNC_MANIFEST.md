# Repo sync manifest

Status date: Dec 30, 2026. Prototype version: v035.
v034 sync pushed Dec 30, 2026 as de65944 through Tor,
88 files. v035 hybrid quantum-resistant signatures coded
after that push. Founder pushes v035 through Tor with a
founder-approved commit message. Push contents below
stand as the exact proposed public tree additions and
updates from the workspace.

## Proposed inclusions

Workspace source root: `mutualist-coin/`. Repository paths
match workspace-relative paths listed here.

- `spec-sheet-plain-english.md` - plain-English spec sheet,
  current rules and proposal labels.
- `p2p-prototype/LAUNCH_GATES.md`
- `p2p-prototype/README.md`
- `p2p-prototype/REPO_SYNC_MANIFEST.md`
- `p2p-prototype/explorer.py`
- `p2p-prototype/guided_join.py`
- `p2p-prototype/mine_stratum.py`
- `p2p-prototype/run_node.py`
- `p2p-prototype/smoke_stratum.py`
- `p2p-prototype/submit_utxo_tx.py`
- `p2p-prototype/mutu_p2p/__init__.py`
- `p2p-prototype/mutu_p2p/activation.py`
- `p2p-prototype/mutu_p2p/axeos.py`
- `p2p-prototype/mutu_p2p/axeos_client.py`
- `p2p-prototype/mutu_p2p/block.py`
- `p2p-prototype/mutu_p2p/chain.py`
- `p2p-prototype/mutu_p2p/commons_exit_proposal.py`
- `p2p-prototype/mutu_p2p/daa.py`
- `p2p-prototype/mutu_p2p/difficulty.py`
- `p2p-prototype/mutu_p2p/exit_tx.py`
- `p2p-prototype/mutu_p2p/guided_join.py`
- `p2p-prototype/mutu_p2p/mempool.py`
- `p2p-prototype/mutu_p2p/messages.py`
- `p2p-prototype/mutu_p2p/node.py`
- `p2p-prototype/mutu_p2p/params.py`
- `p2p-prototype/mutu_p2p/peer.py`
- `p2p-prototype/mutu_p2p/persist.py`
- `p2p-prototype/mutu_p2p/registration.py`
- `p2p-prototype/mutu_p2p/seed_list.py`
- `p2p-prototype/mutu_p2p/seed_vault.py`
- `p2p-prototype/mutu_p2p/signing.py`
- `p2p-prototype/mutu_p2p/snapshot.py`
- `p2p-prototype/mutu_p2p/stratum.py`
- `p2p-prototype/mutu_p2p/stratum_client.py`
- `p2p-prototype/mutu_p2p/submit_inbox.py`
- `p2p-prototype/mutu_p2p/tor.py`
- `p2p-prototype/mutu_p2p/transport.py`
- `p2p-prototype/mutu_p2p/utxo.py`
- `p2p-prototype/mutu_p2p/validation.py`
- `p2p-prototype/mutu_p2p/wallet_vault.py`
- `p2p-prototype/run_explorer.bat`
- `p2p-prototype/run_two_nodes.bat`
- `p2p-prototype/run_two_nodes_activation.bat`
- `p2p-prototype/run_two_nodes_daa.bat`
- `p2p-prototype/run_two_nodes_stratum.bat`
- `p2p-prototype/run_two_nodes_stratum_gamma.bat`
- `p2p-prototype/run_two_nodes_stratum_gamma_axeos.bat`
- `p2p-prototype/run_two_nodes_tor.bat`
- `p2p-prototype/seeds.example.json`
- `p2p-prototype/seeds.json`
- `p2p-prototype/tests/__init__.py`
- `p2p-prototype/tests/helpers.py`
- `p2p-prototype/tests/test_activation.py`
- `p2p-prototype/tests/test_activation_queue_v023.py`
- `p2p-prototype/tests/test_attack_v026.py`
- `p2p-prototype/tests/test_attestation_deferred_v024.py`
- `p2p-prototype/tests/test_axeos.py`
- `p2p-prototype/tests/test_axeos_v011.py`
- `p2p-prototype/tests/test_axeos_v012.py`
- `p2p-prototype/tests/test_axeos_v013.py`
- `p2p-prototype/tests/test_block.py`
- `p2p-prototype/tests/test_chain.py`
- `p2p-prototype/tests/test_churn_v022.py`
- `p2p-prototype/tests/test_daa.py`
- `p2p-prototype/tests/test_eclipse_v028.py`
- `p2p-prototype/tests/test_encrypted_join_v031.py`
- `p2p-prototype/tests/test_explorer.py`
- `p2p-prototype/tests/test_explorer_v015.py`
- `p2p-prototype/tests/test_explorer_v016.py`
- `p2p-prototype/tests/test_explorer_v017.py`
- `p2p-prototype/tests/test_fuzz_resource_v030.py`
- `p2p-prototype/tests/test_guided_join_v027.py`
- `p2p-prototype/tests/test_header_difficulty_v029.py`
- `p2p-prototype/tests/test_hybrid_quantum_v035.py`
- `p2p-prototype/tests/test_launch_decisions_v034.py`
- `p2p-prototype/tests/test_launch_v032.py`
- `p2p-prototype/tests/test_mempool.py`
- `p2p-prototype/tests/test_messages.py`
- `p2p-prototype/tests/test_node_sync.py`
- `p2p-prototype/tests/test_peer_v014.py`
- `p2p-prototype/tests/test_persist.py`
- `p2p-prototype/tests/test_software_registration_v025.py`
- `p2p-prototype/tests/test_status_writer.py`
- `p2p-prototype/tests/test_stratum.py`
- `p2p-prototype/tests/test_tor.py`
- `p2p-prototype/tests/test_utxo_peer_v019.py`
- `p2p-prototype/tests/test_utxo_v018.py`
- `p2p-prototype/tests/test_validation.py`
- `p2p-prototype/tests/test_wallet_encryption_v033.py`

File count in proposed inclusion list: 88 prototype
files plus the spec sheet. Count includes
`p2p-prototype/REPO_SYNC_MANIFEST.md` itself and
`p2p-prototype/LAUNCH_GATES.md`.

Seed files ship empty and placeholder-only:
`p2p-prototype/seeds.json` holds zero addresses, and
`p2p-prototype/seeds.example.json` holds example-marked
placeholder addresses on the .invalid domain. No real onion
address appears in the proposed push. Seed operators
stand unrecruited; real seed addresses land only from
recruited independent operators, never invented.

## Exclusions

- Versioned spec snapshots stay out of the proposed push:
  `spec-v0.2.md`, `spec-v0.3.md`, `spec-v0.4.md`,
  `spec-v0.5.md`, `spec-v0.5.2.md`, `spec-v0.6-proposal.md`,
  `spec-changelog-v0.6.md`. Snapshots stay as-adopted in the
  workspace and never rewrite. Folded payouts and Dec 30,
  2026 launch decisions supersede snapshot language;
  public push carries current rules through the spec
  sheet and prototype README instead.
- Old testnet tree stays out: `testnet/` in full. Old
  testnet code in the public repo still runs old rules.
  Code and current plan mismatch there. Proposed push adds
  prototype code beside old testnet code and changes no old
  testnet file. Mismatch note belongs in push description
  and public README until a separate decision retires or
  replaces old testnet code.
- Zip archives stay out: every `*.zip` in the workspace,
  including prototype, testnet, website, branding, and repo
  archives. Zips remain internal transport only.
- Branding, website, and simulation trees stay out:
  `branding/`, `website/`, `simulation/`, `repo-readme/`,
  `repo-voice/`.
- Workspace design notes stay out pending separate review:
  `GUIDE.md`, `README.md` at workspace root, `docs/`,
  `proof-plan-steps-1-2-folded-work-sybil.md`,
  `gamma-day-oct29.md`, `rig_search_results.json`,
  `START_SITE.bat`, `stratum_bridge_v058.py`.
- Runtime artifacts stay out, wherever found: `__pycache__/`
  directories, `*.pyc` files, node state files
  (`state*.json`, `node-state.json`, guided-join state),
  status files (`status*.json`), `explorer.html`, onion key
  files, onion address files, AxeOS diagnose files, submit
  inbox drops and receipts, wallet or identity key material
  in any form.
- Real names stay out of every pushed file. Attribution
  defers to eggnoggy where attribution stands needed.
  Technical files keep impersonal voice. Name and pronoun
  greps run against the exact inclusion list before any
  push, with results recorded in push description.

## Pre-push checks

1. Grep inclusion list for real names and second-person or
   first-person pronouns in technical files.
2. Confirm zero runtime artifacts in inclusion list.
3. Confirm seed files hold zero real addresses.
4. Run full prototype test suite from a fresh extract.
5. Confirm AxeOS launcher rule fields stand intact.
6. Founder push through Tor and founder-approved commit
   message remain for v035. Dependency note for node
   operators: `cryptography` version 47 or newer stands
   required for ML-DSA support.
