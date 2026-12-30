@echo off
cd /d %~dp0
start "mutu-p2p-a" powershell -NoExit -Command "python run_node.py --port 18001 --mine --mine-interval 5 --node-seed mutu-demo-node-a --status-file status-a.json --state-file state-a.json"
start "mutu-p2p-b" powershell -NoExit -Command "python run_node.py --port 18002 --peers 127.0.0.1:18001 --node-seed mutu-demo-node-b --inject-to-seed mutu-demo-node-a --inject-amount 1.0 --status-file status-b.json --state-file state-b.json"
echo Two nodes starting in separate windows.
echo Node A mines. Node B syncs and sends one demo transfer to node A.
echo Check status-a.json and status-b.json for matching heights.
