@echo off
cd /d %~dp0
start "mutu-p2p-act-a" powershell -NoExit -Command "python run_node.py --port 18001 --mine --mine-interval 5 --node-seed mutu-demo-node-a --status-file status-act-a.json --state-file state-act-a.json --daa --activation --device-th 1.2"
start "mutu-p2p-act-b" powershell -NoExit -Command "python run_node.py --port 18002 --peers 127.0.0.1:18001 --node-seed mutu-demo-node-b --inject-to-seed mutu-demo-node-a --inject-amount 1.0 --status-file status-act-b.json --state-file state-act-b.json --daa --activation --device-th 4.0"
echo Two activation nodes starting in separate windows.
echo Registry starts empty. Nodes register, earn work, escrow bond,
echo then activate after 2 windows. Distinct state files keep the
echo activation demo separate from the DAA demo state files.
echo Check status-act-a.json and status-act-b.json for matching
echo heights, registry counts, and activated counts.
