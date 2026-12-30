@echo off
cd /d %~dp0
rem Tor must already be running with SOCKS (default 127.0.0.1:9050)
rem and control (default 127.0.0.1:9051) ports enabled.
rem The stale address file is deleted so the wait below only ends
rem when node A writes a fresh address. Key files are never deleted:
rem a kept key file keeps the same onion address across restarts.
del onion-addr-a.txt 2>nul
start "mutu-p2p-a" powershell -NoExit -Command "python run_node.py --tor --port 18001 --mine --mine-interval 5 --node-seed mutu-demo-node-a --status-file status-a.json --state-file state-a.json --onion-key-file onion-key-a.txt --onion-address-file onion-addr-a.txt"
:waitaddr
if not exist onion-addr-a.txt (timeout /t 2 >nul & goto waitaddr)
set /p ONION_A=<onion-addr-a.txt
start "mutu-p2p-b" powershell -NoExit -Command "python run_node.py --tor --port 18002 --peers %ONION_A% --node-seed mutu-demo-node-b --inject-to-seed mutu-demo-node-a --inject-amount 1.0 --status-file status-b.json --state-file state-b.json --onion-key-file onion-key-b.txt"
echo Two Tor nodes starting in separate windows.
echo Node A mines over its onion service. Node B syncs over Tor and sends one demo transfer to node A.
echo Check status-a.json and status-b.json for matching heights.
