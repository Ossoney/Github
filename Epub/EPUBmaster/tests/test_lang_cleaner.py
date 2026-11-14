import unittest
from pathlib import Path
from epub_modules.lang_cleaner import LangCleanerModule

class TestLangCleanerModule(unittest.TestCase):
    def setUp(self):
        self.cleaner = LangCleanerModule()
        self.lang_groups = {
            'CA': {'name': 'Catalán', 'files': [Path('f1.epub')]},
            'EN': {'name': 'Inglés', 'files': [Path('f2.epub'), Path('f3.epub')]},
            'GL': {'name': 'Gallego', 'files': [Path('f4.epub')]},
        }
        self.letter_map = {'A': 'CA', 'B': 'EN', 'C': 'GL'}

    def test_parse_single_letter(self):
        self.assertEqual(self.cleaner._parse_user_selection('a', self.letter_map, self.lang_groups), ['CA'])
        self.assertEqual(self.cleaner._parse_user_selection('B', self.letter_map, self.lang_groups), ['EN'])

    def test_parse_multiple_letters_comma_space(self):
        res1 = self.cleaner._parse_user_selection('a, b', self.letter_map, self.lang_groups)
        self.assertEqual(res1, ['CA', 'EN'])
        res2 = self.cleaner._parse_user_selection('B C', self.letter_map, self.lang_groups)
        self.assertEqual(res2, ['EN', 'GL'])

    def test_parse_concatenated_letters(self):
        res = self.cleaner._parse_user_selection('ab', self.letter_map, self.lang_groups)
        self.assertEqual(res, ['CA', 'EN'])
        res2 = self.cleaner._parse_user_selection('cba', self.letter_map, self.lang_groups)
        self.assertEqual(res2, ['GL', 'EN', 'CA'])

    def test_parse_numbers(self):
        res = self.cleaner._parse_user_selection('1', self.letter_map, self.lang_groups)
        self.assertEqual(res, ['CA'])
        res2 = self.cleaner._parse_user_selection('2, 3', self.letter_map, self.lang_groups)
        self.assertEqual(res2, ['EN', 'GL'])

    def test_parse_language_code(self):
        res = self.cleaner._parse_user_selection('en', self.letter_map, self.lang_groups)
        self.assertEqual(res, ['EN'])
        res2 = self.cleaner._parse_user_selection('[ca]', self.letter_map, self.lang_groups)
        self.assertEqual(res2, ['CA'])

    def test_parse_all(self):
        res = self.cleaner._parse_user_selection('t', self.letter_map, self.lang_groups)
        self.assertEqual(sorted(res), ['CA', 'EN', 'GL'])
        res2 = self.cleaner._parse_user_selection('all', self.letter_map, self.lang_groups)
        self.assertEqual(sorted(res2), ['CA', 'EN', 'GL'])

    def test_is_valid_tag(self):
        self.assertTrue(self.cleaner._is_valid_tag('EN'))
        self.assertTrue(self.cleaner._is_valid_tag('en'))
        self.assertTrue(self.cleaner._is_valid_tag('ca'))
        self.assertTrue(self.cleaner._is_valid_tag('GL'))
        # Roman numerals discarded
        self.assertFalse(self.cleaner._is_valid_tag('II'))
        self.assertFalse(self.cleaner._is_valid_tag('IV'))
        self.assertFalse(self.cleaner._is_valid_tag('IX'))
        # Common Spanish words discarded
        self.assertFalse(self.cleaner._is_valid_tag('NO'))

if __name__ == '__main__':
    unittest.main()
