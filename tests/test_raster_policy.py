import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import render_recipe as rr  # noqa: E402


class RasterPolicyTests(unittest.TestCase):
    def policy(self, tags, mode="auto"):
        return rr.raster_policy_for({"tags": tags}, mode)

    def test_photo_tag_preserved(self):
        self.assertEqual(self.policy(["kind:photo"]), "preserve")

    def test_generated_tag_preserved(self):
        self.assertEqual(self.policy(["origin:generated"]), "preserve")

    def test_raster_preserve_tag_preserved(self):
        self.assertEqual(self.policy(["raster:preserve"]), "preserve")

    def test_plain_line_art_still_inverts(self):
        # 태그 없는 레거시 도판은 그대로 반전(골든 유지)
        self.assertEqual(self.policy(["kind:illustration"]), "invert")

    def test_explicit_invert_tag_wins_over_preserve_tags(self):
        self.assertEqual(self.policy(["kind:photo", "raster:invert"]), "invert")

    def test_explicit_preserve_tag_wins(self):
        self.assertEqual(self.policy(["kind:illustration", "raster:preserve"]), "preserve")

    def test_global_preserve_overrides_untagged(self):
        self.assertEqual(self.policy(["kind:illustration"], "preserve"), "preserve")

    def test_global_invert_overrides_photo(self):
        self.assertEqual(self.policy(["kind:photo"], "invert"), "invert")

    def test_invalid_policy_rejected(self):
        with self.assertRaises(SystemExit):
            self.policy([], "bogus")


if __name__ == "__main__":
    unittest.main()
