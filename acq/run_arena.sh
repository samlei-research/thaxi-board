#!/bin/bash
# Wrapper to run arena_bridge with the correct environment
export LD_LIBRARY_PATH=/opt/ArenaSDK_Linux_x64/lib64:/opt/ArenaSDK_Linux_x64/Metavision/lib:/opt/ArenaSDK_Linux_x64/GenICam/library/lib/Linux64_x64
export GENICAM_GENTL64_PATH=/opt/ArenaSDK_Linux_x64/lib64
exec /opt/ArenaSDK_Linux_x64/OutputDirectory/Linux/Miniconda3/envs/lucid_env/bin/python "$(dirname "$0")/arena_bridge.py" "$@"
