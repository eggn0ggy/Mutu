@echo off
cd /d %~dp0
start "mutu-p2p-daa-a" powershell -NoExit -Command "python run_node.py --port 18001 --mine --mine-interval 5 --node-seed mutu-demo-node-a --status-file status-a.json --state-file state-a.json --daa --device-th 1.2"
start "mutu-p2p-daa-b" powershell -NoExit -Command "python run_node.py --port 18002 --peers 127.0.0.1:18001 --node-seed mutu-demo-node-b --inject-to-seed mutu-demo-node-a --inject-amount 1.0 --status-file status-b.json --state-file state-b.json --daa --device-th 4.0"
echo Two DAA nodes starting in separate windows.
echo Registry starts empty. Node A registers in its first block, node B
echo registers after connecting, then both earn work and dividend.
echo Check status-a.json and status-b.json for matching heights and
echo registry counts.
