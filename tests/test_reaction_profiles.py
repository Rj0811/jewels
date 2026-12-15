import unittest
from dataclasses import asdict
from ict_smc_system.reaction_profiles import STRICT, PROFILES

class ReactionProfileTests(unittest.TestCase):
    def test_one_factor_profiles(self):
        baseline = asdict(STRICT)
        for name, profile in PROFILES.items():
            with self.subTest(name=name):
                changes = sum(v != baseline[k] for k, v in asdict(profile).items())
                self.assertEqual(changes, 0 if name == "strict" else 1)
