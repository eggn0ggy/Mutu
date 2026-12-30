@echo off
cd /d %~dp0
echo Edit this file first: replace PC-HOTSPOT-IP with the PC hotspot IPv4
echo from ipconfig. The gateway address and the phone address are not
echo the PC address. The controller binds to the PC address only.
echo Node A serves stratum jobs on port 3333. No software mining runs.
echo Gamma pool settings: URL = PC hotspot IPv4, port 3333,
echo user = node A system address from the node A window, password x.
start "mutu-p2p-strat-gamma-a" powershell -NoExit -Command "python run_node.py --port 18001 --node-seed mutu-demo-node-a --status-file status-strat-gamma-a.json --state-file state-strat-gamma-a.json --daa --activation --device-th 1.2 --stratum --stratum-host PC-HOTSPOT-IP --stratum-port 3333 --stratum-share-bits 40 --stratum-block-bits 44"
start "mutu-p2p-strat-gamma-b" powershell -NoExit -Command "python run_node.py --port 18002 --peers 127.0.0.1:18001 --node-seed mutu-demo-node-b --inject-to-seed mutu-demo-node-a --inject-amount 1.0 --status-file status-strat-gamma-b.json --state-file state-strat-gamma-b.json --daa --activation --device-th 4.0"
echo Two stratum nodes starting in separate windows.
echo Distinct state files keep the Gamma demo separate from the
echo scripted-miner stratum demo state files.
echo Check status-strat-gamma-a.json and status-strat-gamma-b.json
echo for matching heights, registry counts, activated counts,
echo and stratum counts.
