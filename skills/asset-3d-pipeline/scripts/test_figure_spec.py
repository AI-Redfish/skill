# /// script
# # 运行环境：Blender 内置 Python（blender -b --factory-startup -P 本文件）。
# # bpy/mathutils/bmesh 为 Blender 自带模块，不可 pip 安装；不要用 uv run 执行本文件。
# dependencies = []
# ///
"""Headless Blender regression for the reference-led figure path."""
import sys
from pathlib import Path
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import figure_spec as spec


def sample():
    return dict(subject='Forest courier', source='original', evidence=['round ears','short hair'],
                inferred=['rear seam'], features=dict(ears='round', crown='hair', hand='open',
                face='soft', badge='moon'), shape=dict(height_mm=280,head_scale=1.12,build=.9),
                colors=dict(skin='C88755',cloth='215C60',trim='985639',accent='FFBF45'))


class Blueprint(unittest.TestCase):
    def test_named_costume(self):
        # Given a known character, a generic badge must not pass as its signature.
        data = dict(sample(), subject='比克大魔王')
        with self.assertRaisesRegex(ValueError, 'king'):
            spec.validate(data)
        data = spec.king_spec()
        self.assertEqual(spec.validate(data)['features']['badge'], 'ma')
        self.assertFalse(spec.can_publish(data, {}))
        data['features']['crown'] = 'horns'
        with self.assertRaises(ValueError):
            spec.validate(data)

    def test_king_geometry(self):
        import figurine_kit as fk
        import finish
        # Given the restored king, verify scale, silhouette and front emblem placement.
        data = spec.king_spec()
        fk.run(lambda g: spec.build(g, data))
        parts = finish.objects('Model')
        self.assertTrue(finish.figure_checks(parts))
        meshes = [o for o in parts if o.type=='MESH']
        box,_ = finish.bounds(meshes)
        self.assertAlmostEqual((box[1,2]-box[0,2])*1000, data['shape']['height_mm'], places=3)
        self.assertEqual(sum(o.name.startswith('Feeler') for o in meshes),2)
        self.assertLessEqual(sum(len(o.data.loop_triangles) for o in meshes),50000)
        crest,_ = finish.bounds([o for o in meshes if o.name.startswith('Calligraphy')])
        self.assertLess(crest[1,1],0)
        self.assertGreater(crest[1,0]-crest[0,0],.07*(box[1,2]-box[0,2]))

    def test_text_only(self):
        data = sample()
        spec.validate(data)
        self.assertFalse(spec.can_publish(data, None))
        data['source'] = 'unverified'
        self.assertFalse(spec.can_publish(data, {}))

    def test_bad_fields(self):
        for group,key,value in [('shape','height_mm',False), ('shape','build',float('nan')),
                                ('colors','skin','red'), ('features','ears','bogus'), ('shape','typo',1)]:
            data = sample()
            data[group][key] = value
            with self.assertRaises(ValueError):
                spec.validate(data)
        for data in [{},dict(sample(),source='observed'),dict(sample(), evidence=[])]:
            with self.assertRaises(ValueError):
                spec.validate(data)

    def test_review(self):
        data = sample()
        record = spec.review_template(data)
        self.assertFalse(spec.can_publish(data,record))
        record['reviewer'] = 'human'
        record['notes'] = 'Matched both ears, hairstyle and raised palm against the brief.'
        record['checks'] = {k:True for k in record['checks']}
        self.assertTrue(spec.can_publish(data,record))
        data['colors']['skin'] = '112233'
        self.assertFalse(spec.can_publish(data,record))

    def test_image_binding(self):
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as tmp:
            stem = Path(tmp)/'view'
            with self.assertRaises(ValueError):
                spec.preview_digest(stem)
            for view in spec.VIEWS:
                Path(f'{stem}-{view}.png').write_bytes(b'example')
            before = spec.preview_digest(stem)
            Path(f'{stem}-face.png').write_bytes(b'changed')
            self.assertNotEqual(spec.preview_digest(stem),before)

    def test_observed_and_changed_generator(self):
        data = dict(sample(), source='observed', references=['front.png'])
        review = spec.review_template(data)
        review.update(reviewer='vision', notes='Compared front and side')
        review['checks'] = dict.fromkeys(review['checks'], True)
        self.assertTrue(spec.can_publish(data, review))
        review['generator_sha256'] = 'stale'
        self.assertFalse(spec.can_publish(data, review))

    def test_unverified_never_final(self):
        data = dict(sample(), source='unverified')
        review = spec.review_template(data)
        review.update(reviewer='vision',notes='Rendered successfully')
        review['checks'] = dict.fromkeys(review['checks'],True)
        self.assertFalse(spec.can_publish(data,review))

    def test_distinct_geometry(self):
        import bpy
        import finish
        import figurine_kit as fk
        for data in [sample(),dict(sample(),features=dict(ears='pointed',crown='horns',hand='fist',face='sharp',badge='star'),shape=dict(height_mm=380,head_scale=.94,build=1.06))]:
            fk.run(lambda group: spec.build(group,data))
            parts = finish.objects('Model')
            self.assertTrue(finish.figure_checks(parts))
            bounds,_ = finish.bounds(parts)
            self.assertAlmostEqual(float(bounds[0,2]),0,places=5)
            self.assertAlmostEqual(float(bounds[1,2])*1000,data['shape']['height_mm'],places=2)
            self.assertEqual(any(o.name.startswith('Hair') for o in parts),data['features']['crown']=='hair')
            self.assertLess(sum(len(o.data.loop_triangles) for o in parts if o.type=='MESH'),50000)


if __name__ == '__main__':
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(Blueprint)
    if not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful():
        raise RuntimeError('Blueprint tests failed')
