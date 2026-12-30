@echo off
cd /d %~dp0
echo The PC hotspot IPv4 is set on the node A line below.
echo If the hotspot address changes, update that host field only.
echo The gateway address and the phone address are not
echo the PC address. The controller binds to the PC address only.
echo Node A serves Bitcoin-format AxeOS jobs on port 3333.
echo No software mining runs on node A. Node B mines by software
echo as a second peer, not as a Gamma.
echo Gamma pool settings: URL = PC hotspot IPv4, port 3333,
echo user = node A system address from the node A window, password x.
start "mutu-p2p-strat-axeos-a" powershell -NoExit -Command "python run_node.py --port 18001 --node-seed mutu-demo-node-a --status-file status-strat-axeos-a.json --state-file state-strat-axeos-a.json --daa --activation --device-th 1.2 --stratum --stratum-axeos --stratum-host 172.20.10.3 --stratum-port 3333 --stratum-share-bits 40 --stratum-block-bits 44 --stratum-diagnose-file axeos-diagnose.json"
start "mutu-p2p-strat-axeos-b" powershell -NoExit -Command "python run_node.py --port 18002 --peers 127.0.0.1:18001 --node-seed mutu-demo-node-b --inject-to-seed mutu-demo-node-a --inject-amount 1.0 --status-file status-strat-axeos-b.json --state-file state-strat-axeos-b.json --daa --activation --device-th 4.0"
echo Two AxeOS stratum nodes starting in separate windows.
echo Distinct state files keep the AxeOS demo separate from the
echo scripted-miner stratum demo and the Mutu-native Gamma demo.
echo Check status-strat-axeos-a.json and status-strat-axeos-b.json
echo for matching heights, registry counts, activated counts,
echo and stratum counts.
