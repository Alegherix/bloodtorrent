#!/bin/bash
# Marks the display numbers below $1 as taken in the private /tmp, then runs the rest.
first=$1; shift
for ((n = 0; n < first; n++)); do printf '%10d\n' 1 >"/tmp/.X$n-lock"; done
exec "$@"
