# SPDX-License-Identifier: GPL-3.0-or-later
"""Bake four-layer previews to a separate UV set. Preserve source UVs for tangent space."""
if not __package__:
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from static_geometry.terrain import linear, srgb, four_weights, lookup, channels, bake
