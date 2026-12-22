import unittest
from unittest.mock import patch
from assistant import explain,gpt_explain

class AssistantTests(unittest.TestCase):
    def test_empty(self):
        r=explain({})
        self.assertEqual(r["decision"],"WAIT")
        self.assertIsNone(r["probability"])
        self.assertFalse(r["execution_authority"])
    def test_candidate_not_authority(self):
        r=explain({"decision":"BUY","probability":.99,"candidate":{"side":"BUY"}})
        self.assertEqual(r["decision"],"WAIT")
        self.assertIsNone(r["probability"])
        self.assertEqual(r["candidate"]["side"],"BUY")
    def test_no_key(self):
        with patch.dict("os.environ",{},clear=True):
            r=gpt_explain({},"example")
        self.assertEqual(r["commentary_status"],"not configured")
        self.assertIsNone(r["commentary"])
