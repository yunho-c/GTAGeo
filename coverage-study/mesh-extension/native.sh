#!/bin/bash
# Run in the isolated G14W expansion directory.
set -eo pipefail
if [ ! -f deps/include/embree4/rtcore.h ]; then
  mkdir -p deps
  curl -fsSL --retry 2 https://github.com/RenderKit/embree/releases/download/v4.4.0/embree-4.4.0.x86_64.linux.tar.gz | tar -xzf - -C deps --wildcards --no-anchored 'include/embree4/*.h'
fi
libs=$(realpath ../GTAGeo_Expansion_20261211/venv/lib/python3.12/site-packages/embreex.libs)
g++ -Wall -Wextra -O3 -std=c++17 -ffp-contract=off -I deps/include -fPIC -shared first_hits.cpp "$libs"/libembree4-*.so.4 -Wl,--disable-new-dtags,-rpath,"$libs" -o first_hits.so.next
mv first_hits.so.next first_hits.so
