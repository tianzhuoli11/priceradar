#!/bin/bash
# PriceRadar 补丁：在「访达」中双击运行。
DIR="$(cd "$(dirname "$0")" && pwd -P)" || exit 1
exec /bin/bash "$DIR/payload/update.sh"
