# SPDX-License-Identifier: GPL-3.0-or-later
"""Read intact interleaved attributes from --rich surveys."""
if not __package__:
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from static_geometry.streams import Survey, normalize, angle, TYPES
