#!/bin/sh
# Prepares the folders a run writes, then runs the command as the app user (DEC-287).
#
# The folders are mounted from the host; on a clean clone Docker creates them
# owned by root, where the non-root agent could not write. As root, this
# script creates them and gives them to the app user; the agent and the code
# it generates never run as root (DEC-276).
set -e

if [ "$(id -u)" = "0" ]; then
    for folder in docs/cost_reports docs/run_logs workspace_coder workspace_coder_history \
                  workspace_qa .llm_cache; do
        mkdir -p "/app/$folder"
        chown app:app "/app/$folder"
    done
    # setpriv keeps root's HOME; the embedding model was cached under app's at build.
    export HOME=/home/app
    exec setpriv --reuid=app --regid=app --init-groups "$@"
fi
exec "$@"
