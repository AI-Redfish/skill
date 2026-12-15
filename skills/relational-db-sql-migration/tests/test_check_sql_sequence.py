import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts.check_sql_sequence import API, CheckError, config, parse_file, summarize


class SequenceCheckTests(unittest.TestCase):
    def test_parse_scopes_iteration_and_derives_database_from_path(self):
        path = 'mysql/basic_platform_ops/V2026.11.17.16.12.06_6.0.9.2.7__basic_platform_ops_create.sql'
        item = parse_file(path, '6.0.9.2')
        self.assertEqual(item['sequence'], 7)
        self.assertEqual(item['database'], 'basic_platform_ops')
        self.assertIsNone(parse_file(path, '6.0.9.3'))
        self.assertIsNone(parse_file('mysql/basic_platform_mgr/x', '6.0.9.2'))

    def test_filename_database_must_match_directory(self):
        mismatched = 'mysql/basic_platform_mgr/V2026.11.17.16.12.06_6.0.9.2.7__basic_platform_ops_create.sql'
        with self.assertRaises(CheckError):
            parse_file(mismatched, '6.0.9.2')

    def test_malformed_matching_filename_fails_closed(self):
        with self.assertRaises(CheckError):
            parse_file('mysql/basic_platform_ops/Vbad_6.0.9.2.8__basic_platform_ops_create.sql',
                       '6.0.9.2')

    def test_inventory_includes_unmerged_mr_and_detects_collision(self):
        paths = 'mysql/basic_platform_ops/V2026.11.17.16.12.06_6.0.9.2.7__basic_platform_ops_create.sql'
        data = summarize({'local': [], 'target': [], 'mr!1': [paths], 'mr!2': [paths]}, '6.0.9.2')
        self.assertEqual(data['next_sequence'], 8)
        self.assertEqual(data['conflicts'][0]['sequence'], 7)

    def test_next_sequence_is_global_across_directories(self):
        # Reproduces the mgr/ops defect: both db directories allocated .28~.30 independently.
        mgr = ['kingbase/basic_platform_mgr/V2026.12.07.16.40.17_6.0.10.1.%d__basic_platform_mgr_menu.sql' % n
               for n in (28, 29, 30)]
        ops = ['kingbase/basic_platform_ops/V2026.12.07.16.40.17_6.0.10.1.%d__basic_platform_ops_menu.sql' % n
               for n in (28, 29, 30)]
        data = summarize({'local': mgr + ops, 'target': [], 'mr!1': []}, '6.0.10.1')
        self.assertEqual(data['next_sequence'], 31)  # global max + 1, not per-directory 31
        self.assertEqual(data['conflicts'], [])  # merged legacy dupes stay advisory, not hard conflicts
        dupes = {d['sequence']: d for d in data['cross_directory_dupes']}
        self.assertEqual(sorted(dupes), [28, 29, 30])
        self.assertEqual(len(dupes[28]['locations']), 2)

    def test_engine_mirror_shares_sequence_without_dupe(self):
        name = 'V2026.11.17.16.12.06_6.0.9.2.7__basic_platform_ops_create.sql'
        data = summarize({'local': ['mysql/basic_platform_ops/' + name, 'kingbase/basic_platform_ops/' + name]},
                         '6.0.9.2')
        self.assertEqual(data['next_sequence'], 8)
        self.assertEqual(data['conflicts'], [])
        self.assertEqual(data['cross_directory_dupes'], [])
        self.assertEqual(data['directory_maxima']['mysql/basic_platform_ops'], 7)

    def test_new_files_across_directories_take_consecutive_numbers(self):
        batch = ['kingbase/basic_platform_mgr/V2026.12.07.16.40.17_6.0.10.1.31__basic_platform_mgr_menu.sql',
                 'kingbase/basic_platform_ops/V2026.12.07.16.40.17_6.0.10.1.32__basic_platform_ops_menu.sql']
        data = summarize({'local': batch}, '6.0.10.1')
        self.assertEqual(data['next_sequence'], 33)
        self.assertEqual(data['conflicts'], [])
        self.assertEqual(data['cross_directory_dupes'], [])
        self.assertEqual(data['directory_maxima'],
                         {'kingbase/basic_platform_mgr': 31, 'kingbase/basic_platform_ops': 32})

    def test_env_does_not_override_process_environment(self):
        with tempfile.TemporaryDirectory() as td:
            env = Path(td) / '.agents' / '.env'
            env.parent.mkdir()
            env.write_text('GITLAB_TOKEN="from-file"\n', encoding='utf-8')
            with patch.dict(os.environ, {'GITLAB_TOKEN': 'from-process'}):
                self.assertEqual(config(td)['GITLAB_TOKEN'], 'from-process')

    def test_http_requires_explicit_opt_in(self):
        with self.assertRaises(CheckError):
            API('http://gitlab.example', 'token')
        self.assertIsNotNone(API('http://gitlab.example', 'token', allow_http=True))


if __name__ == '__main__':
    unittest.main()
