@echo off
cd /d %~dp0
start "mutu-p2p-strat-a" powershell -NoExit -Command "python run_node.py --port 18001 --node-seed mutu-demo-node-a --status-file status-strat-a.json --state-file state-strat-a.json --daa --activation --device-th 1.2 --stratum --stratum-port 3333 --stratum-share-bits 4"
start "mutu-p2p-strat-b" powershell -NoExit -Command "python run_node.py --port 18002 --peers 127.0.0.1:18001 --node-seed mutu-demo-node-b --inject-to-seed mutu-demo-node-a --inject-amount 1.0 --status-file status-strat-b.json --state-file state-strat-b.json --daa --activation --device-th 4.0"
echo Two stratum nodes starting in separate windows.
echo Node A serves stratum jobs on port 3333. No software mining runs.
echo Run the scripted miner in a third window:
echo python mine_stratum.py --node-seed mutu-demo-node-a --port 3333
echo Distinct state files keep the stratum demo separate from the
echo DAA and activation demo state files.
echo Check status-strat-a.json and status-strat-b.json for matching
echo heights, registry counts, activated counts, and stratum counts.
