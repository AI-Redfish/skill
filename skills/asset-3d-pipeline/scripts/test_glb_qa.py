#!/usr/bin/env python3
# /// script
# dependencies = ["numpy>=1.26"]
# ///
"""Synthetic glTF node-transform regressions; run with uv run this_file.py."""
from __future__ import annotations

import struct
import unittest

import numpy as np

sys_path = __import__('sys').path
from pathlib import Path
sys_path.insert(0, str(Path(__file__).resolve().parent))
import glb_qa


def fixture(nodes):
    vertices = np.array([[0, 0, 0], [1, 0, 0], [0, 2, 3]], dtype='<f4').tobytes()
    indices = np.array([0, 1, 2], dtype='<u2').tobytes()
    blob = vertices + indices
    g = {
        'nodes': nodes,
        'scenes': [{'nodes': [0]}], 'scene': 0,
        'meshes': [{'primitives': [{'attributes': {'POSITION': 0}, 'indices': 1}]}],
        'bufferViews': [{'byteOffset': 0}, {'byteOffset': len(vertices)}],
        'accessors': [
            {'bufferView': 0, 'componentType': 5126, 'type': 'VEC3', 'count': 3},
            {'bufferView': 1, 'componentType': 5123, 'type': 'SCALAR', 'count': 3},
        ],
    }
    return g, blob


class NodeTransforms(unittest.TestCase):
    def test_parent_trs_child_quarter_turn_and_nonuniform_scale(self):
        # Parent scales then translates; child rotates local X to Y and scales Y by 3.
        nodes = [
            {'name': 'root', 'translation': [1, 0, 0], 'scale': [2, 1, 1], 'children': [1]},
            {'name': 'part', 'mesh': 0, 'translation': [0, 1, 0],
             'rotation': [0, 0, 2**-0.5, 2**-0.5], 'scale': [1, 3, 1]},
        ]
        parts = glb_qa.world_parts(*fixture(nodes))
        v = parts['part'][0]
        np.testing.assert_allclose(v.min(0), [-11000, 1000, 0], atol=1e-4)
        np.testing.assert_allclose(v.max(0), [1000, 2000, 3000], atol=1e-4)
        size = v.max(0)-v.min(0)
        np.testing.assert_allclose(size[[0, 2, 1]], [12000, 3000, 1000], atol=1e-4)

    def test_column_major_matrix_translation_rotation_scale(self):
        # Matrix: 90-degree Z rotation, X scale 2, translation (4,5,6).
        mat = [0, 2, 0, 0, -1, 0, 0, 0, 0, 0, 1, 0, 4, 5, 6, 1]
        parts = glb_qa.world_parts(*fixture([{'name': 'matrix-part', 'mesh': 0, 'matrix': mat}]))
        v = parts['matrix-part'][0]
        np.testing.assert_allclose(v.min(0), [2000, 5000, 6000], atol=1e-4)
        np.testing.assert_allclose(v.max(0), [4000, 7000, 9000], atol=1e-4)

    def test_matrix_trs_mix_is_rejected(self):
        with self.assertRaisesRegex(ValueError, 'mixes matrix and TRS'):
            glb_qa.world_parts(*fixture([{'name': 'bad', 'mesh': 0, 'matrix': list(np.eye(4).T.flat),
                                         'translation': [0, 0, 0]}]))


if __name__ == '__main__':
    unittest.main(verbosity=2)
