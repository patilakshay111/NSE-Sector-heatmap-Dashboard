#!/bin/sh
# Single-service launcher: flow terminal (Node) + NSE dashboard (Python).
# The dashboard proxies the terminal same-origin (/app/*), so browsers only
# ever talk to $PORT. If either process dies, the container exits and the
# host restarts it fresh.

# The terminal always listens on 4600 *inside* the container; $PORT belongs
# to the dashboard (Render assigns it). LOCK_SETTINGS comes from the env.
PORT=4600 node flow/src/index.js &
NODE_PID=$!

python run.py &
PY_PID=$!

trap 'kill $NODE_PID $PY_PID 2>/dev/null' TERM INT
while kill -0 $NODE_PID 2>/dev/null && kill -0 $PY_PID 2>/dev/null; do
  sleep 5
done
kill $NODE_PID $PY_PID 2>/dev/null
exit 1
