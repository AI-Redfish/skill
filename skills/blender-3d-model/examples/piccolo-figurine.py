"""Legacy Blender example entry point. Geometry lives in figure_spec.py."""
import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import figure_spec
import figurine_kit as fk


def build(group):
    figure_spec.build(group, {
        "subject": "Jade guardian",
        "source": "original",
        "evidence": [
            "gold horns and pointed ears",
            "star badge, closed fists"
        ],
        "inferred": [
            "back seam"
        ],
        "features": {
            "ears": "pointed",
            "crown": "horns",
            "hand": "fist",
            "face": "sharp",
            "badge": "star"
        },
        "shape": {
            "height_mm": 352,
            "head_scale": 1,
            "build": 1
        },
        "colors": {
            "skin": "65B865",
            "cloth": "393965",
            "trim": "288998",
            "accent": "F7AC49"
        }
    })


if __name__ == '__main__':
    fk.run(build)
