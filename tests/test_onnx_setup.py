import unittest

from dotinventory.onnxruntime_setup import session_options


class SessionOptionsTests(unittest.TestCase):
    def test_the_cpu_arena_is_off(self):
        options = session_options()
        self.assertFalse(options.enable_cpu_mem_arena)
        self.assertFalse(options.enable_mem_pattern)


if __name__ == "__main__":
    unittest.main()