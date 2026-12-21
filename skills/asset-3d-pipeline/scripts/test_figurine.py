# /// script
# # 运行环境：Blender 内置 Python（blender -b --factory-startup -P 本文件）。
# # bpy/mathutils/bmesh 为 Blender 自带模块，不可 pip 安装；不要用 uv run 执行本文件。
# dependencies = []
# ///
"""Run with blender -b --factory-startup --disable-autoexec --python-exit-code 1 -P this_file."""
from pathlib import Path
import sys
import unittest
import bpy

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import figurine_kit as fk
import finish


class Geometry(unittest.TestCase):
    def setUp(self):
        fk.run(lambda group: None)
        self.g = bpy.data.collections['Model']
        self.mat = fk.material('jade', '74B345')

    def limb(self, end=(40, 0, 200)):
        return fk.capsule_limb(self.g, 'Arm', self.mat, (40, 0, 260), end, 15, 9)

    def validate(self):
        return finish.figure_checks(finish.objects('Model'))

    def test_units_and_surface(self):
        # Given endpoints in mm, when built, then a single closed mesh spans them in metres.
        obj = self.limb()
        self.assertEqual(len(self.g.objects), 1)
        box, _ = finish.bounds([obj])
        self.assertAlmostEqual(box[0, 2], .200, places=6)
        self.assertAlmostEqual(box[1, 2], .260, places=6)
        self.assertAlmostEqual(box[0, 0], .025, places=6)
        self.assertTrue(self.validate())

    def test_helper_argument_order(self):
        # Given swapped material/path arguments, fail at the helper boundary.
        with self.assertRaisesRegex(TypeError, 'argument order'):
            fk.sweep(self.g, 'bad', [(0,0,0,1),(0,0,10,1)], self.mat)
        with self.assertRaisesRegex(TypeError, 'argument order'):
            fk.loft(self.g, 'bad', [(0,0,0,1,1),(10,0,0,1,1)], self.mat)
        self.assertFalse(len(self.g.objects))

    def test_invalid(self):
        for end in [(40, 0, 260), (float('nan'), 0, 1)]:
            with self.assertRaises(ValueError):
                self.limb(end)
        with self.assertRaises(ValueError):
            fk.sweep(self.g, 'bad', self.mat, [])
        with self.assertRaises(ValueError):
            fk.loft(self.g, 'bad', self.mat, [(0,0,0,1,1),(1,0,0,-1,2)])
        self.assertFalse(len(self.g.objects))

    def test_legacy_slices(self):
        # Given the old stack (also at 1/1000 scale), publication must fail.
        for i in range(7):
            fk.ellipsoid(self.g, f'Thigh-L-{i}', self.mat, (0,0,100+10*i), (20,20,5.2))
        with self.assertRaisesRegex(ValueError, 'slices'):
            self.validate()
        for o in self.g.objects:
            o.location *= .001
        with self.assertRaisesRegex(ValueError, 'slices'):
            self.validate()

    def test_attachment(self):
        arm = self.limb((60, 0, 210))
        hand = fk.ellipsoid(self.g, 'Hand', self.mat, (60,0,207), (10,10,10))
        fk.contacts(self.g, [(arm, hand)])
        self.assertTrue(self.validate())
        hand.location.x += .080
        with self.assertRaisesRegex(ValueError, 'gap'):
            self.validate()
        self.g.objects.unlink(hand)
        with self.assertRaisesRegex(ValueError, 'missing'):
            self.validate()

    def test_accordion(self):
        fk.sweep(self.g, 'Leg', self.mat, [(10,0,i*10,12 if i%2 else 3) for i in range(9)])
        with self.assertRaisesRegex(ValueError, 'accordion'):
            self.validate()

    def test_product_unaffected(self):
        for i in range(7):
            fk.ellipsoid(self.g, f'Bolt-{i}', self.mat, (0,0,10*i), (4,4,4))
        self.assertFalse(self.validate())


if __name__ == '__main__':
    result = unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(Geometry))
    if not result.wasSuccessful():
        raise RuntimeError('Figurine regression failed')
