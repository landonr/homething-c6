"""Checks the keys that case/deps.py gives the case builders and passes.

A key that is too narrow serves a stale solid or a stale verdict. These checks
edit a copy of the case source and make sure that each key moves when it must.
They also hold the keys narrow, because a key that every edit moves makes each
case experiment a full rebuild.
"""

from pathlib import Path
import re
import shutil
import sys
import tempfile
import unittest

ROOT = Path(__file__).parents[2]
CASE = ROOT / "case"
sys.path.insert(0, str(CASE))

import deps  # noqa: E402

RING = ("RING_", "LED_RING_", "FOOT_", "LIP_", "BORE_")


def graph_of(root):
    """The deps graph of the case source under `root`."""
    home = deps.HERE
    deps.HERE = root
    try:
        return deps.Graph(deps.tracked())
    finally:
        deps.HERE = home


class CaseDeps(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.copy = Path(cls.tmp.name) / "case"
        cls.copy.mkdir()
        for name in ("params.py", "board.py", "cache.py", "deps.py"):
            shutil.copy(CASE / name, cls.copy / name)
        for package in ("model", "checks"):
            shutil.copytree(
                CASE / package, cls.copy / package,
                ignore=shutil.ignore_patterns("__pycache__"),
            )
        cls.before = graph_of(cls.copy)
        cls.parameters = set(deps.Graph([CASE / "params.py"]).nodes)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def edited(self, relative, pattern, replacement):
        """The graph after one regex edit of one file of the copy."""
        path = self.copy / relative
        text = path.read_text()
        changed, count = re.subn(pattern, replacement, text, count=1, flags=re.M)
        self.assertEqual(count, 1, f"{pattern} is not in {relative}")
        path.write_text(changed)
        try:
            return graph_of(self.copy)
        finally:
            path.write_text(text)

    def moved(self, after, name):
        return self.before.key(name) != after.key(name)

    def test_ring_parameter_moves_only_what_reads_the_ring(self):
        after = self.edited("params.py", r"^RING_LOBE_WALL = .*$", "RING_LOBE_WALL = 9.99")
        for name in ("led_ring_insert", "front_shell", "_led_ring_fit", "_fab_walls"):
            self.assertTrue(self.moved(after, name), name)
        for name in (
            "front_blank", "back_shell", "ir_window", "keycap", "keypad_recess_cut",
            "_window_installation", "_support_min_run", "_caps_flush",
        ):
            self.assertFalse(self.moved(after, name), name)

    def test_ir_parameter_moves_only_what_reads_the_window(self):
        after = self.edited("params.py", r"^IR_WINDOW_T = .*$", "IR_WINDOW_T = 9.99")
        for name in ("ir_window", "back_shell", "_window_installation", "_fab_walls"):
            self.assertTrue(self.moved(after, name), name)
        for name in ("front_blank", "front_shell", "led_ring_insert", "keycap", "_led_ring_fit"):
            self.assertFalse(self.moved(after, name), name)

    def test_shared_parameter_moves_every_shell(self):
        after = self.edited("params.py", r"^WALL = .*$", "WALL = 9.99")
        for name in (
            "front_blank", "front_shell", "back_shell", "ir_window",
            "_window_installation", "_led_ring_fit", "_fab_walls", "_interference",
        ):
            self.assertTrue(self.moved(after, name), name)

    def test_function_body_moves_its_callers(self):
        after = self.edited(
            "model/wheel_ring.py", r"^def led_ring_lobes\(flange=False\):$",
            "def led_ring_lobes(flange=False):\n    marker = 1",
        )
        self.assertTrue(self.moved(after, "led_ring_insert"))
        self.assertTrue(self.moved(after, "front_shell"))
        self.assertFalse(self.moved(after, "back_shell"))
        self.assertFalse(self.moved(after, "front_blank"))

    def test_checks_code_moves_the_pass_and_no_builder(self):
        after = self.edited(
            "checks/common.py", r"^class Problem\(str\):$",
            "class Problem(str):\n    marker = 1",
        )
        self.assertTrue(self.moved(after, "_window_installation"))
        self.assertFalse(self.moved(after, "back_shell"))

    def test_docstring_and_comment_move_no_key(self):
        after = self.edited(
            "model/shells.py", r'^(def back_shell\(one_piece=False\):\n    """)',
            r"\1Edited text. ",
        )
        self.assertFalse(self.moved(after, "back_shell"))
        after = self.edited("params.py", r"^WALL = (.*)$", r"WALL = \1  # a comment")
        self.assertFalse(self.moved(after, "back_shell"))

    def test_decorator_and_default_value_are_in_the_key(self):
        after = self.edited(
            "cache.py", r"^def solid\(builder\):$", "def solid(builder):\n    marker = 1"
        )
        for name in ("back_shell", "keycap", "front_blank", "_caps_fit"):
            self.assertTrue(self.moved(after, name), name)
        after = self.edited(
            "model/usb.py", r"\Z",
            "\ndef _probe(depth=params.IR_WINDOW_T):\n    return depth\n",
        )
        self.assertIn("IR_WINDOW_T", after.names("_probe"))

    def test_import_inside_a_function_is_in_the_key(self):
        # led_ring_bore_round() imports face_floor_at in its own body, so the
        # name is a local there. The insert still reads the keypad face.
        self.assertIn("face_floor_at", self.before.names("led_ring_insert"))

    def test_load_time_statement_moves_every_key(self):
        after = self.edited(
            "model/usb.py", r"\Z", "\nfor _item in range(2):\n    pass\n"
        )
        self.assertTrue(after.inits)
        for name in ("back_shell", "keycap", "_caps_flush"):
            self.assertTrue(self.moved(after, name), name)

    def test_dynamic_lookup_moves_every_key(self):
        after = self.edited("model/usb.py", r"\Z", "\n_TABLE = globals()\n")
        for name in ("back_shell", "keycap", "_caps_flush"):
            self.assertTrue(self.moved(after, name), name)

    def test_no_load_time_statement_is_in_every_key(self):
        self.assertEqual(sorted(deps.graph().inits), [])

    def test_front_blank_reads_no_ring_parameter(self):
        names = deps.closure("front_blank")
        ring = sorted(n for n in names & self.parameters if n.startswith(RING))
        self.assertEqual(ring, [])

    def test_every_pass_and_builder_has_a_key(self):
        text = (CASE / "checks" / "cli.py").read_text()
        passes = re.findall(r"^@_check\(.*\)\ndef (\w+)\(", text, flags=re.M)
        self.assertGreater(len(passes), 100)
        builders = []
        for path in (CASE / "model").glob("*.py"):
            builders += re.findall(r"^@cache\.solid\ndef (\w+)\(", path.read_text(), flags=re.M)
        self.assertGreater(len(builders), 10)
        for name in passes + builders:
            self.assertIn(name, deps.graph().nodes)


if __name__ == "__main__":
    unittest.main()
