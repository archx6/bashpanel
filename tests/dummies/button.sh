#!/bin/bash
case "$1" in
    on|off) echo "Mode $1" ;;
    *) exit 1 ;;
esac
